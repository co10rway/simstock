"""系统自检：进程存活、看板数据完整性、账目一致性、异常成交。

退出码：0 全通过，1 有问题。可被 cron、部署脚本或人工调用。
作为模块 import 时不会执行任何检查——只暴露 run()。
"""
import os
import subprocess

from compat import is_zombie as _is_zombie, pid_alive as _compat_pid_alive
import sys
import json
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from portfolio import Portfolio
from intraday import PORTFOLIO_PATH
from config import CFG


class _Checker:
    def __init__(self):
        self.ok = True
        self.problems = []

    def check(self, cond, msg):
        if cond:
            print(f"  ✓ {msg}")
        else:
            self.ok = False
            self.problems.append(msg)
            print(f"  ✗ {msg}")

    def section(self, title):
        print(f"== {title} ==")


def _pid_alive(pid_path):
    if not os.path.exists(pid_path):
        return False
    try:
        pid = int(open(pid_path).read().strip())
    except Exception:
        return False
    if not _compat_pid_alive(pid):
        return False
    return not (_is_zombie(pid) is True)     # 僵尸不算存活；None(无法判定)按存活处理


def _running_copies(script, base):
    """返回该脚本当前的进程 pid 列表；枚举不了返回 None（跳过，不误报）。

    沙箱/受限环境里 ps 可能被拒（Operation not permitted），所以先用
    pgrep -f 再退回 ps，两条都不行就当未知处理。

    匹配串用**绝对路径**而不是裸文件名：`grep live_monitor.py`、编辑器、
    以及包着 health_check 自己的那条 bash 命令行里都会出现脚本名，
    用文件名匹配会把它们也算成一个实例（2026-12-23 自检过一次假阳性）。
    再把自身与父进程排除，父进程往往就是命令行里带这些名字的 shell。
    """
    needle = os.path.join(base, script)
    skip = {os.getpid(), os.getppid()}
    for cmd in (["pgrep", "-f", needle], ["ps", "-axo", "pid=,command="]):
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode not in (0, 1) or not r.stdout.strip():
            continue
        pids = []
        for line in r.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            if cmd[0] == "pgrep":
                if line.isdigit() and int(line) not in skip:
                    pids.append(int(line))
                continue
            head, _, cmdline = line.partition(" ")
            if (head.isdigit() and needle in cmdline
                    and int(head) not in skip):
                pids.append(int(head))
        if pids or r.returncode == 1:
            return pids
    return None


def run():
    """执行全部检查，返回退出码（0 通过 / 1 有问题）。"""
    c = _Checker()
    base = str(CFG.home)
    dash = CFG.dashboard_path
    url = f"http://{CFG.host}:{CFG.port}/dashboard.html"

    c.section("进程")
    # 重复实例检测：pid 文件只记最后一个写入者，被覆盖后旧的仍在跑就看不出来。
    # 2026-12-21 16:40 两个看门狗同时启动，事后 live_monitor / intraday_monitor
    # 各剩两份在跑，而 pid 文件全绿——必须从系统进程表反查实际份数。
    dups, unknown = {}, []
    for script in ("simstock_watchdog.py", "live_monitor.py",
                   "intraday_monitor.py", "serve_dashboard.py"):
        pids = _running_copies(script, base)
        if pids is None:
            unknown.append(script)
        elif len(pids) > 1:
            dups[script] = pids
    if unknown and not dups:
        print(f"  – 跳过重复实例检测（无法枚举进程：{', '.join(unknown)}）")
    else:
        c.check(not dups, f"各服务单实例（{dups if dups else '无重复'}）")

    for tag in ("live_monitor", "intraday_monitor"):
        c.check(_pid_alive(os.path.join(base, "data", f"{tag}.pid")), f"{tag} 存活")

    c.section("看板服务")
    try:
        with urllib.request.urlopen(url, timeout=4) as r:
            c.check(r.status == 200, f"{CFG.host}:{CFG.port} HTTP 200")
    except Exception as e:
        c.check(False, f"看板不可访问（{e}）")

    c.section("看板数据")
    if os.path.exists(dash):
        try:
            d = json.load(open(dash))
            for k in ("positions", "all_trades", "account", "nav"):
                c.check(k in d, f"dashboard.json 含 {k}")
            if d.get("positions"):
                c.check(all("pnl_amt" in p for p in d["positions"]), "持仓含浮盈金额 pnl_amt")
            else:
                c.check(True, "当前空仓（positions 为空属正常）")
        except Exception as e:
            c.check(False, f"dashboard.json 解析失败（{e}）")
    else:
        c.check(False, "dashboard.json 不存在")

    c.section("账目一致性")
    pf = Portfolio(PORTFOLIO_PATH)
    pf.reload()
    total = pf.cash + pf.market_value()
    c.check(abs(total - pf.total_assets()) < 0.01, f"总资产自洽（¥{total:,.2f}）")
    dup = {}
    for t in pf.trades:
        if t.get("side") != "SELL":
            continue
        k = (t.get("date"), t.get("code"))
        dup[k] = dup.get(k, 0) + 1
    bad = {k: v for k, v in dup.items() if v > 1}
    c.check(not bad, f"无同日同标的重复卖出（{bad if bad else '无'}）")
    c.check(pf.cash >= 0, f"现金非负（¥{pf.cash:,.2f}）")
    c.check(all(p["shares"] % 100 == 0 for p in pf.positions.values()), "持仓均为 100 股整手")

    # 盘中成交时间不能越界：实时单必须落在 09:30-11:30 / 13:00-15:00。
    # 收盘价调仓（备注以「收盘/零碎仓」开头，或带 fill_basis='close'）按 15:00 收盘价
    # 成交、15:35 日结才记账，不在此列——2026-12-24 曾把 15:35/15:49 的记账时刻显示成
    # 成交时间，看着像盘后交易；这里加一道回归检查，防止再出现越界的实时成交时间。
    outside = []
    for t in pf.trades:
        note = t.get("note", "") or ""
        basis = t.get("fill_basis") or (
            "close" if note.startswith("收盘") or note.startswith("零碎仓") else "realtime")
        if basis == "close":
            continue
        tm = (t.get("time") or "")[:8]
        if not ("09:30:00" <= tm <= "11:30:00" or "13:00:00" <= tm <= "15:00:00"):
            outside.append(f"{t.get('date')} {tm} {t.get('code')}")
    c.check(not outside, "盘中成交时间均在交易时段内"
            + (f"（越界：{', '.join(outside)}）" if outside else "（无越界）"))

    print()
    if c.ok:
        print("[自检通过]")
        return 0
    print("[自检发现问题]")
    for p in c.problems:
        print(" -", p)
    return 1


def main():
    sys.exit(run())


if __name__ == "__main__":
    main()
