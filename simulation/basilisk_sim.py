"""
Basilisk 卫星轨道与子系统仿真器

使用 Basilisk 框架仿真卫星的轨道运动、姿态、电源、温控、通信等子系统。
产生的遥测数据通过 UDP 推送到对应的 Edge Agent (树莓派)。

仿真参数可配置：
- 轨道参数 (LEO/MEO/GEO)
- 卫星子系统状态
- 故障注入
"""

import json
import logging
import math
import socket
import struct
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

import numpy as np
from Basilisk.utilities.SimulationBaseClass import SimBaseClass
from Basilisk.utilities import macros, orbitalMotion
from Basilisk.simulation import spacecraft, simpleNav, eclipse
from Basilisk.simulation import simpleBattery, simpleSolarPanel
from Basilisk.simulation import groundLocation, spaceToGroundTransmitter
from Basilisk.architecture import messaging

logger = logging.getLogger("basilisk-sim")


@dataclass
class SatelliteConfig:
    """卫星仿真配置"""
    satellite_id: str = "SAT-EDGE-001"
    # 轨道参数
    semi_major_axis_km: float = 6921.0   # ~550km LEO
    eccentricity: float = 0.0001
    inclination_deg: float = 53.0
    raan_deg: float = 0.0
    arg_periapsis_deg: float = 0.0
    true_anomaly_deg: float = 0.0
    # 卫星物理参数
    mass_kg: float = 260.0
    # 电源子系统
    battery_capacity_wh: float = 100.0
    solar_panel_area_m2: float = 2.5
    base_power_draw_w: float = 25.0
    # 通信
    band: str = "Ka"


@dataclass
class SimulationState:
    """仿真运行状态"""
    running: bool = False
    sim_time_ns: int = 0
    step_count: int = 0
    # 最新遥测
    position_km: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    velocity_km_s: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    attitude_sigma: list = field(default_factory=lambda: [0.0, 0.0, 0.0])
    battery_level_wh: float = 100.0
    solar_power_w: float = 0.0
    eclipse_flag: bool = False
    temperature_c: float = 20.0


class BasiliskSimulator:
    """Basilisk 仿真器 - 产生真实的卫星遥测数据"""

    MU_EARTH = 3.986004418e5  # km^3/s^2

    def __init__(self, config: SatelliteConfig):
        self.config = config
        self.state = SimulationState()
        self._sim: Optional[SimBaseClass] = None
        self._sc_object = None
        self._nav_object = None
        self._eclipse_object = None
        self._battery = None
        self._solar_panel = None
        self._ground_station = None
        self._attitude_offset = [0.0, 0.0, 0.0]  # 外部指令累积的姿态偏移
        self._setup_simulation()

    def _setup_simulation(self):
        """初始化 Basilisk 仿真环境"""
        self._sim = SimBaseClass()
        self._sim.SetProgressBar(False)

        # 创建仿真进程
        dyn_process = self._sim.CreateNewProcess("dynProcess")
        dyn_task = self._sim.CreateNewTask("dynTask", macros.sec2nano(1.0))
        dyn_process.addTask(dyn_task)

        # 航天器动力学
        self._sc_object = spacecraft.Spacecraft()
        self._sc_object.ModelTag = "sat"
        self._sc_object.hub.mHub = self.config.mass_kg
        self._sc_object.hub.IHubPntBc_B = [[100.0, 0.0, 0.0],
                                             [0.0, 75.0, 0.0],
                                             [0.0, 0.0, 80.0]]

        # 设置初始轨道
        oe = orbitalMotion.ClassicElements()
        oe.a = self.config.semi_major_axis_km * 1e3    # 转 m
        oe.e = self.config.eccentricity
        oe.i = self.config.inclination_deg * macros.D2R
        oe.Omega = self.config.raan_deg * macros.D2R
        oe.omega = self.config.arg_periapsis_deg * macros.D2R
        oe.f = self.config.true_anomaly_deg * macros.D2R

        mu = self.MU_EARTH * 1e9  # m^3/s^2
        r_N, v_N = orbitalMotion.elem2rv(mu, oe)
        self._sc_object.hub.r_CN_NInit = r_N
        self._sc_object.hub.v_CN_NInit = v_N

        self._sim.AddModelToTask("dynTask", self._sc_object)

        # 导航模块 (输出位置/速度/姿态)
        self._nav_object = simpleNav.SimpleNav()
        self._nav_object.ModelTag = "nav"
        self._nav_object.scStateInMsg.subscribeTo(
            self._sc_object.scStateOutMsg
        )
        self._sim.AddModelToTask("dynTask", self._nav_object)

        # 初始化仿真
        self._sim.InitializeSimulation()
        self.state.battery_level_wh = self.config.battery_capacity_wh
        logger.info(
            "Basilisk 仿真初始化完成: satellite=%s orbit=%.0fkm",
            self.config.satellite_id,
            self.config.semi_major_axis_km - 6371.0,
        )

    def step(self, dt_sec: float = 1.0) -> dict:
        """推进仿真一步并返回遥测数据"""
        target_ns = self.state.sim_time_ns + macros.sec2nano(dt_sec)
        self._sim.ConfigureStopTime(target_ns)
        self._sim.ExecuteSimulation()
        self.state.sim_time_ns = target_ns
        self.state.step_count += 1

        # 读取航天器状态
        nav_msg = self._nav_object.attOutMsg.read()
        sc_msg = self._sc_object.scStateOutMsg.read()

        # 位置和速度 (m -> km)
        r = [sc_msg.r_BN_N[i] / 1e3 for i in range(3)]
        v = [sc_msg.v_BN_N[i] / 1e3 for i in range(3)]
        self.state.position_km = r
        self.state.velocity_km_s = v

        # 姿态 (MRP) + 外部指令偏移
        sigma = [
            nav_msg.sigma_BN[i] + self._attitude_offset[i]
            for i in range(3)
        ]
        self.state.attitude_sigma = sigma

        # 计算轨道参数
        altitude_km = math.sqrt(sum(x**2 for x in r)) - 6371.0
        speed_km_s = math.sqrt(sum(x**2 for x in v))
        lat_deg = math.degrees(math.asin(r[2] / max(math.sqrt(sum(x**2 for x in r)), 1.0)))
        lon_deg = math.degrees(math.atan2(r[1], r[0]))

        # 简化电源模型
        orbital_period_s = 2 * math.pi * math.sqrt(
            (self.config.semi_major_axis_km * 1e3)**3 / (self.MU_EARTH * 1e9)
        )
        sim_time_s = self.state.sim_time_ns * macros.NANO2SEC
        orbit_phase = (sim_time_s % orbital_period_s) / orbital_period_s
        # 地影 ~35% 的轨道时间 (LEO)
        in_eclipse = 0.325 < orbit_phase < 0.675
        self.state.eclipse_flag = in_eclipse

        if in_eclipse:
            self.state.solar_power_w = 0.0
            self.state.battery_level_wh -= (
                self.config.base_power_draw_w * dt_sec / 3600
            )
        else:
            self.state.solar_power_w = self.config.solar_panel_area_m2 * 200
            net_power = self.state.solar_power_w - self.config.base_power_draw_w
            self.state.battery_level_wh += net_power * dt_sec / 3600

        self.state.battery_level_wh = max(0.0, min(
            self.state.battery_level_wh, self.config.battery_capacity_wh
        ))

        # 温度模型 (简化)
        if in_eclipse:
            self.state.temperature_c = max(-20.0, self.state.temperature_c - 0.1)
        else:
            self.state.temperature_c = min(60.0, self.state.temperature_c + 0.05)

        # 组装遥测数据
        sim_time_s = self.state.sim_time_ns * macros.NANO2SEC
        return {
            "satellite_id": self.config.satellite_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "sim_time_s": round(sim_time_s, 3),
            "sim_step": self.state.step_count,
            "position": {
                "orbit_type": "LEO",
                "altitude_km": round(altitude_km, 3),
                "latitude_deg": round(lat_deg, 4),
                "longitude_deg": round(lon_deg, 4),
                "velocity_km_s": round(speed_km_s, 4),
                "position_eci_km": [round(x, 3) for x in r],
                "velocity_eci_km_s": [round(x, 6) for x in v],
                "inclination_deg": self.config.inclination_deg,
            },
            "attitude": {
                "sigma_BN": [round(x, 6) for x in sigma],
            },
            "power": {
                "battery_level_wh": round(self.state.battery_level_wh, 2),
                "battery_percent": round(
                    self.state.battery_level_wh
                    / self.config.battery_capacity_wh * 100, 1
                ),
                "solar_power_w": round(self.state.solar_power_w, 1),
                "base_draw_w": self.config.base_power_draw_w,
                "in_eclipse": in_eclipse,
            },
            "thermal": {
                "temperature_c": round(self.state.temperature_c, 1),
            },
            "rf": {
                "band": self.config.band,
                "frequency_ghz": {"Ka": 26.5, "Ku": 12.0, "S": 2.5, "X": 8.0}.get(
                    self.config.band, 12.0
                ),
                # 基于仰角简化天线增益模型
                "tx_power_dbm": 30.0,
                "antenna_gain_dbi": 38.0,
                "polarization": "RHCP",
                # 波束参数 (由 adjust_beam 指令更新)
                "beam": getattr(self, "_beam_params", {}),
            },
        }

    def reset(self):
        """重置仿真"""
        self._setup_simulation()
        self.state = SimulationState()
        self.state.battery_level_wh = self.config.battery_capacity_wh
        self._attitude_offset = [0.0, 0.0, 0.0]


class UDPTelemetryPublisher:
    """通过 UDP 将仿真遥测数据推送到 Edge Agent"""

    def __init__(self, targets: list[tuple[str, int]]):
        """
        Args:
            targets: [(host, port), ...] Edge Agent 的 UDP 监听地址列表
        """
        self.targets = targets
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def publish(self, telemetry: dict):
        """发送遥测数据到所有目标"""
        data = json.dumps(telemetry).encode("utf-8")
        for host, port in self.targets:
            try:
                self._sock.sendto(data, (host, port))
            except OSError as e:
                logger.warning("UDP 发送失败 %s:%d: %s", host, port, e)

    def close(self):
        self._sock.close()
