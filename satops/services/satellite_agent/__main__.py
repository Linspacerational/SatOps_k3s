"""SatOps Satellite Agent MCP Server 入口"""

from .adapter import mcp

if __name__ == "__main__":
    mcp.run(transport="stdio")
