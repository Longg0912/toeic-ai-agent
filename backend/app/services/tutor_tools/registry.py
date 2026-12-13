"""Core ToolRegistry, ToolDefinition, and validation exceptions for the TOEIC Tutor Agent."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Callable

from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)


class ToolError(RuntimeError):
    """Base exception for Tutor Tool errors."""


class ToolInputError(ToolError):
    """Raised when a tool name or its arguments are invalid."""


class UnknownToolError(ToolInputError):
    """Raised when the requested tool is not registered."""


class ToolExecutionError(ToolError):
    """Raised when a registered tool fails during execution."""


ToolHandler = Callable[
    [Session, int, dict[str, Any]],
    dict[str, Any],
]


@dataclass(frozen=True)
class ToolDefinition:
    """Provider-independent definition of one callable tool."""

    name: str
    description: str
    parameters: dict[str, Any]
    handler: ToolHandler


class ToolRegistry:
    """Register, validate, and execute Tutor tools."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolDefinition] = {}

    def register(self, definition: ToolDefinition) -> None:
        """Register a new tool without allowing duplicate names."""

        if not definition.name.strip():
            raise ValueError("Tool name must not be empty.")

        if definition.name in self._tools:
            raise ValueError(
                f"Tool '{definition.name}' is already registered."
            )

        self._tools[definition.name] = definition

    def get(self, name: str) -> ToolDefinition:
        """Return a registered tool definition."""

        definition = self._tools.get(name)

        if definition is None:
            raise UnknownToolError(
                f"Unknown Tutor tool: '{name}'."
            )

        return definition

    def get_all(self) -> tuple[ToolDefinition, ...]:
        """Return all registered tool definitions."""

        return tuple(self._tools.values())

    @staticmethod
    def _validate_arguments(
        definition: ToolDefinition,
        arguments: dict[str, Any],
    ) -> None:
        """Validate arguments against the supported JSON Schema subset."""

        if not isinstance(arguments, dict):
            raise ToolInputError(
                "Tool arguments must be a JSON object."
            )

        schema = definition.parameters

        if schema.get("type") != "object":
            raise ToolInputError(
                "Tool parameter schema must define an object."
            )

        properties = schema.get("properties", {})
        required = schema.get("required", [])

        if not isinstance(properties, dict):
            raise ToolInputError(
                "Invalid tool parameter properties."
            )

        if not isinstance(required, list):
            raise ToolInputError(
                "Invalid tool required parameters."
            )

        unknown_keys = set(arguments) - set(properties)

        if (
            unknown_keys
            and schema.get("additionalProperties", False) is False
        ):
            raise ToolInputError(
                "Unexpected tool arguments: "
                + ", ".join(sorted(unknown_keys))
            )

        missing_keys = set(required) - set(arguments)

        if missing_keys:
            raise ToolInputError(
                "Missing required tool arguments: "
                + ", ".join(sorted(missing_keys))
            )

        for key, value in arguments.items():
            property_schema = properties[key]
            expected_type = property_schema.get("type")

            if expected_type == "integer":
                if (
                    not isinstance(value, int)
                    or isinstance(value, bool)
                ):
                    raise ToolInputError(
                        f"Argument '{key}' must be an integer."
                    )

            elif expected_type == "string":
                if not isinstance(value, str):
                    raise ToolInputError(
                        f"Argument '{key}' must be a string."
                    )

            elif expected_type == "boolean":
                if not isinstance(value, bool):
                    raise ToolInputError(
                        f"Argument '{key}' must be a boolean."
                    )

            minimum = property_schema.get("minimum")
            maximum = property_schema.get("maximum")

            if minimum is not None and value < minimum:
                raise ToolInputError(
                    f"Argument '{key}' must be at least {minimum}."
                )

            if maximum is not None and value > maximum:
                raise ToolInputError(
                    f"Argument '{key}' must not exceed {maximum}."
                )

    def execute(
        self,
        name: str,
        arguments: dict[str, Any],
        db: Session,
        student_id: int,
    ) -> dict[str, Any]:
        """Validate and execute a tool for the authenticated student."""

        if (
            not isinstance(student_id, int)
            or isinstance(student_id, bool)
            or student_id <= 0
        ):
            raise ToolInputError(
                "Authenticated student ID is invalid."
            )

        definition = self.get(name)

        self._validate_arguments(
            definition=definition,
            arguments=arguments,
        )

        try:
            return definition.handler(
                db,
                student_id,
                arguments,
            )

        except ToolError:
            raise

        except Exception as exc:
            logger.exception(
                "Tutor tool execution failed: tool=%s",
                name,
            )

            raise ToolExecutionError(
                f"Tool '{name}' could not be executed."
            ) from exc
