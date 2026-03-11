"""
Group Agent → 地面服务器上报模块
"""

import logging
import time

import httpx

logger = logging.getLogger("group-agent.reporter")


class GroundReporter:
    """群组状态上报器"""

    def __init__(self, group_id: str, ground_server_url: str, timeout: float = 15.0):
        self.group_id = group_id
        self.ground_server_url = ground_server_url.rstrip("/")
        self.timeout = timeout
        self.failure_count = 0
        self._client = httpx.AsyncClient(timeout=timeout)

    async def report_group_status(self, summary: dict):
        """周期性上报群组汇总到地面"""
        payload = {
            "group_id": self.group_id,
            "report_type": "group_periodic",
            "timestamp": time.time(),
            "summary": summary,
        }
        try:
            resp = await self._client.post(
                f"{self.ground_server_url}/api/v1/group/status",
                json=payload,
            )
            resp.raise_for_status()
            logger.debug("群组状态上报成功")
        except Exception as e:
            self.failure_count += 1
            logger.warning("群组状态上报失败 (第 %d 次): %s", self.failure_count, e)

    async def report_group_anomaly(self, alert: dict):
        """上报群组级异常告警"""
        payload = {
            "group_id": self.group_id,
            "report_type": "group_anomaly",
            "timestamp": time.time(),
            "alert": alert,
        }
        try:
            resp = await self._client.post(
                f"{self.ground_server_url}/api/v1/group/anomaly",
                json=payload,
            )
            resp.raise_for_status()
            logger.info("群组级异常告警上报成功")
        except Exception as e:
            self.failure_count += 1
            logger.warning("群组级异常告警上报失败: %s", e)
