#!/bin/bash
# ================================================================
# Agent 加入令牌生成脚本
#
# 生成树莓派（k3s Agent）加入集群所需的安装命令
# ================================================================

set -euo pipefail

K3S_SERVER_IP=${K3S_SERVER_IP:-$(hostname -I | awk '{print $1}')}
TOKEN_FILE="/var/lib/rancher/k3s/server/node-token"

if [ ! -f "${TOKEN_FILE}" ]; then
    echo "错误: 找不到 k3s token 文件: ${TOKEN_FILE}"
    echo "请确保 k3s Server 已安装并运行。"
    exit 1
fi

K3S_TOKEN=$(sudo cat "${TOKEN_FILE}")

echo "============================================"
echo "  SatOps - 树莓派加入 k3s 集群"
echo "============================================"
echo ""
echo "在每台树莓派上执行以下命令加入集群（使用国内镜像）:"
echo ""
echo "-------------------------------------------"
cat <<EOF
curl -sfL https://rancher-mirror.rancher.cn/k3s/k3s-install.sh | \\
    INSTALL_K3S_MIRROR=cn \\
    K3S_URL=https://${K3S_SERVER_IP}:6443 \\
    K3S_TOKEN=${K3S_TOKEN} \\
    sh -
EOF
echo "-------------------------------------------"
echo ""
echo "加入集群后，在地面服务器上验证:"
echo "  sudo kubectl get nodes"
echo ""
echo "为树莓派节点添加标签（可选）:"
echo "  sudo kubectl label node <PI_NAME> node-role.kubernetes.io/satellite=true"
echo "  sudo kubectl label node <PI_NAME> satops.io/satellite-id=SAT-EDGE-001"
