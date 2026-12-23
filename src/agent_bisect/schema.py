"""Load the bundled JSON Schemas and validate documents against them."""

import json
from functools import cache
from importlib.resources import files
from typing import Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

type SchemaName = Literal["task", "localize", "golden"]


class SchemaError(ValueError):
    """A document doesn't match its schema."""


@cache
def load_schema(name: SchemaName) -> dict[str, Any]:
    text = files("agent_bisect.schemas").joinpath(f"{name}.schema.json").read_text()
    schema: dict[str, Any] = json.loads(text)
    Draft202012Validator.check_schema(schema)
    return schema


def validate(name: SchemaName, document: object) -> None:
    """Raise SchemaError, naming the first problem and where it is, if `document` is invalid."""
    validator = Draft202012Validator(load_schema(name))
    try:
        # validate() raises the most relevant error (jsonschema's best_match).
        validator.validate(document)  # pyright: ignore[reportUnknownMemberType]
    except ValidationError as error:
        where = "/".join(str(p) for p in error.absolute_path) or "(top level)"
        raise SchemaError(f"invalid {name} document at {where}: {error.message}") from None
