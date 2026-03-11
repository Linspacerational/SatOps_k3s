#!/bin/bash
# ================================================================
# SatOps 配置应用脚本
#
# 从 .env 读取 IP 配置，生成 K8s manifest 并应用到集群。
# 同时重启仿真服务器。
#
# 用法:
#   bash scripts/apply-config.sh          # 仅生成 manifest
#   bash scripts/apply-config.sh apply    # 生成并 kubectl apply
#   bash scripts/apply-config.sh status   # 显示当前配置
# ================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${PROJECT_ROOT}/.env"
MANIFEST_DIR="${PROJECT_ROOT}/satops/ground-server/k3s-server/manifests"

# ── 加载 .env ──────────────────────────────────────────────────

if [ ! -f "${ENV_FILE}" ]; then
    echo "错误: 找不到 ${ENV_FILE}"
    exit 1
fi

# 读取基础变量 (不展开引用)
while IFS='=' read -r key val; do
    key="${key%%#*}"    # 去除行内注释
    key="${key// /}"    # 去除空格
    [[ -z "$key" ]] && continue
    val="${val// /}"
    # 只导出非引用变量
    if [[ "$val" != *'${'* ]]; then
        export "$key=$val"
    fi
done < <(grep -v '^\s*#' "${ENV_FILE}" | grep '=')

# 手动组合派生变量
export GROUND_SERVER_URL="http://${GROUND_SERVER_IP}:${GROUND_SERVER_PORT}"
export GROUP_AGENT_URL="http://${KUBEEDGE_IP}:${GROUP_HTTP_PORT}"
export DEFAULT_EDGE_AGENT_URL="http://${PI01_IP}:${EDGE_HTTP_PORT}"
export EDGE_UDP_TARGETS="${PI01_IP}:${EDGE_UDP_PORT}"
export SIM_FEEDBACK_HOST="${GROUND_SERVER_IP}"

# ── 操作函数 ──────────────────────────────────────────────────

show_status() {
    echo "============================================"
    echo "  SatOps 网络配置"
    echo "============================================"
    echo "  地面服务器 (WSL):  ${GROUND_SERVER_IP}"
    echo "  树莓派 (pi01):     ${PI01_IP}"
    echo "  Jetson (kubeedge): ${KUBEEDGE_IP}"
    echo "--------------------------------------------"
    echo "  Ground URL:        ${GROUND_SERVER_URL}"
    echo "  Group Agent URL:   ${GROUP_AGENT_URL}"
    echo "  Edge Agent URL:    ${DEFAULT_EDGE_AGENT_URL}"
    echo "  Edge UDP Target:   ${EDGE_UDP_TARGETS}"
    echo "  Sim Feedback:      ${SIM_FEEDBACK_HOST}:${SIM_FEEDBACK_PORT}"
    echo "============================================"
}

generate_manifests() {
    echo "[1/2] 生成 K8s manifests..."
    for f in "${MANIFEST_DIR}"/*.yaml; do
        sed -i \
            -e "s|__GROUND_SERVER_IP__|${GROUND_SERVER_IP}|g" \
            -e "s|__GROUND_SERVER_PORT__|${GROUND_SERVER_PORT}|g" \
            -e "s|__PI01_IP__|${PI01_IP}|g" \
            -e "s|__KUBEEDGE_IP__|${KUBEEDGE_IP}|g" \
            -e "s|__EDGE_HTTP_PORT__|${EDGE_HTTP_PORT}|g" \
            -e "s|__EDGE_UDP_PORT__|${EDGE_UDP_PORT}|g" \
            -e "s|__GROUP_HTTP_PORT__|${GROUP_HTTP_PORT}|g" \
            -e "s|__SIM_FEEDBACK_PORT__|${SIM_FEEDBACK_PORT}|g" \
            "$f"
        echo "  ✓ $(basename "$f")"
    done
}

apply_manifests() {
    echo "[2/2] 应用 K8s manifests..."
    for f in "${MANIFEST_DIR}"/*.yaml; do
        echo "  kubectl apply -f $(basename "$f")"
        sudo kubectl apply -f "$f"
    done
    echo ""
    echo "等待 Pod 就绪..."
    sleep 5
    sudo kubectl get pods -n satops -o wide
}

# ── 主流程 ────────────────────────────────────────────────────

show_status

case "${1:-}" in
    status)
        ;;
    apply)
        generate_manifests
        apply_manifests
        ;;
    *)
        generate_manifests
        echo ""
        echo "提示: 运行 'bash scripts/apply-config.sh apply' 以应用到集群"
        ;;
esac
