"""盘中监控轮询器（冗余保险线 + 定时任务入口）。

用法:
  python3 intraday_monitor.py            # 盘中循环（仅交易时段实际轮询）
  python3 intraday_monitor.py --once     # 跑一次即退出（供定时任务调用）
  python3 intraday_monitor.py --snap     # 打印一次盘中快照

说明：真实风控节拍由 live_monitor 的高频循环承担（config.schedule.session_poll_s，默认 10 秒）；本进程 300 秒一轮是第二道保险，
并作为盘中定时任务（10:05/10:30/13:30/14:00/14:30）的执行入口。
"""
import os
import sys
import time
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from portfolio import Portfolio
from intraday import (PORTFOLIO_PATH, build_live, current_trade_date,
                      in_trading_session, intraday_snapshot, now_hm,
                      run_intraday_poll, singleton_lock)
from snapshot import build as build_dashboard
from universe import UNIVERSE, TACTICAL
from config import CFG

POLL_INTERVAL = int(CFG.schedule["intraday_poll_s"])
WATCH = [c for c, _ in (UNIVERSE + TACTICAL)]


def run_once(pf=None):
    pf = pf or Portfolio(PORTFOLIO_PATH)
    pf.reload()
    date = current_trade_date()
    prices, names = build_live(WATCH)
    acts = run_intraday_poll(pf, date, {})
    pf.save()
    try:
        build_dashboard(pf, prices=prices, names=names)
    except Exception:
        pass
    print(f"[{now_hm()}] 盘中轮询完成，本轮轮询操作 {len(acts)} 笔"
          f"（全天累计成交已见 data/journal_{date}.jsonl）", flush=True)
    return acts


def snapshot_once(pf=None):
    pf = pf or Portfolio(PORTFOLIO_PATH)
    pf.reload()
    prices, _ = build_live(WATCH)
    print(intraday_snapshot(pf, prices))
    return pf


def main():
    if "--snap" in sys.argv:
        snapshot_once()
        return
    if "--once" in sys.argv:
        run_once()
        return

    pf = Portfolio(PORTFOLIO_PATH)
    if singleton_lock("intraday_monitor") is None:
        return
    print(f"盘中监控启动 {dt.datetime.now():%Y-%m-%d %H:%M:%S}"
          f"（轮询间隔 {POLL_INTERVAL}s），当前是否交易时段: {in_trading_session()}", flush=True)
    while True:
        if not in_trading_session():
            time.sleep(3600)
            continue
        try:
            run_once(pf)
        except Exception as e:
            print(f"[{now_hm()}] 轮询异常: {e}", flush=True)
        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
