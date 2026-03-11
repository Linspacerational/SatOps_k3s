"""
Operations MCP Tools

定义卫星本体/载荷操控的 MCP Tool。
所有工具通过 OperationsClient → HTTP → Edge Agent 执行。

物理参数使用 Pydantic 强类型约束，防止 LLM 产生无效值。

工具命名遵循 design.md 的 sat_* 前缀约定，与 MCP Gateway 路由表对应:
  sat_* → Operations Adapter
"""

import logging
import os
from typing import Annotated, Literal

from pydantic import Field

from .adapter import mcp
from .client import (
    AttitudeAdjustParams,
    BeamAdjustParams,
    BandSwitchParams,
    CollectIntervalParams,
    OperationsClient,
    PowerModeParams,
)

logger = logging.getLogger("operations.tools")


# ── 客户端初始化 ─────────────────────────────────────────────────

_ops_client: OperationsClient | None = None


def _get_client() -> OperationsClient:
    """获取 OperationsClient 单例，自动注册已知 Agent 端点"""
    global _ops_client
    if _ops_client is None:
        _ops_client = OperationsClient()
        # 默认端点：SAT-EDGE-001 -> pi01 NodePort (IP 从 .env 读取)
        from satops.config import cfg as _cfg
        default_url = _cfg.DEFAULT_EDGE_AGENT_URL
        _ops_client.register_agent("SAT-EDGE-001", default_url)
        # 从环境变量批量注册: EDGE_AGENT_ENDPOINTS="SAT-X=url,SAT-Y=url"
        extra = os.environ.get("EDGE_AGENT_ENDPOINTS", "")
        for pair in extra.split(","):
            pair = pair.strip()
            if "=" in pair:
                sat_id, url = pair.split("=", 1)
                _ops_client.register_agent(sat_id.strip(), url.strip())
    return _ops_client


# ── L0 只读工具 ──────────────────────────────────────────────────


@mcp.tool()
async def sat_status_get(satellite_id: str) -> dict:
    """
    获取卫星综合状态

    通过 Edge Agent 获取卫星当前运行模式、遥测快照、异常统计。

    Args:
        satellite_id: 卫星 ID，如 "SAT-EDGE-001"

    安全等级: L0 (只读)
    """
    return await _get_client().get_diagnostics(satellite_id)


# ── L1 低风险工具 ────────────────────────────────────────────────


@mcp.tool()
async def sat_band_switch(
    satellite_id: str,
    band: Literal["Ka", "Ku", "S", "X"],
) -> dict:
    """
    切换卫星通信频段

    Args:
        satellite_id: 卫星 ID
        band: 目标频段 - Ka(26.5GHz) / Ku(12GHz) / S(2.5GHz) / X(8GHz)

    安全等级: L1 (低风险, 可逆操作)
    """
    params = BandSwitchParams(satellite_id=satellite_id, band=band)
    return await _get_client().switch_band(params)


@mcp.tool()
async def sat_collect_interval(
    satellite_id: str,
    interval_sec: Annotated[int, Field(ge=1, le=300)] = 5,
) -> dict:
    """
    调整遥测数据采集间隔

    Args:
        satellite_id: 卫星 ID
        interval_sec: 采集间隔 (1-300 秒)

    安全等级: L1 (低风险)
    """
    params = CollectIntervalParams(
        satellite_id=satellite_id, interval_sec=interval_sec,
    )
    return await _get_client().adjust_collect_interval(params)


# ── L2 中风险工具 ────────────────────────────────────────────────


@mcp.tool()
async def sat_attitude_adjust(
    satellite_id: str,
    roll_deg: Annotated[float, Field(ge=-180, le=180)] = 0.0,
    pitch_deg: Annotated[float, Field(ge=-90, le=90)] = 0.0,
    yaw_deg: Annotated[float, Field(ge=-180, le=180)] = 0.0,
) -> dict:
    """
    调整卫星姿态 (roll/pitch/yaw)

    ⚠️ 物理参数有严格范围约束:
    - roll:  [-180, 180] 度
    - pitch: [-90, 90] 度
    - yaw:   [-180, 180] 度

    调用后，Edge Agent 会将姿态变更通过 UDP 反馈给 Basilisk 仿真器，
    后续遥测数据将反映新的姿态参数。

    Args:
        satellite_id: 卫星 ID
        roll_deg:  滚转角 (度)
        pitch_deg: 俯仰角 (度)
        yaw_deg:   偏航角 (度)

    安全等级: L2 (需确认)
    """
    params = AttitudeAdjustParams(
        satellite_id=satellite_id,
        roll_deg=roll_deg,
        pitch_deg=pitch_deg,
        yaw_deg=yaw_deg,
    )
    return await _get_client().adjust_attitude(params)


@mcp.tool()
async def sat_mode_set(
    satellite_id: str,
    mode: Literal["normal", "eco", "safe", "emergency"],
) -> dict:
    """
    设置卫星运行模式

    模式说明:
    - normal:    正常运行，全功能开启
    - eco:       节能模式，降低功耗
    - safe:      安全模式，仅基本通信和姿态控制
    - emergency: 紧急模式，最小化能耗

    模式切换影响仿真中的功率消耗模型。

    Args:
        satellite_id: 卫星 ID
        mode: 目标运行模式

    安全等级: L2 (需确认)
    """
    params = PowerModeParams(satellite_id=satellite_id, mode=mode)
    return await _get_client().set_power_mode(params)


@mcp.tool()
async def sat_beam_adjust(
    satellite_id: str,
    azimuth_deg: Annotated[float, Field(ge=0, le=360)],
    elevation_deg: Annotated[float, Field(ge=-90, le=90)],
    beam_width_deg: Annotated[float, Field(ge=0.1, le=60)] = 5.0,
) -> dict:
    """
    调整卫星波束指向参数

    ⚠️ 物理参数有严格范围约束:
    - azimuth:    [0, 360] 度 (方位角)
    - elevation:  [-90, 90] 度 (俯仰角)
    - beam_width: [0.1, 60] 度 (波束宽度)

    Args:
        satellite_id: 卫星 ID
        azimuth_deg:   方位角 (度)
        elevation_deg: 俯仰角 (度)
        beam_width_deg: 波束宽度 (度)

    安全等级: L2 (需确认)
    """
    params = BeamAdjustParams(
        satellite_id=satellite_id,
        azimuth_deg=azimuth_deg,
        elevation_deg=elevation_deg,
        beam_width_deg=beam_width_deg,
    )
    return await _get_client().adjust_beam(params)


@mcp.tool()
async def sat_diagnostics(satellite_id: str) -> dict:
    """
    获取卫星详细诊断信息

    包括 Agent 版本、运行时间、当前模式/频段、系统资源等。

    Args:
        satellite_id: 卫星 ID

    安全等级: L0 (只读)
    """
    return await _get_client().get_diagnostics(satellite_id)


@mcp.tool()
async def sat_reset_anomaly(satellite_id: str) -> dict:
    """
    重置卫星异常计数器

    清除 Edge Agent 的异常检测历史和计数。
    通常在确认异常已处理后调用。

    Args:
        satellite_id: 卫星 ID

    安全等级: L1 (低风险)
    """
    return await _get_client().reset_anomaly_counter(satellite_id)
