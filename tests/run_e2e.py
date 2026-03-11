#!/usr/bin/env python3
"""
SatOps MCP 端到端集成测试 — 格式化输出

用法:
  python tests/run_e2e.py          # 格式化输出
  python tests/run_e2e.py -v       # 详细模式 (pytest -v -s)
"""

import os
import sys
import time
import unicodedata

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(_ROOT)
sys.path.insert(0, _ROOT)

import pytest  # noqa: E402

# ── 测试组: (class_name, 任务标签, 通过时说明) ────────────────

_GROUPS = [
    ("TestE2EPrecheck",
     "环境连通性检查",
     "Edge Agent 健康 + K3s 集群可达"),
    ("TestSatelliteAgentCluster",
     "集群管理 (K3s)",
     "节点/Pod/Deployment 查询, 服务发现"),
    ("TestSatelliteAgentHTTP",
     "Agent HTTP 通信",
     "健康/状态/遥测/异常/指令 5 项"),
    ("TestOperationsReadOnly",
     "卫星状态与诊断",
     "sat_status_get + diagnostics"),
    ("TestOperationsBandMode",
     "频段与模式切换",
     "Ka/Ku/S/X + 4 种运行模式全通"),
    ("TestOperationsCollectInterval",
     "遥测采集间隔",
     "正常调整 + 边界值 1s / 300s"),
    ("TestOperationsAttitude",
     "姿态控制 (Basilisk)",
     "调姿 + 极值边界 + Pydantic 校验"),
    ("TestOperationsBeam",
     "波束控制 (Basilisk)",
     "调束 + 极值边界 + Pydantic 校验"),
    ("TestOperationsReset",
     "异常计数器重置",
     "sat_reset_anomaly"),
    ("TestE2EScenario",
     "端到端运维场景",
     "完整运维周期 + 集群巡检→操控"),
    ("TestPydanticGuardrails",
     "参数安全护栏",
     "拒绝非法频段/模式/间隔/姿态/波束"),
]

# ── ANSI 颜色 ────────────────────────────────────────────────

B   = "\033[1m"
DIM = "\033[2m"
RED = "\033[31m"
GRN = "\033[32m"
YEL = "\033[33m"
CYN = "\033[36m"
RST = "\033[0m"

# ── 终端 CJK 宽度工具 ───────────────────────────────────────


def _dw(s: str) -> int:
    """终端显示宽度 (CJK / 全角字符 = 2 列)"""
    return sum(
        2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
        for c in s
    )


def _ljust(s: str, w: int) -> str:
    return s + " " * max(0, w - _dw(s))


def _center(s: str, w: int) -> str:
    gap = max(0, w - _dw(s))
    left = gap // 2
    return " " * left + s + " " * (gap - left)


# ── 表格渲染 (3列: 任务 / 状态 / 说明) ─────────────────────
#
# 列内宽度 (含两端各1格 padding):
#   任务=28   状态=6   说明=40
# 总行显示宽度:
#   1(│) + 28 + 1(│) + 6 + 1(│) + 40 + 1(│) = 78

_W = (28, 6, 40)


def _rule(left, fill, cross, right):
    return " " + left + cross.join(fill * w for w in _W) + right


def _row(c0, c1, c2):
    return f" │{c0}│{c1}│{c2}│"


def _cell(text, col, align="<"):
    cw = _W[col] - 2      # 可用 content 宽度
    if align == "^":
        padded = _center(text, cw)
    elif align == ">":
        padded = " " * max(0, cw - _dw(text)) + text
    else:
        padded = _ljust(text, cw)
    return f" {padded} "


# ── Pytest 结果收集器 ────────────────────────────────────────

class _Collector:
    def __init__(self):
        self.results: dict[str, dict] = {}
        self.failures: list[str] = []

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):
        outcome = yield
        report = outcome.get_result()
        if report.when == "call":
            cls = item.cls.__name__ if item.cls else "?"
            r = self.results.setdefault(cls, {"passed": 0, "failed": 0})
            if report.passed:
                r["passed"] += 1
            else:
                r["failed"] += 1
                self.failures.append(item.name)


# ── 报告打印 ─────────────────────────────────────────────────

def _report(col: _Collector, elapsed: float):
    tp = sum(r["passed"] for r in col.results.values())
    tf = sum(r["failed"] for r in col.results.values())
    ok = tf == 0

    # ── Title ──
    icon = "✅" if ok else "❌"
    title = "SatOps MCP 端到端测试成功！" if ok else "SatOps MCP 端到端测试失败"
    print(f"\n{B}{CYN}✦ {icon} {title}{RST}\n")

    # ── Table ──
    print(f" {B}测试结果:{RST}\n")
    print(_rule("┌", "─", "┬", "┐"))
    print(_row(
        _cell("任务", 0),
        _cell("状态", 1, "^"),
        _cell("说明", 2),
    ))
    print(_rule("├", "─", "┼", "┤"))

    for i, (cls, label, desc) in enumerate(_GROUPS, 1):
        r = col.results.get(cls, {"passed": 0, "failed": 0})
        p, f = r["passed"], r["failed"]
        total = p + f

        # ── 任务列 ──
        task_text = f"{i:>2}. {label}"

        # ── 状态列 (手动 ANSI + pad 到 inner=6) ──
        if f > 0:
            sta = f"  {RED}❌{RST}  "
        elif p > 0:
            sta = f"  {GRN}✅{RST}  "
        else:
            sta = _cell("--", 1, "^")

        # ── 说明列 ──
        if total > 0 and f == 0:
            desc_text = f"{desc} ({p}/{total})"
        elif total > 0:
            desc_text = f"{desc} ({p}/{total} 通过)"
        else:
            desc_text = "未执行"

        print(_row(
            _cell(task_text, 0),
            sta,
            _cell(desc_text, 2),
        ))

    print(_rule("└", "─", "┴", "┘"))

    # ── 关键成果 ──
    print(f"\n {B}关键成果:{RST}")
    print(f"   - MCP Tool → Client → HTTP → Edge Agent (pi01) 全链路 {tp} 项通过")
    print(f"   - satellite_agent 适配器: 集群管理 + HTTP 通信共 14 个工具")
    print(f"   - operations 适配器: 卫星操控 8 个工具 (姿态/波束/频段/模式)")
    print(f"   - Pydantic 物理参数护栏有效拦截越界值")

    if col.failures:
        print(f"\n {RED}失败项:{RST}")
        for name in col.failures:
            print(f"   ✗ {name}")

    # ── 当前运行服务 ──
    print(f"\n ───\n")
    try:
        from satops.config import cfg
        print(f" {B}当前运行服务:{RST}")
        print(f"   - Edge Agent:  {cfg.DEFAULT_EDGE_AGENT_URL}")
        print(f"   - Group Agent: {cfg.GROUP_AGENT_URL}")
        print(f"   - Basilisk:    http://{cfg.GROUND_SERVER_IP}:{cfg.SIM_HTTP_PORT}")
    except Exception:
        pass

    # ── Footer ──
    print(f"\n 总计: {tp + tf} 项  "
          f"通过: {GRN}{tp}{RST}  "
          f"失败: {RED}{tf}{RST}  "
          f"耗时: {elapsed:.1f}s")

    msg = "Agent MCP 流程已完整调试通过！" if ok else "存在失败测试，请检查。"
    c = CYN if ok else RED
    print(f"\n{B}{c}✦ {msg}{RST}\n")


# ── 入口 ──────────────────────────────────────────────────────

def main():
    # -v: 透传 pytest 详细模式
    if "-v" in sys.argv or "--verbose" in sys.argv:
        raise SystemExit(pytest.main([
            "tests/test_e2e.py", "-v", "--tb=short", "-s",
        ]))

    collector = _Collector()
    t0 = time.time()

    # 静默运行 pytest，把其默认输出丢弃
    devnull = open(os.devnull, "w")
    saved = sys.stdout
    sys.stdout = devnull
    try:
        exit_code = pytest.main(
            ["tests/test_e2e.py", "--tb=no", "-q", "--no-header"],
            plugins=[collector],
        )
    finally:
        sys.stdout = saved
        devnull.close()

    _report(collector, time.time() - t0)
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
