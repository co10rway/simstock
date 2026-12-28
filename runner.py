"""收盘调仓（15:35 与日结配合执行，按当日收盘价成交）。

纪律：
- 同一交易日已卖出的标的当日不再买回（sold_today），避免同日往返空耗手续费。
- 卖出优先砍"浮亏且明显跑输指数"的持仓；买入只买"涨幅靠前且量能配合"的标的。
- 总仓位不越过 MAX_POSITION_PCT，持仓数不越过 MAX_POSITIONS。
"""
import os
import sys
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_fetch import get_quotes, get_index_quote, market_breadth
from portfolio import Portfolio, portfolio_lock
from reasoning import record as record_reason, log_work
from universe import UNIVERSE, TACTICAL
import intraday as intra
from intraday import (PORTFOLIO_PATH, MAX_POSITION_PCT, MAX_POSITIONS,
                      SINGLE_MAX_PCT, MIN_NEW_POS_PCT, log_journal)
from config import CFG

WATCH = [c for c, _ in (UNIVERSE + TACTICAL)]

_C = CFG.close
WEAK_UNDERPERF = _C["weak_underperf"]        # 跑输指数超过该百分点视为弱势
SELL_WEAK_MIN_LOSS = _C["sell_weak_min_loss"]  # 弱势且浮亏超过该阈值才砍
BUY_TOP_N = int(_C["buy_top_n"])               # 收盘最多新开几只
BUY_MIN_CHG_PCT = _C["buy_min_chg_pct"]        # 收盘调入的最低当日涨幅（%）
BUY_MIN_VOL_RATIO = _C["buy_min_vol_ratio"]    # 收盘调入的最低量比
BUY_MIN_BREADTH_RATIO = _C.get("buy_min_breadth_ratio", 0.8)  # 弱市闸门：涨跌比低于它不新开仓
CLOSE_PRICE_TIME = "15:00:00"   # 收盘价调仓的成交时刻（15:35 日结记账，见 portfolio.buy/sell 的 price_time）


def close_rebalance(pf, date, prices, qmap):
    """返回 (actions, notes)。在锁内调用。"""
    acts = []
    notes = []

    idx = get_index_quote("000001", "sh") or {}
    idx_chg = idx.get("chg_pct")

    # ---- 1) 卖出：浮亏 + 跑输大盘
    sold_today = pf.sold_today(date)
    for code in list(pf.positions.keys()):
        q = qmap.get(code)
        if not q or not q.get("chg_pct"):
            continue
        pos = pf.positions[code]
        px = q["price"]
        cost = pos.get("avg_cost") or 0
        if not cost:
            continue
        pc = px / cost - 1
        under = (idx_chg - q["chg_pct"]) if idx_chg is not None else 0
        if pc <= SELL_WEAK_MIN_LOSS and under >= WEAK_UNDERPERF:
            t = pf.sell(code, pos["name"], date, px,
                        note=f"收盘调出：浮亏{pc*100:.1f}% 跑输指数{under:.1f}pct",
                        price_time=CLOSE_PRICE_TIME)
            if t:
                acts.append(t)
                notes.append(f"卖出 {pos['name']}({code}) {t['shares']}股 @{px:.2f}")
                log_journal(date, {"ts": dt.datetime.now().isoformat(timespec="seconds"),
                                   "code": code, "name": pos["name"], "side": "SELL",
                                   "price": px, "reason": "close_weak",
                                   "pnl_pct": round(pc, 4),
                                   "shares": t["shares"], "amount": t["amount"],
                                   "fee": t["fee"], "realized_pnl": t.get("realized_pnl")})
                log_work(f"收盘调出卖出 {pos['name']}({code}) @{px:.2f}", code=code,
                         side="SELL", reason="close_weak", pnl_pct=round(pc * 100, 2))
                record_reason("close", f"收盘调出弱势持仓 {pos['name']}({code})",
                              detail=(f"当日浮亏 {pc*100:.2f}%，跑输上证 {under:.1f} 个百分点"
                                      f"（上证 {idx_chg:+.2f}% vs 个股 {q['chg_pct']:+.2f}%）。"
                                      f"持仓相对强度持续走弱，收盘调出以释放额度。"),
                              facts=[("浮亏", f"{pc*100:.2f}%"), ("个股涨幅", f"{q['chg_pct']:+.2f}%"),
                                     ("上证", f"{idx_chg:+.2f}%")],
                              action=f"卖出 {t['shares']} 股 @{px:.2f}", action_type="sell",
                              code=code, name=pos["name"], price=px)

    # ---- 1b) 零碎仓整理：市值远低于最小建仓额的持仓没有管理价值（止损金额
    # 太小、占名额），收盘统一清出；当日刚建的仓给一天时间，不当天买了当天卖
    total_now = pf.total_assets(prices)
    small_floor = total_now * MIN_NEW_POS_PCT * 0.6
    bought = pf.bought_today(date)
    for code in list(pf.positions.keys()):
        if code in pf.sold_today(date) or code in bought:
            continue
        q = qmap.get(code)
        if not q or not q.get("price"):
            continue
        pos = pf.positions[code]
        mv = q["price"] * pos["shares"]
        if mv >= small_floor:
            continue
        cost = pos.get("avg_cost") or 0
        pc = (q["price"] / cost - 1) if cost else 0
        t = pf.sell(code, pos["name"], date, q["price"],
                    note=f"零碎仓整理：市值¥{mv:,.0f} 低于门槛¥{small_floor:,.0f}",
                    price_time=CLOSE_PRICE_TIME)
        if t:
            acts.append(t)
            notes.append(f"整理零碎仓 卖出 {pos['name']}({code}) {t['shares']}股 @{q['price']:.2f}")
            log_journal(date, {"ts": dt.datetime.now().isoformat(timespec="seconds"),
                               "code": code, "name": pos["name"], "side": "SELL",
                               "price": q["price"], "reason": "close_tiny_position",
                               "pnl_pct": round(pc, 4),
                               "shares": t["shares"], "amount": t["amount"],
                               "fee": t["fee"], "realized_pnl": t.get("realized_pnl")})
            log_work(f"零碎仓整理卖出 {pos['name']}({code}) @{q['price']:.2f}", code=code,
                     side="SELL", reason="close_tiny_position", pnl_pct=round(pc * 100, 2))
            record_reason("close", f"零碎仓整理 {pos['name']}({code})",
                          detail=(f"持仓市值 ¥{mv:,.0f}，低于最小建仓额门槛 ¥{small_floor:,.0f}。"
                                  f"这种仓位止损金额过小、又占用持仓名额，收盘清出。"),
                          facts=[("市值", f"{mv:,.0f}"), ("门槛", f"{small_floor:,.0f}"),
                                 ("浮动", f"{pc*100:.2f}%")],
                          action=f"卖出 {t['shares']} 股 @{q['price']:.2f}", action_type="sell",
                          code=code, name=pos["name"], price=q["price"])

    # ---- 2) 买入：当日强势 + 量能配合，且不是今日已卖出
    # 弱市闸门：全A涨跌比低于阈值时不新开仓（与盘中突破「弱市收紧门槛」同向）。
    # 依据（12-16~12-23 的 6 笔收盘调入）：弱市日买入的 4 笔全部亏损——
    #   12-16 涨跌比 0.38 买通威（次日 -2.7%）、赣锋（次日 -1.0%）
    #   12-22 0.26 买汾酒（至今 -0.9%）、12-23 0.16 买招行（至今 -0.8%）
    # 非弱市日的 2 笔是歌尔（+7.2% 锁盈）与中兴（−3.0%）。样本仅 6 笔，
    # 是「减少逆风下的追高」的防守闸门，不是收益保证；设 0 可关。
    # 广度取不到时闸门不生效（fail-open），避免行情源故障把调仓整段停掉。
    # market_breadth 接口挂了会退回历史快照并标 stale=True——那是上一交易日（甚至更早）
    # 的涨跌比，不能当今天的市场环境用：只认 stale=False 的当次读数，过期快照同样
    # 按「不可用」处理（fail-open，并在报告里写明），否则昨天 0.16 的弱市读数会把
    # 今天本可执行的收盘调仓整段拦掉。
    if BUY_MIN_BREADTH_RATIO > 0 and len(pf.positions) < MAX_POSITIONS:
        br = market_breadth(force=True) or {}
        ratio = br.get("ratio")
        if br.get("stale"):
            notes.append(f"全A涨跌比只有过期快照（{br.get('ts', '时间未知')}）：弱市闸门本次未生效")
        elif ratio is None:
            notes.append("全A涨跌比不可用：弱市闸门本次未生效")
        elif ratio < BUY_MIN_BREADTH_RATIO:
            notes.append(f"弱市不再新开仓：全A涨跌比 {ratio} < {BUY_MIN_BREADTH_RATIO}，跳过收盘调入")
            return acts, notes

    if len(pf.positions) < MAX_POSITIONS:
        total = pf.total_assets(prices)
        room = total * MAX_POSITION_PCT - pf.market_value(prices)
        cands = []
        for code, name in UNIVERSE + TACTICAL:
            if code in pf.positions or code in pf.sold_today(date):
                continue
            q = qmap.get(code)
            if not q or not q.get("chg_pct"):
                continue
            if q["chg_pct"] < BUY_MIN_CHG_PCT:
                continue
            vr = q.get("vol_ratio")
            if vr is not None and vr < BUY_MIN_VOL_RATIO:
                continue
            cands.append((code, name, q["price"], q["chg_pct"], vr or 0))
        cands.sort(key=lambda x: (-x[3], -x[4]))
        for code, name, px, chg, vr in cands[:BUY_TOP_N]:
            per = min(room, pf.cash, total * SINGLE_MAX_PCT)
            floor = total * MIN_NEW_POS_PCT
            if per < floor:
                # 剩余额度只够开个零头时不建仓：1% 的仓位既碰不到 -4.2% 止损
                # 的有效金额，又白占一个 MAX_POSITIONS 名额
                notes.append(f"跳过 {name}({code})：剩余额度 ¥{per:,.0f} 低于最小建仓额 "
                             f"¥{floor:,.0f}，不开零碎仓")
                continue
            shares = int(per / px // 100 * 100)
            if shares < 100:
                break
            t = pf.buy(code, name, date, px, shares, note=f"收盘调入：涨{chg:.1f}%",
                       price_time=CLOSE_PRICE_TIME)
            if t:
                acts.append(t)
                room -= t["amount"]
                notes.append(f"买入 {name}({code}) {shares}股 @{px:.2f}")
                log_journal(date, {"ts": dt.datetime.now().isoformat(timespec="seconds"),
                                   "code": code, "name": name, "side": "BUY",
                                   "price": px, "reason": "close_strong", "chg_pct": round(chg, 2),
                                   "shares": t["shares"], "amount": t["amount"], "fee": t["fee"]})
                log_work(f"收盘调入买入 {name}({code}) {shares}股 @{px:.2f}", code=code,
                         side="BUY", reason="close_strong")
                record_reason("close", f"收盘调入强势标的 {name}({code})",
                              detail=(f"当日涨幅 +{chg:.2f}%，量比 {vr:.2f}，"
                                      f"在自选池中强度靠前。收盘调入以跟随相对强势，"
                                      f"仓位仍受 {MAX_POSITION_PCT*100:.0f}% 上限约束。"),
                              facts=[("涨幅", f"+{chg:.2f}%"), ("量比", f"{vr:.2f}"),
                                     ("当前持仓数", str(len(pf.positions)))],
                              action=f"买入 {shares} 股 @{px:.2f}", action_type="buy",
                              code=code, name=name, price=px)
    return acts, notes


def run(pf=None, date=None):
    pf = pf or Portfolio(PORTFOLIO_PATH)
    date = date or dt.date.today().isoformat()
    with portfolio_lock(pf.path) as locked:
        if locked:
            pf.reload()
        qs = get_quotes(WATCH)
        qmap = {x["code"]: x for x in qs if x and x.get("price")}
        prices = {c: q["price"] for c, q in qmap.items()}
        acts, notes = close_rebalance(pf, date, prices, qmap)
        pf.save()
    return acts, notes, prices


if __name__ == "__main__":
    a, n, _ = run()
    print(f"收盘调仓完成，{len(a)} 笔")
    for x in n:
        print(" -", x)
