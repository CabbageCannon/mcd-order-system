from __future__ import annotations


class McpError(Exception):
    code = "MCP_ERROR"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class McpConfigurationError(McpError):
    code = "MCP_CONFIGURATION_ERROR"


class McpConnectionError(McpError):
    code = "MCP_CONNECTION_ERROR"


class McpProtocolError(McpError):
    code = "MCP_PROTOCOL_ERROR"


class McpToolMissingError(McpError):
    code = "MCP_TOOL_MISSING"


class McpToolSchemaChangedError(McpError):
    code = "MCP_TOOL_SCHEMA_CHANGED"


class McpCreateUnknownResultError(McpError):
    code = "UNKNOWN_CREATE_RESULT"
