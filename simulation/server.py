"""
Basilisk 仿真服务 - 运行在地面服务器(WSL)上

启动卫星仿真循环，通过 UDP 推送遥测数据到各 Edge Agent。
同时提供 HTTP API 用于仿真控制（启停、故障注入、参数调整）。

协议分离设计：
- UDP 9000: 仿真遥测数据 → Edge Agent（仿真数据直接到星上，不走星地链路）
- HTTPS 8443: 指令/控制通道（走模拟星地链路）
"""

import asyncio
import json
import logging
import math
import os
import signal
import socket
import threading
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .basilisk_sim import BasiliskSimulator, SatelliteConfig, UDPTelemetryPublisher

# 集中配置: IP 从 .env 文件读取，禁止硬编码
from satops.config import cfg

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
)
logger = logging.getLogger("sim-server")

# ── 配置 ────────────────────────────────────────────────────────

SIM_STEP_INTERVAL = float(os.environ.get("SIM_STEP_INTERVAL", "1.0"))
SIM_DT_SEC = float(os.environ.get("SIM_DT_SEC", "1.0"))

# 卫星命令反馈 UDP 端口 (接收 Edge Agent 回传的参数变更)
SIM_CMD_PORT = cfg.SIM_FEEDBACK_PORT

# Edge Agent UDP 目标: "host1:port1,host2:port2"
# 端口使用 NodePort 30900 (映射到容器内 UDP 9000)
EDGE_TARGETS_STR = cfg.EDGE_UDP_TARGETS

# 解析目标列表
def _parse_targets(s: str) -> list[tuple[str, int]]:
    targets = []
    for part in s.split(","):
        part = part.strip()
        if not part:
            continue
        host, port_str = part.rsplit(":", 1)
        targets.append((host, int(port_str)))
    return targets

EDGE_TARGETS = _parse_targets(EDGE_TARGETS_STR)

# 默认卫星配置
DEFAULT_SAT_CONFIGS = [
    SatelliteConfig(
        satellite_id="SAT-EDGE-001",
        semi_major_axis_km=6921.0,
        inclination_deg=53.0,
        band="Ka",
    ),
]

# ── 全局对象 ────────────────────────────────────────────────────

simulators: dict[str, BasiliskSimulator] = {}
publisher: UDPTelemetryPublisher | None = None
sim_running = False
sim_thread: threading.Thread | None = None
sim_lock = threading.Lock()  # 保护仿真器状态的并发访问
cmd_thread: threading.Thread | None = None


def _simulation_loop():
    """仿真主循环 (在独立线程中运行)"""
    global sim_running
    logger.info(
        "仿真循环启动: %d 颗卫星, 步长=%.1fs, 间隔=%.1fs, 目标=%s",
        len(simulators), SIM_DT_SEC, SIM_STEP_INTERVAL, EDGE_TARGETS,
    )
    while sim_running:
        with sim_lock:
            for sat_id, sim in simulators.items():
                try:
                    telemetry = sim.step(dt_sec=SIM_DT_SEC)
                    if publisher:
                        publisher.publish(telemetry)
                except Exception:
                    logger.exception("仿真步进异常: %s", sat_id)
        time.sleep(SIM_STEP_INTERVAL)
    logger.info("仿真循环停止")


def _command_feedback_listener():
    """
    UDP 命令反馈接收器。

    接收 Edge Agent (卫星) 通过 UDP 回传的参数变更，
    模拟卫星下行链路向地面站回传执行状态的过程。
    收到后将参数变更应用到 Basilisk 仿真器。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", SIM_CMD_PORT))
    sock.settimeout(2.0)
    logger.info("命令反馈接收器启动: UDP port=%d", SIM_CMD_PORT)

    while sim_running:
        try:
            data, addr = sock.recvfrom(65535)
            cmd = json.loads(data.decode("utf-8"))
            _apply_command_to_sim(cmd)
            logger.info(
                "收到卫星反馈: from=%s cmd=%s sat=%s",
                addr, cmd.get("command"), cmd.get("satellite_id"),
            )
        except socket.timeout:
            continue
        except json.JSONDecodeError:
            logger.warning("收到无效的命令反馈数据")
        except OSError:
            if sim_running:
                logger.exception("UDP 命令接收异常")
            break
    sock.close()
    logger.info("命令反馈接收器停止")


def _apply_command_to_sim(cmd: dict):
    """将 Edge Agent 回传的命令参数应用到 Basilisk 仿真器"""
    sat_id = cmd.get("satellite_id")
    command = cmd.get("command")
    params = cmd.get("params", {})

    with sim_lock:
        sim = simulators.get(sat_id)
        if not sim:
            logger.warning("未知卫星 ID: %s", sat_id)
            return

        if command == "adjust_attitude":
            # 将欧拉角调整转换为 MRP 增量 (Modified Rodrigues Parameters)
            # 小角度近似: σ ≈ tan(θ/4) * ê ≈ θ_rad / 4
            roll_rad = math.radians(params.get("roll_deg", 0))
            pitch_rad = math.radians(params.get("pitch_deg", 0))
            yaw_rad = math.radians(params.get("yaw_deg", 0))
            sim._attitude_offset[0] += roll_rad / 4.0
            sim._attitude_offset[1] += pitch_rad / 4.0
            sim._attitude_offset[2] += yaw_rad / 4.0
            logger.info(
                "[%s] 姿态偏移已更新: offset=%s", sat_id,
                [round(x, 6) for x in sim._attitude_offset],
            )

        elif command == "set_mode":
            # 运行模式影响功率消耗
            mode_power = {
                "normal": 25.0, "eco": 15.0,
                "safe": 10.0, "emergency": 5.0,
            }
            mode = params.get("mode", "normal")
            sim.config.base_power_draw_w = mode_power.get(mode, 25.0)
            logger.info("[%s] 功率已更新: mode=%s draw=%.1fW", sat_id, mode, sim.config.base_power_draw_w)

        elif command == "switch_band":
            band = params.get("band", sim.config.band)
            if band in ("Ka", "Ku", "S", "X"):
                sim.config.band = band
                logger.info("[%s] 频段已切换: %s", sat_id, band)

        elif command == "adjust_beam":
            # 存储波束参数，会在下一次遥测数据中反映
            if not hasattr(sim, "_beam_params"):
                sim._beam_params = {}
            sim._beam_params = {
                "azimuth_deg": params.get("azimuth_deg", 0),
                "elevation_deg": params.get("elevation_deg", 0),
                "beam_width_deg": params.get("beam_width_deg", 5.0),
            }
            logger.info("[%s] 波束已更新: %s", sat_id, sim._beam_params)

        else:
            logger.debug("未处理的命令类型: %s", command)


# ── FastAPI 生命周期 ────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    global simulators, publisher, sim_running, sim_thread

    # 初始化仿真器
    for cfg in DEFAULT_SAT_CONFIGS:
        simulators[cfg.satellite_id] = BasiliskSimulator(cfg)

    publisher = UDPTelemetryPublisher(EDGE_TARGETS)

    # 启动仿真循环
    sim_running = True
    sim_thread = threading.Thread(target=_simulation_loop, daemon=True)
    sim_thread.start()

    # 启动命令反馈接收器
    cmd_thread = threading.Thread(target=_command_feedback_listener, daemon=True)
    cmd_thread.start()

    yield

    sim_running = False
    if sim_thread:
        sim_thread.join(timeout=5)
    if cmd_thread:
        cmd_thread.join(timeout=5)
    if publisher:
        publisher.close()
    logger.info("仿真服务关闭")


app = FastAPI(
    title="SatOps Basilisk Simulation Server",
    description="卫星动力学仿真服务 - 通过 UDP 推送遥测数据到 Edge Agent",
    version="1.0.0",
    lifespan=lifespan,
)


# ── 数据模型 ────────────────────────────────────────────────────

class SimStatusResponse(BaseModel):
    running: bool
    satellites: list[str]
    step_interval: float
    targets: list[str]


class SatStatusResponse(BaseModel):
    satellite_id: str
    sim_time_s: float
    step_count: int
    altitude_km: float
    battery_percent: float
    in_eclipse: bool
    temperature_c: float


class FaultInjectRequest(BaseModel):
    satellite_id: str
    fault_type: str = Field(
        ..., description="故障类型: battery_drain, thermal_spike, attitude_drift"
    )
    severity: float = Field(
        default=1.0, ge=0.1, le=10.0, description="故障严重度倍率"
    )


# ── API 端点 ────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {"status": "healthy", "sim_running": sim_running}


@app.get("/status", response_model=SimStatusResponse)
async def get_status():
    return SimStatusResponse(
        running=sim_running,
        satellites=list(simulators.keys()),
        step_interval=SIM_STEP_INTERVAL,
        targets=[f"{h}:{p}" for h, p in EDGE_TARGETS],
    )


@app.get("/satellite/{sat_id}", response_model=SatStatusResponse)
async def get_satellite(sat_id: str):
    sim = simulators.get(sat_id)
    if not sim:
        raise HTTPException(404, f"卫星 {sat_id} 未找到")
    s = sim.state
    alt = math.sqrt(sum(x**2 for x in s.position_km)) - 6371.0
    return SatStatusResponse(
        satellite_id=sat_id,
        sim_time_s=round(s.sim_time_ns * 1e-9, 3),
        step_count=s.step_count,
        altitude_km=round(alt, 3),
        battery_percent=round(s.battery_level_wh / sim.config.battery_capacity_wh * 100, 1),
        in_eclipse=s.eclipse_flag,
        temperature_c=round(s.temperature_c, 1),
    )


@app.post("/control/pause")
async def pause_sim():
    global sim_running
    sim_running = False
    return {"status": "paused"}


@app.post("/control/resume")
async def resume_sim():
    global sim_running, sim_thread
    if not sim_running:
        sim_running = True
        sim_thread = threading.Thread(target=_simulation_loop, daemon=True)
        sim_thread.start()
    return {"status": "running"}


@app.post("/control/reset")
async def reset_sim():
    global sim_running
    was_running = sim_running
    sim_running = False
    if sim_thread:
        sim_thread.join(timeout=5)
    for sim in simulators.values():
        sim.reset()
    if was_running:
        sim_running = True
        t = threading.Thread(target=_simulation_loop, daemon=True)
        t.start()
    return {"status": "reset_complete"}


@app.post("/fault/inject")
async def inject_fault(req: FaultInjectRequest):
    sim = simulators.get(req.satellite_id)
    if not sim:
        raise HTTPException(404, f"卫星 {req.satellite_id} 未找到")

    with sim_lock:
        if req.fault_type == "battery_drain":
            sim.state.battery_level_wh *= max(0.0, 1.0 - 0.3 * req.severity)
        elif req.fault_type == "thermal_spike":
            sim.state.temperature_c += 15 * req.severity
        elif req.fault_type == "attitude_drift":
            for i in range(3):
                sim.state.attitude_sigma[i] += 0.01 * req.severity
        else:
            raise HTTPException(400, f"未知故障类型: {req.fault_type}")

    return {
        "status": "injected",
        "satellite_id": req.satellite_id,
        "fault_type": req.fault_type,
        "severity": req.severity,
    }
