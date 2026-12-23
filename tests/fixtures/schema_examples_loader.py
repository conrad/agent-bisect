"""Load schema examples, for tests that check other data against the same shapes."""

import json
from pathlib import Path
from typing import Any

from agent_bisect.interfaces import JsonObject

EXAMPLES = Path(__file__).parent / "schema_examples"


def golden_with_bad_action(action: JsonObject) -> dict[str, Any]:
    golden: dict[str, Any] = json.loads((EXAMPLES / "golden.valid.json").read_text())
    golden["bad_action"] = action
    return golden
