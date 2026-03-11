"""
SatOps Edge Agent - 卫星边缘执行 Agent (L4)

部署在树莓派上，模拟卫星本地 Agent，职责：
1. 数据采集 - 系统指标、模拟传感器数据
2. 异常检测 - 阈值检测 + 简单趋势分析
3. 快速响应 - 轻量异常本地处理
4. 状态上报 - 周期性向地面服务器汇报
"""

import asyncio
import json
import logging
import os
import signal
import socket
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .collector import SensorCollector
from .detector import AnomalyDetector
from .reporter import StatusReporter

logger = logging.getLogger("edge-agent")

# ─── 配置 ───────────────────────────────────────────────────────

SATELLITE_ID = os.environ.get("SATELLITE_ID", "SAT-EDGE-001")
NODE_NAME = os.environ.get("NODE_NAME", "unknown")
GROUND_SERVER_URL = os.environ.get("GROUND_SERVER_URL", "http://localhost:8900")
REPORT_INTERVAL = int(os.environ.get("REPORT_INTERVAL", "30"))  # 秒
COLLECT_INTERVAL = int(os.environ.get("COLLECT_INTERVAL", "5"))  # 秒
GROUP_AGENT_URL = os.environ.get("GROUP_AGENT_URL", "http://localhost:30081")
UDP_SIM_PORT = int(os.environ.get("UDP_SIM_PORT", "9000"))  # Basilisk 仿真 UDP 端口

# 仿真反馈配置：将卫星侧参数变更通过 UDP 回传给地面 Basilisk 仿真器
SIM_FEEDBACK_HOST = os.environ.get("SIM_FEEDBACK_HOST", "localhost")
SIM_FEEDBACK_PORT = int(os.environ.get("SIM_FEEDBACK_PORT", "9001"))


# ─── 全局组件 ────────────────────────────────────────────────────

collector = SensorCollector(satellite_id=SATELLITE_ID, udp_port=UDP_SIM_PORT)
detector = AnomalyDetector(satellite_id=SATELLITE_ID)
reporter = StatusReporter(
    satellite_id=SATELLITE_ID,
    ground_server_url=GROUND_SERVER_URL,
    group_agent_url=GROUP_AGENT_URL,
)

# 存储最近的遥测数据
telemetry_buffer: list[dict] = []
MAX_BUFFER_SIZE = 1000


# ─── 后台任务 ────────────────────────────────────────────────────

async def collection_loop():
    """周期性采集传感器数据"""
    while True:
        try:
            data = await collector.collect()
            # 异常检测
            anomalies = detector.detect(data)
            data["anomalies"] = anomalies

            telemetry_buffer.append(data)
            if len(telemetry_buffer) > MAX_BUFFER_SIZE:
                telemetry_buffer.pop(0)

            if anomalies:
                logger.warning(
                    "检测到异常: satellite=%s anomalies=%s",
                    SATELLITE_ID, anomalies,
                )
                # 严重异常立即上报
                severe = [a for a in anomalies if a["severity"] == "critical"]
                if severe:
                    await reporter.report_anomaly(data, severe)

        except Exception:
            logger.exception("数据采集异常")

        await asyncio.sleep(COLLECT_INTERVAL)


async def report_loop():
    """周期性向地面服务器上报状态"""
    while True:
        await asyncio.sleep(REPORT_INTERVAL)
        try:
            recent = telemetry_buffer[-10:] if telemetry_buffer else []
            await reporter.report_status(recent)
        except Exception:
            logger.exception("状态上报失败（星地链路可能中断）")


# ─── FastAPI 应用 ─────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    """应用生命周期管理"""
    logger.info(
        "Edge Agent 启动: satellite_id=%s node=%s",
        SATELLITE_ID, NODE_NAME,
    )
    task_collect = asyncio.create_task(collection_loop())
    task_report = asyncio.create_task(report_loop())
    yield
    task_collect.cancel()
    task_report.cancel()
    collector.stop()
    logger.info("Edge Agent 停止")


app = FastAPI(
    title=f"SatOps Edge Agent - {SATELLITE_ID}",
    description="卫星边缘执行 Agent (L4)",
    version="1.0.0",
    lifespan=lifespan,
)


# ─── 数据模型 ────────────────────────────────────────────────────

class CommandRequest(BaseModel):
    command: str = Field(..., description="指令名称")
    params: dict = Field(default_factory=dict, description="指令参数")
    source: str = Field(default="ground", description="指令来源")
    priority: int = Field(default=1, ge=0, le=3, description="优先级 0-3")


class CommandResponse(BaseModel):
    success: bool
    message: str
    data: dict = Field(default_factory=dict)


# ─── API 端点 ────────────────────────────────────────────────────

@app.get("/health")
async def health():
    """健康检查"""
    return {
        "status": "healthy",
        "satellite_id": SATELLITE_ID,
        "node": NODE_NAME,
        "uptime": time.time(),
        "buffer_size": len(telemetry_buffer),
        "data_source": "basilisk" if collector.has_sim_data else "simulated",
    }


@app.get("/status")
async def get_status():
    """获取卫星当前状态"""
    latest = telemetry_buffer[-1] if telemetry_buffer else {}
    return {
        "satellite_id": SATELLITE_ID,
        "node": NODE_NAME,
        "mode": collector.current_mode,
        "latest_telemetry": latest,
        "anomaly_count": detector.anomaly_count,
        "report_failures": reporter.failure_count,
    }


@app.get("/telemetry")
async def get_telemetry(limit: int = 50):
    """获取最近的遥测数据"""
    limit = min(limit, MAX_BUFFER_SIZE)
    return {
        "satellite_id": SATELLITE_ID,
        "count": len(telemetry_buffer[-limit:]),
        "data": telemetry_buffer[-limit:],
    }


@app.get("/anomalies")
async def get_anomalies():
    """获取检测到的异常列表"""
    return {
        "satellite_id": SATELLITE_ID,
        "anomalies": detector.anomaly_history[-100:],
        "total_count": detector.anomaly_count,
    }


@app.post("/command", response_model=CommandResponse)
async def execute_command(req: CommandRequest):
    """接收并执行地面或 Group Agent 下发的指令"""
    logger.info(
        "收到指令: cmd=%s source=%s priority=%d",
        req.command, req.source, req.priority,
    )

    handlers = {
        "set_mode": _handle_set_mode,
        "adjust_collect_interval": _handle_adjust_interval,
        "reset_anomaly_counter": _handle_reset_counter,
        "get_diagnostics": _handle_diagnostics,
        "switch_band": _handle_switch_band,
        "adjust_attitude": _handle_adjust_attitude,
        "adjust_beam": _handle_adjust_beam,
    }

    handler = handlers.get(req.command)
    if not handler:
        raise HTTPException(
            status_code=400,
            detail=f"未知指令: {req.command}",
        )

    return await handler(req.params)


# ─── 仿真反馈 ────────────────────────────────────────────────────

def _send_sim_feedback(command: str, params: dict):
    """
    将卫星侧参数变更通过 UDP 回传给地面 Basilisk 仿真器。

    这模拟了真实卫星通过下行链路向地面站回传执行状态的过程。
    仿真器收到后会更新 Basilisk 仿真参数，使后续遥测数据反映变更。
    """
    payload = json.dumps({
        "type": "command_feedback",
        "satellite_id": SATELLITE_ID,
        "command": command,
        "params": params,
        "timestamp": time.time(),
    }).encode()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.sendto(payload, (SIM_FEEDBACK_HOST, SIM_FEEDBACK_PORT))
        logger.debug(
            "仿真反馈已发送: cmd=%s -> %s:%d",
            command, SIM_FEEDBACK_HOST, SIM_FEEDBACK_PORT,
        )
    except OSError:
        logger.warning("仿真反馈发送失败: %s:%d", SIM_FEEDBACK_HOST, SIM_FEEDBACK_PORT)
    finally:
        sock.close()


# ─── 指令处理器 ──────────────────────────────────────────────────

async def _handle_set_mode(params: dict) -> CommandResponse:
    mode = params.get("mode", "normal")
    if mode not in ("normal", "eco", "safe", "emergency"):
        return CommandResponse(success=False, message=f"无效模式: {mode}")
    collector.current_mode = mode
    _send_sim_feedback("set_mode", {"mode": mode})
    return CommandResponse(
        success=True,
        message=f"运行模式已切换为: {mode}",
        data={"mode": mode},
    )


async def _handle_adjust_interval(params: dict) -> CommandResponse:
    global COLLECT_INTERVAL
    interval = params.get("interval", 5)
    if not (1 <= interval <= 300):
        return CommandResponse(success=False, message="采集间隔应在1-300秒之间")
    COLLECT_INTERVAL = interval
    return CommandResponse(
        success=True,
        message=f"采集间隔已调整为: {interval}s",
        data={"interval": interval},
    )


async def _handle_reset_counter(params: dict) -> CommandResponse:
    detector.anomaly_count = 0
    detector.anomaly_history.clear()
    return CommandResponse(success=True, message="异常计数器已重置")


async def _handle_diagnostics(params: dict) -> CommandResponse:
    diag = await collector.collect_diagnostics()
    return CommandResponse(
        success=True,
        message="诊断信息已收集",
        data=diag,
    )


async def _handle_switch_band(params: dict) -> CommandResponse:
    band = params.get("band", "Ka")
    if band not in ("Ka", "Ku", "S", "X"):
        return CommandResponse(success=False, message=f"无效频段: {band}")
    collector.current_band = band
    _send_sim_feedback("switch_band", {"band": band})
    return CommandResponse(
        success=True,
        message=f"频段已切换为: {band}",
        data={"band": band},
    )


async def _handle_adjust_attitude(params: dict) -> CommandResponse:
    """处理姿态调整指令 — 记录并回传 Basilisk 仿真器"""
    roll = params.get("roll_deg", 0.0)
    pitch = params.get("pitch_deg", 0.0)
    yaw = params.get("yaw_deg", 0.0)
    # 参数校验
    if not (-180 <= roll <= 180 and -90 <= pitch <= 90 and -180 <= yaw <= 180):
        return CommandResponse(
            success=False,
            message="姿态参数超出范围: roll[-180,180] pitch[-90,90] yaw[-180,180]",
        )
    # 通过 UDP 回传给 Basilisk 仿真器更新姿态
    _send_sim_feedback("adjust_attitude", {
        "roll_deg": roll, "pitch_deg": pitch, "yaw_deg": yaw,
    })
    logger.info("姿态调整: roll=%.1f pitch=%.1f yaw=%.1f", roll, pitch, yaw)
    return CommandResponse(
        success=True,
        message=f"姿态调整指令已执行: roll={roll}° pitch={pitch}° yaw={yaw}°",
        data={"roll_deg": roll, "pitch_deg": pitch, "yaw_deg": yaw},
    )


async def _handle_adjust_beam(params: dict) -> CommandResponse:
    """处理波束调整指令 — 记录并回传 Basilisk 仿真器"""
    azimuth = params.get("azimuth_deg", 0.0)
    elevation = params.get("elevation_deg", 0.0)
    beam_width = params.get("beam_width_deg", 5.0)
    # 参数校验
    if not (0 <= azimuth <= 360 and -90 <= elevation <= 90 and 0.1 <= beam_width <= 60):
        return CommandResponse(
            success=False,
            message="波束参数超出范围: azimuth[0,360] elevation[-90,90] width[0.1,60]",
        )
    _send_sim_feedback("adjust_beam", {
        "azimuth_deg": azimuth,
        "elevation_deg": elevation,
        "beam_width_deg": beam_width,
    })
    logger.info(
        "波束调整: az=%.1f el=%.1f bw=%.1f", azimuth, elevation, beam_width,
    )
    return CommandResponse(
        success=True,
        message=f"波束调整指令已执行: az={azimuth}° el={elevation}° bw={beam_width}°",
        data={"azimuth_deg": azimuth, "elevation_deg": elevation, "beam_width_deg": beam_width},
    )
