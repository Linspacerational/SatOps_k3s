"""
异常检测模块

L4 Edge Agent 的轻量异常检测：
- 阈值检测：固定 + 动态阈值
- 趋势分析：简单变化率检测
- 模式分类：基于规则的异常类型判断

决策权限：
- 可自主处理：丢包率 < 3%、延迟波动 < 20%、单节点 CPU > 80%
- 必须上报：丢包率 >= 3%、多指标同时异常、未知故障
"""

import logging
import time
from collections import deque

logger = logging.getLogger("edge-agent.detector")


# 阈值定义
THRESHOLDS = {
    "cpu_percent": {"warning": 70, "critical": 90},
    "memory_percent": {"warning": 80, "critical": 95},
    "temperature_c": {"warning": 65, "critical": 80},
    "disk_percent": {"warning": 85, "critical": 95},
    "bit_error_rate": {"warning": 0.001, "critical": 0.03},
    "packet_loss_percent": {"warning": 1.5, "critical": 3.0},
    "latency_ms": {"warning": 100, "critical": 200},
    "signal_noise_ratio_db": {"warning_below": 10.0, "critical_below": 5.0},
}


class AnomalyDetector:
    """轻量异常检测器"""

    def __init__(self, satellite_id: str, history_size: int = 60):
        self.satellite_id = satellite_id
        self.anomaly_count = 0
        self.anomaly_history: list[dict] = []
        # 用于趋势分析的滑动窗口
        self._metric_history: dict[str, deque] = {}
        self._history_size = history_size

    def detect(self, telemetry: dict) -> list[dict]:
        """对一条遥测数据进行异常检测，返回检测到的异常列表"""
        anomalies: list[dict] = []

        system = telemetry.get("system", {})
        link = telemetry.get("link", {})

        # 1. 阈值检测 - 系统指标
        for metric, thresholds in THRESHOLDS.items():
            value = system.get(metric) or link.get(metric)
            if value is None:
                continue

            self._record_metric(metric, value)

            # 上限阈值
            if "critical" in thresholds and value >= thresholds["critical"]:
                anomalies.append(self._make_anomaly(
                    metric, value, thresholds["critical"],
                    "critical", "threshold_upper",
                ))
            elif "warning" in thresholds and value >= thresholds["warning"]:
                anomalies.append(self._make_anomaly(
                    metric, value, thresholds["warning"],
                    "warning", "threshold_upper",
                ))

            # 下限阈值（如信噪比）
            if "critical_below" in thresholds and value <= thresholds["critical_below"]:
                anomalies.append(self._make_anomaly(
                    metric, value, thresholds["critical_below"],
                    "critical", "threshold_lower",
                ))
            elif "warning_below" in thresholds and value <= thresholds["warning_below"]:
                anomalies.append(self._make_anomaly(
                    metric, value, thresholds["warning_below"],
                    "warning", "threshold_lower",
                ))

        # 2. 趋势分析 - 变化率检测
        trend_anomalies = self._detect_trends()
        anomalies.extend(trend_anomalies)

        # 3. 关联分析 - 多指标同时异常
        if len(anomalies) >= 3:
            anomalies.append({
                "type": "correlated",
                "metric": "multiple",
                "message": f"同时检测到 {len(anomalies)} 项异常",
                "severity": "critical",
                "timestamp": telemetry.get("timestamp", ""),
                "needs_escalation": True,
            })

        # 记录异常
        if anomalies:
            self.anomaly_count += len(anomalies)
            for a in anomalies:
                a["satellite_id"] = self.satellite_id
            self.anomaly_history.extend(anomalies)
            # 保留最近 500 条
            if len(self.anomaly_history) > 500:
                self.anomaly_history = self.anomaly_history[-500:]

        return anomalies

    def _record_metric(self, metric: str, value: float):
        if metric not in self._metric_history:
            self._metric_history[metric] = deque(maxlen=self._history_size)
        self._metric_history[metric].append((time.time(), value))

    def _detect_trends(self) -> list[dict]:
        """检测指标变化趋势"""
        anomalies = []

        for metric, history in self._metric_history.items():
            if len(history) < 10:
                continue

            values = [v for _, v in history]
            recent = values[-5:]
            older = values[-10:-5]

            avg_recent = sum(recent) / len(recent)
            avg_older = sum(older) / len(older)

            if avg_older == 0:
                continue

            change_rate = abs(avg_recent - avg_older) / abs(avg_older)

            # 变化率超过 50% 认为是趋势异常
            if change_rate > 0.5:
                anomalies.append({
                    "type": "trend",
                    "metric": metric,
                    "message": (
                        f"{metric} 快速变化: "
                        f"{avg_older:.2f} -> {avg_recent:.2f} "
                        f"(变化率 {change_rate:.0%})"
                    ),
                    "severity": "warning",
                    "change_rate": round(change_rate, 3),
                    "needs_escalation": change_rate > 1.0,
                })

        return anomalies

    def _make_anomaly(
        self,
        metric: str,
        value: float,
        threshold: float,
        severity: str,
        direction: str,
    ) -> dict:
        op = ">=" if direction == "threshold_upper" else "<="
        return {
            "type": "threshold",
            "metric": metric,
            "value": value,
            "threshold": threshold,
            "message": f"{metric} {op} {threshold} (当前值: {value})",
            "severity": severity,
            "direction": direction,
            "needs_escalation": severity == "critical",
        }
