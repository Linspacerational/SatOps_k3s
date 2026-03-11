"""
卫星 Agent 适配器 (Satellite Agent Adapter)

封装与 k3s 边缘集群的通信，管理树莓派卫星节点上的工作负载。
地面服务器通过此适配器向真实卫星集群下发指令、查询状态。

对应 MCP 工具前缀: agent_*, beam_*, rf_*
"""
