"""
Satellite Agent MCP Tools

定义所有与卫星 Agent / K3s 集群交互的 MCP Tool。
工具分为两类:
  - 集群管理工具 (同步, 通过 kubectl)
  - Edge Agent HTTP 工具 (异步, 通过 httpx)
"""

import os
from functools import lru_cache

from .adapter import mcp
from .client import K3sClient


@lru_cache
def _get_client() -> K3sClient:
    return K3sClient(
        kubeconfig=os.environ.get("KUBECONFIG", "/etc/rancher/k3s/k3s.yaml"),
        namespace=os.environ.get("K3S_NAMESPACE", "satops"),
    )


# ── 集群管理工具 (L0 只读) ───────────────────────────────────────


@mcp.tool()
def agent_list_nodes() -> list[dict]:
    """
    列出 K3s 集群中的所有节点

    返回每个节点的名称、架构、操作系统、Ready 状态及内网 IP。
    安全等级: L0 (只读)
    """
    return _get_client().list_nodes()


@mcp.tool()
def agent_list_pods(label_selector: str = "") -> list[dict]:
    """
    列出 satops 命名空间下的 Pod

    Args:
        label_selector: K8s 标签选择器，如 "app=edge-agent"。留空返回全部。

    安全等级: L0 (只读)
    """
    return _get_client().list_pods(label_selector)


@mcp.tool()
def agent_list_deployments() -> list[dict]:
    """
    列出 satops 命名空间下的所有 Deployment

    安全等级: L0 (只读)
    """
    return _get_client().list_deployments()


# ── 集群管理工具 (L1-L2 写操作) ──────────────────────────────────


@mcp.tool()
def agent_delete_pod(pod_name: str) -> str:
    """
    删除指定 Pod (触发 Deployment 自动重建)

    Args:
        pod_name: Pod 名称

    安全等级: L2 (危险操作)
    """
    return _get_client().delete_pod(pod_name)


@mcp.tool()
def agent_rollout_restart(deployment_name: str) -> str:
    """
    滚动重启 Deployment

    Args:
        deployment_name: Deployment 名称，如 "edge-agent" 或 "group-agent"

    安全等级: L2 (危险操作)
    """
    return _get_client().rollout_restart(deployment_name)


@mcp.tool()
def agent_scale(deployment_name: str, replicas: int) -> str:
    """
    调整 Deployment 副本数

    Args:
        deployment_name: Deployment 名称
        replicas: 目标副本数 (0-10)

    安全等级: L2 (危险操作)
    """
    if not 0 <= replicas <= 10:
        raise ValueError("副本数应在 0-10 之间")
    return _get_client().scale_deployment(deployment_name, replicas)


@mcp.tool()
def agent_apply_manifest(manifest_path: str) -> str:
    """
    应用 K8s manifest 文件

    Args:
        manifest_path: manifest YAML 文件的绝对路径

    安全等级: L2 (危险操作)
    """
    return _get_client().apply_manifest(manifest_path)


# ── Edge Agent HTTP 工具 (L0 只读) ──────────────────────────────


@mcp.tool()
async def agent_health_check(agent_url: str) -> dict:
    """
    检查 Edge Agent 健康状态

    Args:
        agent_url: Agent 的 HTTP 地址，如 "http://<PI01_IP>:30080"

    安全等级: L0 (只读)
    """
    return await _get_client().health_check(agent_url)


@mcp.tool()
async def agent_get_status(agent_url: str) -> dict:
    """
    获取卫星当前状态 (运行模式、最新遥测、异常计数等)

    Args:
        agent_url: Agent 的 HTTP 地址

    安全等级: L0 (只读)
    """
    return await _get_client().get_satellite_status(agent_url)


@mcp.tool()
async def agent_get_telemetry(agent_url: str, limit: int = 50) -> dict:
    """
    获取 Edge Agent 最近的遥测数据

    Args:
        agent_url: Agent 的 HTTP 地址
        limit: 返回条数上限 (1-1000)

    安全等级: L0 (只读)
    """
    return await _get_client().get_satellite_telemetry(
        agent_url, min(max(limit, 1), 1000),
    )


@mcp.tool()
async def agent_get_anomalies(agent_url: str) -> dict:
    """
    获取 Edge Agent 检测到的异常列表

    Args:
        agent_url: Agent 的 HTTP 地址

    安全等级: L0 (只读)
    """
    return await _get_client().get_satellite_anomalies(agent_url)


# ── Edge Agent 指令工具 (L1) ────────────────────────────────────


@mcp.tool()
async def agent_send_command(
    agent_url: str,
    command: str,
    params: dict | None = None,
    priority: int = 1,
) -> dict:
    """
    向 Edge Agent 发送操作指令

    Args:
        agent_url: Agent 的 HTTP 地址
        command: 指令名称，如 "set_mode", "switch_band", "adjust_attitude" 等
        params: 指令参数字典
        priority: 优先级 0(最高)-3(最低)

    安全等级: L1 (普通写入)
    """
    return await _get_client().send_command(agent_url, command, params, priority)


# ── 服务发现工具 ─────────────────────────────────────────────────


@mcp.tool()
def agent_discover() -> list[dict]:
    """
    自动发现集群中所有活跃的 Edge Agent

    通过 K3s Service 查找 app=edge-agent 的 Running Pod，
    返回每个 Agent 的名称、节点、IP 和访问 URL。

    安全等级: L0 (只读)
    """
    return _get_client().discover_edge_agents()


@mcp.tool()
async def agent_broadcast_command(
    command: str,
    params: dict | None = None,
) -> list[dict]:
    """
    向所有活跃的 Edge Agent 广播指令

    自动发现所有活跃 Agent 并逐一发送指令。

    Args:
        command: 指令名称
        params: 指令参数

    返回每个 Agent 的执行结果列表。

    安全等级: L1 (普通写入)
    """
    return await _get_client().broadcast_command(command, params)
