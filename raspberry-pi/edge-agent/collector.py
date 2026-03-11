"""
传感器数据采集模块

在树莓派(Edge Agent)上采集系统指标，并接收来自 Basilisk 仿真的遥测数据。

数据来源：
- 系统指标：真实读取树莓派 /proc/stat, /proc/meminfo 等
- 仿真数据：通过 UDP 从地面 Basilisk 仿真服务接收（轨道、姿态、电源、热控等）
  仿真数据代表"星上传感器"产生的数据，不经过模拟星地链路

协议设计：
- UDP 9000: 接收 Basilisk 仿真遥测（仿真数据通道）
- HTTP 8080: 接收 Group/Ground 指令（指令通道，走模拟星地链路）
"""

import asyncio
import json
import logging
import os
import random
import socket
import threading
import time
from datetime import datetime, timezone

logger = logging.getLogger("edge-agent.collector")


class SensorCollector:
    """传感器数据采集器 - 融合真实系统数据与 Basilisk 仿真数据"""

    def __init__(self, satellite_id: str, udp_port: int = 9000):
        self.satellite_id = satellite_id
        self.current_mode = "normal"    # normal / eco / safe / emergency
        self.current_band = "Ka"        # Ka / Ku / S / X
        self._start_time = time.time()

        # Basilisk 仿真数据缓存（通过 UDP 接收）
        self._sim_data: dict | None = None
        self._sim_data_lock = threading.Lock()
        self._sim_last_update: float = 0.0
        self._udp_port = udp_port

        # 启动 UDP 接收线程
        self._udp_running = True
        self._udp_thread = threading.Thread(
            target=self._udp_receiver, daemon=True
        )
        self._udp_thread.start()
        logger.info("UDP 遥测接收器启动: port=%d", udp_port)

    def _udp_receiver(self):
        """后台线程：接收 Basilisk 仿真 UDP 数据"""
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("0.0.0.0", self._udp_port))
        sock.settimeout(2.0)

        while self._udp_running:
            try:
                data, addr = sock.recvfrom(65535)
                telemetry = json.loads(data.decode("utf-8"))
                with self._sim_data_lock:
                    self._sim_data = telemetry
                    self._sim_last_update = time.time()
            except socket.timeout:
                continue
            except json.JSONDecodeError:
                logger.warning("收到无效 UDP 数据")
            except OSError:
                if self._udp_running:
                    logger.exception("UDP 接收异常")
                break
        sock.close()

    def stop(self):
        """停止 UDP 接收"""
        self._udp_running = False

    @property
    def has_sim_data(self) -> bool:
        """是否有来自 Basilisk 的仿真数据"""
        return (
            self._sim_data is not None
            and (time.time() - self._sim_last_update) < 10.0
        )

    async def collect(self) -> dict:
        """采集一次完整的遥测数据"""
        ts = datetime.now(timezone.utc).isoformat()

        # 获取 Basilisk 仿真数据
        with self._sim_data_lock:
            sim = self._sim_data.copy() if self._sim_data else None

        result = {
            "satellite_id": self.satellite_id,
            "timestamp": ts,
            "mode": self.current_mode,
            "data_source": "basilisk" if self.has_sim_data else "simulated",
            "system": self._collect_system(),
        }

        if sim and self.has_sim_data:
            # 使用 Basilisk 仿真数据
            result["position"] = sim.get("position", {})
            result["attitude"] = sim.get("attitude", {})
            result["power"] = sim.get("power", {})
            result["thermal"] = sim.get("thermal", {})
            result["rf"] = sim.get("rf", {})
            result["sim_time_s"] = sim.get("sim_time_s", 0)
            result["sim_step"] = sim.get("sim_step", 0)
            # 基于仿真位置和功率计算链路参数
            result["link"] = self._derive_link_from_sim(sim)
        else:
            # 回退：使用本地模拟数据
            result["link"] = self._collect_link_fallback()
            result["rf"] = self._collect_rf_fallback()
            result["position"] = self._collect_position_fallback()

        return result

    # ── 系统指标（真实读取树莓派数据） ───────────────────────

    def _collect_system(self) -> dict:
        cpu_percent = self._read_cpu_usage()
        mem = self._read_memory()
        temp = self._read_temperature()
        disk = self._read_disk()

        return {
            "cpu_percent": cpu_percent,
            "memory_total_mb": mem["total"],
            "memory_used_mb": mem["used"],
            "memory_percent": mem["percent"],
            "temperature_c": temp,
            "disk_total_gb": disk["total"],
            "disk_used_gb": disk["used"],
            "disk_percent": disk["percent"],
            "uptime_s": round(time.time() - self._start_time, 1),
            "load_avg": self._read_load_avg(),
        }

    def _read_cpu_usage(self) -> float:
        try:
            with open("/proc/stat") as f:
                line = f.readline()
            parts = line.split()
            idle = int(parts[4])
            total = sum(int(p) for p in parts[1:])
            # 简单近似：用 1 - idle_ratio
            return round((1 - idle / max(total, 1)) * 100, 1)
        except Exception:
            return random.uniform(10, 60)

    def _read_memory(self) -> dict:
        try:
            with open("/proc/meminfo") as f:
                lines = {
                    l.split(":")[0]: int(l.split()[1])
                    for l in f if l.split(":")[0] in (
                        "MemTotal", "MemAvailable",
                    )
                }
            total = lines.get("MemTotal", 0) / 1024
            available = lines.get("MemAvailable", 0) / 1024
            used = total - available
            return {
                "total": round(total, 1),
                "used": round(used, 1),
                "percent": round(used / max(total, 1) * 100, 1),
            }
        except Exception:
            return {"total": 4096, "used": 2048, "percent": 50.0}

    def _read_temperature(self) -> float:
        # 树莓派温度传感器
        try:
            with open("/sys/class/thermal/thermal_zone0/temp") as f:
                return round(int(f.read().strip()) / 1000, 1)
        except Exception:
            return round(random.uniform(35, 55), 1)

    def _read_disk(self) -> dict:
        try:
            st = os.statvfs("/")
            total = st.f_blocks * st.f_frsize / (1024 ** 3)
            free = st.f_bfree * st.f_frsize / (1024 ** 3)
            used = total - free
            return {
                "total": round(total, 1),
                "used": round(used, 1),
                "percent": round(used / max(total, 1) * 100, 1),
            }
        except Exception:
            return {"total": 32.0, "used": 8.0, "percent": 25.0}

    def _read_load_avg(self) -> list[float]:
        try:
            with open("/proc/loadavg") as f:
                parts = f.read().split()
            return [float(parts[i]) for i in range(3)]
        except Exception:
            return [0.5, 0.3, 0.2]

    # ── 模拟传感器数据（Basilisk 不可用时的回退） ──────────────

    def _derive_link_from_sim(self, sim: dict) -> dict:
        """根据 Basilisk 仿真数据推导链路参数"""
        pos = sim.get("position", {})
        power = sim.get("power", {})

        # 链路质量与电池电量、日照状态相关
        battery_pct = power.get("battery_percent", 100)
        in_eclipse = power.get("in_eclipse", False)

        # 误码率与信噪比受日照/电量影响
        base_ber = 0.0001 if self.current_mode == "normal" else 0.001
        base_snr = 15.0 if self.current_mode == "normal" else 10.0

        # 低电量时链路质量下降
        power_factor = max(0.3, battery_pct / 100)
        # 日蚀时热噪声增加
        eclipse_penalty = 2.0 if in_eclipse else 1.0

        altitude = pos.get("altitude_km", 550)
        # 自由空间路径损耗简化模型
        path_loss_factor = max(0.5, 1.0 - (altitude - 500) / 2000)

        return {
            "band": self.current_band,
            "bit_error_rate": round(
                base_ber * eclipse_penalty / power_factor
                * random.uniform(0.8, 1.2), 6
            ),
            "signal_noise_ratio_db": round(
                base_snr * power_factor * path_loss_factor
                + random.uniform(-1, 1), 2
            ),
            "latency_ms": round(
                altitude / 300 * 2 + random.uniform(1, 5), 1
            ),
            "jitter_ms": round(random.uniform(0.5, 3), 1),
            "packet_loss_percent": round(
                (1 - power_factor) * 2 + random.uniform(0, 0.5), 2
            ),
            "throughput_mbps": round(
                150 * power_factor * path_loss_factor
                + random.uniform(-10, 10), 1
            ),
            "link_state": "up",
        }

    def _collect_link_fallback(self) -> dict:
        """模拟链路状态数据"""
        # 根据运行模式调整基线
        base_ber = 0.0001 if self.current_mode == "normal" else 0.001
        base_snr = 15.0 if self.current_mode == "normal" else 10.0

        return {
            "band": self.current_band,
            "bit_error_rate": round(
                base_ber * random.uniform(0.5, 3.0), 6
            ),
            "signal_noise_ratio_db": round(
                base_snr + random.uniform(-3, 3), 2
            ),
            "latency_ms": round(random.uniform(20, 80), 1),
            "jitter_ms": round(random.uniform(1, 10), 1),
            "packet_loss_percent": round(random.uniform(0, 2.0), 2),
            "throughput_mbps": round(random.uniform(50, 200), 1),
            "link_state": "up",
        }

    def _collect_rf_fallback(self) -> dict:
        """模拟射频参数"""
        band_freq = {"Ka": 26.5, "Ku": 12.0, "S": 2.5, "X": 8.0}
        return {
            "band": self.current_band,
            "frequency_ghz": band_freq.get(self.current_band, 12.0),
            "tx_power_dbm": round(random.uniform(20, 35), 1),
            "rx_power_dbm": round(random.uniform(-80, -50), 1),
            "antenna_gain_dbi": round(random.uniform(30, 45), 1),
            "polarization": "RHCP",
        }

    def _collect_position_fallback(self) -> dict:
        """模拟轨道位置参数"""
        return {
            "orbit_type": "LEO",
            "altitude_km": round(550 + random.uniform(-5, 5), 1),
            "inclination_deg": round(53 + random.uniform(-0.1, 0.1), 2),
            "velocity_km_s": round(7.6 + random.uniform(-0.05, 0.05), 3),
            "latitude_deg": round(random.uniform(-53, 53), 2),
            "longitude_deg": round(random.uniform(-180, 180), 2),
        }

    async def collect_diagnostics(self) -> dict:
        """收集诊断信息"""
        data = await self.collect()
        data["diagnostics"] = {
            "agent_version": "1.0.0",
            "start_time": datetime.fromtimestamp(
                self._start_time, tz=timezone.utc
            ).isoformat(),
            "current_mode": self.current_mode,
            "current_band": self.current_band,
            "python_pid": os.getpid(),
        }
        return data
