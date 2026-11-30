import importlib
import os
import re
import subprocess
import sys

import pytest

from ops_manager_sdk.generator import config
from ops_manager_sdk.generator.version import Version

PYPROJECT_FILE = config.PROJECT_ROOT / "pyproject.toml"


def test_docs_version_tracks_the_current_documentation() -> None:
    """DOCS_VERSION pins the generator to the live documentation.

    The documentation is versioned by major and minor (v8.0, v9.0, ...), but those
    URLs keep the content of a released version forever. The SDK must be generated
    from the newest published documents, so the generator follows the versionless
    "current" alias, which the documentation site keeps up to date.
    """
    assert config.DOCS_VERSION == "current"
    assert re.fullmatch(r"current|v\d+\.\d+", config.DOCS_VERSION)

    # The project version is still parsed independently of the documentation version.
    declared = re.search(
        r'^version = "([^"]+)"', PYPROJECT_FILE.read_text(encoding="utf-8"), re.MULTILINE
    )
    assert declared is not None, "pyproject.toml declares no [project] version"
    assert config.PROJECT_VERSION == Version.parse(declared.group(1))  # noqa: SIM300


@pytest.mark.skipif(
    "SITEMAP_URL" in os.environ or "API_BASE_URL" in os.environ,
    reason="the documentation URLs are overridden in the environment",
)
def test_documentation_urls_default_to_the_docs_version() -> None:
    reloaded = importlib.reload(config)
    docs_base_url = f"https://www.mongodb.com/docs/ops-manager/{config.DOCS_VERSION}"

    assert reloaded.SITEMAP_URL == f"{docs_base_url}/sitemap-0.xml"  # noqa: SIM300
    assert reloaded.API_BASE_URL == f"{docs_base_url}/reference/api/"  # noqa: SIM300


@pytest.mark.parametrize(
    "imports",
    [
        # crawler_factory first: it imports config.DOCS_VERSION at module level.
        "import ops_manager_sdk.generator.crawler_factory; import ops_manager_sdk.generator.utils",
        # utils first: it imports crawler_factory at module level.
        "import ops_manager_sdk.generator.utils; import ops_manager_sdk.generator.crawler_factory",
        # the entry point of the CLI.
        "import ops_manager_sdk.generator.__main__",
    ],
)
def test_generator_modules_import_without_cycles(imports: str) -> None:
    """The generator modules must be importable in any order (see the config module)."""
    subprocess.run([sys.executable, "-c", imports], check=True, capture_output=True)
