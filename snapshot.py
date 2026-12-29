"""生成看板数据 dashboard.json。

前端 dashboard.html 只认这份文件的结构，改字段必须同步改前端。
数字口径：涨跌红绿由前端决定，这里只给带符号的原始值。
"""
import os
import json
import datetime as dt

from data_fetch import get_index_quotes, get_quotes, market_breadth
from universe import UNIVERSE, TACTICAL
from config import CFG
from metrics import summary as metrics_summary

BASE = str(CFG.home)
DASH_PATH = CFG.dashboard_path
EVENTS_PATH = CFG.events_path

IDX_LABEL = [("sh000001", "上证指数"), ("sz399001", "深证成指"), ("sz399006", "创业板指")]


def _r(x, n=2):
    try:
        return round(float(x), n)
    except (TypeError, ValueError):
        return None


def trade_time(t):
    """成交记录对外展示用的 (成交时刻, 记账时刻)。

    收盘价调仓按 15:00 收盘价成交，但脚本在 15:35 日结时才记账。旧记录把记账时刻
    （15:35/15:49）写进了 time，看着像盘后交易——这里把成交时刻还原成 15:00:00，
    原记账时刻留在 booked_at，不改动 data/ 里的原始记录。看板、日报、周报共用这一处口径。
    """
    note = t.get("note", "") or ""
    basis = t.get("fill_basis") or (
        "close" if note.startswith("收盘") or note.startswith("零碎仓") else "realtime")
    tm = t.get("time")
    booked = t.get("booked_at")
    if basis == "close" and not booked and tm and tm > "15:00:00":
        booked, tm = tm, "15:00:00"
    return tm, booked


def read_events(limit=40):
    if not os.path.exists(EVENTS_PATH):
        return []
    out = []
    try:
        with open(EVENTS_PATH) as f:
            for ln in f:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    out.append(json.loads(ln))
                except Exception:
                    pass
    except Exception:
        return []
    return out[-limit:][::-1]


def build(pf, prices=None, names=None, quotes=None, notes="纯模拟盘，非投资建议"):
    """返回 dashboard dict（同时写盘）。

    quotes 可由调用方传入（live_monitor 已经抓过一轮，避免重复请求）；
    缺省时自行抓取自选池行情。
    """
    watch_codes = [c for c, _ in (UNIVERSE + TACTICAL)]
    if quotes is None:
        quotes = get_quotes(watch_codes) or []
    qmap = {x["code"]: x for x in quotes if x and x.get("price")}
    if not prices:
        prices = {c: q["price"] for c, q in qmap.items()}
    if not names:
        names = {c: q["name"] for c, q in qmap.items() if q.get("name")}
    names = names or {}

    # ---- 指数
    market = {}
    try:
        iq = get_index_quotes()
        for mc, label in IDX_LABEL:
            q = iq.get(mc)
            if q:
                market[mc] = {"name": label, "price": _r(q.get("price")),
                              "chg_pct": _r(q.get("chg_pct"))}
    except Exception:
        pass

    # ---- 账户
    mv = pf.market_value(prices)
    total = pf.cash + mv
    today = dt.date.today().isoformat()
    prev_dates = sorted(d for d in pf.daily if d < today)
    prev_total = pf.daily[prev_dates[-1]]["total"] if prev_dates else pf.initial_capital
    day_pnl = total - prev_total
    account = {
        "total": _r(total), "cash": _r(pf.cash), "market_value": _r(mv),
        "initial": _r(pf.initial_capital),
        "cum_pnl": _r(total - pf.initial_capital),
        "cum_pct": _r((total - pf.initial_capital) / pf.initial_capital * 100, 3),
        "day_pnl": _r(day_pnl),
        "day_pct": _r(day_pnl / prev_total * 100, 3) if prev_total else None,
        "position_pct": _r(mv / total * 100, 2) if total else None,
        "n_positions": len(pf.positions),
    }
    # 绩效速览：最大回撤 / 当前回撤、已实现盈亏与胜率（口径在 metrics.py）。
    # 看板卡片读这些键；老版本 dashboard.json 没有它们时前端显示 "--"。
    _m = metrics_summary(pf)
    _dd, _rz = _m["drawdown"], _m["realized"]
    account.update({
        "max_drawdown_pct": _dd["max_dd_pct"],
        "current_drawdown_pct": _dd["cur_dd_pct"],
        "dd_peak_date": _dd["max_dd_peak"],
        "dd_trough_date": _dd["max_dd_trough"],
        "peak_date": _dd["peak_date"],
        "realized_pnl": _rz["total"] if _rz["n"] else None,
        "realized_n": _rz["n"],
        "win_rate_pct": _rz["win_rate_pct"],
    })

    # ---- 持仓（含浮盈金额与权重）
    positions = []
    for code, pos in pf.positions.items():
        px = prices.get(code) or pos.get("last_price") or pos.get("avg_cost") or 0
        cost = pos.get("avg_cost") or 0
        sh = pos.get("shares", 0)
        value = sh * px
        pl_amt = (px - cost) * sh if cost else 0.0
        positions.append({
            "code": code, "name": pos.get("name") or names.get(code, code),
            "shares": sh, "cost": _r(cost), "price": _r(px),
            "pnl_pct": _r((px / cost - 1) * 100) if cost else None,
            "pnl_amt": _r(pl_amt),
            "value": _r(value),
            "weight": _r(value / total * 100, 2) if total else None,
            "tod_high": _r(pos.get("tod_high")),
        })
    positions.sort(key=lambda x: -(x["value"] or 0))

    # ---- 成交
    def _t(t):
        note = t.get("note", "") or ""
        # 收盘价调仓（收盘调入/调出/零碎仓整理）按 15:00 收盘价成交，但脚本在
        # 15:35 日结时才记账。旧记录把记账时刻（15:35/15:49）写进了 time，
        # 在「历史成交」里看着像盘后交易——这里把成交时刻还原成 15:00:00，
        # 原记账时刻留在 booked_at，不改动 data/ 里的原始记录。
        basis = t.get("fill_basis") or (
            "close" if note.startswith("收盘") or note.startswith("零碎仓") else "realtime")
        tm, booked = trade_time(t)
        return {"date": t.get("date"), "time": tm, "booked_at": booked,
                "fill_basis": basis, "code": t.get("code"),
                "name": t.get("name"), "side": t.get("side"), "shares": t.get("shares"),
                "price": _r(t.get("price"), 3), "amount": _r(t.get("amount")),
                "cost": _r(t.get("cost"), 3), "fee": _r(t.get("fee")),
                "realized_pnl": _r(t.get("realized_pnl")),
                "note": note}

    trades_today = [_t(t) for t in pf.trades if t.get("date") == today]
    all_trades = [_t(t) for t in pf.trades][-100:][::-1]

    # ---- 净值
    nav = [{"date": d, "total": _r(pf.daily[d].get("total")),
            "day_pnl": _r(pf.daily[d].get("day_pnl"))}
           for d in sorted(pf.daily)][-60:]

    # ---- 自选池（非持仓）
    watch = []
    for code, name in (UNIVERSE + TACTICAL):
        if code in pf.positions:
            continue
        q = qmap.get(code)
        if not q:
            continue
        watch.append({"code": code, "name": names.get(code, name),
                      "price": _r(q.get("price")), "chg_pct": _r(q.get("chg_pct"))})

    doc = {
        "updated": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "market": market,
        # 全市场广度：看板顶栏展示，也是「今天该不该进攻」的背景板。
        # 缺失或过期都不影响其余字段，前端自行降级。
        "breadth": market_breadth(),
        "account": account,
        "positions": positions,
        "trades_today": trades_today,
        "all_trades": all_trades,
        "events": read_events(),
        "nav": nav,
        "watch": watch,
        "notes": notes,
    }
    tmp = DASH_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DASH_PATH)
    return doc


def emit_event(code, name, text, kind="signal"):
    """写一条事件到事件流（滚动保留最近 500 条）。"""
    rec = {"time": dt.datetime.now().strftime("%H:%M:%S"), "code": code,
           "name": name, "text": text, "kind": kind}
    try:
        os.makedirs(os.path.dirname(EVENTS_PATH), exist_ok=True)
        lines = []
        if os.path.exists(EVENTS_PATH):
            with open(EVENTS_PATH) as f:
                lines = [ln for ln in f if ln.strip()][-499:]
        with open(EVENTS_PATH, "w") as f:
            for ln in lines:
                f.write(ln if ln.endswith("\n") else ln + "\n")
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rec
