"""盘前早报 / 周度复盘（daily_ops.py premarket | weekly）。

盘前口径注意：09:15 集合竞价前行情源通常回报昨收价，涨跌幅会显示 0.00%，
这不是"平盘"，而是"还没有价格"。早报里必须如实说明，不能把昨收当今日走势。
"""
import os
import sys
import datetime as dt

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from data_fetch import (get_quotes, get_index_quotes, market_breadth, market_news,
                        money_flow, breadth_rows)
from portfolio import Portfolio
from intraday import PORTFOLIO_PATH, NAV_PATH
from intraday import STOP_CONFIRM_SECONDS as _STOP_CONFIRM_SECONDS
from reasoning import record as record_reason
from snapshot import trade_time
from metrics import summary as metrics_summary
from universe import UNIVERSE, TACTICAL
from config import CFG

BASE = str(CFG.home)
WATCH = [c for c, _ in (UNIVERSE + TACTICAL)]
IDX_LABEL = [("sh000001", "上证指数"), ("sz399001", "深证成指"), ("sz399006", "创业板指")]


def _premarket_facts(up, dn, flat, br, news, flow_rows):
    """盘前留痕的事实清单：自选池 + 全市场广度 + 要闻 + 主力资金。"""
    facts = [("上涨", str(up)), ("下跌", str(dn)), ("平", str(flat))]
    if br:
        facts.append(("全A涨跌比", str(br.get("ratio"))))
        if br.get("median") is not None:      # 逐页被限流时中位数拿不到，不能硬格式化
            facts.append(("全A中位数", f"{br['median']:+.2f}%"))
        if br.get("limit_up") is not None:
            facts.append(("涨跌停式", f"{br['limit_up']}/{br.get('limit_down')}"))
        facts.append(("广度快照", "过期 " + br["ts"] if br.get("stale") else br["ts"]))
    if news:
        facts.append(("要闻条数", str(len(news))))
        facts.append(("首条要闻", news[0]["text"][:60]))
    if flow_rows:
        worst = min(flow_rows)
        best = max(flow_rows)
        stale_tag = "（T-1）" if any(r[5] for r in flow_rows) else ""
        facts += [("主力净流出最多", f"{worst[2]} {worst[0]/1e4:+.0f}万{stale_tag}"),
                  ("主力净流入最多", f"{best[2]} {best[0]/1e4:+.0f}万{stale_tag}")]
    return facts


def premarket():
    pf = Portfolio(PORTFOLIO_PATH)
    pf.reload()
    date = dt.date.today().isoformat()
    qs = get_quotes(WATCH)
    qmap = {x["code"]: x for x in qs if x and x.get("price")}
    iq = get_index_quotes()

    up = dn = flat = 0
    for c in WATCH:
        q = qmap.get(c)
        if not q:
            continue
        p = q.get("chg_pct")
        if p is None or abs(p) < 0.005:
            flat += 1
        elif p > 0:
            up += 1
        else:
            dn += 1

    prices = {c: q["price"] for c, q in qmap.items()}
    total = pf.total_assets(prices)

    wk = "一二三四五六日"[dt.date.today().weekday()]
    L = [f"# 盘前早报 · {date}（周{wk}）", ""]
    L.append("## 指数/情绪概览（当前快照）")
    zero_priced = True
    for mc, label in IDX_LABEL:
        q = iq.get(mc)
        if not q:
            L.append(f"- {label} 数据缺失")
            continue
        p = q.get("chg_pct")
        if p is not None and abs(p) >= 0.005:
            zero_priced = False
        L.append(f"- **{label}** {q['price']:.2f}  ({p:+.2f}%)" if p is not None
                 else f"- **{label}** {q['price']:.2f}  (涨跌幅缺失)")
    if zero_priced:
        L.append("")
        L.append("> 当前处于集合竞价前，行情源回报的是昨收价，涨跌幅 0.00% 表示"
                 "「尚无今日成交」，不代表平盘。真实多空需开盘后判断。")
    L.append("")

    L.append(f"## 自选池 {len(WATCH)} 只统计")
    L.append(f"- 上涨 {up} / 下跌 {dn} / 平 {flat}"
             + ("（盘前为零价快照，参考价值有限）" if zero_priced else ""))
    L.append("")

    # 全市场广度：判断「今天有没有机会」的总开关。指数被权重股撑着而多数
    # 个股在跌时，从自选池里挑强势股是逆水摸鱼。
    br = market_breadth()
    L.append("## 大盘广度（全 A 快照）")
    if not br:
        L.append("- 数据缺失（东财接口不可用且无历史快照），今日判断退回指数与自选池口径")
    else:
        L.extend(f"- {row}" for row in breadth_rows(br))
        ratio = br.get("ratio") or 0
        if br.get("stale"):
            L.append(f"- 判读：广度只有过期快照（{br.get('ts', '时间未知')}，接口不可用），"
                     "过期数据不代表今天，暂不据此判读，等开盘后重新取数")
        elif br.get("partial"):
            L.append("- 判读：盘前广度不完整，暂不据此调整仓位，等开盘后 10:05 的读数")
        elif ratio and ratio < 0.8:
            L.append(f"- 判读：涨跌比 {ratio} < 0.8，赚钱效应偏弱，今日以控仓与减仓为主，"
                     "不追高加仓")
        elif ratio and ratio > 1.5:
            L.append(f"- 判读：涨跌比 {ratio} > 1.5，赚钱效应偏强，可按计划执行突破加仓")
        else:
            L.append(f"- 判读：涨跌比 {ratio}，多空接近均衡，按个股信号执行、不主动加码")
    L.append("")

    # 要闻：只列最近 18 小时、与 A 股相关的快讯，供开盘前扫一眼外部变量
    news = market_news(limit=6)
    L.append("## 盘前要闻（新浪 7x24）")
    if not news:
        L.append("- 快讯源不可用，今日不看消息面，仅按价格与规则执行")
    else:
        for n in news:
            mark = "（过期快照）" if n.get("stale") else ""
            txt = n["text"] if len(n["text"]) <= 110 else n["text"][:110] + "…"
            L.append(f"- {n['time']} {txt}{mark}")
        L.append("")
        L.append("> 要闻只作背景，不构成交易信号；加仓/减仓仍按既定价格规则执行。")
    L.append("")

    L.append("## 当前持仓提醒")
    # 文案跟着 intraday.STOP_CONFIRM_SECONDS 走：12-21 起止损确认从
    # 「连续 2 次轮询」改成「连续 60 秒」，盘前提示一直没同步，会误导读者
    # 以为是按轮询次数计。这里直接引用常量，以后改参数提示自动跟上。
    L.append(f"- 盘中风控：成本 -4.2% 硬止损（浅区间需连续 {_STOP_CONFIRM_SECONDS} 秒确认，"
             "跌破 -6% 立即执行）／浮盈 +5% 后自当日高点回撤 2.5% 锁盈")
    L.append(f"- 持仓 {len(pf.positions)} 只，总资产估算 ¥{total:,.0f}")
    for code, pos in pf.positions.items():
        px = prices.get(code) or pos.get("last_price") or pos.get("avg_cost") or 0
        cost = pos.get("avg_cost") or 0
        pc = (px / cost - 1) * 100 if cost else 0
        L.append(f"  - {code} {pos['name']} {pos['shares']}股 @成本{cost:.2f} "
                 f"（现价{px:.2f}，{pc:+.2f}%）")
    L.append("")

    # 持仓资金流：价格只说明结果，主力/散户谁在买才说明筹码在往谁手里走。
    # 东财按单只股票取，持仓数 = 请求数，故只在盘前跑一次并缓存 30 分钟。
    flow_rows = []
    for code, pos in pf.positions.items():
        f = money_flow(code)
        if not f or f.get("main") is None:
            continue
        amt = (qmap.get(code, {}).get("amount") or 0) * 10000   # 腾讯 amount 单位万元
        pct = (f["main"] / amt * 100) if amt else None
        flow_rows.append((f["main"], code, pos["name"], pct, f.get("super"),
                          bool(f.get("is_prev"))))
    L.append("## 持仓资金流（当日主力净流入）")
    if not flow_rows:
        L.append("- 数据缺失（东财资金流不可用），今日不看筹码结构，仅按价格规则执行")
    else:
        flow_rows.sort(reverse=True)
        for main, code, name, pct, sup, prev in flow_rows:
            tail = f"，占成交额 {pct:+.1f}%" if pct is not None else ""
            sup_txt = f"，超大单 {sup/1e4:+.0f} 万" if sup is not None else ""
            tag = "（上一交易日）" if prev else ""
            L.append(f"- {name}({code}) 主力 {main/1e4:+.0f} 万{tail}{sup_txt}{tag}")
        outflow = [r for r in flow_rows if r[0] < 0]
        if outflow:
            L.append(f"- 口径提示：主力（大单+超大单）净流入为负 = 大资金在卖；"
                     f"今日 {len(outflow)}/{len(flow_rows)} 只主力净流出，"
                     "若同时小单净流入放大，说明是散户在接盘")
    L.append("")

    L.append("---")
    _poll = CFG.schedule.get("session_poll_s", 10)
    L.append(f"> 生成时间 {dt.datetime.now():%Y-%m-%d %H:%M:%S}。盘中 {_poll} 秒一轮实时风控，"
             f"定时点（10:05/10:30/13:30/14:00/14:30）另做一次显式检查。")
    L.append("> 盘前早报供模拟盘运营参考，非投资建议。")

    body = "\n".join(L)
    with open(os.path.join(BASE, "premarket_latest.md"), "w") as f:
        f.write(body)
    record_reason("premarket", f"盘前早报 {date}",
                  detail=f"自选池 {up} 涨 / {dn} 跌 / {flat} 平，持仓 {len(pf.positions)} 只。",
                  facts=_premarket_facts(up, dn, flat, br, news, flow_rows),
                  action="生成盘前早报", action_type="none")
    print(body)


def weekly():
    pf = Portfolio(PORTFOLIO_PATH)
    pf.reload()
    today = dt.date.today()
    days = sorted(pf.daily)
    week = [d for d in days if (today - dt.date.fromisoformat(d)).days <= 7]

    L = [f"# 周度复盘 · 至 {today.isoformat()}", ""]
    L.append("## 本周净值")
    if week:
        first, last = pf.daily[week[0]], pf.daily[week[-1]]
        delta = last["total"] - first["total"]
        L.append(f"- 期初 {week[0]}：¥{first['total']:,.2f}")
        L.append(f"- 期末 {week[-1]}：¥{last['total']:,.2f}")
        L.append(f"- 本周变动 {delta:+,.2f}（{delta / first['total'] * 100:+.3f}%）")
        L.append("")
        L.append("| 日期 | 总资产 | 当日盈亏 |")
        L.append("|---|---|---|")
        for d in week:
            r = pf.daily[d]
            L.append(f"| {d} | {r['total']:,.2f} | {r.get('day_pnl', 0):+,.2f} |")
    else:
        L.append("- 本周无结算记录。")
    L.append("")

    # ---- 绩效指标：周报原来只有净值和成交，看不出「回撤多深、纪律性卖出赚不赚钱」
    _pm = metrics_summary(pf)
    _dd, _rz = _pm["drawdown"], _pm["realized"]
    L.append("## 绩效指标")
    if _dd["max_dd_pct"] is not None:
        L.append(f"- 最大回撤 {_dd['max_dd_pct']:+.2f}%（{_dd['max_dd_peak']} 峰值 → "
                 f"{_dd['max_dd_trough']} 谷底）｜当前回撤 {_dd['cur_dd_pct']:+.2f}%"
                 f"（距峰值日 {_dd['peak_date']}）")
    if _rz["n"]:
        _pf = f"，盈亏比 {_rz['profit_factor']:.2f}" if _rz["profit_factor"] is not None else ""
        L.append(f"- 已实现盈亏（本版本起 {_rz['n']} 笔卖出，不含更早的记录）：{_rz['total']:+,.2f}，"
                 f"胜率 {_rz['win_rate_pct']:.1f}%（{_rz['wins']} 胜 / {_rz['losses']} 负）{_pf}")
    else:
        L.append("- 已实现盈亏：本版本起暂无带 realized_pnl 的卖出记录")
    L.append("")

    wt = [t for t in pf.trades if (today - dt.date.fromisoformat(t["date"])).days <= 7]
    L.append(f"## 本周成交（{len(wt)} 笔）")
    if wt:
        for t in wt:
            L.append(f"- {t['date']} {trade_time(t)[0] or ''} {t['side']} {t['name']}({t['code']}) "
                     f"{t['shares']}股 @{t['price']} — {t.get('note','')}")
    else:
        L.append("- 本周无成交。")
    L.append("")
    L.append("---")
    L.append("> 纯模拟盘，非投资建议。")

    # 周报原来只有净值和成交，看不到「这周结束时手里是什么」，
    # 复盘时得另开日报对账——补一段期末持仓
    L.append("## 期末持仓")
    if pf.positions:
        L.append("| 代码 | 名称 | 股数 | 成本 | 期末价 | 浮动盈亏% |")
        L.append("|---|---|---|---|---|---|")
        rows = []
        for code, pos in pf.positions.items():
            cost = pos.get("avg_cost") or 0
            px = pos.get("last_price") or cost
            pc = (px / cost - 1) * 100 if cost else 0
            rows.append((pc, code, pos.get("name"), pos.get("shares"), cost, px))
        rows.sort(reverse=True)
        for pc, code, name, sh, cost, px in rows:
            L.append(f"| {code} | {name} | {sh} | {cost:.2f} | {px:.2f} | {pc:+.2f}% |")
    else:
        L.append("- 期末空仓。")
    L.append("")
    L.append("## 下周关注（程序性提示，非预测）")
    L.append("- 浮亏最深的持仓优先看：跌破成本 −4.2% 按纪律出局，不因为周线还红而放宽")
    L.append("- 全A涨跌比低于 0.8 时收盘不再新开仓（弱市闸门 config.close.buy_min_breadth_ratio，"
             "设 0 可关）；高于该值时仍按原门槛（涨幅≥1.5%、量比≥1.2）执行")
    L.append("- 本报告不含个股评分排名：系统目前没有评分模块，不做无依据的推荐")
    L.append("")

    L.append("---")
    L.append("> 纯模拟盘，非投资建议。")

    body = "\n".join(L)
    with open(os.path.join(BASE, "weekly_latest.md"), "w") as f:
        f.write(body)
    record_reason("weekly", f"周度复盘 {today.isoformat()}",
                  detail=f"本周成交 {len(wt)} 笔。", action="生成周度复盘", action_type="none")
    print(body)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "premarket"
    if cmd == "weekly":
        weekly()
    else:
        premarket()
