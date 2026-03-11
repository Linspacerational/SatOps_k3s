"""
SatOps 集中网络配置

从项目根目录 .env 文件加载 IP/端口配置。
所有地面服务器端 Python 代码应从此模块导入，禁止硬编码 IP。

用法:
    from satops.config import cfg
    print(cfg.GROUND_SERVER_IP)   # "192.168.54.251"
    print(cfg.EDGE_UDP_TARGETS)   # "192.168.54.41:30900"
"""

import os
from pathlib import Path

# 定位 .env 文件: 从当前文件向上找到项目根目录
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_ENV_FILE = _PROJECT_ROOT / ".env"


def _load_env(path: Path) -> dict[str, str]:
    """解析 .env 文件，支持 ${VAR} 变量替换"""
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        key, _, val = line.partition("=")
        key = key.strip()
        val = val.strip()
        # 展开 ${VAR} 引用
        import re
        def _replace(m: re.Match) -> str:
            return values.get(m.group(1), os.environ.get(m.group(1), ""))
        val = re.sub(r"\$\{(\w+)}", _replace, val)
        values[key] = val
    return values


class _Config:
    """配置单例，属性访问 .env 中的值，环境变量优先"""

    def __init__(self):
        self._env = _load_env(_ENV_FILE)

    def _get(self, key: str, default: str = "") -> str:
        """环境变量 > .env 文件 > default"""
        return os.environ.get(key, self._env.get(key, default))

    # ── 主机 IP ──────────────────────────────────────────────
    @property
    def GROUND_SERVER_IP(self) -> str:
        return self._get("GROUND_SERVER_IP", "127.0.0.1")

    @property
    def PI01_IP(self) -> str:
        return self._get("PI01_IP", "127.0.0.1")

    @property
    def KUBEEDGE_IP(self) -> str:
        return self._get("KUBEEDGE_IP", "127.0.0.1")

    # ── 端口 ─────────────────────────────────────────────────
    @property
    def GROUND_SERVER_PORT(self) -> int:
        return int(self._get("GROUND_SERVER_PORT", "8900"))

    @property
    def SIM_HTTP_PORT(self) -> int:
        return int(self._get("SIM_HTTP_PORT", "8800"))

    @property
    def SIM_FEEDBACK_PORT(self) -> int:
        return int(self._get("SIM_FEEDBACK_PORT", "9001"))

    @property
    def EDGE_HTTP_PORT(self) -> int:
        return int(self._get("EDGE_HTTP_PORT", "30080"))

    @property
    def EDGE_UDP_PORT(self) -> int:
        return int(self._get("EDGE_UDP_PORT", "30900"))

    @property
    def GROUP_HTTP_PORT(self) -> int:
        return int(self._get("GROUP_HTTP_PORT", "30081"))

    # ── 派生 URL ─────────────────────────────────────────────
    @property
    def GROUND_SERVER_URL(self) -> str:
        return self._get(
            "GROUND_SERVER_URL",
            f"http://{self.GROUND_SERVER_IP}:{self.GROUND_SERVER_PORT}",
        )

    @property
    def GROUP_AGENT_URL(self) -> str:
        return self._get(
            "GROUP_AGENT_URL",
            f"http://{self.KUBEEDGE_IP}:{self.GROUP_HTTP_PORT}",
        )

    @property
    def DEFAULT_EDGE_AGENT_URL(self) -> str:
        return self._get(
            "DEFAULT_EDGE_AGENT_URL",
            f"http://{self.PI01_IP}:{self.EDGE_HTTP_PORT}",
        )

    @property
    def EDGE_UDP_TARGETS(self) -> str:
        return self._get(
            "EDGE_UDP_TARGETS",
            f"{self.PI01_IP}:{self.EDGE_UDP_PORT}",
        )

    @property
    def SIM_FEEDBACK_HOST(self) -> str:
        return self._get("SIM_FEEDBACK_HOST", self.GROUND_SERVER_IP)


cfg = _Config()
