"""
satellite_agent - 卫星 Agent 适配器的 k3s API 客户端

封装与 k3s 集群的通信，管理树莓派卫星节点上的工作负载。
地面服务器通过此客户端向真实卫星集群下发指令、查询状态。
"""

import json
import logging
import subprocess
from typing import Any

import httpx

logger = logging.getLogger("satellite-agent.client")


class K3sClient:
    """
    k3s Agent API 客户端

    两种操作模式：
    1. kubectl 模式 - 通过 kubectl 命令管理集群资源
    2. HTTP 模式 - 直接调用 Edge Agent 的 REST API
    """

    def __init__(
        self,
        kubeconfig: str = "/etc/rancher/k3s/k3s.yaml",
        namespace: str = "satops",
        kubectl_bin: str = "kubectl",
        timeout: float = 30.0,
    ):
        self.kubeconfig = kubeconfig
        self.namespace = namespace
        self.kubectl_bin = kubectl_bin
        self.timeout = timeout
        self._http = httpx.AsyncClient(timeout=timeout)

    # ─── kubectl 封装 ──────────────────────────────────────────

    def _kubectl(self, *args: str) -> dict[str, Any]:
        """执行 kubectl 命令并返回 JSON 结果"""
        cmd = [
            self.kubectl_bin,
            "--kubeconfig", self.kubeconfig,
            "-n", self.namespace,
            *args,
            "-o", "json",
        ]
        logger.debug("kubectl: %s", " ".join(cmd))
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=self.timeout,
        )
        if result.returncode != 0:
            raise RuntimeError(
                f"kubectl 执行失败 (rc={result.returncode}): {result.stderr}"
            )
        return json.loads(result.stdout)

    def _kubectl_apply(self, manifest_path: str) -> str:
        """kubectl apply -f"""
        cmd = [
            self.kubectl_bin,
            "--kubeconfig", self.kubeconfig,
            "apply", "-f", manifest_path,
        ]
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=self.timeout,
        )
        if result.returncode != 0:
            raise RuntimeError(f"kubectl apply 失败: {result.stderr}")
        return result.stdout.strip()

    # ─── 节点管理 ──────────────────────────────────────────────

    def list_nodes(self) -> list[dict]:
        """列出所有 k3s 节点"""
        data = self._kubectl("get", "nodes")
        nodes = []
        for item in data.get("items", []):
            meta = item.get("metadata", {})
            status = item.get("status", {})
            conditions = {
                c["type"]: c["status"]
                for c in status.get("conditions", [])
            }
            node_info = status.get("nodeInfo", {})
            nodes.append({
                "name": meta.get("name"),
                "labels": meta.get("labels", {}),
                "arch": node_info.get("architecture"),
                "os_image": node_info.get("osImage"),
                "kernel": node_info.get("kernelVersion"),
                "container_runtime": node_info.get("containerRuntimeVersion"),
                "ready": conditions.get("Ready") == "True",
                "internal_ip": self._get_internal_ip(status),
            })
        return nodes

    def get_node(self, node_name: str) -> dict:
        """获取单个节点详情"""
        data = self._kubectl("get", "node", node_name)
        return data

    @staticmethod
    def _get_internal_ip(status: dict) -> str | None:
        for addr in status.get("addresses", []):
            if addr.get("type") == "InternalIP":
                return addr.get("address")
        return None

    # ─── Pod 管理 ──────────────────────────────────────────────

    def list_pods(self, label_selector: str = "") -> list[dict]:
        """列出 Pod"""
        args = ["get", "pods"]
        if label_selector:
            args.extend(["-l", label_selector])
        data = self._kubectl(*args)
        pods = []
        for item in data.get("items", []):
            meta = item.get("metadata", {})
            spec = item.get("spec", {})
            status = item.get("status", {})
            pods.append({
                "name": meta.get("name"),
                "namespace": meta.get("namespace"),
                "node": spec.get("nodeName"),
                "phase": status.get("phase"),
                "pod_ip": status.get("podIP"),
                "containers": [
                    {
                        "name": cs.get("name"),
                        "ready": cs.get("ready", False),
                        "restart_count": cs.get("restartCount", 0),
                        "image": cs.get("image"),
                    }
                    for cs in status.get("containerStatuses", [])
                ],
            })
        return pods

    def get_pod(self, pod_name: str) -> dict:
        """获取单个 Pod 详情"""
        return self._kubectl("get", "pod", pod_name)

    def delete_pod(self, pod_name: str) -> str:
        """删除 Pod（触发重建）"""
        cmd = [
            self.kubectl_bin,
            "--kubeconfig", self.kubeconfig,
            "-n", self.namespace,
            "delete", "pod", pod_name,
            "--grace-period=30",
        ]
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=self.timeout,
        )
        if result.returncode != 0:
            raise RuntimeError(f"删除 Pod 失败: {result.stderr}")
        return result.stdout.strip()

    # ─── Deployment 管理 ───────────────────────────────────────

    def list_deployments(self) -> list[dict]:
        """列出 Deployment"""
        data = self._kubectl("get", "deployments")
        deps = []
        for item in data.get("items", []):
            meta = item.get("metadata", {})
            spec = item.get("spec", {})
            status = item.get("status", {})
            deps.append({
                "name": meta.get("name"),
                "replicas": spec.get("replicas"),
                "ready_replicas": status.get("readyReplicas", 0),
                "available_replicas": status.get("availableReplicas", 0),
                "updated_replicas": status.get("updatedReplicas", 0),
            })
        return deps

    def apply_manifest(self, manifest_path: str) -> str:
        """应用 K8s manifest"""
        return self._kubectl_apply(manifest_path)

    def rollout_restart(self, deployment_name: str) -> str:
        """滚动重启 Deployment"""
        cmd = [
            self.kubectl_bin,
            "--kubeconfig", self.kubeconfig,
            "-n", self.namespace,
            "rollout", "restart",
            f"deployment/{deployment_name}",
        ]
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=self.timeout,
        )
        if result.returncode != 0:
            raise RuntimeError(f"rollout restart 失败: {result.stderr}")
        return result.stdout.strip()

    def scale_deployment(self, deployment_name: str, replicas: int) -> str:
        """扩缩容"""
        cmd = [
            self.kubectl_bin,
            "--kubeconfig", self.kubeconfig,
            "-n", self.namespace,
            "scale", f"deployment/{deployment_name}",
            f"--replicas={replicas}",
        ]
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=self.timeout,
        )
        if result.returncode != 0:
            raise RuntimeError(f"scale 失败: {result.stderr}")
        return result.stdout.strip()

    # ─── Edge Agent HTTP 通信 ─────────────────────────────────

    async def get_satellite_status(self, agent_url: str) -> dict:
        """直接调用 Edge Agent 获取卫星状态"""
        resp = await self._http.get(f"{agent_url}/status")
        resp.raise_for_status()
        return resp.json()

    async def get_satellite_telemetry(
        self, agent_url: str, limit: int = 50,
    ) -> dict:
        """获取遥测数据"""
        resp = await self._http.get(
            f"{agent_url}/telemetry", params={"limit": limit},
        )
        resp.raise_for_status()
        return resp.json()

    async def get_satellite_anomalies(self, agent_url: str) -> dict:
        """获取异常列表"""
        resp = await self._http.get(f"{agent_url}/anomalies")
        resp.raise_for_status()
        return resp.json()

    async def send_command(
        self,
        agent_url: str,
        command: str,
        params: dict | None = None,
        priority: int = 1,
    ) -> dict:
        """向 Edge Agent 发送指令"""
        payload = {
            "command": command,
            "params": params or {},
            "source": "ground",
            "priority": priority,
        }
        resp = await self._http.post(
            f"{agent_url}/command", json=payload,
        )
        resp.raise_for_status()
        return resp.json()

    async def health_check(self, agent_url: str) -> dict:
        """Edge Agent 健康检查"""
        resp = await self._http.get(f"{agent_url}/health")
        resp.raise_for_status()
        return resp.json()

    # ─── 服务发现 ─────────────────────────────────────────────

    def discover_edge_agents(self) -> list[dict]:
        """
        通过 k3s Service 发现所有 Edge Agent 端点

        返回每个 Edge Agent 的访问地址
        """
        pods = self.list_pods(label_selector="app=edge-agent")
        agents = []
        for pod in pods:
            if pod["phase"] == "Running" and pod.get("pod_ip"):
                agents.append({
                    "name": pod["name"],
                    "node": pod["node"],
                    "pod_ip": pod["pod_ip"],
                    "url": f"http://{pod['pod_ip']}:8080",
                })
        return agents

    async def broadcast_command(
        self,
        command: str,
        params: dict | None = None,
    ) -> list[dict]:
        """向所有 Edge Agent 广播指令"""
        agents = self.discover_edge_agents()
        results = []
        for agent in agents:
            try:
                r = await self.send_command(
                    agent["url"], command, params,
                )
                results.append({
                    "agent": agent["name"],
                    "node": agent["node"],
                    "success": True,
                    "result": r,
                })
            except Exception as e:
                results.append({
                    "agent": agent["name"],
                    "node": agent["node"],
                    "success": False,
                    "error": str(e),
                })
        return results
