"""
Group Agent 协调器

管理 Edge Agent 群组状态，汇聚异常，群组级决策。
"""

import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field

import httpx

logger = logging.getLogger("group-agent.coordinator")


@dataclass
class AgentState:
    """单个 Edge Agent 的状态"""
    satellite_id: str
    last_update: float = 0.0
    status_summary: dict = field(default_factory=dict)
    recent_anomalies: list = field(default_factory=list)
    anomaly_count: int = 0
    # Edge Agent 通信地址（通过注册或K8s服务发现）
    endpoint: str = ""


class GroupCoordinator:
    """群组协调器 - 管理多个 Edge Agent"""

    def __init__(self, group_id: str):
        self.group_id = group_id
        self.agents: dict[str, AgentState] = {}
        self.total_anomaly_count = 0
        self._http_client = httpx.AsyncClient(timeout=10.0)

    def update_agent_status(
        self, satellite_id: str, summary: dict, timestamp: float
    ):
        """更新 Edge Agent 状态"""
        if satellite_id not in self.agents:
            self.agents[satellite_id] = AgentState(satellite_id=satellite_id)
            logger.info("新 Edge Agent 注册: %s", satellite_id)

        agent = self.agents[satellite_id]
        agent.last_update = timestamp
        agent.status_summary = summary

    def record_anomaly(
        self, satellite_id: str, anomalies: list[dict], telemetry: dict
    ):
        """记录 Edge Agent 上报的异常"""
        if satellite_id not in self.agents:
            self.agents[satellite_id] = AgentState(satellite_id=satellite_id)

        agent = self.agents[satellite_id]
        agent.anomaly_count += len(anomalies)
        self.total_anomaly_count += len(anomalies)

        # 保留最近 100 条异常
        for a in anomalies:
            a["_from_satellite"] = satellite_id
            a["_telemetry_snapshot"] = {
                "system": telemetry.get("system", {}),
                "data_source": telemetry.get("data_source", "unknown"),
            }
        agent.recent_anomalies.extend(anomalies)
        if len(agent.recent_anomalies) > 100:
            agent.recent_anomalies = agent.recent_anomalies[-100:]

    def evaluate_group_anomaly(self) -> dict | None:
        """评估群组级异常 - 多个 Agent 同时报异常"""
        now = time.time()
        recent_window = 60  # 60 秒窗口

        agents_with_anomalies = []
        for sat_id, agent in self.agents.items():
            recent = [
                a for a in agent.recent_anomalies
                if a.get("timestamp", 0)
                and (now - agent.last_update) < recent_window
            ]
            if recent:
                agents_with_anomalies.append({
                    "satellite_id": sat_id,
                    "anomaly_count": len(recent),
                    "severities": [a.get("severity") for a in recent],
                })

        # 超过半数 Agent 报异常 → 群组级告警
        if (
            len(agents_with_anomalies) > 0
            and len(agents_with_anomalies) >= len(self.agents) / 2
        ):
            return {
                "group_id": self.group_id,
                "alert_type": "group_anomaly",
                "timestamp": now,
                "affected_agents": agents_with_anomalies,
                "total_agents": len(self.agents),
                "message": (
                    f"群组 {self.group_id}: "
                    f"{len(agents_with_anomalies)}/{len(self.agents)} "
                    f"个 Agent 报告异常"
                ),
            }
        return None

    def check_stale_agents(self, timeout_sec: float = 120) -> list[str]:
        """检查心跳超时的 Agent"""
        now = time.time()
        stale = []
        for sat_id, agent in self.agents.items():
            if agent.last_update > 0 and (now - agent.last_update) > timeout_sec:
                stale.append(sat_id)
        return stale

    def get_agent_list(self) -> list[dict]:
        """获取所有 Agent 简要信息"""
        now = time.time()
        return [
            {
                "satellite_id": a.satellite_id,
                "last_update": a.last_update,
                "stale": (now - a.last_update) > 120 if a.last_update > 0 else True,
                "anomaly_count": a.anomaly_count,
            }
            for a in self.agents.values()
        ]

    def get_agent_info(self, satellite_id: str) -> dict | None:
        """获取特定 Agent 详细信息"""
        agent = self.agents.get(satellite_id)
        if not agent:
            return None
        return {
            "satellite_id": agent.satellite_id,
            "last_update": agent.last_update,
            "status_summary": agent.status_summary,
            "anomaly_count": agent.anomaly_count,
            "recent_anomalies": agent.recent_anomalies[-10:],
            "endpoint": agent.endpoint,
        }

    def get_group_summary(self) -> dict:
        """获取群组汇总"""
        now = time.time()
        active = sum(
            1 for a in self.agents.values()
            if a.last_update > 0 and (now - a.last_update) < 120
        )
        return {
            "group_id": self.group_id,
            "total_agents": len(self.agents),
            "active_agents": active,
            "total_anomaly_count": self.total_anomaly_count,
            "timestamp": now,
            "agents": self.get_agent_list(),
        }

    async def forward_command(
        self, target: str, command: str, params: dict
    ) -> list[dict]:
        """转发指令到 Edge Agent"""
        results = []

        if target == "all":
            targets = list(self.agents.values())
        else:
            agent = self.agents.get(target)
            targets = [agent] if agent else []

        for agent in targets:
            if not agent.endpoint:
                results.append({
                    "satellite_id": agent.satellite_id,
                    "success": False,
                    "message": "无可用端点",
                })
                continue
            try:
                resp = await self._http_client.post(
                    f"{agent.endpoint}/command",
                    json={
                        "command": command,
                        "params": params,
                        "source": f"group-{self.group_id}",
                    },
                )
                results.append({
                    "satellite_id": agent.satellite_id,
                    "success": resp.status_code == 200,
                    "data": resp.json(),
                })
            except Exception as e:
                results.append({
                    "satellite_id": agent.satellite_id,
                    "success": False,
                    "message": str(e),
                })

        return results
