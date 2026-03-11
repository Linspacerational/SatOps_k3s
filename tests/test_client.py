"""
satellite_agent/client.py 单元测试

使用 mock 隔离 kubectl 子进程调用和 HTTP 请求，
验证 K3sClient 各方法逻辑正确性。
"""

import json
import subprocess
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from satops.services.satellite_agent.client import K3sClient


# ─── Fixtures ──────────────────────────────────────────────────

@pytest.fixture
def client():
    return K3sClient(
        kubeconfig="/tmp/test-kubeconfig.yaml",
        namespace="satops-test",
        kubectl_bin="kubectl",
        timeout=10.0,
    )


def _make_completed_process(stdout="", stderr="", returncode=0):
    """构造 subprocess.CompletedProcess 模拟对象"""
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr,
    )


# ─── kubectl 封装测试 ─────────────────────────────────────────

class TestKubectl:
    @patch("subprocess.run")
    def test_kubectl_success(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout='{"items": []}',
        )
        result = client._kubectl("get", "pods")
        assert result == {"items": []}
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert "kubectl" in cmd
        assert "--kubeconfig" in cmd
        assert "/tmp/test-kubeconfig.yaml" in cmd
        assert "-n" in cmd
        assert "satops-test" in cmd
        assert "-o" in cmd
        assert "json" in cmd

    @patch("subprocess.run")
    def test_kubectl_failure(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            returncode=1, stderr="connection refused",
        )
        with pytest.raises(RuntimeError, match="kubectl 执行失败"):
            client._kubectl("get", "pods")

    @patch("subprocess.run")
    def test_kubectl_apply_success(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout="deployment.apps/edge-agent configured",
        )
        result = client._kubectl_apply("/tmp/manifest.yaml")
        assert "configured" in result
        cmd = mock_run.call_args[0][0]
        assert "apply" in cmd
        assert "-f" in cmd
        assert "/tmp/manifest.yaml" in cmd

    @patch("subprocess.run")
    def test_kubectl_apply_failure(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            returncode=1, stderr="invalid yaml",
        )
        with pytest.raises(RuntimeError, match="kubectl apply 失败"):
            client._kubectl_apply("/tmp/bad.yaml")


# ─── 节点管理测试 ─────────────────────────────────────────────

class TestNodeManagement:
    NODES_JSON = {
        "items": [
            {
                "metadata": {
                    "name": "pi01",
                    "labels": {"kubernetes.io/arch": "arm64"},
                },
                "status": {
                    "conditions": [
                        {"type": "Ready", "status": "True"},
                        {"type": "MemoryPressure", "status": "False"},
                    ],
                    "nodeInfo": {
                        "architecture": "arm64",
                        "osImage": "Ubuntu 22.04",
                        "kernelVersion": "5.15.0",
                        "containerRuntimeVersion": "containerd://1.7.0",
                    },
                    "addresses": [
                        {"type": "InternalIP", "address": "192.168.54.41"},
                        {"type": "Hostname", "address": "pi01"},
                    ],
                },
            },
            {
                "metadata": {
                    "name": "pi03",
                    "labels": {"kubernetes.io/arch": "arm64"},
                },
                "status": {
                    "conditions": [
                        {"type": "Ready", "status": "False"},
                    ],
                    "nodeInfo": {
                        "architecture": "arm64",
                        "osImage": "Ubuntu 22.04",
                        "kernelVersion": "5.15.0",
                        "containerRuntimeVersion": "containerd://1.7.0",
                    },
                    "addresses": [
                        {"type": "InternalIP", "address": "192.168.197.49"},
                    ],
                },
            },
        ]
    }

    @patch("subprocess.run")
    def test_list_nodes(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout=json.dumps(self.NODES_JSON),
        )
        nodes = client.list_nodes()
        assert len(nodes) == 2

        pi01 = nodes[0]
        assert pi01["name"] == "pi01"
        assert pi01["arch"] == "arm64"
        assert pi01["ready"] is True
        assert pi01["internal_ip"] == "192.168.54.41"

        pi03 = nodes[1]
        assert pi03["name"] == "pi03"
        assert pi03["ready"] is False
        assert pi03["internal_ip"] == "192.168.197.49"

    @patch("subprocess.run")
    def test_list_nodes_empty(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout='{"items": []}',
        )
        nodes = client.list_nodes()
        assert nodes == []

    @patch("subprocess.run")
    def test_get_node(self, mock_run, client):
        node_data = {"metadata": {"name": "pi01"}, "status": {}}
        mock_run.return_value = _make_completed_process(
            stdout=json.dumps(node_data),
        )
        result = client.get_node("pi01")
        assert result["metadata"]["name"] == "pi01"

    def test_get_internal_ip(self):
        status = {
            "addresses": [
                {"type": "InternalIP", "address": "10.0.0.1"},
                {"type": "Hostname", "address": "node1"},
            ]
        }
        assert K3sClient._get_internal_ip(status) == "10.0.0.1"

    def test_get_internal_ip_missing(self):
        assert K3sClient._get_internal_ip({"addresses": []}) is None
        assert K3sClient._get_internal_ip({}) is None


# ─── Pod 管理测试 ─────────────────────────────────────────────

class TestPodManagement:
    PODS_JSON = {
        "items": [
            {
                "metadata": {"name": "edge-agent-abc12", "namespace": "satops"},
                "spec": {"nodeName": "pi01"},
                "status": {
                    "phase": "Running",
                    "podIP": "10.42.1.12",
                    "containerStatuses": [
                        {
                            "name": "edge-agent",
                            "ready": True,
                            "restartCount": 0,
                            "image": "satops/edge-agent:latest",
                        }
                    ],
                },
            }
        ]
    }

    @patch("subprocess.run")
    def test_list_pods(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout=json.dumps(self.PODS_JSON),
        )
        pods = client.list_pods()
        assert len(pods) == 1
        pod = pods[0]
        assert pod["name"] == "edge-agent-abc12"
        assert pod["node"] == "pi01"
        assert pod["phase"] == "Running"
        assert pod["pod_ip"] == "10.42.1.12"
        assert len(pod["containers"]) == 1
        assert pod["containers"][0]["ready"] is True

    @patch("subprocess.run")
    def test_list_pods_with_selector(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout=json.dumps(self.PODS_JSON),
        )
        client.list_pods(label_selector="app=edge-agent")
        cmd = mock_run.call_args[0][0]
        assert "-l" in cmd
        assert "app=edge-agent" in cmd

    @patch("subprocess.run")
    def test_list_pods_without_selector(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout='{"items": []}',
        )
        client.list_pods()
        cmd = mock_run.call_args[0][0]
        assert "-l" not in cmd

    @patch("subprocess.run")
    def test_delete_pod(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout='pod "edge-agent-abc12" deleted',
        )
        result = client.delete_pod("edge-agent-abc12")
        assert "deleted" in result
        cmd = mock_run.call_args[0][0]
        assert "delete" in cmd
        assert "edge-agent-abc12" in cmd

    @patch("subprocess.run")
    def test_delete_pod_failure(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            returncode=1, stderr="not found",
        )
        with pytest.raises(RuntimeError, match="删除 Pod 失败"):
            client.delete_pod("nonexistent")


# ─── Deployment 管理测试 ──────────────────────────────────────

class TestDeploymentManagement:
    DEPLOYMENTS_JSON = {
        "items": [
            {
                "metadata": {"name": "llamacpp"},
                "spec": {"replicas": 0},
                "status": {
                    "readyReplicas": 0,
                    "availableReplicas": 0,
                    "updatedReplicas": 0,
                },
            }
        ]
    }

    @patch("subprocess.run")
    def test_list_deployments(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout=json.dumps(self.DEPLOYMENTS_JSON),
        )
        deps = client.list_deployments()
        assert len(deps) == 1
        assert deps[0]["name"] == "llamacpp"
        assert deps[0]["replicas"] == 0

    @patch("subprocess.run")
    def test_apply_manifest(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout="namespace/satops created",
        )
        result = client.apply_manifest("/tmp/edge-agent.yaml")
        assert "created" in result

    @patch("subprocess.run")
    def test_rollout_restart(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout="deployment.apps/edge-agent restarted",
        )
        result = client.rollout_restart("edge-agent")
        assert "restarted" in result
        cmd = mock_run.call_args[0][0]
        assert "deployment/edge-agent" in cmd

    @patch("subprocess.run")
    def test_rollout_restart_failure(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            returncode=1, stderr="not found",
        )
        with pytest.raises(RuntimeError, match="rollout restart 失败"):
            client.rollout_restart("nonexistent")

    @patch("subprocess.run")
    def test_scale_deployment(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout="deployment.apps/llamacpp scaled",
        )
        result = client.scale_deployment("llamacpp", 2)
        assert "scaled" in result
        cmd = mock_run.call_args[0][0]
        assert "--replicas=2" in cmd

    @patch("subprocess.run")
    def test_scale_failure(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            returncode=1, stderr="error",
        )
        with pytest.raises(RuntimeError, match="scale 失败"):
            client.scale_deployment("bad", 1)


# ─── Edge Agent HTTP 通信测试 ─────────────────────────────────

class TestEdgeAgentHTTP:
    AGENT_URL = "http://10.42.1.12:8080"

    @pytest.mark.asyncio
    async def test_health_check(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "healthy", "satellite_id": "pi01"}
        mock_resp.raise_for_status = MagicMock()
        client._http.get = AsyncMock(return_value=mock_resp)

        result = await client.health_check(self.AGENT_URL)
        assert result["status"] == "healthy"
        client._http.get.assert_called_once_with(f"{self.AGENT_URL}/health")

    @pytest.mark.asyncio
    async def test_get_satellite_status(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "satellite_id": "pi01", "mode": "normal",
        }
        mock_resp.raise_for_status = MagicMock()
        client._http.get = AsyncMock(return_value=mock_resp)

        result = await client.get_satellite_status(self.AGENT_URL)
        assert result["satellite_id"] == "pi01"
        assert result["mode"] == "normal"

    @pytest.mark.asyncio
    async def test_get_satellite_telemetry(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"data": [{"cpu": 15.2}], "count": 1}
        mock_resp.raise_for_status = MagicMock()
        client._http.get = AsyncMock(return_value=mock_resp)

        result = await client.get_satellite_telemetry(self.AGENT_URL, limit=10)
        assert result["count"] == 1
        client._http.get.assert_called_once_with(
            f"{self.AGENT_URL}/telemetry", params={"limit": 10},
        )

    @pytest.mark.asyncio
    async def test_get_satellite_anomalies(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"anomalies": [], "total": 0}
        mock_resp.raise_for_status = MagicMock()
        client._http.get = AsyncMock(return_value=mock_resp)

        result = await client.get_satellite_anomalies(self.AGENT_URL)
        assert result["total"] == 0

    @pytest.mark.asyncio
    async def test_send_command(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "accepted", "command": "set_mode"}
        mock_resp.raise_for_status = MagicMock()
        client._http.post = AsyncMock(return_value=mock_resp)

        result = await client.send_command(
            self.AGENT_URL, "set_mode", params={"mode": "eco"}, priority=2,
        )
        assert result["status"] == "accepted"
        client._http.post.assert_called_once()
        call_kwargs = client._http.post.call_args
        payload = call_kwargs.kwargs["json"]
        assert payload["command"] == "set_mode"
        assert payload["params"] == {"mode": "eco"}
        assert payload["source"] == "ground"
        assert payload["priority"] == 2

    @pytest.mark.asyncio
    async def test_send_command_default_params(self, client):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "accepted"}
        mock_resp.raise_for_status = MagicMock()
        client._http.post = AsyncMock(return_value=mock_resp)

        await client.send_command(self.AGENT_URL, "get_diagnostics")
        payload = client._http.post.call_args.kwargs["json"]
        assert payload["params"] == {}
        assert payload["priority"] == 1

    @pytest.mark.asyncio
    async def test_http_error_propagates(self, client):
        mock_resp = MagicMock()
        mock_resp.raise_for_status.side_effect = httpx.HTTPStatusError(
            "500 Internal Server Error",
            request=MagicMock(),
            response=MagicMock(),
        )
        client._http.get = AsyncMock(return_value=mock_resp)

        with pytest.raises(httpx.HTTPStatusError):
            await client.health_check(self.AGENT_URL)


# ─── 服务发现测试 ─────────────────────────────────────────────

class TestServiceDiscovery:
    @patch("subprocess.run")
    def test_discover_edge_agents(self, mock_run, client):
        pods_json = {
            "items": [
                {
                    "metadata": {"name": "edge-agent-abc", "namespace": "satops"},
                    "spec": {"nodeName": "pi01"},
                    "status": {
                        "phase": "Running",
                        "podIP": "10.42.1.12",
                        "containerStatuses": [{
                            "name": "edge-agent", "ready": True,
                            "restartCount": 0, "image": "satops/edge-agent:latest",
                        }],
                    },
                },
                {
                    "metadata": {"name": "edge-agent-def", "namespace": "satops"},
                    "spec": {"nodeName": "pi03"},
                    "status": {
                        "phase": "Pending",
                        "podIP": None,
                        "containerStatuses": [],
                    },
                },
            ]
        }
        mock_run.return_value = _make_completed_process(
            stdout=json.dumps(pods_json),
        )
        agents = client.discover_edge_agents()
        assert len(agents) == 1
        assert agents[0]["name"] == "edge-agent-abc"
        assert agents[0]["node"] == "pi01"
        assert agents[0]["url"] == "http://10.42.1.12:8080"

    @patch("subprocess.run")
    def test_discover_no_agents(self, mock_run, client):
        mock_run.return_value = _make_completed_process(
            stdout='{"items": []}',
        )
        agents = client.discover_edge_agents()
        assert agents == []

    @pytest.mark.asyncio
    @patch("subprocess.run")
    async def test_broadcast_command(self, mock_run, client):
        pods_json = {
            "items": [
                {
                    "metadata": {"name": "edge-agent-abc", "namespace": "satops"},
                    "spec": {"nodeName": "pi01"},
                    "status": {
                        "phase": "Running",
                        "podIP": "10.42.1.12",
                        "containerStatuses": [{
                            "name": "edge-agent", "ready": True,
                            "restartCount": 0, "image": "satops/edge-agent:latest",
                        }],
                    },
                },
            ]
        }
        mock_run.return_value = _make_completed_process(
            stdout=json.dumps(pods_json),
        )
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"status": "accepted"}
        mock_resp.raise_for_status = MagicMock()
        client._http.post = AsyncMock(return_value=mock_resp)

        results = await client.broadcast_command("set_mode", {"mode": "eco"})
        assert len(results) == 1
        assert results[0]["success"] is True
        assert results[0]["agent"] == "edge-agent-abc"

    @pytest.mark.asyncio
    @patch("subprocess.run")
    async def test_broadcast_command_with_failure(self, mock_run, client):
        pods_json = {
            "items": [
                {
                    "metadata": {"name": "edge-agent-abc", "namespace": "satops"},
                    "spec": {"nodeName": "pi01"},
                    "status": {
                        "phase": "Running",
                        "podIP": "10.42.1.12",
                        "containerStatuses": [{
                            "name": "edge-agent", "ready": True,
                            "restartCount": 0, "image": "satops/edge-agent:latest",
                        }],
                    },
                },
            ]
        }
        mock_run.return_value = _make_completed_process(
            stdout=json.dumps(pods_json),
        )
        client._http.post = AsyncMock(
            side_effect=httpx.ConnectError("connection refused"),
        )

        results = await client.broadcast_command("set_mode")
        assert len(results) == 1
        assert results[0]["success"] is False
        assert "connection refused" in results[0]["error"]


# ─── 集成测试（连接真实集群） ─────────────────────────────────

class TestIntegrationWithCluster:
    """
    通过真实 kubectl 和 Edge Agent 验证端到端功能。
    需要 K3s 集群运行。IP 从 .env 配置读取。
    """

    from satops.config import cfg as _cfg
    _EDGE_URL = _cfg.DEFAULT_EDGE_AGENT_URL

    @pytest.fixture
    def real_client(self):
        return K3sClient(
            kubeconfig="/etc/rancher/k3s/k3s.yaml",
            namespace="satops",
            kubectl_bin="sudo kubectl" if True else "kubectl",
        )

    @pytest.mark.integration
    def test_real_list_nodes(self):
        client = K3sClient(kubectl_bin="sudo")
        # 这里不执行，仅标记为集成测试
        # nodes = client.list_nodes()
        pass

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_real_edge_agent_health(self):
        """测试真实 Edge Agent 健康检查"""
        client = K3sClient()
        result = await client.health_check(self._EDGE_URL)
        assert result["status"] == "healthy"
        await client._http.aclose()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_real_edge_agent_status(self):
        """测试真实 Edge Agent 状态接口"""
        client = K3sClient()
        result = await client.get_satellite_status(self._EDGE_URL)
        assert "satellite_id" in result
        assert "mode" in result
        await client._http.aclose()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_real_edge_agent_telemetry(self):
        """测试真实 Edge Agent 遥测接口"""
        client = K3sClient()
        result = await client.get_satellite_telemetry(
            self._EDGE_URL, limit=5,
        )
        assert "data" in result or "satellite_id" in result
        await client._http.aclose()

    @pytest.mark.integration
    @pytest.mark.asyncio
    async def test_real_send_command(self):
        """测试真实 Edge Agent 指令接口"""
        client = K3sClient()
        result = await client.send_command(
            self._EDGE_URL,
            "get_diagnostics",
        )
        assert result["success"] is True
        assert "data" in result
        await client._http.aclose()
