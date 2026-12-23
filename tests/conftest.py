"""Test-suite policy shared by every test.

- `slow`, `bench` and `real_model` tests are skipped unless the `-m`
  expression names that marker (for example `pytest -m slow`). So
  `-m "not slow"` still skips `real_model`, which spends tokens.
- Sockets are blocked (`--disable-socket` in pyproject) except in
  `real_model` tests.
"""

import pytest

OPT_IN_MARKERS = ("slow", "bench", "real_model")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    markexpr = str(config.getoption("markexpr", default="") or "")
    for item in items:
        if item.get_closest_marker("real_model") is not None:
            item.add_marker(pytest.mark.enable_socket)
        for name in OPT_IN_MARKERS:
            if name in markexpr:
                continue
            if item.get_closest_marker(name) is not None:
                item.add_marker(pytest.mark.skip(reason=f"{name} tests run only with -m {name}"))
                break
