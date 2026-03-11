"""
卫星操作控制客户端

通过 Edge Agent 的 /command 端点间接控制卫星本体操作。
Operations Adapter 运行在地面服务器，向 Edge Agent 发送控制指令。
"""

import logging
from typing import Literal

import httpx
from pydantic import BaseModel, Field
from typing_extensions import Annotated

logger = logging.getLogger("operations.client")


# ── 物理参数模型 (防止 LLM 幻觉) ─────────────────────────────


class AttitudeAdjustParams(BaseModel):
    """姿态调整参数 - 强类型约束"""
    satellite_id: str
    roll_deg: Annotated[float, Field(ge=-180, le=180)] = 0.0
    pitch_deg: Annotated[float, Field(ge=-90, le=90)] = 0.0
    yaw_deg: Annotated[float, Field(ge=-180, le=180)] = 0.0


class PowerModeParams(BaseModel):
    """电源模式参数"""
    satellite_id: str
    mode: Literal["normal", "eco", "safe", "emergency"]


class BandSwitchParams(BaseModel):
    """频段切换参数"""
    satellite_id: str
    band: Literal["Ka", "Ku", "S", "X"]


class BeamAdjustParams(BaseModel):
    """波束调整参数 - 强类型约束 (参考 design.md)"""
    satellite_id: str
    azimuth_deg: Annotated[float, Field(ge=0, le=360)]
    elevation_deg: Annotated[float, Field(ge=-90, le=90)]
    beam_width_deg: Annotated[float, Field(ge=0.1, le=60)] = 5.0


class CollectIntervalParams(BaseModel):
    """采集间隔调整参数"""
    satellite_id: str
    interval_sec: Annotated[int, Field(ge=1, le=300)] = 5


# ── 操作客户端 ─────────────────────────────────────────────────


class OperationsClient:
    """
    卫星操作控制客户端

    通过 Edge Agent HTTP API 转发卫星控制指令。
    提供强类型参数约束，防止 LLM 产生无效物理参数。
    """

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout
        self._http = httpx.AsyncClient(timeout=timeout)
        # satellite_id -> agent_url 的映射
        self._agent_endpoints: dict[str, str] = {}

    def register_agent(self, satellite_id: str, agent_url: str):
        """注册 Edge Agent 端点"""
        self._agent_endpoints[satellite_id] = agent_url.rstrip("/")
        logger.info("注册 Agent 端点: %s -> %s", satellite_id, agent_url)

    def _get_url(self, satellite_id: str) -> str:
        url = self._agent_endpoints.get(satellite_id)
        if not url:
            raise ValueError(f"未知卫星 {satellite_id}，请先注册 Agent 端点")
        return url

    async def _send_command(
        self, satellite_id: str, command: str, params: dict
    ) -> dict:
        """通用指令发送"""
        url = self._get_url(satellite_id)
        payload = {
            "command": command,
            "params": params,
            "source": "operations",
            "priority": 2,
        }
        resp = await self._http.post(f"{url}/command", json=payload)
        resp.raise_for_status()
        return resp.json()

    # ── 卫星本体操作 ──────────────────────────────────────────

    async def adjust_attitude(self, params: AttitudeAdjustParams) -> dict:
        """姿态调整"""
        return await self._send_command(
            params.satellite_id,
            "adjust_attitude",
            {
                "roll_deg": params.roll_deg,
                "pitch_deg": params.pitch_deg,
                "yaw_deg": params.yaw_deg,
            },
        )

    async def set_power_mode(self, params: PowerModeParams) -> dict:
        """电源模式切换"""
        return await self._send_command(
            params.satellite_id,
            "set_mode",
            {"mode": params.mode},
        )

    async def switch_band(self, params: BandSwitchParams) -> dict:
        """通信频段切换"""
        return await self._send_command(
            params.satellite_id,
            "switch_band",
            {"band": params.band},
        )

    async def adjust_beam(self, params: BeamAdjustParams) -> dict:
        """波束指向调整"""
        return await self._send_command(
            params.satellite_id,
            "adjust_beam",
            {
                "azimuth_deg": params.azimuth_deg,
                "elevation_deg": params.elevation_deg,
                "beam_width_deg": params.beam_width_deg,
            },
        )

    async def adjust_collect_interval(
        self, params: CollectIntervalParams,
    ) -> dict:
        """调整遥测采集间隔"""
        return await self._send_command(
            params.satellite_id,
            "adjust_collect_interval",
            {"interval": params.interval_sec},
        )

    async def get_diagnostics(self, satellite_id: str) -> dict:
        """获取卫星诊断信息"""
        return await self._send_command(
            satellite_id, "get_diagnostics", {},
        )

    async def reset_anomaly_counter(self, satellite_id: str) -> dict:
        """重置异常计数器"""
        return await self._send_command(
            satellite_id, "reset_anomaly_counter", {},
        )
