#!/bin/bash
# ================================================================
# k3s-fix-ip.sh - Agent 节点开机 IP 自动修复
#
# 部署到 pi01 和 kubeedge 的 /usr/local/bin/k3s-fix-ip.sh
# 由 systemd k3s-fix-ip.service 在 k3s-agent 启动前执行
#
# 原理:
#   - 手机热点下 IP 格式为 192.168.X.{固定尾数}
#   - 192/168/尾数 不变，仅第三段 X 会变
#   - 开机时读取自身 IP 获取 X，更新 K3S_URL
# ================================================================

set -eu

K3S_TOKEN='K10e88e00a2866345be6fc73de6579f42dc945754e774a11963c5e0394591f8e0e7::server:f451bebecf2558aa79520ce065dfb193'
SERVER_LAST_OCTET=251
ENV_FILE="/etc/systemd/system/k3s-agent.service.env"
LOG_TAG="k3s-fix-ip"
MAX_WAIT=60   # 最长等待网络 60 秒

log() { echo "[k3s-fix-ip] $*"; logger -t "$LOG_TAG" "$*" 2>/dev/null || true; }

# ── 等待网络就绪，获取热点 IP ───────────────────────────────────

OUR_IP=""
for i in $(seq 1 "$MAX_WAIT"); do
    # 从默认路由接口获取 192.168.x.x 地址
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
    log "ERROR: 等待 ${MAX_WAIT}s 后仍未获取到 192.168.x.x 地址"
    exit 1
fi

# ── 提取第三段 ──────────────────────────────────────────────────

THIRD_OCTET=$(echo "$OUR_IP" | cut -d. -f3)
NEW_SERVER_IP="192.168.${THIRD_OCTET}.${SERVER_LAST_OCTET}"
NEW_K3S_URL="https://${NEW_SERVER_IP}:6443"

log "本机 IP: ${OUR_IP}, 第三段: ${THIRD_OCTET}, K3S Server: ${NEW_SERVER_IP}"

# ── 检查是否需要更新 ────────────────────────────────────────────

if [ -f "$ENV_FILE" ]; then
    CURRENT_URL=$(grep K3S_URL "$ENV_FILE" 2>/dev/null | sed "s/.*'\(.*\)'/\1/" || echo "")
    if [ "$CURRENT_URL" = "$NEW_K3S_URL" ]; then
        log "K3S_URL 已是最新: ${NEW_K3S_URL}"
        exit 0
    fi
    log "K3S_URL 需更新: ${CURRENT_URL} -> ${NEW_K3S_URL}"
fi

# ── 写入新配置 ──────────────────────────────────────────────────

cat > "$ENV_FILE" << EOF
K3S_TOKEN='${K3S_TOKEN}'
K3S_URL='${NEW_K3S_URL}'
EOF

log "已更新 ${ENV_FILE}"

# systemd 重新加载（k3s-agent 会在之后由 systemd 启动）
systemctl daemon-reload
log "完成"
