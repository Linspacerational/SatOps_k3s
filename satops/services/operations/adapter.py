"""
Operations MCP 适配器

MCP Server，暴露卫星本体/载荷操控工具。
运行在地面服务器，Agent 通过 MCP 协议调用。

调用链 (保证真实性):
  LLM/Agent → MCP → adapter → tools → OperationsClient
    → HTTP POST → Edge Agent (pi01) /command     （模拟星地上行链路）
    → Edge Agent 执行 → UDP feedback → Sim Server  （模拟星地下行链路）
    → Sim Server 更新 Basilisk 参数 → 新遥测 UDP → Edge Agent
"""

from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "SatOps Operations Adapter",
    instructions=(
        "卫星操作控制适配器 - 通过 Edge Agent 间接控制卫星本体和载荷。\n\n"
        "能力:\n"
        "- 姿态控制: 调整卫星 roll/pitch/yaw\n"
        "- 电源管理: 切换运行模式 (normal/eco/safe/emergency)\n"
        "- 通信控制: 切换频段 (Ka/Ku/S/X)、调整波束指向\n"
        "- 遥测配置: 调整数据采集间隔\n"
        "- 诊断复位: 获取诊断信息、重置异常计数器\n\n"
        "⚠️ 所有物理参数有严格范围约束，防止无效值。\n"
        "⚠️ 控制指令通过 HTTPS 发送到卫星(Edge Agent)，卫星通过 UDP 回传。"
    ),
)

# tools.py 中的 @mcp.tool() 装饰器自动注册到此实例
from . import tools  # noqa: E402, F401
