#!/usr/bin/env python3
"""simstock 账户初始化器（只用标准库）。

职责：建 data/ reports/、写初始账本 data/portfolio.json、建 data/nav_history.csv 表头。
默认 home = 本脚本所在目录的上级目录，即"克隆到哪就在哪跑"。
"""
import argparse
import json
import os
import sys

NAV_HEADER = ("date,total,cash,market_value,day_pnl,day_pct,"
              "cum_pnl,cum_pct,n_positions,positions")
DEFAULT_CAPITAL = 1_000_000.0


def repo_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def config_capital(home):
    """从 config.json 读 initial_capital；读不到返回 None。"""
    path = os.path.join(home, "config.json")
    try:
        with open(path, encoding="utf-8") as f:
            val = json.load(f).get("initial_capital")
        return float(val) if val is not None else None
    except Exception:
        return None


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="bootstrap.py",
        description="simstock 模拟盘账户初始化（建目录、写初始账本、建 NAV 表头）",
    )
    ap.add_argument("--home", default=None,
                    help="部署目录（默认：本脚本上级目录，即仓库根）")
    ap.add_argument("--capital", type=float, default=None,
                    help="初始资金（默认取 config.json，再退到 1000000）")
    ap.add_argument("--force", action="store_true",
                    help="账本已存在也重置（会丢历史数据）")
    args = ap.parse_args(argv)

    home = os.path.abspath(os.path.expanduser(args.home or repo_root()))
    if not os.path.isdir(home):
        print("[错误] home 目录不存在: %s" % home, file=sys.stderr)
        return 2

    capital = args.capital
    if capital is None:
        capital = config_capital(home)
    if capital is None:
        capital = DEFAULT_CAPITAL
    if capital < 0:
        print("[错误] 初始资金不能为负: %s" % capital, file=sys.stderr)
        return 2

    data_dir = os.path.join(home, "data")
    reports_dir = os.path.join(home, "reports")
    for d in (data_dir, reports_dir):
        try:
            os.makedirs(d, exist_ok=True)
        except OSError as exc:
            print("[错误] 建目录失败 %s: %s" % (d, exc), file=sys.stderr)
            return 2

    portfolio_path = os.path.join(data_dir, "portfolio.json")
    created = False

    if os.path.exists(portfolio_path) and not args.force:
        print("已存在，跳过初始化：%s" % portfolio_path)
    else:
        if os.path.exists(portfolio_path):
            backup = "%s.bak.%s" % (
                portfolio_path,
                __import__("datetime").datetime.now().strftime("%Y%m%d%H%M%S"),
            )
            try:
                os.replace(portfolio_path, backup)
                print("[--force] 旧账本已备份到 %s" % backup)
            except OSError as exc:
                print("[错误] 备份旧账本失败: %s" % exc, file=sys.stderr)
                return 2
        ledger = {
            "initial_capital": float(capital),
            "cash": float(capital),
            "positions": {},
            "trades": [],
            "daily": {},
        }
        try:
            write_json(portfolio_path, ledger)
        except OSError as exc:
            print("[错误] 写账本失败 %s: %s" % (portfolio_path, exc), file=sys.stderr)
            return 2
        created = True
        print("已写入初始账本：%s" % portfolio_path)

    nav_path = os.path.join(data_dir, "nav_history.csv")
    if os.path.exists(nav_path):
        print("已是现成 NAV 文件，表头保持不动：%s" % nav_path)
    else:
        try:
            with open(nav_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(NAV_HEADER + "\n")
            print("已创建 NAV 记录表：%s" % nav_path)
        except OSError as exc:
            print("[错误] 写 NAV 表头失败 %s: %s" % (nav_path, exc), file=sys.stderr)
            return 2

    cur = read_json(portfolio_path) or {}
    try:
        ic = float(cur.get("initial_capital", capital))
        cash = float(cur.get("cash", ic))
        n_pos = len(cur.get("positions") or {})
        n_trade = len(cur.get("trades") or [])
    except (TypeError, ValueError):
        ic, cash, n_pos, n_trade = capital, capital, 0, 0

    print("")
    print("== 账户摘要 ==")
    print("home        : %s" % home)
    print("data        : %s" % data_dir)
    print("reports     : %s" % reports_dir)
    print("账本状态    : %s" % ("新建" if created else "沿用已有"))
    print("初始资金    : %.2f" % ic)
    print("现金        : %.2f" % cash)
    print("持仓 / 成交 : %d / %d" % (n_pos, n_trade))
    return 0


if __name__ == "__main__":
    sys.exit(main())
