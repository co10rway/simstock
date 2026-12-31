"""实时监控主循环（看门狗托管）：交易时段按 config.schedule.session_poll_s 轮询（默认 10 秒），负责价格刷新、事件流、看板重建。

关键点：
- 交易时段高频轮询（默认 10 秒一轮），它同时也是 run_intraday_poll 的真实节拍（风控不是 30 分钟一次）。
- 非交易时段 emit_events=False：只刷新收盘价与看板，不再向事件流刷价量异动。
- 每轮刷新交易日，长期运行的进程跨日后不能把成交记到旧日期。
"""
import os
import sys
import time
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_fetch import get_quotes
from portfolio import Portfolio
import intraday as intra
from config import CFG
from intraday import (PORTFOLIO_PATH, build_live, current_trade_date,
                      in_trading_session, now_hm, run_intraday_poll, singleton_lock)
from snapshot import build as build_dashboard, emit_event
from universe import UNIVERSE, TACTICAL

SESSION_POLL_S = int(CFG.schedule.get("session_poll_s", 10))   # 交易时段轮询节拍
                             # 与轮询频率解耦，加密不会改变策略松紧，只缩短止损滑点
IDLE_POLL_S = int(CFG.schedule.get("idle_poll_s", 60))       # 非交易时段轮询
NEWS_INTERVAL_S = 180

WATCH = [c for c, _ in (UNIVERSE + TACTICAL)]
_LAST_EVENT = {}          # (code, kind) -> ts，用于事件去重
EVENT_COOLDOWN_S = 600


def detect_events(wq, names, held):
    """价量异动检测。只描述观察到的事实，不给买卖建议。"""
    now = time.time()
    for code, q in wq.items():
        chg = q.get("chg_pct")
        vr = q.get("vol_ratio")
        name = names.get(code, code)
        kind = None
        text = None
        if chg is not None and abs(chg) >= 3.0:
            kind = "move"
            text = f"涨跌 {chg:+.2f}%"
            if vr and vr >= 2.0:
                text += f"，量比 {vr:.1f} 放大"
            if code in held:
                text = "【持仓】" + text
        elif chg is not None and vr and vr >= 2.5 and abs(chg) >= 1.5:
            kind = "volume"
            text = f"量比 {vr:.1f}，涨跌 {chg:+.2f}%"
        if not kind:
            continue
        key = (code, kind)
        if now - _LAST_EVENT.get(key, 0) < EVENT_COOLDOWN_S:
            continue
        _LAST_EVENT[key] = now
        emit_event(code, name, text, kind=kind)


def one_iteration(pf, date, emit_events=True, trade=True):
    quotes = get_quotes(WATCH)
    wq = {x["code"]: x for x in quotes if x and x.get("price")}
    names = {x["code"]: x["name"] for x in quotes if x and x.get("name")}
    prices = {c: q["price"] for c, q in wq.items()}

    if emit_events:
        try:
            detect_events(wq, names, set(pf.positions))
        except Exception:
            pass

    # trade=False：非交易时段只刷新行情与看板，不跑止损/锁盈/突破加仓。
    # 原来这里无条件调 run_intraday_poll，空闲轮询（60s 一次）照样拿收盘后的
    # 行情做决策——2026-12-30 15:35:45 就这么在盘后「放量突破」买入了宁德时代
    # 400 股（收盘价 215.85、量比 2.04），成交时间落在盘后，被 health_check 抓到。
    acts = run_intraday_poll(pf, date, {}) if trade else []
    try:
        build_dashboard(pf, prices=prices, names=names, quotes=quotes)
    except Exception as e:
        print(f"[{now_hm()}] 看板生成异常: {e}", flush=True)
    return acts, prices


def main():
    if singleton_lock("live_monitor") is None:
        return
    pf = Portfolio(PORTFOLIO_PATH)
    print(f"实时监控启动 {dt.datetime.now():%Y-%m-%d %H:%M:%S}"
          f"（交易时段每 {SESSION_POLL_S}s 轮询；浅止损需连续{intra.STOP_CONFIRM_SECONDS}秒确认）", flush=True)
    while True:
        date = current_trade_date()
        in_session = in_trading_session()
        try:
            pf.reload()
            acts, prices = one_iteration(pf, date, emit_events=in_session, trade=in_session)
            if acts:
                print(f"[{now_hm()}] 本轮操作 {len(acts)} 笔", flush=True)
        except Exception as e:
            print(f"[{now_hm()}] 轮询异常: {e}", flush=True)
        time.sleep(SESSION_POLL_S if in_session else IDLE_POLL_S)


if __name__ == "__main__":
    main()
