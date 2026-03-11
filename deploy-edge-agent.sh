#!/bin/bash
# ================================================================
# SatOps Edge Agent 部署脚本
#
# 方案：在主机上用 QEMU+buildx 构建 ARM64 镜像，打包为 tar，
#       直接传输到树莓派导入 k3s containerd，然后应用 K8s manifests。
#
# 前提：
#   - 已安装 qemu-user-static (sudo apt install qemu-user-static)
#   - 树莓派已加入 k3s 集群
#   - 地面服务器可 SSH 到树莓派（需输入密码）
#
# 用法: bash deploy-edge-agent.sh
# ================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}" && pwd)"

IMAGE_NAME="satops/edge-agent"
IMAGE_TAG="latest"
FULL_IMAGE="${IMAGE_NAME}:${IMAGE_TAG}"
IMAGE_TAR="/tmp/edge-agent-arm64.tar"

# 树莓派配置 (从 .env 读取)
SCRIPT_DIR_ABS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ -f "${SCRIPT_DIR_ABS}/.env" ]; then
    # shellcheck disable=SC1091
    source "${SCRIPT_DIR_ABS}/.env"
fi
PI_IP="${PI01_IP:-192.168.54.41}"
PI_USER="pi01"
PI_SSH="${PI_USER}@${PI_IP}"

echo "============================================"
echo "  SatOps Edge Agent 部署"
echo "============================================"
echo "  镜像: ${FULL_IMAGE}"
echo "  目标: ${PI_SSH}"
echo "============================================"
echo ""

# ─── 步骤 1: 注册 QEMU binfmt (如果需要) ──────────────────────

echo "[1/5] 检查 QEMU aarch64 支持..."
if [ ! -f /proc/sys/fs/binfmt_misc/qemu-aarch64 ]; then
    echo "  注册 QEMU aarch64 binfmt..."
    sudo sh -c 'echo ":qemu-aarch64:M::\x7fELF\x02\x01\x01\x00\x00\x00\x00\x00\x00\x00\x00\x00\x02\x00\xb7\x00:\xff\xff\xff\xff\xff\xff\xff\x00\xff\xff\xff\xff\xff\xff\xff\xff\xfe\xff\xff\xff:/usr/bin/qemu-aarch64-static:FPC" > /proc/sys/fs/binfmt_misc/register'
fi
echo "  QEMU aarch64 已就绪"
echo ""

# ─── 步骤 2: 构建 ARM64 镜像并导出 tar ────────────────────────

echo "[2/5] 构建 ARM64 Docker 镜像..."
cd "${PROJECT_ROOT}"
docker buildx build \
    --platform linux/arm64 \
    -f Dockerfile.edge-agent \
    -t "${FULL_IMAGE}" \
    --load \
    .
echo "  构建完成，导出镜像..."
docker save "${FULL_IMAGE}" -o "${IMAGE_TAR}"
echo "  镜像大小: $(du -h ${IMAGE_TAR} | cut -f1)"
echo ""

# ─── 步骤 3: 传输 tar 到树莓派并导入 ──────────────────────────

echo "[3/5] 传输镜像到树莓派 (${PI_SSH})..."
echo "  (如果提示输入密码，请输入树莓派密码)"
scp "${IMAGE_TAR}" "${PI_SSH}:/tmp/edge-agent-arm64.tar"
echo "  传输完成，在 Pi 上导入镜像到 k3s containerd..."

ssh "${PI_SSH}" bash -s <<'REMOTE_IMPORT'
set -euo pipefail

echo "  [Pi] 导入镜像到 k3s containerd..."
sudo ctr --address /run/k3s/containerd/containerd.sock \
    --namespace k8s.io \
    images import /tmp/edge-agent-arm64.tar

echo "  [Pi] 验证镜像..."
sudo ctr --address /run/k3s/containerd/containerd.sock \
    --namespace k8s.io \
    images ls | grep satops || echo "  [Pi] 警告: 镜像验证失败"

rm -f /tmp/edge-agent-arm64.tar
echo "  [Pi] 导入完成!"
REMOTE_IMPORT

echo ""

# ─── 步骤 4: 应用 K8s Manifests ────────────────────────────────

echo "[4/5] 应用 K8s manifests..."
MANIFESTS_DIR="${PROJECT_ROOT}/satops/ground-server/k3s-server/manifests"

sudo kubectl apply -f "${MANIFESTS_DIR}/edge-agent.yaml"
echo "  edge-agent (Namespace + DaemonSet + Service) 已应用"

sudo kubectl apply -f "${MANIFESTS_DIR}/sensor-service.yaml"
echo "  sensor-service DaemonSet 已应用"

sudo kubectl apply -f "${MANIFESTS_DIR}/llamacpp.yaml"
echo "  llamacpp Deployment 已应用 (replicas=0)"
echo ""

# ─── 步骤 5: 等待并验证 ────────────────────────────────────────

echo "[5/5] 等待 Pod 调度..."
sleep 30

echo ""
echo "===== Pod 状态 ====="
sudo kubectl get pods -n satops -o wide 2>/dev/null || echo "  获取 Pod 状态失败"

echo ""
echo "===== 节点状态 ====="
sudo kubectl get nodes -o wide 2>/dev/null || echo "  获取节点状态失败"

echo ""
echo "============================================"
echo "  部署完成！"
echo "============================================"
echo ""
echo "常用命令:"
echo "  查看 Pod:    sudo kubectl get pods -n satops -o wide"
echo "  查看日志:    sudo kubectl logs -n satops -l app=edge-agent -f"
echo "  健康检查:    curl http://${PI_IP}:30080/health"
echo "  卫星状态:    curl http://${PI_IP}:30080/status"
echo "  遥测数据:    curl http://${PI_IP}:30080/telemetry"
