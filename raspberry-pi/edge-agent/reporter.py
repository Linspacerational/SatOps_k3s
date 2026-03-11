"""
状态上报模块

Edge Agent 向 Group Agent / 地面服务器上报：
- 周期性状态汇报（包含最近遥测数据摘要）
- 实时异常告警（检测到严重异常时立即上报）

协议设计：
- HTTP → Group Agent (星间链路, 优先)
- HTTP → 地面服务器 (星地链路, 备用/同时)
"""

import logging
import os
import time

import httpx

logger = logging.getLogger("edge-agent.reporter")

GROUP_AGENT_URL = os.environ.get("GROUP_AGENT_URL", "")


class StatusReporter:
    """状态上报器 - 向 Group Agent 和地面服务器汇报"""

    def __init__(
        self,
        satellite_id: str,
        ground_server_url: str,
        group_agent_url: str = "",
        timeout: float = 10.0,
    ):
        self.satellite_id = satellite_id
        self.ground_server_url = ground_server_url.rstrip("/")
        self.group_agent_url = (group_agent_url or GROUP_AGENT_URL).rstrip("/")
        self.timeout = timeout
        self.failure_count = 0
        self._client = httpx.AsyncClient(timeout=timeout)

    async def report_status(self, recent_telemetry: list[dict]):
        """周期性状态上报 - 优先上报到 Group Agent，同时上报地面"""
        payload = {
            "satellite_id": self.satellite_id,
            "report_type": "periodic",
            "timestamp": time.time(),
            "summary": self._summarize(recent_telemetry),
            "sample_count": len(recent_telemetry),
        }

        # 上报到 Group Agent (星间链路)
        if self.group_agent_url:
            try:
                resp = await self._client.post(
                    f"{self.group_agent_url}/api/v1/edge/status",
                    json=payload,
                )
                resp.raise_for_status()
                logger.debug("状态上报 Group Agent 成功")
            except Exception as e:
                logger.warning("状态上报 Group Agent 失败: %s", e)

        # 上报到地面服务器 (星地链路)
        try:
            resp = await self._client.post(
                f"{self.ground_server_url}/api/v1/satellite/status",
                json=payload,
            )
            resp.raise_for_status()
            logger.debug("状态上报地面成功: satellite=%s", self.satellite_id)
        except Exception as e:
            self.failure_count += 1
            logger.warning(
                "状态上报地面失败 (第 %d 次): %s", self.failure_count, e
            )

    async def report_anomaly(self, telemetry: dict, anomalies: list[dict]):
        """实时异常告警上报 - 同时上报 Group Agent 和地面"""
        payload = {
            "satellite_id": self.satellite_id,
            "report_type": "anomaly",
            "timestamp": time.time(),
            "telemetry": telemetry,
            "anomalies": anomalies,
        }

        # 上报到 Group Agent
        if self.group_agent_url:
            try:
                resp = await self._client.post(
                    f"{self.group_agent_url}/api/v1/edge/anomaly",
                    json=payload,
                )
                resp.raise_for_status()
                logger.info(
                    "异常告警上报 Group Agent 成功: anomaly_count=%d",
                    len(anomalies),
                )
            except Exception as e:
                logger.warning("异常告警上报 Group Agent 失败: %s", e)

        # 上报到地面
        try:
            resp = await self._client.post(
                f"{self.ground_server_url}/api/v1/satellite/anomaly",
                json=payload,
            )
            resp.raise_for_status()
            logger.info(
                "异常告警上报地面成功: satellite=%s anomaly_count=%d",
                self.satellite_id, len(anomalies),
            )
        except Exception as e:
            self.failure_count += 1
            logger.warning("异常告警上报地面失败: %s", e)

    def _summarize(self, telemetry_list: list[dict]) -> dict:
        """汇总最近遥测数据"""
        if not telemetry_list:
            return {"status": "no_data"}

        cpu_vals = []
        mem_vals = []
        temp_vals = []
        loss_vals = []

        for t in telemetry_list:
            sys = t.get("system", {})
            link = t.get("link", {})
            if "cpu_percent" in sys:
                cpu_vals.append(sys["cpu_percent"])
            if "memory_percent" in sys:
                mem_vals.append(sys["memory_percent"])
            if "temperature_c" in sys:
                temp_vals.append(sys["temperature_c"])
            if "packet_loss_percent" in link:
                loss_vals.append(link["packet_loss_percent"])

        def _stats(vals: list[float]) -> dict:
            if not vals:
                return {}
            return {
                "min": round(min(vals), 2),
                "max": round(max(vals), 2),
                "avg": round(sum(vals) / len(vals), 2),
            }

        anomaly_count = sum(
            len(t.get("anomalies", [])) for t in telemetry_list
        )

        return {
            "cpu": _stats(cpu_vals),
            "memory": _stats(mem_vals),
            "temperature": _stats(temp_vals),
            "packet_loss": _stats(loss_vals),
            "anomaly_count": anomaly_count,
        }
