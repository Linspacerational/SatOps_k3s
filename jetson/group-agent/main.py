"""
SatOps Group Agent - L3 卫星群组管理 Agent

部署在 kubeedge (NVIDIA Jetson Orin) 上，管理一组 L4 Edge Agent。

职责：
1. 收集聚合群组内 Edge Agent 的状态和异常报告
2. 本地 LLM 推理（llama.cpp 3B），进行群组级决策
3. 星地链路中断时代替地面进行紧急决策
4. 向地面服务器压缩上报汇总数据

协议设计：
- HTTP 8081: 接收 Edge Agent 状态上报（星间链路）
- HTTP 8081: 接收地面/Coordinator 指令（星地链路）
"""

import asyncio
import json
import logging
import os
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from .coordinator import GroupCoordinator
from .reporter import GroundReporter

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
)
logger = logging.getLogger("group-agent")

# ── 配置 ────────────────────────────────────────────────────────

GROUP_ID = os.environ.get("GROUP_ID", "GROUP-001")
NODE_NAME = os.environ.get("NODE_NAME", "kubeedge")
GROUND_SERVER_URL = os.environ.get("GROUND_SERVER_URL", "http://localhost:8900")
REPORT_INTERVAL = int(os.environ.get("REPORT_INTERVAL", "60"))
LLAMA_CPP_URL = os.environ.get("LLAMA_CPP_URL", "")  # llama.cpp server URL

# ── 全局组件 ────────────────────────────────────────────────────

coordinator = GroupCoordinator(group_id=GROUP_ID)
ground_reporter = GroundReporter(
    group_id=GROUP_ID,
    ground_server_url=GROUND_SERVER_URL,
)


# ── 后台任务 ────────────────────────────────────────────────────

async def report_loop():
    """周期性向地面服务器上报群组汇总"""
    while True:
        await asyncio.sleep(REPORT_INTERVAL)
        try:
            summary = coordinator.get_group_summary()
            await ground_reporter.report_group_status(summary)
        except Exception:
            logger.exception("群组状态上报失败")


async def health_check_loop():
    """周期性检查 Edge Agent 健康状态"""
    while True:
        await asyncio.sleep(30)
        try:
            stale = coordinator.check_stale_agents(timeout_sec=120)
            if stale:
                logger.warning("Edge Agent 心跳超时: %s", stale)
        except Exception:
            logger.exception("健康检查异常")


# ── FastAPI 应用 ─────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Group Agent 启动: group=%s node=%s", GROUP_ID, NODE_NAME)
    task_report = asyncio.create_task(report_loop())
    task_health = asyncio.create_task(health_check_loop())
    yield
    task_report.cancel()
    task_health.cancel()
    logger.info("Group Agent 停止")


app = FastAPI(
    title=f"SatOps Group Agent - {GROUP_ID}",
    description="卫星群组管理 Agent (L3) - 管理 Edge Agent 群组",
    version="1.0.0",
    lifespan=lifespan,
)


# ── 数据模型 ────────────────────────────────────────────────────

class EdgeStatusReport(BaseModel):
    satellite_id: str
    report_type: str = "periodic"
    timestamp: float
    summary: dict = Field(default_factory=dict)
    sample_count: int = 0


class EdgeAnomalyReport(BaseModel):
    satellite_id: str
    report_type: str = "anomaly"
    timestamp: float
    telemetry: dict = Field(default_factory=dict)
    anomalies: list[dict] = Field(default_factory=list)


class CommandRequest(BaseModel):
    command: str
    params: dict = Field(default_factory=dict)
    source: str = "ground"
    priority: int = Field(default=1, ge=0, le=3)
    target: str = Field(default="all", description="目标 Edge Agent ID 或 'all'")


class CommandResponse(BaseModel):
    success: bool
    message: str
    data: dict = Field(default_factory=dict)


# ── Edge Agent 上报端点（星间链路） ─────────────────────────────

@app.post("/api/v1/edge/status")
async def receive_edge_status(report: EdgeStatusReport):
    """接收 Edge Agent 周期状态上报"""
    coordinator.update_agent_status(
        report.satellite_id, report.summary, report.timestamp
    )
    return {"status": "received", "satellite_id": report.satellite_id}


@app.post("/api/v1/edge/anomaly")
async def receive_edge_anomaly(report: EdgeAnomalyReport):
    """接收 Edge Agent 异常告警"""
    coordinator.record_anomaly(
        report.satellite_id, report.anomalies, report.telemetry
    )

    # 群组级异常判断
    group_alert = coordinator.evaluate_group_anomaly()
    if group_alert:
        logger.warning("群组级异常: %s", group_alert)
        await ground_reporter.report_group_anomaly(group_alert)

    return {
        "status": "received",
        "satellite_id": report.satellite_id,
        "group_alert": group_alert is not None,
    }


# ── 管理端点 ────────────────────────────────────────────────────

@app.get("/health")
async def health():
    return {
        "status": "healthy",
        "group_id": GROUP_ID,
        "node": NODE_NAME,
        "managed_agents": len(coordinator.agents),
        "uptime": time.time(),
    }


@app.get("/status")
async def get_status():
    return {
        "group_id": GROUP_ID,
        "node": NODE_NAME,
        "agents": coordinator.get_agent_list(),
        "summary": coordinator.get_group_summary(),
        "anomaly_count": coordinator.total_anomaly_count,
    }


@app.get("/agents")
async def list_agents():
    """列出管理的所有 Edge Agent"""
    return coordinator.get_agent_list()


@app.get("/agents/{satellite_id}")
async def get_agent(satellite_id: str):
    """获取特定 Edge Agent 的详细信息"""
    info = coordinator.get_agent_info(satellite_id)
    if not info:
        raise HTTPException(404, f"Agent {satellite_id} 未找到")
    return info


@app.post("/command", response_model=CommandResponse)
async def dispatch_command(req: CommandRequest):
    """接收地面/Coordinator 指令，转发给 Edge Agent"""
    logger.info(
        "收到指令: cmd=%s target=%s source=%s",
        req.command, req.target, req.source,
    )

    if req.command == "group_status":
        return CommandResponse(
            success=True,
            message="群组状态",
            data=coordinator.get_group_summary(),
        )

    # 转发指令到 Edge Agent
    results = await coordinator.forward_command(
        req.target, req.command, req.params
    )
    return CommandResponse(
        success=all(r.get("success") for r in results),
        message=f"指令已转发到 {len(results)} 个 Agent",
        data={"results": results},
    )
