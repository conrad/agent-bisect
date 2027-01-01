"""Read which tests failed from a pytest JUnit XML report.

The report is written by a command that runs model-written code, so it's untrusted: a
`DOCTYPE` is refused, which rules out entity expansion, and pytest never writes one. The
caller limits the size.
"""

from dataclasses import dataclass
from xml.etree import ElementTree


class JUnitError(ValueError):
    """The data isn't a usable report."""


@dataclass(frozen=True, slots=True)
class JUnitReport:
    failing: tuple[str, ...]
    """`classname::name` of each test that failed or raised an error, once and sorted. A
    module that couldn't be collected has no classname, so it's the name alone."""
    passed: bool
    """Nothing failed, at least one test passed, and there's no nameless testcase, the
    sign of a session cut short. Not every early exit leaves one."""


class _NoDoctype(ElementTree.TreeBuilder):
    # Called before any entity of the DOCTYPE is declared.
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise JUnitError("it has a DOCTYPE")


def parse_junit(data: bytes) -> JUnitReport:
    """Raise JUnitError if `data` isn't a report."""
    parser = ElementTree.XMLParser(target=_NoDoctype())
    try:
        parser.feed(data)
        root = parser.close()
    # The last two come from a declared encoding that can't be used.
    except (ElementTree.ParseError, LookupError, ValueError) as error:
        raise JUnitError(str(error)) from error
    if root.tag not in ("testsuites", "testsuite"):
        raise JUnitError(f"the root element is {root.tag!r}, not a test suite")

    failing: set[str] = set()
    any_passed = False
    cut_short = False
    for case in root.iter("testcase"):
        classname, name = case.get("classname"), case.get("name")
        # pytest leaves a nameless one when `pytest.exit` in a test's body ends the session.
        # From a fixture's setup or teardown, it leaves no trace.
        if not name:
            cut_short = True
        if case.find("failure") is not None or case.find("error") is not None:
            failing.add("::".join(part for part in (classname, name) if part) or "(unnamed)")
        elif name and case.find("skipped") is None:
            any_passed = True
    passed = any_passed and not failing and not cut_short
    return JUnitReport(tuple(sorted(failing)), passed)
