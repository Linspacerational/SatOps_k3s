#!/bin/bash
# ================================================================
# k3s-fix-ip-server.sh - K3S Server (WSL) 开机 IP 自动修复
#
# 部署到 WSL 地面服务器的 /usr/local/bin/k3s-fix-ip-server.sh
# 由 systemd k3s-fix-ip-server.service 在 k3s 启动前执行
#
# 处理:
#   1. k3s.service 中的 --node-ip / --advertise-address
#   2. TLS 证书 SAN（IP 变化时删除旧证书让 k3s 重新生成）
#   3. 项目 .env 文件中的 GROUND_SERVER_IP
# ================================================================

set -eu

K3S_SERVICE="/etc/systemd/system/k3s.service"
K3S_CERT_DIR="/var/lib/rancher/k3s/server/tls"
PROJECT_ENV="/home/lins/competition/c4/SatOps/.env"
LOG_TAG="k3s-fix-ip-server"
MAX_WAIT=60
MY_LAST_OCTET=251

log() { echo "[k3s-fix-ip-server] $*"; logger -t "$LOG_TAG" "$*" 2>/dev/null || true; }

# ── 等待网络就绪 ───────────────────────────────────────────────

OUR_IP=""
for i in $(seq 1 "$MAX_WAIT"); do
    DEF_IF=$(ip route 2>/dev/null | awk '/default/ {print $5; exit}')
    if [ -n "$DEF_IF" ]; then
        OUR_IP=$(ip -4 addr show dev "$DEF_IF" 2>/dev/null \
            | awk '/inet 192\.168\./ {print $2; exit}' \
            | cut -d/ -f1)
        [ -n "$OUR_IP" ] && break
    fi
    sleep 1
done

if [ -z "$OUR_IP" ]; then
    log "ERROR: 等待 ${MAX_WAIT}s 后仍未获取到 IP"
    exit 1
fi

THIRD_OCTET=$(echo "$OUR_IP" | cut -d. -f3)
EXPECTED_IP="192.168.${THIRD_OCTET}.${MY_LAST_OCTET}"
log "检测到 IP: ${OUR_IP}, 预期 server IP: ${EXPECTED_IP}"

# ── 1. 修复 k3s.service 中的 IP ─────────────────────────────────

CHANGED=false

if grep -q "node-ip\|advertise-address" "$K3S_SERVICE"; then
    # 提取当前 service 文件中的 IP
    CURRENT_IP=$(grep -oP '(?<=--node-ip=)[\d.]+' "$K3S_SERVICE" || echo "")
    if [ -n "$CURRENT_IP" ] && [ "$CURRENT_IP" != "$EXPECTED_IP" ]; then
        log "更新 k3s.service: ${CURRENT_IP} -> ${EXPECTED_IP}"
        sed -i "s|--node-ip=${CURRENT_IP}|--node-ip=${EXPECTED_IP}|g" "$K3S_SERVICE"
        sed -i "s|--advertise-address=${CURRENT_IP}|--advertise-address=${EXPECTED_IP}|g" "$K3S_SERVICE"
        CHANGED=true
    else
        log "k3s.service IP 已是最新"
    fi
fi

# ── 2. 检查 TLS 证书 SAN ────────────────────────────────────────

if [ -f "${K3S_CERT_DIR}/serving-kube-apiserver.crt" ]; then
    CERT_HAS_IP=$(openssl x509 -in "${K3S_CERT_DIR}/serving-kube-apiserver.crt" \
        -text -noout 2>/dev/null | grep -c "${EXPECTED_IP}" || echo "0")
    if [ "$CERT_HAS_IP" -eq 0 ]; then
        log "TLS 证书不含 ${EXPECTED_IP}，删除旧证书以便 k3s 重新生成"
        rm -f "${K3S_CERT_DIR}/serving-kube-apiserver.crt" \
              "${K3S_CERT_DIR}/serving-kube-apiserver.key"
        CHANGED=true
    else
        log "TLS 证书已包含 ${EXPECTED_IP}"
    fi
fi

# ── 3. 更新项目 .env ─────────────────────────────────────────────

if [ -f "$PROJECT_ENV" ]; then
    OLD_GS_IP=$(grep "^GROUND_SERVER_IP=" "$PROJECT_ENV" | cut -d= -f2)
    if [ -n "$OLD_GS_IP" ] && [ "$OLD_GS_IP" != "$EXPECTED_IP" ]; then
        log "更新 .env: GROUND_SERVER_IP ${OLD_GS_IP} -> ${EXPECTED_IP}"
        sed -i "s|^GROUND_SERVER_IP=.*|GROUND_SERVER_IP=${EXPECTED_IP}|" "$PROJECT_ENV"
    fi
fi

# ── 完成 ─────────────────────────────────────────────────────────

if [ "$CHANGED" = true ]; then
    systemctl daemon-reload
    log "daemon-reload 完成，k3s 将以新 IP 启动"
else
    log "无需更新"
fi
