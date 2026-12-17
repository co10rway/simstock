"""盘中风控与加仓决策的核心逻辑。

三条设计原则，改之前先读：
1) 决策频率靠轮询，成交纪律靠确认。止损不是"价格穿过就卖"：浅止损区间要求连续
   两次轮询都在线下（约 60 秒），过滤插针；深度跌破才立即执行。
2) 移动止盈的基准必须是"当日最高"，且优先采用行情 high 字段（交易所口径）。
   只用采样价会漏掉两次轮询之间的冲高；沿用历史高点会让回撤被系统性高估，
   一过 +5% 浮盈就被假回撤踢出。
3) 交易必须可复盘：每笔买卖都写 journal + reasoning，理由基于当时可见的事实。
"""
import os
import json
import time
import datetime as dt

from data_fetch import get_quotes, get_index_quote, get_index_quotes
from portfolio import Portfolio, portfolio_lock
from reasoning import record as record_reason, log_work
from universe import UNIVERSE, TACTICAL

from config import CFG

BASE = str(CFG.home)
PORTFOLIO_PATH = CFG.portfolio_path
NAV_PATH = CFG.nav_path

# ---------------- 风控参数（全部来自 config.json，改参数不用动代码）
_R = CFG.risk
INTRADAY_STOP_PCT = _R["intraday_stop_pct"]     # 盘中硬止损
HARD_STOP_PCT = _R["hard_stop_pct"]             # 深度止损：免确认
STOP_CONFIRM_POLLS = int(_R["stop_confirm_polls"])
TRAIL_TRIGGER_PCT = _R["trail_trigger_pct"]     # 浮盈起配线
TRAIL_PULLBACK_PCT = _R["trail_pullback_pct"]   # 自当日高点回撤锁盈

# ---------------- 建仓/加仓参数
_B = CFG.breakout
BREAKOUT_MOVE_PCT = _B["move_pct"]
BREAKOUT_VOL_RATIO = _B["vol_ratio"]
WEAK_MARKET_CHG = _B["weak_market_chg"]
WEAK_VOL_RATIO = _B["weak_vol_ratio"]
WEAK_MOVE_MULT = _B["weak_move_mult"]
MAX_POSITIONS = int(_R["max_positions"])
MAX_POSITION_PCT = _R["max_position_pct"]
SINGLE_MAX_PCT = _R["single_max_pct"]
MIN_NEW_POS_PCT = _R.get("min_new_pos_pct", 0.03)
MAX_ADD_PER_POLL = int(_R["max_add_per_poll"])
MAX_ADD_DAILY = int(_R["max_add_daily"])

TRADING_SESSIONS = [tuple(x) for x in CFG.sessions]


# ---------------------------------------------------------------- 时间
def now_hm():
    return dt.datetime.now().strftime("%H:%M")


def in_trading_session(now=None):
    now = now or dt.datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return any(a <= hm <= b for a, b in TRADING_SESSIONS)


def current_trade_date():
    """交易日以行情日期为准；行情日期与系统日期相差超过 1 天则退回系统日期，
    避免长期运行的进程跨日后把成交记到旧日期。"""
    try:
        idx = get_index_quote("000001", "sh")
        d = (idx or {}).get("date") or ""
        if len(d) == 10:
            md = dt.date.fromisoformat(d)
            if abs((dt.date.today() - md).days) <= 1:
                return d
    except Exception:
        pass
    return dt.date.today().isoformat()


# ---------------------------------------------------------------- 单例锁
def singleton_lock(tag):
    """防止同一长期进程被重复拉起导致双份风控/加仓。"""
    lock = os.path.join(BASE, "data", f"{tag}.pid")
    try:
        if os.path.exists(lock):
            with open(lock) as f:
                old = f.read().strip()
            if old.isdigit():
                try:
                    os.kill(int(old), 0)
                    print(f"[singleton] 已有 {tag} 监控在运行 (pid {old})，本实例退出。")
                    return None
                except OSError:
                    pass
        os.makedirs(os.path.dirname(lock), exist_ok=True)
        with open(lock, "w") as f:
            f.write(str(os.getpid()))
        return lock
    except Exception:
        return lock


# ---------------------------------------------------------------- 日志
def log_journal(date, rec):
    path = os.path.join(BASE, "data", f"journal_{date}.jsonl")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass


def read_journal(date):
    path = os.path.join(BASE, "data", f"journal_{date}.jsonl")
    out = []
    if os.path.exists(path):
        with open(path) as f:
            for ln in f:
                ln = ln.strip()
                if ln:
                    try:
                        out.append(json.loads(ln))
                    except Exception:
                        pass
    return out


# ---------------------------------------------------------------- 行情
WATCH = [c for c, _ in (UNIVERSE + TACTICAL)]


def build_live(codes=None):
    qs = get_quotes(codes or WATCH)
    prices = {x["code"]: x["price"] for x in qs if x and x.get("price")}
    names = {x["code"]: x["name"] for x in qs if x and x.get("name")}
    return prices, names


def market_state():
    """返回 (指数文本, 上证涨跌幅)。"""
    try:
        idx = get_index_quote("000001", "sh")
        if idx:
            pct = idx.get("chg_pct")
            txt = f"上证指数 {idx['price']:.2f}" + (f" ({pct:+.2f}%)" if pct is not None else "")
            return txt, pct
    except Exception:
        pass
    return "上证指数 数据缺失", None


# ---------------------------------------------------------------- 主轮询
def run_intraday_poll(pf, date, last_times=None):
    """取跨进程排他锁 → 重载磁盘 → 决策 → 落盘，整段串行化。"""
    with portfolio_lock(pf.path) as locked:
        if locked:
            try:
                pf.reload()
            except Exception:
                pass
        try:
            acts = _poll_core(pf, date, last_times or {})
        finally:
            try:
                pf.save()
            except Exception:
                pass
        return acts


def _poll_core(pf, date, last_times):
    qs = get_quotes(WATCH)
    wq = {x["code"]: x for x in qs if x and x.get("price")}
    prices = {c: x["price"] for c, x in wq.items()}
    actions = []
    real_pf = (os.path.abspath(pf.path) == os.path.abspath(PORTFOLIO_PATH))

    # ---------------- 1) 持仓风控
    for code in list(pf.positions.keys()):
        q = wq.get(code)
        if not q:
            continue
        px = q["price"]
        pos = pf.positions[code]
        name = pos["name"]
        cost = pos.get("avg_cost") or 0
        if not cost:
            continue
        pc = px / cost - 1

        # 跨日必须重置"当日最高"，否则会拿建仓以来的历史高点当回撤基准
        if pos.get("last_date") != date:
            pos["tod_high"] = 0
            pos["stop_streak"] = 0
        pos["last_price"] = px
        pos["last_date"] = date

        # 行情 high 是交易所当日最高，不受采样密度影响；采样价只作补充
        q_high = q.get("high") or 0
        tod_high = max(pos.get("tod_high") or 0, q_high, px)
        pos["tod_high"] = tod_high

        # --- 硬止损（两段确认）
        if pc <= -INTRADAY_STOP_PCT:
            pos["stop_streak"] = int(pos.get("stop_streak") or 0) + 1
        else:
            pos["stop_streak"] = 0
        confirmed = (pos.get("stop_streak", 0) >= STOP_CONFIRM_POLLS)
        deep = (pc <= -HARD_STOP_PCT)
        if pc <= -INTRADAY_STOP_PCT and (deep or confirmed):
            pf.reload()
            if code not in pf.positions:
                continue
            t = pf.sell(code, name, date, px, note=f"盘中止损({pc*100:.1f}%)")
            if t:
                actions.append(t)
                if real_pf:
                    why = "深度止损免确认" if deep else f"连续{STOP_CONFIRM_POLLS}次确认"
                    log_journal(date, {"ts": dt.datetime.now().isoformat(timespec="seconds"),
                                       "code": code, "name": name, "side": "SELL",
                                       "price": px, "reason": "intraday_stop", "pnl_pct": round(pc, 4),
                                       "note": why})
                    log_work(f"盘中止损卖出 {name}({code}) @{px:.2f}（{why}）",
                             code=code, side="SELL", reason="intraday_stop", pnl_pct=round(pc*100, 2))
                    record_reason("intraday", f"盘中硬止损卖出 {name}({code})",
                                  detail=(f"现价 {px:.2f} 较成本 {cost:.2f} 下跌 {pc*100:.2f}%，"
                                          f"触发盘中硬止损线 -{INTRADAY_STOP_PCT*100:.1f}%。"
                                          f"{why}后执行，目的是截断日内快速下跌。"),
                                  facts=[("成本", f"{cost:.2f}"), ("盘中价", f"{px:.2f}"),
                                         ("浮亏", f"{pc*100:.2f}%"),
                                         ("止损线", f"-{INTRADAY_STOP_PCT*100:.1f}%"),
                                         ("确认状态", why)],
                                  action=f"卖出 {t['shares']} 股 @{px:.2f}", action_type="sell",
                                  code=code, name=name, price=px)
                continue

        # --- 移动止盈（基准 = 当日最高）
        if pc >= TRAIL_TRIGGER_PCT:
            pullback = tod_high / px - 1
            if pullback >= TRAIL_PULLBACK_PCT:
                pf.reload()
                if code not in pf.positions:
                    continue
                t = pf.sell(code, name, date, px, note=f"盘中锁盈(回撤{pullback*100:.1f}%)")
                if t:
                    actions.append(t)
                    if real_pf:
                        log_journal(date, {"ts": dt.datetime.now().isoformat(timespec="seconds"),
                                           "code": code, "name": name, "side": "SELL",
                                           "price": px, "reason": "trail_tp",
                                           "pnl_pct": round(pc, 4),
                                           "tod_high": tod_high, "pullback": round(pullback, 4)})
                        log_work(f"盘中锁盈卖出 {name}({code}) @{px:.2f}", code=code,
                                 side="SELL", reason="trail_tp", pnl_pct=round(pc*100, 2))
                        record_reason("intraday", f"盘中移动止盈锁定利润 {name}({code})",
                                      detail=(f"现价 {px:.2f} 较成本 {cost:.2f} 浮盈 {pc*100:.2f}%，"
                                              f"自当日最高 {tod_high:.2f} 回撤 {pullback*100:.2f}%，"
                                              f"触发移动止盈（浮盈≥+{TRAIL_TRIGGER_PCT*100:.1f}% 且回撤≥"
                                              f"{TRAIL_PULLBACK_PCT*100:.1f}%），锁住利润离场。"),
                                      facts=[("成本", f"{cost:.2f}"), ("盘中价", f"{px:.2f}"),
                                             ("当日最高", f"{tod_high:.2f}"),
                                             ("回撤", f"{pullback*100:.2f}%"),
                                             ("浮盈", f"{pc*100:.2f}%")],
                                      action=f"卖出 {t['shares']} 股 @{px:.2f}", action_type="sell",
                                      code=code, name=name, price=px)
                continue

    # ---------------- 2) 自选池突破加仓
    actions.extend(_breakout_add(pf, date, wq, prices, real_pf))
    return actions


def _breakout_add(pf, date, wq, prices, real_pf):
    from universe import UNIVERSE as U
    acts = []
    if len(pf.positions) >= MAX_POSITIONS:
        return acts

    idx_txt, idx_chg = market_state()
    weak = (idx_chg is not None and idx_chg <= WEAK_MARKET_CHG)
    move_need = BREAKOUT_MOVE_PCT * (WEAK_MOVE_MULT if weak else 1.0)
    vol_need = WEAK_VOL_RATIO if weak else BREAKOUT_VOL_RATIO

    total = pf.total_assets(prices)
    invested = pf.market_value(prices)
    room = total * MAX_POSITION_PCT - invested      # 剩余可投额度
    if room <= total * 0.005:
        return acts

    sold_today = pf.sold_today(date)
    added_today = len(pf.bought_today(date))
    if added_today >= MAX_ADD_DAILY:
        return acts

    cands = []
    for code, name in U:
        if code in pf.positions or code in sold_today:
            continue
        q = wq.get(code)
        if not q:
            continue
        chg = q.get("chg_pct")
        if chg is None or chg < move_need * 100:
            continue
        vr = q.get("vol_ratio")
        if vr is None:
            if weak:
                continue        # 走弱日缺量比不追
        elif vr < vol_need:
            continue
        # 只买在当日高位区间，避免追已回落的票
        high = q.get("high") or q["price"]
        if q["price"] < high * 0.985:
            continue
        cands.append((code, name, q["price"], chg, vr or 0))

    if not cands:
        return acts
    cands.sort(key=lambda x: (-x[3], -x[4]))
    cands = cands[:MAX_ADD_PER_POLL]

    per = min(room, pf.cash) / len(cands)
    per = min(per, total * SINGLE_MAX_PCT)
    if per < total * MIN_NEW_POS_PCT:
        return acts          # 分摊后额度不足，不开零碎仓
    for code, name, px, chg, vr in cands:
        shares = int(per / px // 100 * 100)
        if shares < 100:
            continue
        t = pf.buy(code, name, date, px, shares, note=f"放量突破 +{chg:.1f}%")
        if not t:
            continue
        acts.append(t)
        if real_pf:
            log_journal(date, {"ts": dt.datetime.now().isoformat(timespec="seconds"),
                               "code": code, "name": name, "side": "BUY", "price": px,
                               "reason": "breakout", "chg_pct": round(chg, 2),
                               "vol_ratio": round(vr, 2)})
            log_work(f"盘中突破加仓买入 {name}({code}) {shares}股 @{px:.2f}", code=code,
                     side="BUY", reason="breakout")
            record_reason("intraday", f"盘中放量突破加仓 {name}({code})",
                          detail=(f"涨幅 +{chg:.2f}% 达门槛 {move_need*100:.1f}%，量比 {vr:.2f} 达门槛 "
                                  f"{vol_need:.1f}，价格处于当日高位（≥当日最高 98.5%）。"
                                  f"市场环境：{idx_txt}{'（走弱，已收紧门槛）' if weak else ''}。"
                                  f"买入后总仓位仍受 {MAX_POSITION_PCT*100:.0f}% 上限约束。"),
                          facts=[("涨幅", f"+{chg:.2f}%"), ("量比", f"{vr:.2f}"),
                                 ("指数", idx_txt), ("仓位上限", f"{MAX_POSITION_PCT*100:.0f}%")],
                          action=f"买入 {shares} 股 @{px:.2f}", action_type="buy",
                          code=code, name=name, price=px)
    return acts


# ---------------------------------------------------------------- 快照
def intraday_snapshot(pf, prices=None):
    L = [f"盘中快照 {dt.datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"]
    idx_txt, _ = market_state()
    L.append(idx_txt)
    if not prices:
        prices, _ = build_live()
    if pf.positions:
        L.append(f"{'代码':<8}{'名称':<10}{'现价':>9}{'成本':>9}{'浮盈%':>8}{'今高':>9}")
        for code, pos in pf.positions.items():
            px = prices.get(code) or pos.get("last_price") or 0
            cost = pos.get("avg_cost") or 0
            pc = (px / cost - 1) * 100 if cost else 0
            L.append(f"{code:<8}{pos['name']:<10}{px:>9.2f}{cost:>9.2f}"
                     f"{pc:>7.2f}%{pos.get('tod_high', 0):>9.2f}")
    else:
        L.append("当前空仓。")
    L.append(f"现金 ¥{pf.cash:,.2f}  总资产 ¥{pf.total_assets(prices):,.2f}")
    return "\n".join(L)
