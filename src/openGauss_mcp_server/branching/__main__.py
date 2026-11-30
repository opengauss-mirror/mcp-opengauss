"""Isolated branch-only stdio MCP server: python -m openGauss_mcp_server.branching."""

from mcp.server.fastmcp import FastMCP

from .tools import register_tools

app = FastMCP("openGauss_branching")
register_tools(app)

if __name__ == "__main__":
    app.run(transport="stdio")
