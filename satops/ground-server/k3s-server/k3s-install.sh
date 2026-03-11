#!/bin/bash
# ================================================================
# k3s Server 安装脚本 - 地面服务器端
# 
# 在 x86 地面服务器上安装 k3s Server（控制平面）
# 使用国内镜像加速，适合无法翻墙的环境
# ================================================================

set -euo pipefail

INSTALL_K3S_MIRROR=${INSTALL_K3S_MIRROR:-cn}
K3S_NODE_IP=${K3S_NODE_IP:-$(hostname -I | awk '{print $1}')}
NODE_MONITOR_GRACE_PERIOD=${NODE_MONITOR_GRACE_PERIOD:-2h}

echo "============================================"
echo "  SatOps - k3s Server 安装"
echo "============================================"
echo "  节点 IP: ${K3S_NODE_IP}"
echo "  国内镜像: ${INSTALL_K3S_MIRROR}"
echo "============================================"

# 安装 k3s Server
curl -sfL https://rancher-mirror.rancher.cn/k3s/k3s-install.sh | \
    INSTALL_K3S_MIRROR=${INSTALL_K3S_MIRROR} \
    sh -s - server \
    --node-ip="${K3S_NODE_IP}" \
    --advertise-address="${K3S_NODE_IP}" \
    --kube-controller-manager-arg=node-monitor-grace-period="${NODE_MONITOR_GRACE_PERIOD}" \
    --write-kubeconfig-mode=644

echo ""
echo "k3s Server 安装完成！"
echo ""
echo "查看节点:  sudo kubectl get nodes"
echo "查看Token: sudo cat /var/lib/rancher/k3s/server/node-token"
echo ""
echo "树莓派加入集群命令，请运行: bash agent-join-token.sh"
