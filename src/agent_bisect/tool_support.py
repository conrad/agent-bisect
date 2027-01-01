"""What every tool needs: its input schema, validation and structured errors."""

from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import ValidationError

from agent_bisect.interfaces import JsonObject, JsonValue, Observation, ToolSpec

_MAX_ERROR_CHARS = 500


class ToolError(Exception):
    """Something the model can put right, to be returned as an error observation."""

    def __init__(self, code: str, message: str, **data: JsonValue) -> None:
        super().__init__(message)
        self.code = code
        self.data = data


def validate_input(spec: ToolSpec, arguments: dict[str, Any]) -> None:
    validator = Draft202012Validator(spec.input_schema)
    try:
        validator.validate(arguments)  # pyright: ignore[reportUnknownMemberType]
    except ValidationError as error:
        where = "/".join(str(p) for p in error.absolute_path) or "(top level)"
        raise ToolError("invalid_input", f"invalid input at {where}: {error.message}") from None


def error_observation(code: str, message: str, **data: JsonValue) -> Observation:
    # Messages quote the model's input, which can be huge. The middle is what goes: the
    # field is named at the start, and jsonschema puts the expected type at the end.
    if len(message) > _MAX_ERROR_CHARS:
        half = _MAX_ERROR_CHARS // 2
        message = f"{message[:half]} … {message[-half:]}"
    return Observation(content=message, is_error=True, data={"error": code, **data})


def object_schema(required: list[str], **properties: JsonObject) -> JsonObject:
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
