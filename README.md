# simstock · A 股纯模拟盘（paper trading）

[![CI](https://github.com/co10rway/simstock/actions/workflows/ci.yml/badge.svg)](https://github.com/co10rway/simstock/actions/workflows/ci.yml) ![访客数](https://visitor-badge.laobi.icu/badge?page_id=co10rway.simstock&left_text=visitors&left_color=%23595959&right_color=%231283c3&logo=github) ![Stars](https://img.shields.io/github/stars/co10rway/simstock?style=for-the-badge&logo=github&logoColor=white&color=yellow)


一句话：**在你自己电脑上跑一套 A 股自动交易与风控系统，初始资金 100 万，全部是模拟撮合——不接券商、不下真实订单、不产生任何真实资金流动。**

> ## ⚠️ 免责声明
>
> - 本项目是**纯模拟盘（paper trading）**：所有成交都写进本地 JSON 账本，**没有接任何券商接口，不会下真实订单**，不需要也没有资金账户。
> - **不是投资建议，不是量化策略推荐，不保证任何收益**。策略门槛（止损 -4.2%、突破 +3.5% 等）只是这个模拟器的规则参数，不代表它们在真实市场中有效。
> - 模拟撮合**按行情快照价成交**，不计滑点、不计流动性冲击、不计涨跌停无法成交、不计停牌与集合竞价的撮合细则。所以**这套模拟盘跑出来的收益数字必然比真实交易乐观**。
> - 行情来自公开 HTTP 接口（腾讯 / 新浪），可能延迟、限流或缺字段；据此产生的任何决策与后果由使用者自负。
> - 用之前请自己读一遍代码。它的定位是「一个能长期无人值守跑下去、每笔决策都能复盘的风控练习台」。

---

## 给 AI agent 的一句话部署

这个项目是**为 agent 部署而设计**的。你不需要读代码、不需要一步步跟着装——一句话就够：

> 从 https://github.com/co10rway/simstock.git 部署 simstock，按 AGENTS.md 执行

不用附参数、不用列步骤、不用交代要建哪些定时任务：默认值、8 个任务、验证与汇报要求全在
[`AGENTS.md`](AGENTS.md) 里，agent 自己读自己做完。换端口/换资金/换目录时也只是同一句话加一项，
见 [`docs/AGENT_PROMPT.md`](docs/AGENT_PROMPT.md)。

agent 会读仓库根目录的 [`AGENTS.md`](AGENTS.md)，然后自己完成：

| agent 做的事 | 依据 |
|---|---|
| 探测 python（≥3.8）、装 `requests`、生成 `config.json` | `AGENTS.md` §2.3 / `scripts/deploy.sh` |
| 初始化账户（`data/portfolio.json`，初始 100 万现金、0 持仓） | `scripts/bootstrap.py` |
| 注册自启服务（macOS launchd `com.simstock.watchdog` / Linux systemd user unit） | `scripts/install_service.sh` |
| 用**自己的 schedule 工具**创建全部 8 个定时任务（读 `tasks.json` 的 `rrule`，时区 `Asia/Shanghai`；命令里换成解释器绝对路径 + `cd 部署目录`） | [`tasks.json`](tasks.json) / `AGENTS.md` §3 |
| 验证（看板 HTTP 200 + `health_check.py` 退出码 0）并汇报部署路径、看板 URL、日志位置 | `AGENTS.md` §2.5 / §4 |

没有 schedule 工具的 agent 会退到 `bash scripts/deploy.sh --with-cron --yes`，把 `tasks.json` 的 cron 表达式写进你的 crontab（带 `# simstock-managed` 标记块，不碰你已有的条目）。

`AGENTS.md` 里还写明了 agent 的**硬性纪律**：不反问、不用 `sudo`、不改风控参数、不动 `data/`、绝不把看板暴露到公网、不谎报成功。

---

## 手动安装（三行）

```bash
git clone https://github.com/co10rway/simstock.git ~/simstock && cd ~/simstock
bash scripts/deploy.sh --yes
open http://127.0.0.1:8131/dashboard.html      # Linux 用 xdg-open
```

前提：Python 3.8+、`curl`。唯一第三方依赖是 `requests`（脚本会自动 `pip install --user`）。不需要数据库、Docker、Node。

详细参数、macOS/Linux 差别、`--with-cron` 的风险、卸载与无 systemd 的兜底：见 [`docs/INSTALL.md`](docs/INSTALL.md)。

---

## 看板

![看板](docs/screenshot.png)

> 上图是用仓库自带的 `dashboard.html` 搭配演示数据渲染的实际界面（**不是任何真实账户**）。看板零外部依赖、每 15 秒自动刷新。

看板是**单文件、零外部依赖**的静态页（没有 CDN、没有构建、没有前端框架），由标准库 `ThreadingHTTPServer` 提供服务，**只监听 `127.0.0.1`**：

| 项 | 值 |
|---|---|
| 地址 | `http://127.0.0.1:8131/dashboard.html` |
| 数据源 | 同目录下的 `dashboard.json`（每 15 秒 `fetch` 一次，`cache: 'no-store'`） |
| 面板 | 指数横条、8 张账户/绩效卡片（总资产、累计/今日盈亏、持仓市值、可用现金、仓位占比、**最大回撤**、**已实现盈亏+胜率**）、持仓（含浮盈金额与权重）、今日成交、历史成交、净值曲线、事件流、自选池 |
| 暴露面 | 仅回环地址。**刻意不监听 `0.0.0.0`**，账户数据不出本机；远程查看请用 `ssh -L 8131:127.0.0.1:8131 user@host` |

---

## 功能特性

只列真实实现，代码里没有的一律不写。

| 特性 | 实现要点 |
|---|---|
| **盘中高频风控（默认 10 秒一轮）** | `live_monitor.py` 在交易时段按 `config.schedule.session_poll_s`（默认 10 秒）跑一轮完整风控（不是几分钟一次的定时任务）；`intraday_monitor.py` 300 秒一轮作第二道保险线 |
| **T+1 撮合 + 真实费率** | 当日买入不可卖（`today_bought`）；100 股整手；买入佣金 0.025%（最低 5 元）；卖出加收印花税 0.05% |
| **两段式止损** | 浅区间 `-4.2% ~ -6%` 需**连续 60 秒**都在线下确认（`config.risk.stop_confirm_seconds`，按时间不按轮询次数），过滤插针；跌破 `-6%` **免确认**立即执行 |
| **移动止盈（锁盈）** | 浮盈 ≥ `+5%` 启动，自**当日最高**回撤 `2.5%` 卖出。基准用行情 `high` 字段（交易所口径）+ 跨日重置，不用建仓以来最高 |
| **放量突破加仓** | 涨幅 ≥ `3.5%` + 量比 ≥ `1.5` + 价格在当日最高 `98.5%` 以上；上证 ≤ `-0.8%` 走弱时量比门槛升到 `2.5`、涨幅门槛 ×`1.6`，且缺量比不追 |
| **仓位硬约束** | 总仓位 ≤ `65%`、单只 ≤ `9%`、最多 10 只、单轮最多加 2 只、单日最多加 3 只 |
| **内网零依赖看板** | 标准库 HTTP 服务 + 单文件前端，无 CDN、无框架、无鉴权需求（因为只在本机） |
| **崩溃自愈看门狗** | `simstock_watchdog.py` 每 60 秒确认三个服务存活并拉起；macOS 用 launchd（`com.simstock.watchdog`）、Linux 用 systemd user unit |
| **并发安全** | `portfolio_lock()` 用 `fcntl.flock` 把「读盘 → 决策 → 写盘」整段串行化，两个监控进程不会重复卖同一持仓 |
| **决策留痕** | 每笔成交写 `data/journal_*.jsonl`（含 `reason`）；每次决策写 `data/reasoning.jsonl`（含「当时看到的事实」`facts` 与据此的 `action`） |
| **日报 / 周报** | `daily_digest.py` 收盘调仓 + 日结 + `reports/report_YYYY-MM-DD.md`（含规则化复盘）；`daily_ops.py weekly` 生成周度复盘 |
| **绩效速览（回撤 / 已实现盈亏）** | `metrics.py` 统一口径：按每日结算净值算**历史最大回撤**（峰值→谷底）与**当前回撤**；已实现盈亏只统计带 `realized_pnl` 的卖出（12-25 起记录），给胜率与盈亏比。看板两张卡片（最大回撤、已实现盈亏）＋ 看板今日/历史成交与日报「今日成交」的「已实现盈亏」列（买入/旧记录显示 `—`）＋ 日报「账户概览」回撤行 ＋ 周报「绩效指标」一节；没有记录时显示 `--` / 如实写「暂无」，不补造 |
| **零价防护** | 盘前/停牌现价为 0 时退回昨收、涨跌幅置 `null`，避免算出 -100% 触发全仓止损 |
| **行情自动降级** | 腾讯 `qt.gtimg.cn` 主源 → 新浪 `hq.sinajs.cn`（带 Referer）自动切换；批量打包请求（50 只/次），不做 N+1 |
| **大盘广度** | 东方财富全 A 逐页取涨跌幅（约 56 页，3 线程 + 退避），给出涨/跌/平、涨跌停、涨跌超 3% 家数与全市场中位数；结果缓存 30 分钟并落盘 `data/breadth_latest.json`，接口被限流时用最近快照并标注时间，绝不把过期数据当当天讲 |
| **财经快讯** | 新浪 7x24 全球财经快讯（`zhibo_id=152`）——无需签名/cookie，时间戳真实；按 A 股相关关键词优先、其余按时间补齐，盘前列 6 条、日结列 5 条；抓不到就用落盘快照并标注过期，绝不阻断日结 |
| **AI agent 可部署** | `AGENTS.md` + `tasks.json`（同时给 cron 与 RFC5545 rrule）+ `scripts/deploy.sh`（幂等、非交互） |

**没有的东西**（避免误解）：没有回测引擎、没有券商对接、没有机器学习选股、没有多账户、没有做空/融资、没有分钟级 K 线入库、没有公网部署方案。

---

## 项目热度

<p align="center">
  <a href="https://star-history.com/#co10rway/simstock&Date">
    <img src="https://api.star-history.com/svg?repos=co10rway/simstock&type=Date&theme=dark" alt="simstock Star 历史" width="640">
  </a>
</p>

> 访客数与 Star 曲线由第三方服务渲染（visitor-badge / star-history）；它们只统计本 README 页面的访问和仓库 Star，与程序本体的本地运行数据无关。

---

## 快速开始

```bash
cd ~/simstock

# 看一眼配置是否被正确读到（含端口、资金、自选池只数）
python3 -c "from config import CFG; import json; print(json.dumps(CFG.summary(), ensure_ascii=False, indent=2))"

# 系统自检（退出码 0 = 全通过）
python3 health_check.py; echo "exit=$?"

# 立刻生成第一份看板数据
python3 intraday_monitor.py --once

# 打印一次盘中快照（终端里的表格）
python3 intraday_monitor.py --snap
```

账户初始化后是**满现金、0 持仓**——要等盘中行情触发门槛（或收盘调仓）才会开始买入。想立刻看到成交，得等到交易时段；非交易时段不会有任何买卖动作。

---

## 配置说明

配置优先级：**环境变量 > `config.json` > 内置默认值**（`config.py` 的 `DEFAULTS`）。

`deploy.sh` 生成的 `config.json` 只写 5 个键（`host` / `port` / `timezone` / `initial_capital` / `universe_file`），其余全部走默认值。**要调风控参数，就照 [`config.example.json`](config.example.json) 把对应段补进 `config.json`**，改完必须重启进程才生效。

### 主要字段

| 字段 | 默认 | 说明 |
|---|---|---|
| `host` | `127.0.0.1` | 看板监听地址。**不要改成 `0.0.0.0`** |
| `port` | `8131` | 看板端口（`serve_dashboard`、`health_check`、看门狗端口探测都读它） |
| `initial_capital` | `1000000` | 初始模拟资金（CNY） |
| `universe_file` | `universes/default.json` | 自选池文件，25 核心 + 4 战术 |
| `fees.commission_rate` | `0.00025` | 佣金 0.025% |
| `fees.commission_min` | `5.0` | 单笔最低佣金 5 元 |
| `fees.stamp_tax_rate` | `0.0005` | 印花税 0.05%，**仅卖出** |
| `fees.lot` | `100` | 整手股数 |
| `risk.intraday_stop_pct` | `0.042` | 盘中硬止损线 -4.2% |
| `risk.hard_stop_pct` | `0.06` | 深度止损 -6%，免确认 |
| `risk.stop_confirm_seconds` | `60` | 浅止损区间需要的连续确认秒数 |
| ~~`risk.stop_confirm_polls`~~ | `2` | 已废弃，仅兼容读取 |
| `risk.trail_trigger_pct` | `0.05` | 移动止盈启动线（浮盈 +5%） |
| `risk.trail_pullback_pct` | `0.025` | 自当日最高回撤 2.5% 锁盈 |
| `risk.max_positions` | `10` | 最多持仓只数 |
| `risk.max_position_pct` | `0.65` | 总仓位硬上限 |
| `risk.single_max_pct` | `0.09` | 单只最大占比 |
| `risk.max_add_per_poll` | `2` | 单轮最多加仓只数 |
| `risk.max_add_daily` | `3` | 单日最多加仓只数 |
| `breakout.move_pct` | `0.035` | 突破加仓的涨幅门槛 |
| `breakout.vol_ratio` | `1.5` | 突破加仓的量比门槛 |
| `breakout.weak_market_chg` | `-0.8` | 上证 ≤ 该值视为走弱 |
| `breakout.weak_vol_ratio` | `2.5` | 走弱日量比门槛 |
| `breakout.weak_move_mult` | `1.6` | 走弱日涨幅门槛倍数 |
| `close.weak_underperf` | `2.0` | 收盘调出：跑输指数超过该百分点视为弱势 |
| `close.sell_weak_min_loss` | `-0.01` | 收盘调出：浮亏超过 1% 才砍 |
| `close.buy_top_n` | `2` | 收盘最多新开几只 |
| `close.buy_min_breadth_ratio` | `0.8` | 弱市闸门：全A涨跌比低于该值，收盘不再新开仓（设 0 关闭） |
| `schedule.session_poll_s` | `10` | 交易时段轮询间隔 |
| `schedule.idle_poll_s` | `60` | 非交易时段轮询间隔 |
| `schedule.intraday_poll_s` | `300` | 保险线轮询间隔 |
| `schedule.watchdog_interval_s` | `60` | 看门狗巡检间隔 |
| `schedule.event_cooldown_s` | `600` | 同类事件去重窗口 |
| `sessions` | `[["09:30","11:30"],["13:00","15:00"]]` | 交易时段（周末视为非交易日） |

### 环境变量（可覆盖对应字段）

| 变量 | 覆盖 |
|---|---|
| `SIMSTOCK_HOME` | 部署目录（默认 = 代码所在目录） |
| `SIMSTOCK_PORT` | `port` |
| `SIMSTOCK_HOST` | `host` |
| `SIMSTOCK_CAPITAL` | `initial_capital` |
| `SIMSTOCK_UNIVERSE` | `universe_file` |

自选池改成自己的：复制一份 `universes/default.json`，改 `core`/`tactical` 两个数组（代码写 6 位数字），把 `config.json` 的 `universe_file` 指过去，重启服务。

---

## 定时任务

清单在 [`tasks.json`](tasks.json)，8 个任务**同时给了 cron 表达式和 RFC5545 rrule**，表达同一组时点。用 agent 的 schedule 工具就取 `rrule`（已带 `TZID=Asia/Shanghai`），用系统 cron 就取 `cron`——**选一种，别重复创建**。

| id | 时间（Asia/Shanghai） | 命令 | 作用 |
|---|---|---|---|
| `premarket` | 09:15 工作日 | `python3 daily_ops.py premarket` | 盘前早报 `premarket_latest.md` |
| `intraday_1005` | 10:05 | `python3 intraday_monitor.py --once` | 显式检查点（跑一轮风控） |
| `intraday_1030` | 10:30 | 同上 | 同上 |
| `intraday_1330` | 13:30 | 同上 | 同上 |
| `intraday_1400` | 14:00 | 同上 | 同上 |
| `intraday_1430` | 14:30 | 同上 | 同上 |
| `digest` | 15:35 | `python3 daily_digest.py` | 收盘调仓 → 日结 → 日报 |
| `weekly` | 周六 10:00 | `python3 daily_ops.py weekly` | 周度复盘 `weekly_latest.md` |

> **盘中这 5 个检查点只是显式汇报点**，真正的高频风控节拍由常驻进程 `live_monitor` 承担（默认 10 秒一轮）——即使一个定时任务都没装，风控照跑。

写进系统 cron：

```bash
bash scripts/deploy.sh --with-cron --yes
crontab -l | grep -A12 simstock-managed      # 查看写入的块
```

它会写出带 `# simstock-managed begin/end` 标记的块（内含 `CRON_TZ` 与 `PATH`），只删自己块内的行，不动你其它条目。注意部分 cron 实现不认 `CRON_TZ` 会静默按系统时区跑（见 [`docs/INSTALL.md`](docs/INSTALL.md) §5.3）。

---

## 运维命令

```bash
cd ~/simstock

# 自检（进程 / 看板 200 / dashboard.json 字段 / 账目一致性 / 无重复卖出 / 整手）
python3 health_check.py; echo "exit=$?"

# 跑一轮盘中风控（一次性，供定时任务或手工调用）
python3 intraday_monitor.py --once

# 终端里打印一次盘中快照
python3 intraday_monitor.py --snap

# 收盘调仓 + 日结 + 日报（只应由 15:35 定时任务触发；盘中别反复跑）
python3 daily_digest.py

# 盘前早报 / 周度复盘
python3 daily_ops.py premarket
python3 daily_ops.py weekly

# 只做收盘调仓，不结算
python3 runner.py

# 备份：立即打一份快照 / 查看已有备份 / 解包恢复
python3 backup.py
python3 backup.py --list
python3 backup.py --restore ~/simstock-backup/simstock_20260101_153500.tar.gz /tmp/restore

# 看板与服务状态
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8131/dashboard.html
lsof -nP -iTCP:8131 -sTCP:LISTEN

# 服务状态（按平台）
launchctl print "gui/$(id -u)/com.simstock.watchdog" | head -10
systemctl --user status simstock-watchdog.service --no-pager

# 改完 config.json 后重启（没有 --restart 参数，用系统服务管理器）
launchctl kickstart -k "gui/$(id -u)/com.simstock.watchdog"
systemctl --user restart simstock-watchdog.service

# 卸载（默认保留 data/ 与 reports/）
bash scripts/uninstall.sh --home ~/simstock
```

日志与数据都在 `data/`，按症状排障见 [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md)。

---

## 备份与恢复

`daily_digest.py` 在日结落盘后自动调用 `backup.py` 打一份快照。

- **位置**：默认 `~/simstock-backup/`，可用 `config.json` 的 `backup.dir` 改。
  刻意放在部署目录**之外**——代码和账本住在同一个可被一键清空的目录里，
  备份也放里面就会跟着一起没，那份备份就失去意义了。
- **保留**：最近 30 份（`backup.keep`），自动清理最旧的。
- **校验**：打完立刻用 `tarfile` 回读条目数，不一致就报错并删掉坏文件。
  损坏的备份比没有备份更危险，因为它会让人以为有备份。
- **内容**：`data/`、`reports/` 与全部代码（排除 `__pycache__`、`.pyc`、`.tmp`、`.lock`）。
- **失败不影响日结**：备份异常只打印警告，账本此时已经写完。

恢复不是原地覆盖，而是解到指定目录供你核对：

```bash
python3 backup.py --restore ~/simstock-backup/simstock_20260101_153500.tar.gz /tmp/restore
# 核对 /tmp/restore/simstock/data/portfolio.json 的 cash
#   与 nav_history.csv 末行的 total 是否一致
```

要关掉备份：`config.json` 中 `"backup": {"enabled": false}`（不建议）。

---

## 目录结构

```
simstock/
├── config.py                 ← 配置加载（环境变量 > config.json > DEFAULTS）
├── config.example.json       ← 全字段示例（含 risk/breakout/close/schedule）
├── data_fetch.py             ← 行情：腾讯主源 → 新浪降级；零价防护；批量 50 只/请求
├── portfolio.py              ← 账本、费用、T+1、日结、flock 并发锁
├── intraday.py               ← 盘中风控与突破加仓（高频风控节拍的核心）
├── runner.py                 ← 收盘调仓
├── snapshot.py               ← 生成 dashboard.json、事件流
├── reasoning.py              ← 决策留痕（reasoning.jsonl / worklog.jsonl）
├── live_monitor.py           ← 常驻：交易时段 30s、闲时 60s
├── intraday_monitor.py       ← 常驻/一次性：300s 保险线；--once / --snap
├── serve_dashboard.py        ← 看板静态服务（127.0.0.1，标准库）
├── simstock_watchdog.py      ← 看门狗（60s 巡检，拉起三个服务）
├── health_check.py           ← 系统自检（退出码 0/1）
├── daily_digest.py           ← 15:35 收盘调仓 + 日结 + 日报
├── daily_ops.py              ← premarket / weekly
├── dashboard.html            ← 看板前端（零外部依赖，15s 轮询）
├── universe.py               ← 自选池兼容层（读 config）
├── universes/default.json    ← 自选池：25 核心 + 4 战术
├── tasks.json                ← 8 个定时任务（cron + rrule）
├── AGENTS.md                 ← 给 AI agent 的部署协议
├── scripts/
│   ├── deploy.sh             ← 一键部署（幂等、非交互、7 步）
│   ├── bootstrap.py          ← 账户初始化
│   ├── install_service.sh    ← launchd / systemd 注册与卸载
│   └── uninstall.sh          ← 停服 + 清 cron + 可选清数据
├── docs/                     ← INSTALL / ARCHITECTURE / TROUBLESHOOTING
├── data/                     ← ★ 账本与日志（卸载默认保留）
│   ├── portfolio.json        ← 唯一真相：现金/持仓/成交/逐日结算
│   ├── portfolio.json.lock   ← flock 锁文件
│   ├── nav_history.csv       ← 逐日净值
│   ├── journal_*.jsonl       ← 当日成交（含 reason）
│   ├── reasoning.jsonl       ← 决策留痕
│   ├── worklog.jsonl         ← 成交流水
│   ├── events.jsonl          ← 事件流（滚动 500 条）
│   └── watchdog.out.log / .err.log
├── reports/                  ← 日报
├── premarket_latest.md       ← 盘前早报
├── weekly_latest.md          ← 周度复盘
└── dashboard.json            ← 看板数据（可删，会重建）
```

更细的进程模型、数据流、flock 与日结口径、JSON schema：见 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)。

---

## 两个设计上的坑（这个项目最值得读的部分）

这两条都是**真实踩过并修掉**的，写在 [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) §5 里有完整推理。

**1）移动止盈的基准必须是「当日最高」，不是「建仓以来最高」。**
历史高点残留会让回撤基准被系统性高估。真实案例：账本里某只票残留 `tod_high = 159.97`，而当日真实最高只有 `155.00`；浮盈一过 `+5%`，`159.97/155.00 - 1 ≈ 3.2% ≥ 2.5%`，「假回撤」立刻成立，持仓被提前踢出。
修法：按 `last_date` **跨日重置** `tod_high`，并采用行情 `high` 字段（交易所口径），采样价只作补充。

**2）止损不能「穿透即卖」，否则会被插针洗出去。**
修法：浅止损区间 `-4.2% ~ -6%` 要求**连续 60 秒都在线下**（`stop_confirm_seconds`，按时间确认、与轮询频率解耦），深度跌破 `-6%` 免确认立即执行。
由此得出的结论：**精度来自基准正确，不是来自更高的轮询频率。** 把轮询间隔压到 3 秒也补不回两次轮询之间的冲高；基准取对了，10 秒一轮就够。

---

## 常见问题

| 问题 | 回答 |
|---|---|
| 盘前打开看板，涨跌幅全是 `0.00%` 或 `--`，是不是坏了？ | 正常。盘前/停牌行情源回报的现价是 0，**零价防护**会退回昨收并把涨跌幅置 `null`（`--`）。真用 0 当现价会算出 -100% 并触发全仓止损。开盘后第一轮轮询就有真实价格。 |
| 账户数字和日报里的累计值对不上？ | 口径不同：`day_pnl` 的基准是**紧邻上一交易日**的结算总资产，`cum_pnl` 的基准是初始资金。两者本来就不该相等。 |
| 同一持仓会不会被卖两次？ | 不会。`fcntl.flock` 把「读盘→决策→写盘」整段串行化，卖之前还会 `reload()` 再确认持仓在。`health_check.py` 会检查「无同日同标的重复卖出」。 |
| 能接实盘吗？ | 不能，也不打算做。没有券商接口、没有下单通道、没有资金账户。 |
| 有回测吗？ | 没有回测引擎。想验证参数请自己写脚本回放历史数据——本项目的定位是**真实行情驱动、模拟撮合、逐笔留痕**，不是研究框架。 |
| Windows 能跑吗？ | 不能。依赖 `fcntl.flock` 与 POSIX 的 pid/launchd/systemd 语义。 |
| 能放到服务器上，从外网看吗？ | 看板只监听 `127.0.0.1`。要远程看用 `ssh -L 8131:127.0.0.1:8131 user@host`，**不要**改成 `0.0.0.0`（它没有鉴权）。 |
| 怎么改风控参数？ | 照 `config.example.json` 把 `risk`/`breakout` 段写进 `config.json`，然后**重启服务**（配置在进程启动时读一次）。步骤见 [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) §10。 |
| 想换股票池？ | 复制 `universes/default.json` 改 `core`/`tactical`，把 `universe_file` 指过去，重启。 |
| 能给同一个用户装两份吗？ | 能装，但**只有一份能开机自启**：launchd label `com.simstock.watchdog` 与 systemd unit `simstock-watchdog.service` 每用户全局唯一。换目录请先 `bash scripts/uninstall.sh --home <旧目录>` 再装新的（`uninstall.sh` 有归属守卫，不会拆掉别的目录的服务）。 |
| 数据在哪？备份哪个文件？ | `data/portfolio.json` 是唯一真相（含持仓、成交、逐日结算）。备份它就够，`dashboard.json` 是可重建的派生视图。 |
| 收益能保证吗？ | 不能。这是模拟盘，策略门槛只是规则参数；且模拟撮合不计滑点与流动性冲击，结果必然比真实交易乐观。 |

---

## 文档

| 文件 | 内容 |
|---|---|
| [`docs/INSTALL.md`](docs/INSTALL.md) | 详细安装：前置要求、`deploy.sh` 全参数表、`--with-cron` 的风险、验证、卸载、无 systemd 的兜底 |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | 进程模型、数据流、flock、日结口径、`dashboard.json` schema、`tod_high` 与两段止损的设计推理 |
| [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) | 按症状排障：看板打不开/不更新、盘前全 0、行情取不到、数字对不上、重复成交、launchd/systemd/cron、日志位置 |
| [`AGENTS.md`](AGENTS.md) | 给 AI agent 的部署协议（一句话触发器 → 部署 → 定时任务 → 验证 → 汇报） |
| [`docs/AGENT_PROMPT.md`](docs/AGENT_PROMPT.md) | **一句话部署**：常复制的那句 + 换端口/换目录/卸载等变体；细节都在 `AGENTS.md` |

---

## 许可

MIT，见 [`LICENSE`](LICENSE)。

---

> **再声明一次**：纯模拟盘，不接券商，不下真实订单，不是投资建议。用它练习纪律可以，别拿它的数字当业绩。
