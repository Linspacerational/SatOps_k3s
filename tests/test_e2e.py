#!/usr/bin/env python3
"""
SatOps 端到端集成测试

完整覆盖 MCP Tool → Client → HTTP → Edge Agent 全链路。
测试两个 MCP Adapter 的所有工具：
  - satellite_agent (14 tools): 集群管理 + Edge Agent HTTP
  - operations (8 tools): 卫星本体/载荷操控

前置条件：
  1. Edge Agent Pod 在 pi01 上运行 (kubectl -n satops get pods)
  2. 从地面服务器可达 Edge Agent (curl http://<PI01_IP>:30080/health)
  3. (可选) Basilisk 仿真运行中 → 姿态/波束命令产生 UDP 反馈

运行:
  cd /home/lins/competition/c4/SatOps
  python -m pytest tests/test_e2e.py -v --tb=short -s
  python -m pytest tests/test_e2e.py -v --tb=short -s -k operations
  python -m pytest tests/test_e2e.py -v --tb=short -s -k satellite
"""

import asyncio
import json
import os
import subprocess
import time

import httpx
import pytest

from satops.config import cfg

# ═════════════════════════════════════════════════════════════════
#  Fixtures
# ═════════════════════════════════════════════════════════════════

EDGE_AGENT_URL = cfg.DEFAULT_EDGE_AGENT_URL   # http://<PI01_IP>:30080
SATELLITE_ID = "SAT-EDGE-001"
KUBECONFIG = os.path.expanduser("~/.kube/config")
NAMESPACE = "satops"


@pytest.fixture(scope="session")
def edge_url():
    return EDGE_AGENT_URL


@pytest.fixture(scope="session")
def satellite_id():
    return SATELLITE_ID


@pytest.fixture(scope="session")
def http_client():
    """共享 httpx 异步客户端"""
    client = httpx.AsyncClient(timeout=15.0)
    yield client
    asyncio.get_event_loop().run_until_complete(client.aclose())


@pytest.fixture(scope="session")
def k3s_client():
    """K3sClient 实例，用于 satellite_agent 测试"""
    from satops.services.satellite_agent.client import K3sClient
    return K3sClient(kubeconfig=KUBECONFIG, namespace=NAMESPACE)


@pytest.fixture(scope="session")
def ops_client():
    """OperationsClient 实例，用于 operations 测试"""
    from satops.services.operations.client import OperationsClient
    client = OperationsClient()
    client.register_agent(SATELLITE_ID, EDGE_AGENT_URL)
    return client


# ═════════════════════════════════════════════════════════════════
#  连通性前置检查
# ═════════════════════════════════════════════════════════════════

class TestE2EPrecheck:
    """前置检查 - 确保测试环境就绪"""

    def test_edge_agent_reachable(self, edge_url):
        """Edge Agent HTTP 端口可达"""
        resp = httpx.get(f"{edge_url}/health", timeout=5.0)
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "healthy"
        print(f"\n  ✓ Edge Agent 健康  satellite_id={data['satellite_id']}")

    def test_k3s_cluster_accessible(self):
        """kubectl 可以访问集群"""
        result = subprocess.run(
            ["kubectl", "--kubeconfig", KUBECONFIG, "get", "nodes",
             "-o", "jsonpath={.items[*].metadata.name}"],
            capture_output=True, text=True, timeout=10,
        )
        assert result.returncode == 0, f"kubectl 失败: {result.stderr}"
        nodes = result.stdout.strip().split()
        assert len(nodes) >= 2, f"节点不足: {nodes}"
        print(f"\n  ✓ K3s 集群就绪  nodes={nodes}")


# ═════════════════════════════════════════════════════════════════
#  第一部分: satellite_agent 适配器测试 (14 tools)
# ═════════════════════════════════════════════════════════════════

class TestSatelliteAgentCluster:
    """satellite_agent - 集群管理工具 (kubectl, 同步)"""

    # ── L0 只读 ──────────────────────────────────────────────

    def test_agent_list_nodes(self, k3s_client):
        """agent_list_nodes: 列出所有 K3s 节点"""
        nodes = k3s_client.list_nodes()
        assert isinstance(nodes, list)
        assert len(nodes) >= 2

        names = [n["name"] for n in nodes]
        ready = [n["name"] for n in nodes if n["ready"]]
        print(f"\n  节点列表: {names}")
        print(f"  Ready 节点: {ready}")

        for n in nodes:
            assert "name" in n
            assert "arch" in n
            assert "ready" in n
            assert "internal_ip" in n

        # pi01 必须存在且 Ready
        pi01 = next((n for n in nodes if n["name"] == "pi01"), None)
        assert pi01 is not None, "pi01 节点不存在"
        assert pi01["ready"], "pi01 节点未就绪"
        assert pi01["arch"] == "arm64"
        print(f"  ✓ pi01:  ip={pi01['internal_ip']}  arch={pi01['arch']}")

    def test_agent_list_pods(self, k3s_client):
        """agent_list_pods: 列出 satops 命名空间 Pod"""
        pods = k3s_client.list_pods()
        assert isinstance(pods, list)
        assert len(pods) >= 1

        for p in pods:
            assert "name" in p
            assert "phase" in p
            print(f"\n  Pod: {p['name']:30s}  node={p.get('node'):10s}  phase={p['phase']}")

        # edge-agent 必须 Running
        edge_pods = [p for p in pods if "edge-agent" in p["name"]]
        assert edge_pods, "未找到 edge-agent Pod"
        assert edge_pods[0]["phase"] == "Running"
        print(f"  ✓ edge-agent Pod 运行中")

    def test_agent_list_pods_with_selector(self, k3s_client):
        """agent_list_pods: 按标签过滤 Pod"""
        pods = k3s_client.list_pods(label_selector="app=edge-agent")
        assert len(pods) >= 1
        for p in pods:
            assert "edge-agent" in p["name"]
        print(f"\n  ✓ 标签过滤 app=edge-agent 返回 {len(pods)} 个 Pod")

    def test_agent_list_deployments(self, k3s_client):
        """agent_list_deployments: 列出所有 Deployment"""
        deps = k3s_client.list_deployments()
        assert isinstance(deps, list)

        names = [d["name"] for d in deps]
        print(f"\n  Deployments: {names}")
        for d in deps:
            status = "✓" if d.get("ready_replicas", 0) == d["replicas"] else "✗"
            print(f"  {status} {d['name']:20s}  replicas={d['replicas']}  ready={d.get('ready_replicas', 0)}")

        assert "edge-agent" in names, "edge-agent Deployment 不存在"

    def test_agent_discover(self, k3s_client):
        """agent_discover: 自动发现活跃 Edge Agent"""
        agents = k3s_client.discover_edge_agents()
        assert isinstance(agents, list)
        assert len(agents) >= 1

        for a in agents:
            assert "name" in a
            assert "node" in a
            assert "url" in a
            print(f"\n  发现 Agent: {a['name']}  node={a['node']}  url={a['url']}")
        print(f"  ✓ 共发现 {len(agents)} 个活跃 Edge Agent")


class TestSatelliteAgentHTTP:
    """satellite_agent - Edge Agent HTTP 工具 (异步)"""

    # ── L0 只读 ──────────────────────────────────────────────

    @pytest.mark.asyncio
    async def test_agent_health_check(self, k3s_client, edge_url):
        """agent_health_check: Edge Agent 健康检查"""
        result = await k3s_client.health_check(edge_url)
        assert result["status"] == "healthy"
        assert result["satellite_id"] == SATELLITE_ID
        print(f"\n  satellite_id: {result['satellite_id']}")
        print(f"  data_source:  {result.get('data_source', 'unknown')}")
        print(f"  buffer_size:  {result.get('buffer_size', 0)}")
        print(f"  ✓ Edge Agent 健康")

    @pytest.mark.asyncio
    async def test_agent_get_status(self, k3s_client, edge_url):
        """agent_get_status: 获取卫星当前状态"""
        result = await k3s_client.get_satellite_status(edge_url)
        assert "satellite_id" in result
        assert "mode" in result
        print(f"\n  satellite_id:   {result['satellite_id']}")
        print(f"  mode:           {result['mode']}")
        print(f"  anomaly_count:  {result.get('anomaly_count', 0)}")
        print(f"  ✓ 卫星状态获取成功")

    @pytest.mark.asyncio
    async def test_agent_get_telemetry(self, k3s_client, edge_url):
        """agent_get_telemetry: 获取遥测数据"""
        result = await k3s_client.get_satellite_telemetry(edge_url, limit=5)
        assert "satellite_id" in result
        assert "data" in result
        count = result.get("count", len(result["data"]))
        print(f"\n  返回 {count} 条遥测记录")
        if result["data"]:
            sample = result["data"][-1]
            ts = sample.get("timestamp", "N/A")
            print(f"  最新时间戳: {ts}")
            # 展示部分遥测指标
            system = sample.get("system", {})
            if system:
                print(f"  CPU:    {system.get('cpu_percent', 'N/A')}%")
                print(f"  Memory: {system.get('memory_percent', 'N/A')}%")
        print(f"  ✓ 遥测数据获取成功")

    @pytest.mark.asyncio
    async def test_agent_get_anomalies(self, k3s_client, edge_url):
        """agent_get_anomalies: 获取异常列表"""
        result = await k3s_client.get_satellite_anomalies(edge_url)
        assert "satellite_id" in result
        assert "anomalies" in result
        count = result.get("total_count", len(result["anomalies"]))
        print(f"\n  异常总数:   {count}")
        print(f"  最近异常数: {len(result['anomalies'])}")
        print(f"  ✓ 异常列表获取成功")

    @pytest.mark.asyncio
    async def test_agent_send_command(self, k3s_client, edge_url):
        """agent_send_command: 向 Edge Agent 发送指令"""
        result = await k3s_client.send_command(
            edge_url, "get_diagnostics", {},
        )
        assert result["success"] is True
        print(f"\n  指令: get_diagnostics")
        print(f"  响应: {result['message']}")
        print(f"  ✓ 指令发送成功")


# ═════════════════════════════════════════════════════════════════
#  第二部分: operations 适配器测试 (8 tools)
# ═════════════════════════════════════════════════════════════════

class TestOperationsReadOnly:
    """operations - 只读工具 (L0)"""

    @pytest.mark.asyncio
    async def test_sat_status_get(self, ops_client, satellite_id):
        """sat_status_get: 获取卫星综合状态"""
        result = await ops_client.get_diagnostics(satellite_id)
        assert result["success"] is True
        data = result.get("data", {})
        print(f"\n  指令响应: {result['message']}")
        if data:
            print(f"  satellite_id: {data.get('satellite_id', 'N/A')}")
            print(f"  mode:         {data.get('mode', 'N/A')}")
            print(f"  band:         {data.get('band', 'N/A')}")
            print(f"  uptime:       {data.get('uptime_sec', 'N/A')}s")
        print(f"  ✓ 卫星综合状态获取成功")

    @pytest.mark.asyncio
    async def test_sat_diagnostics(self, ops_client, satellite_id):
        """sat_diagnostics: 获取卫星详细诊断信息"""
        result = await ops_client.get_diagnostics(satellite_id)
        assert result["success"] is True
        data = result.get("data", {})
        print(f"\n  诊断结果:")
        for k, v in list(data.items())[:8]:
            print(f"    {k}: {v}")
        print(f"  ✓ 诊断信息获取成功")


class TestOperationsBandMode:
    """operations - 频段切换与模式设置 (L1/L2)"""

    @pytest.mark.asyncio
    async def test_sat_band_switch_all_bands(self, ops_client, satellite_id):
        """sat_band_switch: 遍历所有频段 Ka/Ku/S/X"""
        from satops.services.operations.client import BandSwitchParams

        bands = ["Ka", "Ku", "S", "X"]
        for band in bands:
            params = BandSwitchParams(satellite_id=satellite_id, band=band)
            result = await ops_client.switch_band(params)
            assert result["success"] is True, f"频段切换失败: {band}"
            assert result["data"]["band"] == band
            print(f"\n  ✓ 频段 → {band}  ({result['message']})")

        # 恢复默认
        params = BandSwitchParams(satellite_id=satellite_id, band="Ka")
        await ops_client.switch_band(params)
        print(f"  ✓ 已恢复默认频段 Ka")

    @pytest.mark.asyncio
    async def test_sat_mode_set_all_modes(self, ops_client, satellite_id):
        """sat_mode_set: 遍历所有运行模式 normal/eco/safe/emergency"""
        from satops.services.operations.client import PowerModeParams

        modes = ["eco", "safe", "emergency", "normal"]
        for mode in modes:
            params = PowerModeParams(satellite_id=satellite_id, mode=mode)
            result = await ops_client.set_power_mode(params)
            assert result["success"] is True, f"模式切换失败: {mode}"
            assert result["data"]["mode"] == mode
            print(f"\n  ✓ 模式 → {mode}  ({result['message']})")

        print(f"  ✓ 已恢复默认模式 normal")


class TestOperationsCollectInterval:
    """operations - 遥测采集间隔调整 (L1)"""

    @pytest.mark.asyncio
    async def test_sat_collect_interval(self, ops_client, satellite_id):
        """sat_collect_interval: 调整采集间隔"""
        from satops.services.operations.client import CollectIntervalParams

        # 调整为 10 秒
        params = CollectIntervalParams(satellite_id=satellite_id, interval_sec=10)
        result = await ops_client.adjust_collect_interval(params)
        assert result["success"] is True
        print(f"\n  ✓ 采集间隔 → 10s  ({result['message']})")

        # 恢复为 5 秒
        params = CollectIntervalParams(satellite_id=satellite_id, interval_sec=5)
        result = await ops_client.adjust_collect_interval(params)
        assert result["success"] is True
        print(f"  ✓ 采集间隔 → 5s (已恢复)")

    @pytest.mark.asyncio
    async def test_sat_collect_interval_boundary(self, ops_client, satellite_id):
        """sat_collect_interval: 边界值验证 (1s / 300s)"""
        from satops.services.operations.client import CollectIntervalParams

        for interval in [1, 300]:
            params = CollectIntervalParams(satellite_id=satellite_id, interval_sec=interval)
            result = await ops_client.adjust_collect_interval(params)
            assert result["success"] is True
            print(f"\n  ✓ 边界值 {interval}s 通过")

        # 恢复
        params = CollectIntervalParams(satellite_id=satellite_id, interval_sec=5)
        await ops_client.adjust_collect_interval(params)


class TestOperationsAttitude:
    """operations - 姿态调整 (L2, 影响 Basilisk 仿真)"""

    @pytest.mark.asyncio
    async def test_sat_attitude_adjust_basic(self, ops_client, satellite_id):
        """sat_attitude_adjust: 基本姿态调整"""
        from satops.services.operations.client import AttitudeAdjustParams

        params = AttitudeAdjustParams(
            satellite_id=satellite_id,
            roll_deg=5.0, pitch_deg=3.0, yaw_deg=-2.0,
        )
        result = await ops_client.adjust_attitude(params)
        assert result["success"] is True
        data = result["data"]
        assert data["roll_deg"] == 5.0
        assert data["pitch_deg"] == 3.0
        assert data["yaw_deg"] == -2.0
        print(f"\n  ✓ 姿态调整: roll=5° pitch=3° yaw=-2°")
        print(f"    响应: {result['message']}")

    @pytest.mark.asyncio
    async def test_sat_attitude_adjust_boundary(self, ops_client, satellite_id):
        """sat_attitude_adjust: 极值边界测试"""
        from satops.services.operations.client import AttitudeAdjustParams

        cases = [
            ("最大正值", 180.0, 90.0, 180.0),
            ("最大负值", -180.0, -90.0, -180.0),
            ("零值", 0.0, 0.0, 0.0),
        ]
        for label, roll, pitch, yaw in cases:
            params = AttitudeAdjustParams(
                satellite_id=satellite_id,
                roll_deg=roll, pitch_deg=pitch, yaw_deg=yaw,
            )
            result = await ops_client.adjust_attitude(params)
            assert result["success"] is True, f"{label} 失败"
            print(f"\n  ✓ {label}: roll={roll}° pitch={pitch}° yaw={yaw}°")

    @pytest.mark.asyncio
    async def test_sat_attitude_pydantic_validation(self):
        """sat_attitude_adjust: Pydantic 参数校验 (防 LLM 幻觉)"""
        from pydantic import ValidationError
        from satops.services.operations.client import AttitudeAdjustParams

        invalid_cases = [
            ("roll 超限", {"roll_deg": 200, "pitch_deg": 0, "yaw_deg": 0}),
            ("pitch 超限", {"roll_deg": 0, "pitch_deg": 100, "yaw_deg": 0}),
            ("yaw 超限", {"roll_deg": 0, "pitch_deg": 0, "yaw_deg": 999}),
        ]
        for label, kwargs in invalid_cases:
            with pytest.raises(ValidationError):
                AttitudeAdjustParams(satellite_id="test", **kwargs)
            print(f"\n  ✓ {label} → Pydantic 正确拒绝")


class TestOperationsBeam:
    """operations - 波束调整 (L2, 影响 Basilisk 仿真)"""

    @pytest.mark.asyncio
    async def test_sat_beam_adjust_basic(self, ops_client, satellite_id):
        """sat_beam_adjust: 基本波束调整"""
        from satops.services.operations.client import BeamAdjustParams

        params = BeamAdjustParams(
            satellite_id=satellite_id,
            azimuth_deg=45.0, elevation_deg=30.0, beam_width_deg=5.0,
        )
        result = await ops_client.adjust_beam(params)
        assert result["success"] is True
        data = result["data"]
        assert data["azimuth_deg"] == 45.0
        assert data["elevation_deg"] == 30.0
        assert data["beam_width_deg"] == 5.0
        print(f"\n  ✓ 波束调整: az=45° el=30° bw=5°")
        print(f"    响应: {result['message']}")

    @pytest.mark.asyncio
    async def test_sat_beam_adjust_boundary(self, ops_client, satellite_id):
        """sat_beam_adjust: 极值边界测试"""
        from satops.services.operations.client import BeamAdjustParams

        cases = [
            ("最小方位角", 0.0, 0.0, 0.1),
            ("最大方位角", 360.0, 90.0, 60.0),
            ("负俯仰角", 180.0, -90.0, 30.0),
        ]
        for label, az, el, bw in cases:
            params = BeamAdjustParams(
                satellite_id=satellite_id,
                azimuth_deg=az, elevation_deg=el, beam_width_deg=bw,
            )
            result = await ops_client.adjust_beam(params)
            assert result["success"] is True, f"{label} 失败"
            print(f"\n  ✓ {label}: az={az}° el={el}° bw={bw}°")

    @pytest.mark.asyncio
    async def test_sat_beam_pydantic_validation(self):
        """sat_beam_adjust: Pydantic 参数校验 (防 LLM 幻觉)"""
        from pydantic import ValidationError
        from satops.services.operations.client import BeamAdjustParams

        invalid_cases = [
            ("方位角超限", {"azimuth_deg": 400, "elevation_deg": 0}),
            ("俯仰角超限", {"azimuth_deg": 0, "elevation_deg": 100}),
            ("波束宽度过小", {"azimuth_deg": 0, "elevation_deg": 0, "beam_width_deg": 0.0}),
            ("波束宽度过大", {"azimuth_deg": 0, "elevation_deg": 0, "beam_width_deg": 70}),
        ]
        for label, kwargs in invalid_cases:
            with pytest.raises(ValidationError):
                BeamAdjustParams(satellite_id="test", **kwargs)
            print(f"\n  ✓ {label} → Pydantic 正确拒绝")


class TestOperationsReset:
    """operations - 异常计数器重置 (L1)"""

    @pytest.mark.asyncio
    async def test_sat_reset_anomaly(self, ops_client, satellite_id):
        """sat_reset_anomaly: 重置异常计数器"""
        result = await ops_client.reset_anomaly_counter(satellite_id)
        assert result["success"] is True
        print(f"\n  ✓ 异常计数器已重置  ({result['message']})")


# ═════════════════════════════════════════════════════════════════
#  第三部分: 端到端场景测试
# ═════════════════════════════════════════════════════════════════

class TestE2EScenario:
    """完整场景: 模拟运维流程全链路"""

    @pytest.mark.asyncio
    async def test_scenario_full_ops_cycle(self, ops_client, k3s_client, edge_url, satellite_id):
        """
        场景: 完整运维周期

        1. 健康检查
        2. 获取诊断状态
        3. 切换到节能模式
        4. 调整采集间隔
        5. 切换频段
        6. 调姿态
        7. 调波束
        8. 获取遥测验证
        9. 重置异常计数
        10. 恢复初始状态
        """
        from satops.services.operations.client import (
            AttitudeAdjustParams, BandSwitchParams, BeamAdjustParams,
            CollectIntervalParams, PowerModeParams,
        )
        print()

        # Step 1: 健康检查
        health = await k3s_client.health_check(edge_url)
        assert health["status"] == "healthy"
        print(f"  [1/10] 健康检查          ✓  status={health['status']}")

        # Step 2: 获取诊断
        diag = await ops_client.get_diagnostics(satellite_id)
        assert diag["success"]
        print(f"  [2/10] 获取诊断          ✓  mode={diag['data'].get('mode', '?')}")

        # Step 3: 切换到节能模式
        result = await ops_client.set_power_mode(
            PowerModeParams(satellite_id=satellite_id, mode="eco"),
        )
        assert result["success"]
        print(f"  [3/10] 模式 → eco        ✓")

        # Step 4: 调整采集间隔
        result = await ops_client.adjust_collect_interval(
            CollectIntervalParams(satellite_id=satellite_id, interval_sec=15),
        )
        assert result["success"]
        print(f"  [4/10] 采集间隔 → 15s    ✓")

        # Step 5: 切换频段
        result = await ops_client.switch_band(
            BandSwitchParams(satellite_id=satellite_id, band="Ku"),
        )
        assert result["success"]
        print(f"  [5/10] 频段 → Ku         ✓")

        # Step 6: 调姿态
        result = await ops_client.adjust_attitude(
            AttitudeAdjustParams(
                satellite_id=satellite_id,
                roll_deg=10.0, pitch_deg=5.0, yaw_deg=-8.0,
            ),
        )
        assert result["success"]
        print(f"  [6/10] 姿态调整          ✓  roll=10° pitch=5° yaw=-8°")

        # Step 7: 调波束
        result = await ops_client.adjust_beam(
            BeamAdjustParams(
                satellite_id=satellite_id,
                azimuth_deg=120.0, elevation_deg=45.0, beam_width_deg=8.0,
            ),
        )
        assert result["success"]
        print(f"  [7/10] 波束调整          ✓  az=120° el=45° bw=8°")

        # Step 8: 获取遥测验证
        telemetry = await k3s_client.get_satellite_telemetry(edge_url, limit=3)
        assert "data" in telemetry
        print(f"  [8/10] 遥测获取          ✓  count={telemetry.get('count', 0)}")

        # Step 9: 重置异常计数
        result = await ops_client.reset_anomaly_counter(satellite_id)
        assert result["success"]
        print(f"  [9/10] 异常计数重置      ✓")

        # Step 10: 恢复初始状态
        await ops_client.set_power_mode(
            PowerModeParams(satellite_id=satellite_id, mode="normal"),
        )
        await ops_client.switch_band(
            BandSwitchParams(satellite_id=satellite_id, band="Ka"),
        )
        await ops_client.adjust_collect_interval(
            CollectIntervalParams(satellite_id=satellite_id, interval_sec=5),
        )
        await ops_client.adjust_attitude(
            AttitudeAdjustParams(satellite_id=satellite_id),
        )
        print(f"  [10/10] 恢复初始状态     ✓  mode=normal band=Ka interval=5s")
        print(f"\n  ══ 完整运维周期测试通过 ══")

    @pytest.mark.asyncio
    async def test_scenario_cluster_then_operate(self, k3s_client, ops_client, edge_url, satellite_id):
        """
        场景: 先巡检集群，再操控卫星

        模拟真实工作流: Coordinator Agent 先查看集群状态，
        发现 Edge Agent 健康后下发操控指令。
        """
        from satops.services.operations.client import BandSwitchParams, PowerModeParams
        print()

        # Phase 1: 集群巡检
        nodes = k3s_client.list_nodes()
        ready_nodes = [n for n in nodes if n["ready"]]
        print(f"  [巡检] 节点总数={len(nodes)}  Ready={len(ready_nodes)}")

        deps = k3s_client.list_deployments()
        for d in deps:
            rr = d.get("ready_replicas", 0)
            print(f"  [巡检] Deployment {d['name']:20s}  {rr}/{d['replicas']}")

        agents = k3s_client.discover_edge_agents()
        print(f"  [巡检] 发现 {len(agents)} 个活跃 Edge Agent")
        assert len(agents) >= 1

        # Phase 2: 选择目标 Agent 进行操控
        health = await k3s_client.health_check(edge_url)
        assert health["status"] == "healthy"
        print(f"  [操控] 目标 Agent 健康  ✓")

        result = await ops_client.set_power_mode(
            PowerModeParams(satellite_id=satellite_id, mode="safe"),
        )
        assert result["success"]
        print(f"  [操控] 模式 → safe      ✓")

        result = await ops_client.switch_band(
            BandSwitchParams(satellite_id=satellite_id, band="S"),
        )
        assert result["success"]
        print(f"  [操控] 频段 → S         ✓")

        # 恢复
        await ops_client.set_power_mode(
            PowerModeParams(satellite_id=satellite_id, mode="normal"),
        )
        await ops_client.switch_band(
            BandSwitchParams(satellite_id=satellite_id, band="Ka"),
        )
        print(f"  [恢复] mode=normal band=Ka  ✓")
        print(f"\n  ══ 集群巡检 + 卫星操控场景通过 ══")


# ═════════════════════════════════════════════════════════════════
#  第四部分: 参数校验 (防御 LLM 幻觉)
# ═════════════════════════════════════════════════════════════════

class TestPydanticGuardrails:
    """Pydantic 参数约束 - 确保 LLM 无法产生超范围物理量"""

    def test_band_invalid_value(self):
        """BandSwitchParams: 拒绝非法频段"""
        from pydantic import ValidationError
        from satops.services.operations.client import BandSwitchParams

        with pytest.raises(ValidationError):
            BandSwitchParams(satellite_id="test", band="L")
        print(f"\n  ✓ 非法频段 'L' → 拒绝")

    def test_mode_invalid_value(self):
        """PowerModeParams: 拒绝非法模式"""
        from pydantic import ValidationError
        from satops.services.operations.client import PowerModeParams

        with pytest.raises(ValidationError):
            PowerModeParams(satellite_id="test", mode="turbo")
        print(f"\n  ✓ 非法模式 'turbo' → 拒绝")

    def test_collect_interval_out_of_range(self):
        """CollectIntervalParams: 拒绝越界采集间隔"""
        from pydantic import ValidationError
        from satops.services.operations.client import CollectIntervalParams

        with pytest.raises(ValidationError):
            CollectIntervalParams(satellite_id="test", interval_sec=0)
        with pytest.raises(ValidationError):
            CollectIntervalParams(satellite_id="test", interval_sec=301)
        print(f"\n  ✓ 越界间隔 0/301 → 拒绝")
