"""收盘日结 + 日报生成（15:35 定时任务入口）。

顺序很重要：先按收盘价做调仓，再结算当日净值——这样日结反映的是真实收盘后的账户状态。
日报里的"今日成交"必须读 journal 全量，不能只看某一次轮询的输出（守护进程会在
定时检查点之外成交）。
"""
import os
import sys
import json
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_fetch import (get_quotes, get_index_quote, market_breadth, market_news,
                        breadth_rows)
from portfolio import Portfolio
from runner import run as close_rebalance
from intraday import (PORTFOLIO_PATH, NAV_PATH, read_journal, log_journal)
from reasoning import record as record_reason
from snapshot import build as build_dashboard, trade_time
from metrics import summary as metrics_summary
from universe import UNIVERSE, TACTICAL
from config import CFG

BASE = str(CFG.home)
REPORTS = str(CFG.reports_dir)
WATCH = [c for c, _ in (UNIVERSE + TACTICAL)]


def _fmt(x, n=2):
    return f"{x:,.{n}f}" if isinstance(x, (int, float)) else str(x)


def build_report(pf, date, prices, notes, acts, idx_txt, qmap=None, idx_chg=None):
    rec = pf.daily.get(date, {})
    if not rec:
        # 当日尚未结算时用实时值兜底，避免日报里出现 None
        mv = pf.market_value(prices)
        total = pf.cash + mv
        prev_dates = sorted(d for d in pf.daily if d < date)
        prev_total = pf.daily[prev_dates[-1]]["total"] if prev_dates else pf.initial_capital
        rec = {"total": total, "cash": pf.cash, "market_value": mv,
               "day_pnl": total - prev_total,
               "day_pct": (total / prev_total - 1) * 100 if prev_total else None,
               "cum_pnl": total - pf.initial_capital,
               "cum_pct": (total / pf.initial_capital - 1) * 100,
               "n_positions": len(pf.positions)}
    journal = read_journal(date)
    # 成交时刻统一走 snapshot.trade_time：旧记录把 15:35 的记账时刻写进了 time，
    # 日报的「今日成交」要跟看板一致显示 15:00:00（回补历史某天时也一样）。
    trades_today = [dict(t, time=trade_time(t)[0]) for t in pf.trades if t.get("date") == date]

    L = [f"# 模拟盘日报 · {date}", ""]

    # ---- 账户
    L.append("## 账户概览")
    L.append(f"- 总资产 **¥{_fmt(rec.get('total'))}**"
             f"（累计 {rec.get('cum_pnl', 0):+,.2f} / {rec.get('cum_pct', 0):+.3f}%）")
    L.append(f"- 当日盈亏 {rec.get('day_pnl', 0):+,.2f}（{rec.get('day_pct', 0):+.3f}%）")
    L.append(f"- 现金 ¥{_fmt(rec.get('cash'))}，持仓市值 ¥{_fmt(rec.get('market_value'))}，"
             f"仓位 {rec.get('market_value', 0) / rec.get('total', 1) * 100:.1f}%")
    L.append(f"- 持仓 {rec.get('n_positions', 0)} 只 | {idx_txt}")
    _dd = metrics_summary(pf)["drawdown"]
    if _dd["max_dd_pct"] is not None:
        L.append(f"- 回撤：当前 {_dd['cur_dd_pct']:+.2f}%（峰值日 {_dd['peak_date']}）｜"
                 f"历史最大 {_dd['max_dd_pct']:+.2f}%（{_dd['max_dd_peak']} → {_dd['max_dd_trough']}）")
    L.append("")

    # ---- 市场广度：给「今天为什么这么做」一个可核对的市场背景
    br = market_breadth(detail=True)
    L.append("## 市场广度（全 A）")
    if not br:
        L.append("- 数据缺失（东财接口不可用且无历史快照），当日结论仅基于指数与个股")
    else:
        L.extend(f"- {row}" for row in breadth_rows(br))
    L.append("")

    # ---- 当日要闻：给复盘一个外部变量视角，只陈述快讯原文，不编因果
    news = market_news(limit=5)
    if news:
        L.append("## 当日要闻")
        for n in news:
            txt = n["text"] if len(n["text"]) <= 110 else n["text"][:110] + "…"
            L.append(f"- {n['time']} {txt}" + ("（过期快照）" if n.get("stale") else ""))
        L.append("")

    # ---- 成交
    L.append(f"## 今日成交（{len(trades_today)} 笔）")
    if trades_today:
        L.append("| 时间 | 方向 | 代码 | 名称 | 股数 | 价格 | 金额 | 已实现盈亏 | 备注 |")
        L.append("|---|---|---|---|---|---|---|---|---|")
        for t in trades_today:
            rz = t.get("realized_pnl")
            rz_txt = f"{rz:+,.2f}" if (str(t.get("side", "")).upper() == "SELL" and rz is not None) else "—"
            L.append(f"| {t.get('time')} | {t.get('side')} | {t.get('code')} | {t.get('name')} | "
                     f"{t.get('shares')} | {t.get('price')} | {_fmt(t.get('amount'))} | {rz_txt} | {t.get('note','')} |")
    else:
        L.append("今日无成交——没有触发止损/锁盈，也没有达到加仓门槛的标的。")
    L.append("")

    # ---- 持仓表现
    L.append("## 持仓表现")
    if pf.positions:
        rows = []
        for code, pos in pf.positions.items():
            px = prices.get(code) or pos.get("last_price") or pos.get("avg_cost") or 0
            cost = pos.get("avg_cost") or 0
            pc = (px / cost - 1) * 100 if cost else 0
            amt = (px - cost) * pos.get("shares", 0)
            rows.append((pc, code, pos.get("name"), pos.get("shares"), cost, px, amt))
        rows.sort(reverse=True)
        # 收盘调仓的卖出条件看的是「当日跑输指数」，而表里原来只有累计浮动，
        # 光看浮亏会误以为「该卖没卖」（2026-12-18 迈瑞 −2.67% 但当日 +0.25%、
        # 上证 +0.10%，实际跑赢 0.15pct，本就不该卖）。把当日涨幅与相对强度显式列出。
        has_q = bool(qmap) and idx_chg is not None
        if has_q:
            L.append("| 代码 | 名称 | 股数 | 成本 | 收盘 | 当日% | 跑输指数(pct) | 浮动盈亏% | 浮动盈亏(元) |")
            L.append("|---|---|---|---|---|---|---|---|---|")
        else:
            L.append("| 代码 | 名称 | 股数 | 成本 | 收盘 | 浮动盈亏% | 浮动盈亏(元) |")
            L.append("|---|---|---|---|---|---|---|")
        for pc, code, name, sh, cost, px, amt in rows:
            if has_q:
                chg = (qmap.get(code) or {}).get("chg_pct")
                if chg is None:
                    L.append(f"| {code} | {name} | {sh} | {cost:.2f} | {px:.2f} | — | — | {pc:+.2f}% | {amt:+,.2f} |")
                else:
                    under = idx_chg - chg
                    L.append(f"| {code} | {name} | {sh} | {cost:.2f} | {px:.2f} | "
                             f"{chg:+.2f}% | {under:+.2f} | {pc:+.2f}% | {amt:+,.2f} |")
            else:
                L.append(f"| {code} | {name} | {sh} | {cost:.2f} | {px:.2f} | {pc:+.2f}% | {amt:+,.2f} |")
    else:
        L.append("当前空仓。")
    L.append("")

    # ---- 已实现盈亏（只统计带 realized_pnl 的卖出；旧成交没这个字段）
    # 以前 realized_pnl 只挂在持仓对象上，卖光就被 pop 掉，日报里只有浮动盈亏，
    # 看不见「止损/调出到底落地了多少亏损」。12-17 单日 -0.96% 就是这种情况。
    sells_real = [t for t in pf.trades
                  if t.get("side") == "SELL" and t.get("realized_pnl") is not None]
    if sells_real:
        tot_real = sum(t["realized_pnl"] for t in sells_real)
        wins = [t for t in sells_real if t["realized_pnl"] > 0]
        losses = [t for t in sells_real if t["realized_pnl"] <= 0]
        L.append(f"## 已实现盈亏（本版本起记录的 {len(sells_real)} 笔卖出，合计 {tot_real:+,.2f}）")
        L.append("| 日期 | 代码 | 名称 | 股数 | 成本 | 卖出价 | 已实现盈亏 | 备注 |")
        L.append("|---|---|---|---|---|---|---|---|")
        for t in sells_real[-10:]:
            L.append(f"| {t.get('date')} | {t['code']} | {t['name']} | {t['shares']} | "
                     f"{t.get('cost', 0):.2f} | {t['price']:.2f} | {t['realized_pnl']:+,.2f} | "
                     f"{t.get('note', '')} |")
        avg_win = (sum(t["realized_pnl"] for t in wins) / len(wins)) if wins else 0.0
        avg_loss = (sum(t["realized_pnl"] for t in losses) / len(losses)) if losses else 0.0
        L.append(f"- 盈利 {len(wins)} 笔 / 亏损 {len(losses)} 笔；平均盈利 {avg_win:+,.2f}，"
                 f"平均亏损 {avg_loss:+,.2f}（已扣卖出费用）")
        L.append("- 说明：此表只统计带 realized_pnl 的卖出成交（本版本起的记录）；"
                 "更早的卖出没有该字段，不计入。")
        L.append("")

    # ---- 净值
    L.append("## 近 5 个交易日净值")
    dates = sorted(pf.daily)[-5:]
    for d in dates:
        r = pf.daily[d]
        L.append(f"- {d}：¥{_fmt(r.get('total'))}（{r.get('day_pnl', 0):+,.2f}）")
    L.append("")

    # ---- 复盘与优化
    L.append("## 当日复盘与优化")
    L.extend(_review(pf, date, prices, trades_today, rec, idx_txt))
    L.append("")

    if notes:
        L.append("## 收盘调仓明细")
        for n in notes:
            L.append(f"- {n}")
        L.append("")

    L.append("---")
    L.append("> 纯模拟盘，非投资建议。所有成交按当日收盘价或盘中实时价模拟撮合，"
             "未计滑点与流动性冲击。")
    return "\n".join(L)


def _review(pf, date, prices, trades_today, rec, idx_txt):
    """规则化复盘：只陈述可核对的事实与由此得出的改进点，不编造结论。"""
    out = []
    n_buy = len([t for t in trades_today if t["side"] == "BUY"])
    n_sell = len([t for t in trades_today if t["side"] == "SELL"])
    out.append(f"- 换手：买入 {n_buy} 笔 / 卖出 {n_sell} 笔。")

    fees = sum(t.get("fee", 0) or 0 for t in trades_today)
    out.append(f"- 今日交易成本合计 ¥{fees:,.2f}（佣金 0.025% 最低 5 元 + 卖出印花税 0.05%）。")

    sells_real = [t for t in pf.trades
                  if t.get("side") == "SELL" and t.get("realized_pnl") is not None]
    if sells_real:
        tot = sum(t["realized_pnl"] for t in sells_real)
        n_w = len([t for t in sells_real if t["realized_pnl"] > 0])
        out.append(f"- 已实现盈亏（本版本开始记录，不含 12-25 之前的卖出）{tot:+,.2f}"
                   f"（{len(sells_real)} 笔卖出，其中盈利 {n_w} 笔，已扣费用）。"
                   f"这部分是止损/调出落地的盈亏，与持仓浮动盈亏是两笔账；"
                   f"不代表开户以来的累计已实现。")

    pos_pct = rec.get("market_value", 0) / rec.get("total", 1) * 100 if rec.get("total") else 0
    if pos_pct >= 63:
        out.append(f"- 仓位 {pos_pct:.1f}% 已贴近 65% 硬上限：即便出现高质量突破，"
                   f"可动用额度也很小。这是当前结构性约束，改进方向是提高单只质量而非增加只数。")
    elif pos_pct <= 40:
        out.append(f"- 仓位仅 {pos_pct:.1f}%，现金拖累明显，可考虑在门槛达标时提高建仓效率。")

    if pf.positions:
        perf = []
        for code, pos in pf.positions.items():
            px = prices.get(code) or pos.get("last_price") or pos.get("avg_cost") or 0
            cost = pos.get("avg_cost") or 0
            if cost:
                perf.append((px / cost - 1, pos.get("name")))
        perf.sort(reverse=True)
        out.append(f"- 最强持仓 {perf[0][1]}（{perf[0][0]*100:+.2f}%）；"
                   f"最弱 {perf[-1][1]}（{perf[-1][0]*100:+.2f}%）。")
        weak_hold = [p for p in perf if p[0] <= -0.015]
        if weak_hold:
            names = "、".join(f"{n}({v*100:+.2f}%)" for v, n in weak_hold)
            out.append(f"- 浮亏超 1.5% 的持仓：{names}。距 -4.2% 止损线仍有缓冲，"
                       f"下一交易日重点观察是否继续跑输指数。")

    if not trades_today:
        out.append("- 无成交日不产生摩擦成本，本身不是缺点；但需确认是「无机会」而非"
                   "「门槛过严」——若连续多日零成交且自选池有达标标的，应复核门槛。")
    return out


def main():
    pf = Portfolio(PORTFOLIO_PATH)
    pf.reload()
    date = dt.date.today().isoformat()

    # 1) 收盘调仓（按收盘价）
    acts, notes, prices = close_rebalance(pf, date)
    pf.reload()

    # 2) 补齐收盘价后结算
    qs = get_quotes(WATCH)
    qmap = {x["code"]: x for x in qs if x and x.get("price")}
    prices = {c: q["price"] for c, q in qmap.items()}
    for code, pos in pf.positions.items():
        if code in prices:
            pos["last_price"] = prices[code]
            pos["last_date"] = date

    rec = pf.record_daily(date, prices)
    pf.append_nav(date, NAV_PATH)
    pf.save()

    idx = get_index_quote("000001", "sh") or {}
    idx_txt = (f"上证 {idx.get('price')} ({idx.get('chg_pct'):+.2f}%)"
               if idx.get("chg_pct") is not None else "上证 数据缺失")

    # 3) 日报
    os.makedirs(REPORTS, exist_ok=True)
    body = build_report(pf, date, prices, notes, acts, idx_txt,
                        qmap=qmap, idx_chg=idx.get("chg_pct"))
    with open(os.path.join(REPORTS, f"report_{date}.md"), "w") as f:
        f.write(body)
    with open(os.path.join(REPORTS, "report_latest.md"), "w") as f:
        f.write(body)

    # 4) 看板与留痕
    try:
        build_dashboard(pf, prices=prices, quotes=qs)
    except Exception:
        pass
    # 留痕带上当日市场背景：只有总资产和盈亏，事后无法判断「今天该不该出手」
    close_facts = [("总资产", f"{rec['total']:.2f}"), ("当日盈亏", f"{rec['day_pnl']:+.2f}"),
                   ("成交笔数", str(len([t for t in pf.trades if t.get('date') == date])))]
    br_close = market_breadth(detail=True)
    if br_close:
        close_facts.append(("全A涨跌比", str(br_close.get("ratio"))))
        if br_close.get("median") is not None:
            close_facts.append(("全A中位数", f"{br_close['median']:+.2f}%"))
        if br_close.get("limit_up") is not None:
            close_facts.append(("涨跌停式", f"{br_close['limit_up']}/{br_close.get('limit_down')}"))
        close_facts.append(("广度快照", "过期 " + br_close["ts"] if br_close.get("stale") else br_close["ts"]))
    news_close = market_news(limit=3)
    if news_close:
        close_facts.append(("首条要闻", news_close[0]["text"][:60]))
    record_reason("close", f"收盘日结 {date}",
                  detail=f"当日结算完成：总资产 {rec['total']:.2f}，当日盈亏 {rec['day_pnl']:+.2f}。",
                  facts=close_facts,
                  action="日结", action_type="none")

    print(body[:1200])
    print(f"\n[日结完成] 总资产 ¥{rec['total']:,.2f}  当日 {rec['day_pnl']:+,.2f}"
          f"  日报 reports/report_{date}.md")

    # 日结落盘后立刻做一次快照：账本与代码同处一个目录，必须有目录外的副本。
    # 备份失败只告警，绝不影响日结结果（账本已经写完了）。
    if CFG.backup.get("enabled", True):
        try:
            import backup
            backup.run()
        except Exception as e:
            print(f"[警告] 日结后备份失败（日结本身已完成，账本未受影响）: {e}")


if __name__ == "__main__":
    main()
