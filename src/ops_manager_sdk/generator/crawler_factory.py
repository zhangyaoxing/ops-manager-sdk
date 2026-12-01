import os
import re
import time
from datetime import datetime, timezone
from typing import Any, ClassVar, Literal

import httpx
from loguru import logger
from playwright.sync_api import (
    Browser,
    BrowserContext,
    Locator,
    Page,
    Playwright,
    Response,
    sync_playwright,
)
from playwright.sync_api import (
    TimeoutError as PlaywrightTimeoutError,
)

from ops_manager_sdk.generator.config import DOCS_VERSION
from ops_manager_sdk.generator.html_to_markdown import html_to_markdown

DOCS_BASE_URL: str = (
    f"https://www.mongodb.com/docs/ops-manager/{DOCS_VERSION}/reference/api/"
)
"""Prefix shared by every documentation page that describes one API endpoint."""

FRAGMENT_CRAWLERS: list[tuple[str, str]] = [
    ("create-org-api-key-access-list", "organization_access_lists"),
    ("/events/get-all", "events"),
    ("/measures/", "events"),
    ("/third-party-integration-settings-create/", "integration"),
    ("/third-party-integration-settings-update/", "integration"),
    ("/get-all-hosts-in-group/", "get_all_hosts_in_one_project"),
    ("/get-all-invitations/", "invitations"),
    ("/automation-status-full/", "automation_status"),
    ("/update-one-snapshot-schedule-by-cluster-id/", "update_ss"),
    ("/restorejobs/create-one-restore-job", "create_one_restore_job"),
]
"""Crawlers selected by a distinctive fragment of the documentation path."""

EXACT_URL_CRAWLERS: list[tuple[str, str]] = [
    ("kmip-keys/get-master-key/", "group_id_to_project_id"),
    ("kmip-keys/rotate-master-key/", "group_id_to_project_id"),
    ("third-party-integration-settings-create/", "group_id_to_project_id"),
    ("backup/get-snapshot-schedule/", "group_id_to_project_id"),
    ("log-collections/log-collections-get-one/", "missing_header_4_cols"),
    ("performance-advisor/get-slow-queries/", "missing_header_4_cols"),
    ("performance-advisor/get-suggested-indexes/", "missing_header_4_cols"),
    ("restorejobs/get-all-restore-jobs-for-one-cluster/", "missing_header_4_cols"),
    ("global-alerts-get-all/", "missing_header_5_cols"),
    ("log-collections/log-collections-get-all/", "missing_header_5_cols"),
    ("usage/create-one-report/", "missing_header_5_cols"),
    ("diagnostics/get-project-diagnostic-archive/", "missing_header_5_cols"),
    (
        "admin/backup/snapshot/filesystemconfigs/get-all-file-system-store-configurations/",
        "missing_header_5_cols",
    ),
    (
        "admin/backup/snapshot/s3configs/get-all-s3-blockstore-configurations/",
        "missing_header_5_cols",
    ),
    ("clusters/clusters-get-all-key/", "duplicate_base_url"),
    ("third-party-integration-settings-get-all/", "duplicate_base_url"),
    ("om-log-collections/om-log-collections-submit/", "server_log_collection"),
    ("global-alert-configurations-test-one/", "no_base_url"),
    ("alert-configurations-test-config/", "no_base_url"),
    ("root/", "root"),
    ("automation-config/update-automation-config/", "automation"),
    ("automation-config/update-automation-config-no-secrets/", "automation"),
]
"""Crawlers selected by the exact documentation page they handle."""


def select_crawler_name(url: str) -> str:
    """Select the name of the crawler that handles the given documentation URL.

    The documentation is not consistent, so a few pages need a more forgiving or a
    slightly different extractor. The checks are tried in order and the first match
    wins: path fragments first, then exact document URLs, then the fallback.
    """
    for fragment, crawler_name in FRAGMENT_CRAWLERS:
        if fragment in url:
            return crawler_name
    for document_path, crawler_name in EXACT_URL_CRAWLERS:
        if url == f"{DOCS_BASE_URL}{document_path}":
            return crawler_name
    return "standard"


class StandardCrawler:
    LOCATORS: ClassVar[dict[str, str]] = {
        "title": "xpath=(//h1)[1]",
        "name": "xpath=(//a[@aria-current='page'])[1]",
        "description": "xpath=(//div[@class='body'])[1]/section[1]/p[1]",
        "base_url": "xpath=(//div[@class='body'])[1]//p[contains(text(), 'Base URL')][1]/code[1]",
        "endpoints": "xpath=(//h2[contains(text(), 'Resource') or contains(text(), 'Request') or contains(text(), 'Syntax') or contains(text(), 'Endpoint')])[1]/following-sibling::div[contains(@class, 'intro-code-block')]//pre",
        "path_params": "xpath=(//h3[contains(text(), 'Path Parameters')])[1]/following-sibling::div[1]/table",
        "query_params": "xpath=(//h3[contains(text(), 'Query Parameters')])[1]/following-sibling::div/table",
        "body_params": "xpath=(//h3[contains(text(), 'Body Parameters')])[1]/following-sibling::div/table",
        "body_desc": "xpath=(//h3[contains(text(), 'Body Parameters')])[1]/following-sibling::p[1]",
        # The resource name is the last breadcrumb that links to a resource page, for example
        # ".../reference/api/access-list/" for the "Access List" resource. It must not be read
        # from the page body: the "Back/Next" navigation there also links to API pages and the
        # first such link is not the resource of the current page.
        "resource": (
            "xpath=(//nav[contains(@class, 'Breadcrumbs')]"
            "//li/a[contains(@href, '/reference/api/')])[last()]"
        ),
    }
    COLUMN_MAPPING: tuple[int, int, int, int, int] = (0, 0, 0, 0, 0)

    def __init__(self, context: BrowserContext):
        self.context: BrowserContext = context

    def _column_mapping(self, params_locator: Locator) -> tuple[int, int, int, int, int]:
        """Determines the column indices for parameter name, type, required status, description, and default value.
        Args:
            params_locator: A Playwright Locator pointing to the parameter table in the API documentation.
        Returns:
            A tuple containing the column indices for name, type, required status, description, and default value.
        """
        header_locator = params_locator.locator("xpath=./thead/tr/th")
        name_col, type_col, required_col, desc_col, default_col = self.COLUMN_MAPPING
        for i in range(header_locator.count()):
            header_text = header_locator.nth(i).inner_text().strip().lower()
            # The column name of parameter name varies.
            if (
                "name" in header_text
                or "parameter" in header_text
                or "path element" in header_text
                or "field" in header_text
            ):
                name_col = i + 1
            elif "type" in header_text:
                type_col = i + 1
            elif "required" in header_text or "necessity" in header_text:
                required_col = i + 1
            elif "description" in header_text:
                desc_col = i + 1
            elif "default" in header_text:
                default_col = i + 1
            # name_col = 1
        return name_col, type_col, required_col, desc_col, default_col

    def _parse_param_row(
        self,
        param: Locator,
        columns: tuple[int, int, int, int, int],
        overrides: tuple[str | None, str | None],
    ) -> dict[str, Any]:
        """Extracts one parameter row from the parameter table of the document.

        `overrides` holds the optional (required, type) values that replace whatever the
        document claims; `page_url` is taken from the row for the debug messages.
        """
        required_override, type_override = overrides
        page_url: str = param.page.url
        param_name: str = param.locator(f"xpath=./td[{columns[0]}]").inner_text()
        # In some pages the parameter is surrounded by {}.
        # The [n] indicates the parameter is an array, which is already known from the type.
        param_name = param_name.replace("[n]", "").strip("{}")
        param_type: str = "string"
        if type_override is not None:
            param_type = type_override
        else:
            param_type_locator = param.locator(f"xpath=./td[{columns[1]}]")
            if param_type_locator.count() > 0:
                param_type = param_type_locator.inner_text()
        # If param_name is one of the following, overwrite the type.
        # Because some pages have incorrect type for these parameters
        if param_name in ["pageNum", "itemsPerPage"]:
            param_type = "number"
        if param_name in ["envelope", "pretty"]:
            param_type = "boolean"

        # Not every parameter table has a "Default" column, and some have no "Necessity"
        # column either. Missing columns are recorded as 0 by _column_mapping.
        desc_locator: Locator = param.locator(f"xpath=./td[{columns[3]}]")
        if desc_locator.count() == 0 and columns[2] != 0:
            # Some documents put the description in the necessity column.
            desc_locator = param.locator(f"xpath=./td[{columns[2]}]")
        desc: str = (
            html_to_markdown(desc_locator.inner_html())
            if desc_locator.count() > 0
            else "No description."
        )
        if (
            param_name != "envelope"
            and desc_locator.locator("xpath=(.//table|.//ul)").count() > 0
        ):
            # The debug message keeps the parameter on one line.
            logger.debug(
                f"Parameter {param_name.replace(chr(10), ' ')} ({page_url}) has a table"
                " in its description."
            )
        if param_type == "object" and "." in param_name:
            logger.debug(f"Parameter {param_name} ({page_url}) type may be wrong.")

        required: str = (
            required_override
            if required_override is not None
            else self._required_from_document(param, columns[2], desc, param_name)
        )
        if "\nrequired" in param_name.lower():
            param_name = param_name.split("\n")[0]
        param_name = param_name.replace("\n", "").strip()

        default_locator: Locator = param.locator(f"xpath=./td[{columns[4]}]")
        default_value: str | None = None
        if default_locator.count() > 0:
            default_value = default_locator.inner_text() or None
        return {
            "name": param_name,
            "type": param_type,
            "required": required,
            "description": desc,
            "default": default_value,
        }

    @staticmethod
    def _required_from_document(
        param: Locator, required_col: int, desc: str, param_name: str
    ) -> str:
        """Reads the required status of one parameter from the document."""
        required_locator = param.locator(f"xpath=./td[{required_col}]")
        if required_locator.count() > 0:
            return required_locator.inner_text()
        if "required" in desc.lower() or "required" in param_name.lower():
            return "Required"
        return "Optional"

    def _get_params(self, params_locator: Locator, **kwargs) -> list[dict[str, Any]]:
        """Extracts parameters from the given locator.
        Args:
            params_locator: A Playwright Locator pointing to the parameter rows in the API documentation.
            kwargs: Optional keyword arguments for parameter extraction.
                - required_override: If provided, this value will be used for the "required" field of all parameters, overriding any value found in the document.
                - type_override: If provided, this value will be used for the "type" field of all parameters, overriding any value found in the document.
        Returns:
            A list of dictionaries, each representing a parameter with its name, type, required status, and default value.
        """
        overrides = (kwargs.get("required_override"), kwargs.get("type_override"))
        params: list[dict[str, Any]] = []

        # In some documents, the parameters are listed in multiple tables instead of one table.
        # So we need to loop through all tables to get the parameters.
        tables: list = params_locator.all()
        for table in tables:
            columns = self._param_columns(table, tables[0])
            params.extend(
                self._parse_param_row(param, columns, overrides)
                for param in table.locator("xpath=./tbody/tr").all()
            )
        return params

    def _param_columns(
        self, table: Locator, first_table: Locator
    ) -> tuple[int, int, int, int, int]:
        """Determine the column positions of name, type, required, description and default.

        The documentation renders the same columns in different orders and sometimes omits
        one of them, so the header row is authoritative. Tables that have no header row are
        resolved from their cell count, because a page may contain both a three column path
        parameter table and a four column query parameter table.
        """
        has_header: bool = table.locator("xpath=./thead/tr/th").count() > 0
        if has_header:
            return self._column_mapping(table)
        columns = self._columns_from_cell_count(table)
        if columns is not None:
            return columns
        # Unknown layout: fall back to the first table of the page, then to the crawler default.
        columns = self._column_mapping(first_table)
        if columns != self.COLUMN_MAPPING:
            return columns
        logger.warning(
            "Cannot determine column mapping for parameters. Fallback to default mapping."
        )
        return (1, 0, 0, 0, 0)

    @staticmethod
    def _columns_from_cell_count(table: Locator) -> tuple[int, int, int, int, int] | None:
        """Infer the column positions from the cell count of a table without a header row."""
        rows = table.locator("xpath=./tbody/tr")
        if rows.count() == 0:
            return None
        cell_count: int = rows.first.locator("xpath=./td").count()
        layouts: dict[int, tuple[int, int, int, int, int]] = {
            # name, type, necessity, description, default
            5: (1, 2, 3, 4, 5),
            # name, type, description, default
            4: (1, 2, 0, 3, 4),
            # name, type, description
            3: (1, 2, 0, 3, 0),
            # name, type
            2: (1, 2, 0, 0, 0),
        }
        return layouts.get(cell_count)

    def get_title(self, page: Page) -> str:
        title_locator = page.locator(self.LOCATORS["title"])
        if title_locator.count() > 0:
            title: str = title_locator.inner_text()
            logger.debug(f"Extracted title: {title} from {page.url}")
            return title
        logger.warning(f"No title found in document: {page.url}")
        return "Untitled API"

    def get_base_url(self, page: Page) -> str:
        base_url_locator = page.locator(self.LOCATORS["base_url"])
        if base_url_locator.count() > 0:
            base_url: str = base_url_locator.inner_text()
            base_url = base_url.split("{PORT}")[1].strip()
            base_url = base_url.removesuffix("/")
            logger.debug(f"Extracted base URL: {base_url} from {page.url}")
            return base_url
        logger.warning(f"No base URL found in document: {page.url}")
        return ""

    def get_resource_name(self, page: Page) -> str:
        resource_name_locator = page.locator(self.LOCATORS["resource"])
        if resource_name_locator.count() > 0:
            breadcrumb = resource_name_locator.last.inner_text().strip().replace("\n", " ")
            resource_name: str = re.sub(r"[^a-zA-Z0-9]", "", breadcrumb.title())
            if resource_name:
                logger.debug(f"Extracted resource name: {resource_name} from {page.url}")
                return resource_name
        logger.warning(f"No resource name found in document: {page.url}")
        return "Root"

    def get_action_name(self, page: Page) -> str:
        action_name_locator = page.locator(self.LOCATORS["name"])
        if action_name_locator.count() > 0:
            action_name: str = action_name_locator.inner_text()
            logger.debug(f"Extracted action name: {action_name} from {page.url}")
            return action_name
        logger.warning(f"No name found in document: {page.url}")
        return "Unknown Action Name"

    def get_description(self, page: Page) -> str:
        description_locator = page.locator(self.LOCATORS["description"])
        if description_locator.count() > 0:
            description: str = html_to_markdown(description_locator.inner_html())
            logger.debug(f"Extracted description: {description} from {page.url}")
            if "Base URL" not in description:
                return description
        logger.debug(f"No description found in document: {page.url}")
        return "No description."

    def get_endpoints(self, page: Page) -> list[str]:
        endpoints = page.locator(self.LOCATORS["endpoints"]).all_inner_texts()
        logger.debug(f"Extracted endpoints: {endpoints} from {page.url}")
        return endpoints

    def get_path_params(self, page: Page) -> list[dict[str, Any]]:
        # All path parameters are required. Sometimes documents miss the "Required" column.
        # All path parameters are of type string.
        # Sometimes documents miss the "Type" column or have incorrect type for path parameters.
        return self._get_params(
            page.locator(self.LOCATORS["path_params"]),
            required_override="Required",
            type_override="string",
        )

    def get_query_params(self, page: Page) -> list[dict[str, Any]]:
        return self._get_params(page.locator(self.LOCATORS["query_params"]))

    def get_body_params(self, page: Page) -> list[dict[str, Any]]:
        return self._get_params(page.locator(self.LOCATORS["body_params"]))

    def get_body_description(self, page: Page) -> str:
        body_desc_locator = page.locator(self.LOCATORS["body_desc"])
        if body_desc_locator.count() > 0:
            body_desc: str = body_desc_locator.inner_text()
            if "array of" in body_desc.lower():
                return "array"

        return "object"

    def _extract_document(self, page: Page, url: str, status: int | None) -> dict[str, Any]:
        """Extracts the API metadata from an already loaded documentation page."""
        return {
            "title": self.get_title(page),
            "base_url": self.get_base_url(page),
            "name": self.get_action_name(page),
            "description": self.get_description(page),
            "endpoints": self.get_endpoints(page),
            "path_params": self.get_path_params(page),
            "query_params": self.get_query_params(page),
            "body_params": self.get_body_params(page),
            "body_type": self.get_body_description(page),
            "capture_time": datetime.now(timezone.utc).isoformat(),
            "doc_url": url,
            "status": status,
        }

    def crawl(
        self,
        url: str,
        wait_until: (
            Literal["commit", "domcontentloaded", "load", "networkidle"] | None
        ) = "domcontentloaded",
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Fetches the API documentation page and extracts the metadata from it.
        Args:
            url: The API documentation page to crawl.
            wait_until: The Playwright load state to wait for before extracting the
                content. Use "networkidle" for pages rendered by JavaScript.
        Returns:
            The resource name and the extracted API documentation.
        """
        page: Page | None = None
        status: int | None = 500
        try:
            page = self.context.new_page()
            res: Response | None = page.goto(url, wait_until=wait_until)
            status = res.status if res else None
            if status is None or status >= 300 or status < 200:
                raise httpx.HTTPError(f"Failed to load page with status code: {status}")

            if len(self.get_endpoints(page)) == 0:
                logger.warning(
                    f"No endpoints found for URL: {url}. Skipping this API documentation."
                )
                return None, None
            return self.get_resource_name(page), self._extract_document(page, url, status)
        except (httpx.HTTPError, AttributeError, PlaywrightTimeoutError) as exc:
            logger.error(f"Error processing URL {url}: {exc}")
            if isinstance(exc, PlaywrightTimeoutError):
                time.sleep(10)
        finally:
            if page is not None:
                page.close()
        return "Root", {
            "title": "Error",
            "capture_time": datetime.now(timezone.utc).isoformat(),
            "doc_url": url,
            "status": status,
        }


class OrganizationAccessListsCrawler(StandardCrawler):
    def get_body_params(self, page: Page) -> list[dict[str, Any]]:
        params = super().get_body_params(page)
        for param in params:
            param["name"] = param["name"].replace("[i].", "")
        return params


class EventsCrawler(StandardCrawler):
    LOCATORS = StandardCrawler.LOCATORS.copy()

    def __init__(self, context) -> None:
        super().__init__(context)
        # This is a special handling for the following page which has a different structure for body parameters.
        # f https://www.mongodb.com/docs/ops-manager/{DOCS_VERSION}/reference/api/events/
        self.LOCATORS["query_params"] = (
            "xpath=(//h3[contains(text(), 'Query Parameters')])[1]/following-sibling::section/div/table"
        )


class GroupIDtoProjectIDCrawler(StandardCrawler):
    def get_endpoints(self, page: Page) -> list[str]:
        # Special handling for the integration pages where the "groupId" is used instead of "projectId".
        endpoints = super().get_endpoints(page)
        endpoints = [endpoint.replace("{GROUP-ID}", "{PROJECT-ID}") for endpoint in endpoints]
        endpoints = [endpoint.replace("/CLUSTER-ID/", "/{CLUSTER-ID}/") for endpoint in endpoints]
        return endpoints

    def get_path_params(self, page: Page) -> list[dict[str, Any]]:
        path_params = super().get_path_params(page)
        for param in path_params:
            if param["name"] == "GROUP-ID":
                param["name"] = "PROJECT-ID"
        return path_params


class IntegrationCrawler(GroupIDtoProjectIDCrawler):
    def get_description(self, page) -> str:
        return """Use the following dataclasses to pass the integration settings:
- PagerDutyIntegrationSettings
- SlackIntegrationSettings
- DatadogIntegrationSettings
- HipChatIntegrationSettings
- OpsgenieIntegrationSettings
- VictorOpsIntegrationSettings
- WebhookIntegrationSettings
- MicrosoftTeamsIntegrationSettings
- PrometheusIntegrationSettings
"""

    def get_body_params(self, page) -> list[dict[str, Any]]:
        return [
            {
                "name": "type",
                "type": "string",
                "required": "Required",
                "description": "The type of the third-party integration.",
                "default": None,
            }
        ]


# The tables of these pages used to have no header row and needed a fixed column mapping. The
# crawler now detects the columns from the header row or, when it is missing, from the cell count.
class MissingHeader4ColsCrawler(StandardCrawler):
    pass


class MissingHeader5ColsCrawler(StandardCrawler):
    pass


class InvitationsCrawler(StandardCrawler):
    pass


class GetAllHostsInOneProjectCrawler(StandardCrawler):
    def get_query_params(self, page: Page) -> list[dict[str, Any]]:
        params: list[dict[str, Any]] = super().get_query_params(page)
        params[-1]["name"] = "clusterId"
        return params


class AutomationStatusCrawler(StandardCrawler):
    def get_endpoints(self, page: Page) -> list[str]:
        endpoints = [e.replace("/GROUP-ID/", "/{GROUP-ID}/") for e in super().get_endpoints(page)]
        return list(endpoints)


class UpdateSSCrawler(StandardCrawler):
    def get_base_url(self, page):
        return "/api/public/v1.0"


class DuplicateBaseURLCrawler(GroupIDtoProjectIDCrawler):
    def get_endpoints(self, page):
        endpoints = super().get_endpoints(page)
        endpoints = [e.replace("/api/public/v1.0", "") for e in endpoints]
        return endpoints


class ServerLogCollectionCrawler(StandardCrawler):
    LOCATORS = StandardCrawler.LOCATORS.copy()

    def __init__(self, context) -> None:
        super().__init__(context)
        # This is a special handling for the following page which has a different structure for body parameters.
        # f https://www.mongodb.com/docs/ops-manager/{DOCS_VERSION}/reference/api/om-log-collections/om-log-collections-submit/
        self.LOCATORS["body_params"] = (
            "xpath=((//h3[contains(text(), 'Body Parameters')])[1]/following-sibling::div/table)[1]"
        )


class NoBaseUrlCrawler(StandardCrawler):
    def get_base_url(self, page: Page) -> str:
        return "/api/public/v1.0"

    def get_endpoints(self, page: Page) -> list[str]:
        endpoints = super().get_endpoints(page)
        endpoints = [e.replace("/api/public/v1.0", "") for e in endpoints]
        return endpoints


class RootCrawler(StandardCrawler):
    def get_resource_name(self, page: Page) -> str:
        return "Root"


class AutomationCrawler(StandardCrawler):
    def get_body_description(self, page: Page) -> str:
        return "any"


# This page loads content asynchronously. Need to wait for the content to load.
# f https://www.mongodb.com/docs/ops-manager/{DOCS_VERSION}/reference/api/restorejobs/create-one-restore-job-for-one-cluster/
class CreateOneRestoreJobCrawler(StandardCrawler):
    def crawl(
        self,
        url: str,
        wait_until: (
            Literal["commit", "domcontentloaded", "load", "networkidle"] | None
        ) = "networkidle",
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Crawls the page once the JavaScript on it has finished running.
        The content of this page is rendered asynchronously, so waiting only for
        "domcontentloaded" extracts the metadata before it is present.
        Args:
            url: The API documentation page to crawl.
            wait_until: The Playwright load state to wait for.
        Returns:
            The resource name and the extracted API documentation.
        """
        return super().crawl(url, wait_until=wait_until)


class CrawlerFactory:
    crawlers: ClassVar[dict[str, StandardCrawler]] = {}
    playwright: Playwright
    browser: Browser

    @staticmethod
    def initiate_crawler() -> None:
        is_debug: bool = os.getenv("ENV", "").upper() == "DEVELOPMENT"
        CrawlerFactory.playwright = sync_playwright().start()
        CrawlerFactory.browser = CrawlerFactory.playwright.chromium.launch(headless=not is_debug)
        context = CrawlerFactory.browser.new_context()
        context.set_default_timeout(10000)
        CrawlerFactory.crawlers["standard"] = StandardCrawler(context)
        CrawlerFactory.crawlers["organization_access_lists"] = OrganizationAccessListsCrawler(
            context
        )
        CrawlerFactory.crawlers["events"] = EventsCrawler(context)
        CrawlerFactory.crawlers["group_id_to_project_id"] = GroupIDtoProjectIDCrawler(context)
        CrawlerFactory.crawlers["integration"] = IntegrationCrawler(context)
        CrawlerFactory.crawlers["missing_header_4_cols"] = MissingHeader4ColsCrawler(context)
        CrawlerFactory.crawlers["missing_header_5_cols"] = MissingHeader5ColsCrawler(context)
        CrawlerFactory.crawlers["invitations"] = InvitationsCrawler(context)
        CrawlerFactory.crawlers["get_all_hosts_in_one_project"] = GetAllHostsInOneProjectCrawler(
            context
        )
        CrawlerFactory.crawlers["automation_status"] = AutomationStatusCrawler(context)
        CrawlerFactory.crawlers["update_ss"] = UpdateSSCrawler(context)
        CrawlerFactory.crawlers["duplicate_base_url"] = DuplicateBaseURLCrawler(context)
        CrawlerFactory.crawlers["server_log_collection"] = ServerLogCollectionCrawler(context)
        CrawlerFactory.crawlers["no_base_url"] = NoBaseUrlCrawler(context)
        CrawlerFactory.crawlers["root"] = RootCrawler(context)
        CrawlerFactory.crawlers["automation"] = AutomationCrawler(context)
        CrawlerFactory.crawlers["create_one_restore_job"] = CreateOneRestoreJobCrawler(context)

    @staticmethod
    def close() -> None:
        CrawlerFactory.browser.close()
        CrawlerFactory.playwright.stop()

    @staticmethod
    def crawl(original_url: str) -> tuple[str | None, dict[str, Any] | None]:
        crawler_name = select_crawler_name(original_url.lower())
        return CrawlerFactory.crawlers[crawler_name].crawl(original_url)
