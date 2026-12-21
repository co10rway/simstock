"""系统自检：进程存活、看板数据完整性、账目一致性、异常成交。

退出码：0 全通过，1 有问题。可被 cron、部署脚本或人工调用。
作为模块 import 时不会执行任何检查——只暴露 run()。
"""
import os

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


def run():
    """执行全部检查，返回退出码（0 通过 / 1 有问题）。"""
    c = _Checker()
    base = str(CFG.home)
    dash = CFG.dashboard_path
    url = f"http://{CFG.host}:{CFG.port}/dashboard.html"

    c.section("进程")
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
