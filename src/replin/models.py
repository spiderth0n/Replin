"""Pydantic models describing an MCP server and its tools."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, model_validator


class ToolParameter(BaseModel):
    """A single named argument of a tool."""

    name: str
    type: str = "string"
    description: str = ""
    required: bool = False
    default: Any = None
    enum: list[Any] | None = None


class Tool(BaseModel):
    """A tool exposed by an MCP server."""

    name: str
    description: str = ""
    parameters: list[ToolParameter] = Field(default_factory=list)
    # Original JSON Schema, kept verbatim when the tool came from a live server.
    input_schema: dict[str, Any] | None = None

    @model_validator(mode="before")
    @classmethod
    def _accept_mcp_shape(cls, data: Any) -> Any:
        """Accept raw MCP tool dicts (camelCase inputSchema) as well as native ones."""
        if isinstance(data, dict) and "inputSchema" in data:
            data = dict(data)
            schema = data.pop("inputSchema") or {}
            data.setdefault("input_schema", schema)
            if "parameters" not in data:
                data["parameters"] = _parameters_from_schema(schema)
        return data

    def json_schema(self) -> dict[str, Any]:
        """JSON Schema for this tool's arguments."""
        if self.input_schema is not None:
            return self.input_schema
        properties: dict[str, Any] = {}
        for p in self.parameters:
            prop: dict[str, Any] = {"type": p.type}
            if p.description:
                prop["description"] = p.description
            if p.enum is not None:
                prop["enum"] = p.enum
            if p.default is not None:
                prop["default"] = p.default
            properties[p.name] = prop
        schema: dict[str, Any] = {"type": "object", "properties": properties}
        required = [p.name for p in self.parameters if p.required]
        if required:
            schema["required"] = required
        return schema


class ServerManifest(BaseModel):
    """Everything Replin needs to know to package an MCP server."""

    name: str
    version: str = "0.0.0"
    description: str = ""
    transport: str = "stdio"
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    tools: list[Tool] = Field(default_factory=list)
    permissions: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    size_mb: float = 0.0

    @property
    def tool_count(self) -> int:
        return len(self.tools)


def _parameters_from_schema(schema: dict[str, Any]) -> list[ToolParameter]:
    props = (schema or {}).get("properties") or {}
    required = set((schema or {}).get("required") or [])
    params: list[ToolParameter] = []
    for name, spec in props.items():
        spec = spec if isinstance(spec, dict) else {}
        raw_type = spec.get("type", "string")
        if isinstance(raw_type, list):
            raw_type = next((t for t in raw_type if t != "null"), "string")
        params.append(
            ToolParameter(
                name=name,
                type=str(raw_type),
                description=spec.get("description", ""),
                required=name in required,
                default=spec.get("default"),
                enum=spec.get("enum"),
            )
        )
    return params
