import json
from pathlib import Path

import pytest

from agent_bisect.schema import SchemaError, SchemaName, load_schema, validate
from fixtures.sample import TASK_FILE

EXAMPLES = Path(__file__).parent / "fixtures" / "schema_examples"
NAMES: tuple[SchemaName, ...] = ("task", "localize", "golden")


def examples(kind: str) -> list[Path]:
    return sorted(EXAMPLES.glob(f"*.{kind}.*json"))


def schema_of(path: Path) -> SchemaName:
    name = path.name.split(".")[0]
    assert name in NAMES
    return name


@pytest.mark.parametrize("name", NAMES)
def test_schema_is_valid_draft_2020_12(name: SchemaName) -> None:
    assert load_schema(name)["$schema"].endswith("2020-12/schema")


@pytest.mark.parametrize("name", NAMES)
def test_every_schema_has_valid_and_invalid_examples(name: SchemaName) -> None:
    assert any(schema_of(p) == name for p in examples("valid"))
    assert any(schema_of(p) == name for p in examples("invalid"))


@pytest.mark.parametrize("path", examples("valid"), ids=lambda p: p.name)
def test_valid_examples_validate(path: Path) -> None:
    validate(schema_of(path), json.loads(path.read_text()))


@pytest.mark.parametrize("path", examples("invalid"), ids=lambda p: p.name)
def test_invalid_examples_are_rejected(path: Path) -> None:
    with pytest.raises(SchemaError, match=f"invalid {schema_of(path)} document"):
        validate(schema_of(path), json.loads(path.read_text()))


def test_error_names_the_location() -> None:
    with pytest.raises(SchemaError, match=r"at limits/max_steps: 0 is less than the minimum"):
        validate("task", {"id": "t", "prompt": "p", "workspace": "w", "limits": {"max_steps": 0}})


def test_sample_task_file_is_valid() -> None:
    validate("task", json.loads(TASK_FILE.read_text()))
