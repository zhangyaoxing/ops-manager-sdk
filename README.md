# Ops Manager SDK Generator

This tool is used to generate MongoDB Ops Manager SDKs. Currently only Python SDK is done for Ops Manager 9.0.

## How Is It Built
The SDK code is generated based on the [Ops Mananger API document](https://www.mongodb.com/docs/ops-manager/current/api/).
1. Playwright is used to crawl pages listed in the sitemap.
2. Metadata of each API endpoint is extracted from the page.
3. The code generator uses the metadata to generate Python code SDK.

You can find the original metadata extracted from API documents in the file `.data/api_docs.json`. It's then normalized and saved in `.data/normalized_api_docs.json`.

## Configuration
The generator reads its configuration from a `.env` file in the project root. Copy the template and adjust as needed — every variable is optional:
```bash
cp .env.example .env
```

| Variable | Default | Description |
| --- | --- | --- |
| `SITEMAP_URL` | `https://www.mongodb.com/docs/ops-manager/current/sitemap-0.xml` | Sitemap used to discover the API documentation pages. |
| `API_BASE_URL` | `https://www.mongodb.com/docs/ops-manager/current/reference/api/` | Only sitemap entries with this prefix are treated as API documents. |
| `HOME_DIR` | `.data` | Directory holding `api_docs.json` and `normalized_api_docs.json`. Relative paths are resolved against the working directory the command starts in. |
| `EXPIRE_DAYS` | `7` | Number of days after which a crawled API document expires and gets recrawled. |
| `LOG_LEVEL` | `INFO` | Loguru log level, one of `CRITICAL`, `ERROR`, `WARNING`, `SUCCESS`, `INFO`, `DEBUG`, `TRACE`. |
| `ENV` | `INFO` | Set to `DEVELOPMENT` to crawl only a few pages per run before stopping. |
| `FORCE_CRAWL` | `0` | Set to `1`, `true` or `yes` to ignore the cached `api_docs.json` and recrawl everything. |

`SITEMAP_URL` and `API_BASE_URL` are not set in `.env.example`. They default to the `current` alias of the documentation site, so the generator always follows the newest published documents. The documentation version is the `DOCS_VERSION` constant in `src/ops_manager_sdk/generator/config.py`; changing it (for example to `v9.0`) pins the generator to that versioned documentation, and uncommenting the two variables in `.env` overrides the URLs without touching the code.

Exported environment variables take precedence over `.env`, so `FORCE_CRAWL=1 make crawl` still works.

## How to Use
The `Makefile` has some targets that can help you run the code:

### Crawl the Documents
```bash
make crawl
```
This will crawl the document in the `.data/api_docs.json` which are:
- Older than `EXPIRE_DAYS` days (7 by default), or
- Returned non-200 HTTP response.

If the crawls are all successful, it will generate a normalized version of the API metadata `.data/normalized_api_docs.json`. The normalized metadata fixes some known issues, and is easier to use for code generation.

The crawl then runs the [crawl checks](#check-the-crawl-result), so a problem such as a resource that ended up empty shows up right away.

### Recrawl the Documents
If there are new API endpoints added, or if you simply want to recrawl all the document, use this target:
```bash
make recrawl
```

### Check the Crawl Result
```bash
make check
```
This inspects the crawled data without touching it and reports the problems it finds. `make crawl` and `make recrawl` run it automatically; the command exits with a non-zero status when it finds an issue, so it also works in CI.

The checks live in [`src/ops_manager_sdk/generator/checks.py`](src/ops_manager_sdk/generator/checks.py). Each check is a function that receives a `CrawlSnapshot` and returns the `Issue` objects it found; decorate it with `crawl_check` and it is picked up automatically by `make check` and by the crawl itself:

```python
@crawl_check("my-check", "What the check guarantees.")
def check_something(snapshot: CrawlSnapshot) -> list[Issue]:
    return [Issue(resource=name, message="...") for name in ...]
```

The built-in `empty-resources` check reports every resource that was seen during the crawl but produced no API entry, which usually means that all its pages failed to load or that the page layout no longer matches the crawler. `failed-documents` and `missing-endpoints` report documents that did not return a successful status or that describe no endpoint.

### Reset and Crawl
If you wish to recrawl all documents of a certain resource, use the reset target. It will set the `status` of each document to `404`, so in the next crawl run, the documents can be recrawled.
```bash
make reset KEY=SnapshotSchedule
make crawl
```

### Generate Python SDK Code
After crawling the document, you can generate code for Python SDK
```bash
make pygen
```

### Format Generated Code
Optional. Use Black to format the generated code:
```bash
make format-resources
```

### Lint the Generator Code
```bash
make lint
```
This runs [ruff](https://docs.astral.sh/ruff/) first and then pylint on `src/` and `tests/`. Ruff reads its settings from `[tool.ruff]` in `pyproject.toml`; the generated SDK under `pyomsdk/` is excluded because it is produced by `make pygen` and linted/documented separately in that repository.

## Known Issues
- The API document website has rate limits and sometimes you can't finish crawling all documents and get 403 forbidden. In this case, wait for a few minutes and try again. It will auto retry the failed URLs.
- The document is not always accurate. Sometimes I have to make reasonable assumptions. For example, the necessity can be missing. In this case the parameter is always marked as `optional`. These problems will be gone when we fix the document.