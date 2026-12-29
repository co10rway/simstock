"""账户绩效指标（只读纯函数）：回撤、已实现盈亏统计。

看板卡片（snapshot）、日报（daily_digest）、周报（daily_ops）共用这一处口径，
避免三个地方各算各的。不写盘、不改账本、不抓行情。
"""
import datetime as dt


def drawdown(daily):
    """按 pf.daily（{日期: {"total": 总资产}}）算回撤，返回 dict：

    - max_dd_pct   历史最大回撤 %（≤ 0），从峰值到谷底的最大跌幅
    - max_dd_peak  最大回撤对应的峰值日
    - max_dd_trough 最大回撤对应的谷底日
    - cur_dd_pct   最新一天相对历史峰值的回撤 %
    - peak_date    最新峰值日

    口径：净值取每日结算的 total（本系统没有出入金，total 即净值）；
    峰值 = 截至当日的最高 total；回撤 = total / 峰值 - 1。
    没有任何结算记录时各字段为 None。
    """
    out = {"max_dd_pct": None, "max_dd_peak": None, "max_dd_trough": None,
           "cur_dd_pct": None, "peak_date": None}
    if not daily:
        return out
    peak = None
    peak_d = None
    max_dd = 0.0
    for d in sorted(daily):
        t = (daily[d] or {}).get("total")
        if t is None or t <= 0:
            continue
        if peak is None or t > peak:
            peak, peak_d = t, d
        dd = (t / peak - 1) * 100
        if dd < max_dd:
            max_dd = dd
            out["max_dd_peak"] = peak_d
            out["max_dd_trough"] = d
        out["peak_date"] = peak_d
        out["cur_dd_pct"] = round(dd, 2)
    if peak is None:
        return out
    out["max_dd_pct"] = round(max_dd, 2)
    if out["max_dd_peak"] is None:       # 从未回撤：峰值日=谷底日=最新峰值日
        out["max_dd_peak"] = peak_d
        out["max_dd_trough"] = peak_d
    return out


def realized(trades):
    """已实现盈亏统计：只统计带 realized_pnl 的卖出（本版本起 12-25 之后的成交才有）。

    - n              有已实现盈亏的卖出笔数
    - total          合计（已扣费用）
    - wins / losses  盈利（>0）/ 亏损（<0）笔数；恰好为 0 的既不算胜也不算负
    - win_rate_pct   胜率 % = 盈利笔数 / 有效笔数（n）
    - avg_win / avg_loss  平均盈利 / 平均亏损（亏损为负数）
    - profit_factor  盈亏比 = 总盈利 / |总亏损|；没有亏损单时为 None（不写 ∞ 误导）
    """
    sells = [t for t in (trades or [])
             if t.get("side") == "SELL" and t.get("realized_pnl") is not None]
    wins = [t for t in sells if t["realized_pnl"] > 0]
    losses = [t for t in sells if t["realized_pnl"] < 0]
    total = sum(t["realized_pnl"] for t in sells)
    gross_w = sum(t["realized_pnl"] for t in wins)
    gross_l = sum(t["realized_pnl"] for t in losses)
    out = {"n": len(sells), "total": round(total, 2),
           "wins": len(wins), "losses": len(losses),
           "win_rate_pct": round(len(wins) / len(sells) * 100, 1) if sells else None,
           "avg_win": round(gross_w / len(wins), 2) if wins else None,
           "avg_loss": round(gross_l / len(losses), 2) if losses else None,
           "profit_factor": round(gross_w / abs(gross_l), 2) if gross_l < 0 else None}
    return out


def summary(pf):
    """账户绩效汇总，给看板/日报/周报直接取用。"""
    return {"drawdown": drawdown(getattr(pf, "daily", None) or {}),
            "realized": realized(getattr(pf, "trades", None) or [])}
