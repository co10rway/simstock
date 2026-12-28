# 架构说明

> 写给下一个维护者。所有结论都对应仓库里的真实代码，改动前请先读对应源文件的模块 docstring——那里的约束是踩过坑之后写的。

## 0. 一句话

单机、无数据库、无第三方服务、无 Web 框架的**纯模拟盘**：一个 Python 进程池（3 个常驻 + 若干定时一次性任务）围绕 `data/portfolio.json` 这一份 JSON 账本工作，行情来自两个公开 HTTP 接口，前端是一个零依赖静态页。

不接券商、不下真实订单、不连任何交易网关。**所有成交都在本地 JSON 里撮合**。

## 1. 进程模型

```mermaid
graph TD
    WD[simstock_watchdog.py<br/>每 60s 巡检] -->|拉起| SD[serve_dashboard.py<br/>ThreadingHTTPServer<br/>127.0.0.1:port]
    WD -->|拉起| LM[live_monitor.py<br/>交易时段 30s / 闲时 60s]
    WD -->|拉起| IM[intraday_monitor.py<br/>300s 保险线]
    LM -->|run_intraday_poll| CORE[intraday.py<br/>风控 + 突破加仓]
    IM -->|run_intraday_poll| CORE
    CORE -->|flock| PF[(data/portfolio.json)]
    LM -->|snapshot.build| DJ[dashboard.json]
    IM -->|snapshot.build| DJ
    SD -->|静态读取| DJ
    BROWSER[浏览器 dashboard.html] -->|每 15s GET| SD
    CRON[launchd / systemd / cron] -->|15:35| DD[daily_digest.py<br/>收盘调仓 + 日结 + 日报]
    CRON -->|09:15| DO[daily_ops.py premarket<br/>盘前早报]
    CRON -->|周五收盘后| DW[daily_ops.py weekly<br/>周度复盘]
    DD -->|runner.close_rebalance| PF
```

ASCII 版本（进程与文件的关系）：

```
                    ┌───────────────────────────────────────────┐
                    │  simstock_watchdog.py （每 60s，唯一守护者）│
                    └───────┬───────────────┬───────────────┬───┘
      端口探测 port │               │ pid 锁检查     │ pid 锁检查
                    ▼               ▼               ▼
        serve_dashboard.py   live_monitor.py   intraday_monitor.py
          （静态 HTTP）        （30s 真节拍）      （300s 保险线）
                    │               │               │
                    │               └───────┬───────┘
                    │                       ▼
                    │            intraday.run_intraday_poll()
                    │             └─ portfolio_lock()  ← fcntl.flock 排他
                    │             └─ 决策 → portfolio.save()
                    │                       │
                    │            snapshot.build() → dashboard.json
                    ▼                       │
            dashboard.json  ◀───────────────┘
             （原子写：.tmp + os.replace）
```

三个常驻进程的职责边界很硬：

| 进程 | 周期 | 职责 | 不做什么 |
|---|---|---|---|
| `serve_dashboard.py` | 常驻 | 用标准库 `ThreadingHTTPServer` 把仓库目录当静态站点，`Cache-Control: no-store`；只监听 `config.host:config.port`（默认 `127.0.0.1:8131`） | 不做鉴权、不做 API、不读账本、不抓行情 |
| `live_monitor.py` | 交易时段 30s，非交易时段 60s | **真实风控节拍**：抓行情 → 检出价量异动写事件流 → `run_intraday_poll()` → 重建看板 | 不做日结、不写日报 |
| `intraday_monitor.py` | 300s（仅交易时段实际轮询） | 第二道保险线 + 定时任务入口（`--once` / `--snap`） | 不承担真节拍；与 live_monitor 撞车时靠 flock 串行 |

一次性任务（由 launchd / systemd timer / cron 触发，不是常驻）：

| 脚本 | 典型触发 | 作用 |
|---|---|---|
| `daily_digest.py` | 15:35 | 先按收盘价跑 `runner.run()` 调仓，再 `record_daily()` 结算、写 `nav_history.csv`、生成 `reports/report_YYYY-MM-DD.md` 与 `reports/report_latest.md`、重建看板 |
| `daily_ops.py premarket` | 09:15 | 盘前早报 `premarket_latest.md`（含「零价防护导致涨跌幅全 0」的显式说明） |
| `daily_ops.py weekly` | 周五收盘后 | 周度复盘 `weekly_latest.md` |
| `runner.py` | 手工 | 只跑收盘调仓，不结算 |
| `health_check.py` | 手工 / cron | 自检：进程存活、看板 200、dashboard.json 字段、账目自洽、无同日重复卖出、整手校验；退出码 0/1 |
| `intraday_monitor.py --once` | 盘中定时点 | 跑一轮风控后退出 |

**为什么要有「单例 pid 锁」和「看门狗」两层**：看门狗负责「进程死了要拉起来」，`intraday.singleton_lock(tag)` 负责「进程没死透时不要再起第二份」。`singleton_lock` 读 `data/<tag>.pid`，`os.kill(pid, 0)` 能探活就打印一行 `[singleton] 已有 <tag> 监控在运行 (pid N)，本实例退出。` 后退出。所以同一时刻最多一份 live_monitor、一份 intraday_monitor。

## 2. 数据流

```
                    腾讯 qt.gtimg.cn （主源，50 只/请求，GBK）
data_fetch.get_quotes ─┤
                    新浪 hq.sinajs.cn （降级，带 Referer: finance.sina.com.cn）
                            │
                            ▼
              list[dict]：code/name/price/prev_close/open/high/low/chg_pct/vol_ratio/date…
                            │
        ┌───────────────────┼────────────────────┐
        ▼                   ▼                    ▼
  风控决策             突破加仓              看板渲染
intraday._poll_core  _breakout_add      snapshot.build
        │                   │                    │
        └─────────┬─────────┘                    │
                  ▼                              │
       portfolio_lock(portfolio.json.lock)       │
       reload → 决策 → sell/buy → save()          │
                  │                              │
     ┌────────────┼─────────────┐                │
     ▼            ▼             ▼                ▼
portfolio.json  journal_*.jsonl  reasoning.jsonl  dashboard.json
 (账本，唯一       (当日成交      (决策留痕)        (看板数据)
  真相来源)        原始记录)     worklog.jsonl
                                     │
                                     ▼
                          dashboard.html（每 15s fetch dashboard.json）
```

要点：

- **行情一次打包，不做 N+1**：`data_fetch.BATCH = 50`；盘中 10 秒一轮，请求数是硬约束。指数（`sh000001`/`sz399001`/`sz399006`）走同一个 `get_quotes`。
- **零价防护**：`price == 0`（盘前、停牌、集合竞价前）时退回 `prev_close`，并把 `chg`/`chg_pct` 置 `None`——`None` 的语义是「无意义」，不是「0%」。这一层在 `_get_quotes_tencent` / `_get_quotes_sina` 各自实现，两源口径一致。若连昨收都没有，该条直接丢弃。
- **降级是自动的**：`_get_quotes_tencent` 返回 `None`（网络异常、响应里没有 `v_`）时 `get_quotes` 整体切新浪。新浪源天然缺 `vol_ratio`/`turnover`/`pe`，所以**降级期间突破加仓会整体失效**（`chg_pct` 够了也判不出量比），这是刻意的保守取舍，不是 bug。
- **写盘全是原子替换**：`portfolio.save()` 与 `snapshot.build()` 都先写 `<path>.tmp` 再 `os.replace()`。读者永远不会读到半个 JSON。
- **账本是唯一真相**：`dashboard.json` 只是派生视图，删掉它下一秒会被重建；`data/portfolio.json` 删掉就是清仓重开。

## 3. 并发：为什么用 flock，而不是「小心一点」

要把「读盘 → 判断该不该卖 → 写盘」整段串行化，否则两个进程会基于同一份快照各自决策：

```
live_monitor:     读盘(持仓 600519 1000 股) ── 判定触发止损 ── 写盘(清仓)
intraday_monitor:     读盘(持仓 600519 1000 股) ── 判定触发止损 ── 写盘(清仓?)  ← 已经没了
```

`portfolio.portfolio_lock(path)` 的实现（`fcntl.flock` 排他锁，锁文件是 `<portfolio.json>.lock`）：

```python
with portfolio_lock(pf.path) as locked:
    if locked:
        pf.reload()        # 进锁后必须重读磁盘，丢弃内存态
    ...决策与成交...
    pf.save()              # 出锁前落盘
```

三道保险叠在一起：

1. **锁是整段包住的**：`run_intraday_poll()` 和 `runner.run()` 都是「进锁 → reload → 决策 → save → 出锁」，不是只在写的时候加锁。
2. **卖之前再 reload**：`_poll_core()` 里每个卖出动作前都 `pf.reload()` 并重新确认 `code in pf.positions`，所以即使内存里还留着旧持仓，也不会对已清仓的标的重复下单。
3. **T+1 兜底**：`available_shares()` 会扣掉 `today_bought`，当日买入部分无论如何卖不出去。

`portfolio_lock` 拿到锁失败时 `yield False`（不抛异常）——调用方看到 `locked=False` 就跳过 reload，但**仍然会走决策与 save**。这一条是刻意的：锁拿不到时宁可少一次 reload，也不要让整个轮询崩掉。macOS/Linux 上 `fcntl` 总是可用；**Windows 没有 `fcntl`**，本项目的锁与守护机制都是 POSIX 语义。

## 4. 账本与日结口径

`portfolio.py` 的字段（`data/portfolio.json`）：

| 字段 | 含义 |
|---|---|
| `initial_capital` | 初始资金，来自 `config.json` 的 `initial_capital`（默认 1000000） |
| `cash` | 可用现金 |
| `positions{code: {...}}` | 持仓。单只含 `name/shares/avg_cost/last_price/last_date/tod_high/stop_streak/today_bought/realized_pnl` |
| `trades[]` | 全部成交明细（含 `date/time/side/shares/price/amount/fee/note`） |
| `daily{date: {...}}` | 逐日结算记录（`total/cash/market_value/day_pnl/day_pct/cum_pnl/cum_pct/n_positions/prev_total`） |

交易规则（全部落在 `Portfolio.buy/sell`）：

- **100 股整手**：`shares = int(shares // LOT * LOT)`；买不起一手返回 `None`，调用方跳过。
- **买入费用** `max(5, amount * 0.00025)`；**卖出费用** `max(5, amount * 0.00025) + amount * 0.0005`（印花税只在卖出收）。
- **T+1**：`today_bought = {"date":..., "shares":...}`，`available_shares(code, date)` 用总股数减当日买入量。
- **加仓均价**：`avg_cost = (旧均价*旧股数 + 本次金额) / 新股数`（**不含手续费**，手续费直接进现金支出，不摊进成本）。
- **清仓**：`shares <= 0` 时从 `positions` 里 `pop`，`realized_pnl` 随之消失——已实现盈亏只用于当时的复盘，不累计到别处。

**日结口径（最容易搞错的一处）**：

```python
prev_dates = sorted(d for d in self.daily if d < date)
prev_total = self.daily[prev_dates[-1]]["total"] if prev_dates else self.initial_capital
day_pnl = total - prev_total
```

基准是**紧邻上一交易日的结算总资产**，不是历史最高、不是初始资金。用 `max()` 会把「从高点回落」当成当日亏损，`day_pnl` 会系统性地偏负。累计口径 `cum_pnl = total - initial_capital` 单独算，两者不混用。`prev_total` 也一并存进记录里，方便日后核对。

`snapshot.build()` 里实时算 `day_pnl` 时用同一套规则（按 `dt.date.today()` 找前一日结算），所以**盘中看到的「今日盈亏」= 现值 − 上一交易日结算值**，15:35 日结后两者对齐。

`append_nav()` 写 `data/nav_history.csv`，同日重复执行会**替换**该日行而不是追加（先过滤 `date + ","` 开头的行再重写），所以反复跑 `daily_digest.py` 不会把净值曲线灌成锯齿。

## 5. 风控决策链

`intraday._poll_core()` 对每只持仓按固定顺序判断，命中一个就走人（`continue`）：

```
对每只持仓：
  1) 跨日 → pos["tod_high"]=0, pos["stop_streak"]=0     （见 5.1）
  2) 更新 tod_high = max(旧值, 行情high, 现价)          （见 5.1）
  3) 浮亏 ≤ -4.2%？
       ├─ 是 → stop_streak += 1；否则 stop_streak = 0
       ├─ 深度（≤ -6%）或 stop_streak ≥ 2 → 卖出，理由「盘中止损」
  4) 浮盈 ≥ +5% 且 (tod_high/px - 1) ≥ 2.5% → 卖出，理由「盘中锁盈」
  5) 都不命中 → 继续持有，只更新 last_price/last_date
```

参数（`config.json` → `risk`，`intraday.py` 顶部只做读取）：

| 键 | 默认 | 含义 |
|---|---|---|
| `intraday_stop_pct` | 0.042 | 盘中硬止损线 |
| `hard_stop_pct` | 0.06 | 深度止损线，**免确认**立即执行 |
| `stop_confirm_seconds` | 60 | 浅止损区间需要的连续确认秒数（时间维度，与轮询频率解耦） |
| ~~`stop_confirm_polls`~~ | 2 | 已废弃，仅兼容读取 |
| `trail_trigger_pct` | 0.05 | 移动止盈的浮盈起配线 |
| `trail_pullback_pct` | 0.025 | 自**当日最高**的回撤幅度 |
| `max_positions` | 10 | 最多持仓只数 |
| `max_position_pct` | 0.65 | 总仓位硬上限 |
| `single_max_pct` | 0.09 | 单只最大占比 |
| `max_add_per_poll` | 2 | 单轮最多加仓只数 |
| `max_add_daily` | 3 | 单日最多加仓只数（按 `bought_today` 计） |

### 5.1 `tod_high` 必须是「当日最高」

**错误做法**（历史版本踩过）：把建仓以来的最高价一直留在 `tod_high` 里。后果是移动止盈的回撤基准被系统性高估——真实案例：某只票账本里的高点残留 `159.97`，而当日真实最高只有 `155.00`；浮盈一过 `+5%`，`159.97/155.00 - 1 ≈ 3.2% ≥ 2.5%`，「假回撤」立刻成立，持仓被提前踢出。

**现在的做法**，两条一起用：

1. **跨日重置**：进决策时若 `pos["last_date"] != date`，先把 `tod_high` 与 `stop_streak` 归零，再参与 `max()`。日期来自 `current_trade_date()`（取行情日期，与系统日期相差 >1 天才退回系统日期），保证长跑进程跨日后不会把成交和基准记到旧日期。
2. **采用行情 `high` 字段**：`tod_high = max(旧值, q["high"], px)`。`q["high"]` 是交易所当日最高，不受采样密度影响；采样价 `px` 只是补充（新浪源也有 `high`，`p[4]`）。

**结论：精度来自基准正确，不是来自更高的轮询频率。** 把轮询间隔压到 3 秒，也补不回两次轮询之间的冲高；但基准取对了，10 秒一轮足够。

### 5.2 两段止损：为什么不是「穿透即卖」

「价格穿过止损线就卖」的失败模式是插针：一根 1 秒的下影线打穿 -4.2%，下一笔就回到 -2%，然后你被自己的止损洗出去，还付了双边手续费。

现行规则把浅区间和深区间分开：

| 区间 | 条件 | 行为 |
|---|---|---|
| 浅止损 | `-6% < 浮亏 ≤ -4.2%` | 记下首次跌破时刻 `stop_since`，**连续 `stop_confirm_seconds`（默认 60 秒）都在线下**才确认；按时间不按轮询次数 |
| 深度止损 | `浮亏 ≤ -6%` | `deep=True`，**免确认**立即卖 |

`stop_since` 只要有一次回到线上就清零，所以「打穿又收回」不会累积（`stop_streak` 字段仅为展示/兼容保留）。反过来，`deep` 不加确认是刻意的：跌幅到 -6% 说明趋势已经走坏，等待反而扩大损失。`risk.stop_confirm_seconds` 在 `config.json` 的 `risk` 段（`stop_confirm_polls` 已废弃）；止损线 `INTRADAY_STOP_PCT`（-4.2%）与 `HARD_STOP_PCT`（-6%）是 `intraday.py` 里的常量。改完重启 `live_monitor` / `intraday_monitor` 生效。

### 5.3 突破加仓的门槛

`_breakout_add()` 在同一个锁内跑，先看额度再看标的：

1. 持仓数 `< max_positions`；`room = 总资产 * 0.65 - 持仓市值`，`room <= 总资产 * 0.5%` 直接放弃。
2. 单日已加仓只数 `< max_add_daily`。
3. 候选池 = 自选池全部（`UNIVERSE + TACTICAL`，默认 25 + 4 = 29 只，与收盘调入、`WATCH` 报价池一致）。逐只过滤：`chg_pct >= 门槛`（默认 3.5%）、`vol_ratio >= 门槛`（默认 1.5）、`现价 >= 当日最高 * 0.985`；已在持仓、当日已卖出的跳过。
4. **大盘走弱时收紧**：上证涨跌幅 `<= -0.8` 时，量比门槛升到 `2.5`、涨幅门槛 ×`1.6`（即 5.6%），且**缺量比（新浪降级）时不追**。
5. 按 `(-涨幅, -量比)` 排序，取前 `max_add_per_poll` 只；每只额度 `min(room, cash) / 只数`，再被 `总资产 * 单只上限` 截断。

## 6. 时间与节拍

| 参数 | 默认 | 来源 |
|---|---|---|
| 交易时段 | 09:30–11:30、13:00–15:00 | `config.sessions` → `intraday.TRADING_SESSIONS` |
| 周末 | 硬编码为非交易日 | `intraday.in_trading_session()` 里 `now.weekday() >= 5` |
| 交易时段轮询 | 10s | `schedule.session_poll_s` → `live_monitor.SESSION_POLL_S` |
| 闲时轮询 | 60s | `schedule.idle_poll_s` → `live_monitor.IDLE_POLL_S` |
| 保险线轮询 | 300s | `schedule.intraday_poll_s` → `intraday_monitor.POLL_INTERVAL` |
| 看门狗间隔 | 60s | `schedule.watchdog_interval_s` → `simstock_watchdog.WATCHDOG_INTERVAL` |
| 事件去重窗口 | 600s | `schedule.event_cooldown_s` → `live_monitor.EVENT_COOLDOWN_S` |
| 前端刷新 | 15s | `dashboard.html` 的 `POLL_MS = 15000`（**前端常量，不是配置**） |

节拍全部在模块导入时从 `CFG` 读成常量，所以改 `config.json` 后**必须重启对应进程**才生效（见 `TROUBLESHOOTING.md` §10）。唯一不受 `config.json` 影响的是前端 15 秒刷新——那是 `dashboard.html` 里的 `POLL_MS`，要改得动前端。

**已知的硬编码 / 未使用项**（读代码时会遇到，不是文档写错）：

| 项 | 现状 | 影响 |
|---|---|---|
| `runner.py` 收盘买入门槛 | 已改为读 `config.close`：`buy_min_chg_pct` / `buy_min_vol_ratio` / `buy_min_breadth_ratio` | 三个都能在 `config.json` 调；`buy_min_breadth_ratio` 是弱市闸门，设 0 关闭 |
| `reasoning.py` 的落盘目录 | 已走 `CFG.reasoning_path` / `CFG.data_dir`（`BASE = str(CFG.home)`） | 与 `SIMSTOCK_HOME` 一致，旧版「固定落代码目录」的问题已不存在 |
| `schedule.news_interval_s` | 读进 `live_monitor.NEWS_INTERVAL_S`，但**没有任何代码使用** | 当前没有资讯/新闻模块，改它没有效果 |
| `currency` | 在 `DEFAULTS` 里，**没有代码读取** | 纯占位，改它没有效果 |
| `dashboard.html` 的 `POLL_MS` | 前端常量 15000 | 要改刷新频率得改前端，不是配置 |

## 7. `dashboard.json` schema

`snapshot.build()` 生成，写在仓库根目录（`config.dashboard_path`）。前端 `dashboard.html` 只认这份结构，**改字段必须同步改前端**。所有数值已按口径取整（金额 2 位、价格 3 位、百分比 2~3 位），涨跌颜色由前端决定。

| 键 | 类型 | 说明 |
|---|---|---|
| `updated` | string | 生成时间 `YYYY-MM-DD HH:MM:SS`；前端顶部「更新于 …」，也是判断「数据没更新」的唯一依据 |
| `market` | object | 键为 `sh000001`/`sz399001`/`sz399006`，值为 `{name, price, chg_pct}`；取不到时为空对象 |
| `account.total` | number | 总资产 = `cash + market_value` |
| `account.cash` | number | 可用现金 |
| `account.market_value` | number | 持仓市值 |
| `account.initial` | number | 初始资金（卡片副标题「初始 …」） |
| `account.cum_pnl` / `cum_pct` | number | 累计盈亏 / 累计收益率（对初始资金） |
| `account.day_pnl` / `day_pct` | number | 今日盈亏 / 今日收益率（对**上一交易日结算**） |
| `account.position_pct` | number | 仓位占比 = 市值 / 总资产 × 100 |
| `account.n_positions` | number | 持仓只数 |
| `positions[]` | array | 每项 `{code, name, shares, cost, price, pnl_pct, pnl_amt, value, weight, tod_high}`，按 `value` 降序 |
| `trades_today[]` | array | 当日成交 `{date, time, code, name, side, shares, price, amount, note}` |
| `all_trades[]` | array | 最近 100 笔，**最新在上** |
| `events[]` | array | 最近 40 条事件 `{time, code, name, text, kind}`，最新在上；`kind` 为 `move` / `volume` / `signal` |
| `nav[]` | array | 最近 60 个交易日 `{date, total, day_pnl}`，**按日期升序**（画曲线用） |
| `watch[]` | array | 自选池中**非持仓**的标的 `{code, name, price, chg_pct}` |
| `notes` | string | 固定文案「纯模拟盘，非投资建议」，前端右下角展示 |

字段缺失时前端不报错而是显示 `--`（`n()`/`pct()`/`ratio()` 都做了空值保护），所以 `null` 是合法值：`chg_pct` 为 `null` 表示「零价防护生效，涨跌幅无意义」。

## 8. 留痕：三份日志的分工

| 文件 | 写入者 | 内容 | 用途 |
|---|---|---|---|
| `data/journal_YYYY-MM-DD.jsonl` | `intraday.log_journal` / `runner` | 每笔成交的 `ts/code/side/price/reason/pnl_pct`（`reason` ∈ `intraday_stop`/`trail_tp`/`breakout`/`close_weak`/`close_strong`） | 当日复盘、日报「今日成交」的原始来源 |
| `data/reasoning.jsonl` | `reasoning.record` | `ts/kind/title/detail/facts/action/action_type`，`facts` 是**当时看到的事实** | 「为什么这么做」的审计线，禁止事后美化 |
| `data/worklog.jsonl` | `reasoning.log_work` | 一行一句的成交流水文本 | 快速 `grep` 查某只票的历史动作 |
| `data/events.jsonl` | `snapshot.emit_event` | 价量异动事件，滚动保留最近 500 条 | 看板「事件流」面板 |

`reasoning.record` 的 `facts` 是列表 `[(标签, 值), ...]`——写日志时只能填「当时可见的数字」，不能填事后才知道的结果。这条约定比字段本身重要。

## 9. 故障排查入口

按「先看进程、再看节拍、再看数据、最后看账本」的顺序：

| 症状 | 先看哪里 |
|---|---|
| 页面打不开 | `curl -sI http://127.0.0.1:8131/dashboard.html`；`lsof -nP -iTCP:8131 -sTCP:LISTEN`；`data/watchdog.out.log`（端口以 `config.json` 的 `port` 为准） |
| 页面能开但数字不动 | `dashboard.json` 的 `updated` 字段；`live_monitor.pid` 是否指活进程；`data/watchdog.out.log` |
| 该成交没成交 | `intraday.in_trading_session()` 的时段判断；`data/journal_*.jsonl` 是否有 `reason`；阈值是否被 `config.json` 覆盖 |
| 重复成交 / 卖穿了 | `data/portfolio.json.lock` 是否存在；nfs 挂载上 `flock` 是否真的生效（见 `TROUBLESHOOTING.md`） |
| 数字对不上 | 用 `daily` 里 `prev_total` 反算；`data/nav_history.csv` 是否被手工改过 |
| 启动即退出 | 终端里的 `[singleton] 已有 xxx 监控在运行` —— 旧进程没死，`data/<tag>.pid` 指着活进程 |

完整症状清单与处理命令见 [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md)。

## 10. 改代码时的雷区

1. **不要在 `serve_dashboard.py` 里把 host 改成 `0.0.0.0`**。看板没有任何鉴权，暴露到局域网等于把账户数据公开。要远程看请用 SSH 端口转发（`ssh -L 8131:127.0.0.1:8131 user@host`）。
2. **不要在锁外写 `portfolio.json`**。任何新的成交路径都必须走 `with portfolio_lock(pf.path)`，并且进锁后 `pf.reload()`。
3. **不要用 `max(pf.daily)` 当日盈亏基准**，会变成「相对历史最高」的回撤。
4. **不要把 `tod_high` 改成建仓以来最高**，见 5.1。
5. **不要让 `get_quotes` 把零价当 0 用**，`chg_pct = None` 是契约，下游（突破加仓）依赖它跳过。
6. **改 `dashboard.json` 字段要同时改 `dashboard.html`**，前端不做 schema 校验，字段名写错只会静默显示 `--`。
7. **`fcntl` 是 POSIX 专属**，本项目不支持 Windows 部署（`docs/INSTALL.md` 只覆盖 macOS 与 Linux）。
