"""Step 11: the JUnit XML parser. The fixtures are trimmed pytest 9 reports."""

from pathlib import Path

import pytest

from agent_bisect.junit import JUnitError, JUnitReport, parse_junit

FIXTURES = Path(__file__).parent / "fixtures" / "junit"


def fixture(name: str) -> bytes:
    return (FIXTURES / f"{name}.xml").read_bytes()


def suite(*cases: str) -> bytes:
    return f"<testsuite>{''.join(cases)}</testsuite>".encode()


PASSING = '<testcase classname="t" name="test_ok"/>'
SKIPPED = '<testcase classname="t" name="test_skip"><skipped/></testcase>'
# What pytest leaves behind for a `pytest.exit`.
NAMELESS = '<testcase time="0.000"/>'


@pytest.mark.parametrize(
    ("name", "report"),
    [
        ("passed", JUnitReport((), passed=True)),
        (
            "failures",
            JUnitReport(
                (
                    "tests.test_auth.TestAccount::test_locked",
                    "tests.test_auth.TestLogin::test_expired[utc::z one]",
                    "tests.test_auth::test_cleanup",
                ),
                passed=False,
            ),
        ),
        ("collection_error", JUnitReport(("tests.test_broken",), passed=False)),
    ],
)
def test_the_fixtures(name: str, report: JUnitReport) -> None:
    assert parse_junit(fixture(name)) == report


def test_testsuite_may_be_the_root() -> None:
    data = suite(PASSING, '<testcase classname="t" name="test_no"><failure/></testcase>')
    assert parse_junit(data) == JUnitReport(("t::test_no",), passed=False)


@pytest.mark.parametrize(
    "case",
    [
        "<testcase><failure/></testcase>",
        '<testcase classname="" name=""><error/></testcase>',
    ],
)
def test_a_failure_without_a_name_is_not_lost(case: str) -> None:
    assert parse_junit(suite(PASSING, case)) == JUnitReport(("(unnamed)",), passed=False)


@pytest.mark.parametrize(
    "cases",
    [(SKIPPED,), (), (PASSING, NAMELESS), (NAMELESS,)],
    ids=["skips-only", "empty", "cut-short", "nothing-ran"],
)
def test_without_evidence_nothing_passed(cases: tuple[str, ...]) -> None:
    assert parse_junit(suite(*cases)) == JUnitReport((), passed=False)


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"<testsuites><testsuite>",
        b"<html/>",
        b'<?xml version="1.0" encoding="nonsense"?><testsuite/>',
        b'<?xml version="1.0" encoding="utf-32"?><testsuite/>',
        b"<!DOCTYPE testsuite><testsuite/>",
        b'<!DOCTYPE testsuite [<!ENTITY a "aaaa">]>'
        b'<testsuite><testcase classname="t" name="&a;"/></testsuite>',
    ],
    ids=["empty", "truncated", "wrong-root", "encoding", "utf-32", "doctype", "entity"],
)
def test_what_is_not_a_report_raises(data: bytes) -> None:
    with pytest.raises(JUnitError):
        parse_junit(data)
