"""Tests for the crawl checks."""

import json
from pathlib import Path

import pytest

from ops_manager_sdk.generator import checks
from ops_manager_sdk.generator.checks import (
    CheckReport,
    CrawlCheck,
    CrawlSnapshot,
    Issue,
    check_empty_resources,
    check_failed_documents,
    check_missing_endpoints,
    format_report,
    run_crawl_checks,
)


def _entry(doc_url: str = "https://example.test/api/get-one/", **overrides) -> dict:
    entry = {
        "title": "Get One",
        "endpoints": ["GET /groups/{PROJECT-ID}"],
        "status": 200,
        "doc_url": doc_url,
    }
    entry.update(overrides)
    return entry


def test_empty_resources_reports_resource_without_entries() -> None:
    snapshot = CrawlSnapshot(
        api_docs={
            "Empty": [],
            "Full": [_entry()],
        }
    )

    issues = check_empty_resources(snapshot)

    assert [issue.resource for issue in issues] == ["Empty"]
    assert "has no API entry" in issues[0].message


def test_empty_resources_reports_normalized_resource_without_entries() -> None:
    snapshot = CrawlSnapshot(
        api_docs={"Full": [_entry()]},
        normalized_api_docs={"FullResource": [_entry()], "EmptyResource": []},
    )

    issues = check_empty_resources(snapshot)

    assert [issue.resource for issue in issues] == ["EmptyResource"]
    assert "normalized" in issues[0].message


def test_empty_resources_accepts_complete_crawl() -> None:
    snapshot = CrawlSnapshot(
        api_docs={"Full": [_entry()]},
        normalized_api_docs={"FullResource": [_entry()]},
    )

    assert check_empty_resources(snapshot) == []


def test_failed_documents_reports_non_success_statuses() -> None:
    snapshot = CrawlSnapshot(
        api_docs={
            "Broken": [
                _entry(status=404, doc_url="https://example.test/not-found/"),
                _entry(status=None, doc_url="https://example.test/no-status/"),
            ]
        }
    )

    issues = check_failed_documents(snapshot)

    assert len(issues) == 2
    assert {issue.doc_url for issue in issues} == {
        "https://example.test/not-found/",
        "https://example.test/no-status/",
    }


def test_missing_endpoints_reports_documents_without_endpoints() -> None:
    snapshot = CrawlSnapshot(
        api_docs={
            "Partial": [
                _entry(),
                _entry(doc_url="https://example.test/empty/", endpoints=[]),
            ]
        }
    )

    issues = check_missing_endpoints(snapshot)

    assert [issue.doc_url for issue in issues] == ["https://example.test/empty/"]


def test_run_crawl_checks_runs_only_the_given_checks() -> None:
    snapshot = CrawlSnapshot(api_docs={"Empty": []})
    custom = CrawlCheck(
        name="custom",
        description="returns nothing",
        function=lambda _snapshot: [],
    )

    report = run_crawl_checks(snapshot, checks=[custom])

    assert not report.issues
    assert report.passed == ["custom"]
    assert report.failed is False


def test_run_crawl_checks_reports_a_check_that_raises_and_keeps_going() -> None:
    snapshot = CrawlSnapshot(api_docs={"Empty": []})

    def broken(_snapshot: CrawlSnapshot) -> list[Issue]:
        raise RuntimeError("boom")

    report = run_crawl_checks(
        snapshot,
        checks=[
            CrawlCheck(name="broken", description="raises", function=broken),
            CrawlCheck(
                name="empty",
                description="finds the empty resource",
                function=check_empty_resources,
            ),
        ],
    )

    assert report.errors == {"broken": "RuntimeError: boom"}
    assert "empty" in report.issues
    assert report.failed is True


def test_crawl_check_registers_the_function() -> None:
    registered_before = list(checks.REGISTERED_CHECKS)

    @checks.crawl_check("test-only-check", "registered by the test suite")
    def test_only_check(_snapshot: CrawlSnapshot) -> list[Issue]:
        return []

    try:
        assert "test-only-check" in [check.name for check in checks.REGISTERED_CHECKS]
        assert not test_only_check(CrawlSnapshot(api_docs={}))
    finally:
        checks.REGISTERED_CHECKS[:] = registered_before


def test_format_report_lists_issues_and_errors() -> None:
    report = CheckReport(
        passed=["fine"],
        issues={"empty-resources": [Issue(resource="Empty", message="has no API entry")]},
        errors={"broken": "RuntimeError: boom"},
    )

    text = format_report(report)

    assert "empty-resources: 1 issue(s)" in text
    assert "Empty: has no API entry" in text
    assert "broken: check raised RuntimeError: boom" in text


def test_format_report_without_findings() -> None:
    assert format_report(CheckReport(passed=["fine"])) == "All checks passed."


def test_snapshot_load_reads_crawl_files(tmp_path: Path) -> None:
    api_docs = {"Full": [_entry()]}
    (tmp_path / "api_docs.json").write_text(json.dumps(api_docs), encoding="utf-8")
    normalized = {"FullResource": [_entry()]}
    (tmp_path / "normalized_api_docs.json").write_text(json.dumps(normalized), encoding="utf-8")

    snapshot = CrawlSnapshot.load(tmp_path)

    assert snapshot.api_docs == api_docs
    assert snapshot.normalized_api_docs == normalized
    assert snapshot.total_entries == 1


def test_snapshot_load_without_normalized_file(tmp_path: Path) -> None:
    (tmp_path / "api_docs.json").write_text(json.dumps({"Full": []}), encoding="utf-8")

    snapshot = CrawlSnapshot.load(tmp_path)

    assert snapshot.normalized_api_docs is None


def test_snapshot_load_requires_api_docs(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="make crawl"):
        CrawlSnapshot.load(tmp_path)
