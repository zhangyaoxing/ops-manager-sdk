"""Consistency checks for the crawled API documentation.

A check inspects the crawl result and reports the problems it finds. Checks do
not change the data and never raise on their own: a check that raises is
reported with its error so one broken check cannot hide the other results.

Adding a check
--------------
Decorate a function with :func:`crawl_check`. It receives a
:class:`CrawlSnapshot` and returns an iterable of :class:`Issue`::

    @crawl_check("my-check", "What the check guarantees.")
    def check_something(snapshot: CrawlSnapshot) -> list[Issue]:
        return [Issue(resource=name, message="...") for name in ...]

Registered checks are picked up by :func:`run_crawl_checks`, which the ``crawl``
command runs automatically and which ``python -m ops_manager_sdk.generator check``
runs on its own, so no registration list has to be edited.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from loguru import logger


@dataclass(frozen=True)
class Issue:
    """One problem found by a check.

    Attributes:
        message: Human readable description of the problem.
        resource: First-level ``api_docs.json`` key (or normalized class name) the
            issue belongs to. Empty for issues that are not specific to a resource.
        doc_url: Documentation page that caused the issue, when there is one.
    """

    message: str
    resource: str = ""
    doc_url: str = ""

    def __str__(self) -> str:
        location = self.resource or "<crawl>"
        if self.doc_url:
            location = f"{location} ({self.doc_url})"
        return f"{location}: {self.message}"


@dataclass(frozen=True)
class CrawlSnapshot:
    """The crawl output a check works on.

    Attributes:
        api_docs: Content of ``api_docs.json``, keyed by resource name.
        normalized_api_docs: Content of ``normalized_api_docs.json``, keyed by
            resource class name. ``None`` when the file has not been written.
    """

    api_docs: dict[str, list[dict[str, Any]]]
    normalized_api_docs: dict[str, list[dict[str, Any]]] | None = None

    @classmethod
    def load(cls, home_dir: Path) -> CrawlSnapshot:
        """Load the crawl output from ``home_dir``.

        Args:
            home_dir: Directory holding ``api_docs.json`` and, optionally,
                ``normalized_api_docs.json``.

        Raises:
            FileNotFoundError: If ``api_docs.json`` does not exist.

        Returns:
            The snapshot of the files on disk.
        """
        api_docs_file = home_dir / "api_docs.json"
        if not api_docs_file.exists():
            raise FileNotFoundError(
                f"API documentation not found at {api_docs_file}. Run `make crawl` first."
            )
        normalized_file = home_dir / "normalized_api_docs.json"
        return cls(
            api_docs=json.loads(api_docs_file.read_text(encoding="utf-8")),
            normalized_api_docs=(
                json.loads(normalized_file.read_text(encoding="utf-8"))
                if normalized_file.exists()
                else None
            ),
        )

    @property
    def total_entries(self) -> int:
        """Number of crawled API entries over all resources."""
        return sum(len(entries) for entries in self.api_docs.values())


CheckFunction = Callable[[CrawlSnapshot], Iterable[Issue]]


@dataclass(frozen=True)
class CrawlCheck:
    """A registered check.

    Attributes:
        name: Short identifier, used in logs.
        description: What the check guarantees.
        function: The check implementation.
    """

    name: str
    description: str
    function: CheckFunction


@dataclass
class CheckReport:
    """Result of running one or more checks.

    Attributes:
        passed: Names of the checks that found nothing.
        issues: Issues found, grouped by check name.
        errors: Checks that raised instead of returning issues.
    """

    passed: list[str] = field(default_factory=list)
    issues: dict[str, list[Issue]] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)

    @property
    def failed(self) -> bool:
        """True when at least one issue was found or a check raised."""
        return bool(self.issues or self.errors)

    @property
    def issue_count(self) -> int:
        """Total number of issues over all checks."""
        return sum(len(found) for found in self.issues.values())


REGISTERED_CHECKS: list[CrawlCheck] = []


def crawl_check(name: str, description: str) -> Callable[[CheckFunction], CheckFunction]:
    """Register a function as a crawl check.

    Args:
        name: Short identifier, used in logs.
        description: What the check guarantees.

    Returns:
        The decorator that registers the function and returns it unchanged.
    """

    def register(function: CheckFunction) -> CheckFunction:
        REGISTERED_CHECKS.append(CrawlCheck(name=name, description=description, function=function))
        return function

    return register


def run_crawl_checks(
    snapshot: CrawlSnapshot, checks: Iterable[CrawlCheck] | None = None
) -> CheckReport:
    """Run checks against the crawl output.

    Args:
        snapshot: The crawl output to inspect.
        checks: Checks to run. Defaults to every registered check.

    Returns:
        The report with the issues grouped by check name.
    """
    report = CheckReport()
    for check in REGISTERED_CHECKS if checks is None else checks:
        try:
            found = list(check.function(snapshot))
        # Any failure of one check is reported and the remaining checks still run.
        except Exception as exc:  # pylint: disable=broad-exception-caught
            report.errors[check.name] = f"{type(exc).__name__}: {exc}"
            logger.error(f"Check {check.name!r} failed: {type(exc).__name__}: {exc}")
            continue
        if found:
            report.issues[check.name] = found
        else:
            report.passed.append(check.name)
    return report


def iter_issues(report: CheckReport) -> Iterator[tuple[str, Issue]]:
    """Yield every issue of the report together with the name of its check.

    Args:
        report: The report to iterate over.

    Yields:
        Pairs of check name and issue.
    """
    for check_name, found in report.issues.items():
        for issue in found:
            yield check_name, issue


def format_report(report: CheckReport) -> str:
    """Render the report as multi-line text, one line per issue.

    Args:
        report: The report to render.

    Returns:
        The text to show to the user.
    """
    lines: list[str] = []
    for check_name, found in report.issues.items():
        lines.append(f"{check_name}: {len(found)} issue(s)")
        lines.extend(f"  - {issue}" for issue in found)
    lines.extend(f"{name}: check raised {error}" for name, error in report.errors.items())
    if not lines:
        lines.append("All checks passed.")
    return "\n".join(lines)


@crawl_check(
    "empty-resources",
    "Every crawled resource must contain at least one API entry.",
)
def check_empty_resources(snapshot: CrawlSnapshot) -> list[Issue]:
    """Report resources that were seen but produced no API entry.

    An empty list means the crawler created the resource key while none of the
    pages mapped to it produced an entry. That happens when every page of the
    resource failed to load, when the page layout no longer matches the crawler,
    or when the resource name changed between the pages of one crawl.

    Args:
        snapshot: The crawl output to inspect.

    Returns:
        One issue per empty resource, for both the crawled and the normalized
        documentation.
    """
    issues = [
        Issue(resource=resource_name, message="resource exists but has no API entry")
        for resource_name, entries in sorted(snapshot.api_docs.items())
        if not entries
    ]
    for class_name, normalized_entries in sorted((snapshot.normalized_api_docs or {}).items()):
        if not normalized_entries:
            issues.append(
                Issue(resource=class_name, message="normalized resource has no API entry")
            )
    return issues


@crawl_check(
    "failed-documents",
    "Every crawled document must report a successful HTTP status.",
)
def check_failed_documents(snapshot: CrawlSnapshot) -> list[Issue]:
    """Report documents whose last crawl did not return a successful status.

    Args:
        snapshot: The crawl output to inspect.

    Returns:
        One issue per document with a missing or non 2xx status.
    """
    issues: list[Issue] = []
    for resource_name, entries in sorted(snapshot.api_docs.items()):
        for entry in entries:
            status = entry.get("status")
            if status is None or status < 200 or status >= 300:
                issues.append(
                    Issue(
                        resource=resource_name,
                        message=f"last crawl returned status {status}",
                        doc_url=str(entry.get("doc_url", "")),
                    )
                )
    return issues


@crawl_check(
    "missing-endpoints",
    "Every crawled document must describe at least one endpoint.",
)
def check_missing_endpoints(snapshot: CrawlSnapshot) -> list[Issue]:
    """Report documents that produced no endpoint.

    Args:
        snapshot: The crawl output to inspect.

    Returns:
        One issue per document without endpoints.
    """
    return [
        Issue(
            resource=resource_name,
            message="document describes no endpoint",
            doc_url=str(entry.get("doc_url", "")),
        )
        for resource_name, entries in sorted(snapshot.api_docs.items())
        for entry in entries
        if not entry.get("endpoints")
    ]
