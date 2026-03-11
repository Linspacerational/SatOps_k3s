"""
Satellite Agent MCP 适配器

MCP Server，暴露 K3s 集群管理和 Edge Agent 通信工具。
运行在地面服务器，Agent 通过 MCP 协议调用。

调用链:
  LLM/Agent → MCP → adapter.py → tools.py → client.py → kubectl/HTTP → Edge Agent
"""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "SatOps Satellite Agent Adapter",
    instructions=(
        "卫星 Agent 管理适配器 - 通过 K3s 管理卫星边缘节点和 Edge Agent。\n\n"
        "能力:\n"
        "- 集群管理: 列出节点/Pod/Deployment，滚动重启，扩缩容\n"
        "- Agent 通信: 健康检查、状态查询、遥测获取、异常查询\n"
        "- 指令下发: 向指定或全部 Edge Agent 发送控制指令\n"
        "- 服务发现: 自动发现集群中活跃的 Edge Agent\n\n"
        "所有 Agent HTTP 通信通过 K8s NodePort 进行。"
    ),
)

# tools.py 中的 @mcp.tool() 装饰器会自动注册到此实例
from . import tools  # noqa: E402, F401
