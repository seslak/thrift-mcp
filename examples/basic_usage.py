"""Minimal in-process example for Thrift helpers.

For real MCP usage, run server.py as a stdio MCP server. This example only
shows how the gateway handler can be called from Python tests or scripts.
"""

from server import thrift_gateway

text, structured, result = thrift_gateway({
    "action": "count_tokens",
    "params": {"text": "hello from thrift", "profile": "balanced"},
})

print(text)
print(structured)
