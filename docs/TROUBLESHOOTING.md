# 故障排查手册

> 按症状查。每条都是「现象 → 原因 → 处理命令」。
> 下面所有命令里的 `$SIMSTOCK_HOME` 指部署目录，先设一次：

```bash
export SIMSTOCK_HOME="$HOME/simstock"      # 换成你的实际部署路径
# 不确定在哪时：看 launchd/systemd 里写的是哪个路径
launchctl print "gui/$(id -u)/com.simstock.watchdog" 2>/dev/null | grep -m1 workingDirectory
systemctl --user cat simstock-watchdog.service 2>/dev/null | grep -m1 WorkingDirectory
```

一条命令看全局状态，先跑它再往下查：

```bash
cd "$SIMSTOCK_HOME" && python3 health_check.py; echo "exit=$?"
```

退出码 `0` 全通过；`1` 说明下面某一项 ✗，`✗` 那一行就是入口。

> **判据只有一个：看板 `HTTP 200`。**
> `deploy.sh` 第 6 步只以「30 秒内 `http://127.0.0.1:<port>/dashboard.html` 返回 200」判定部署成功；
> `health_check.py` 的退出码是**软判据**——全新账户在首轮行情返回前必然报「pid 不存在 / `dashboard.json` 不存在」，
> 那不算失败。所以：**200 拿不到 = 真故障（往下看 §1）；200 拿到了但 `health_check` 在 90 秒后仍失败 = 按对应条目排查**。

---

## 1. 看板打不开

### 1.1 端口没人监听（curl 返回 `000`）

**现象**：浏览器 `连接被拒绝`；`curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8131/dashboard.html` 打印 `000`。

**原因**：`serve_dashboard.py` 没在跑。看门狗按「TCP 能不能连上 `config.host:config.port`」判断它活着，连不上就会每 60 秒重拉一次——所以先确认看门狗本身在不在。

**处理**：

```bash
# 1) 看门狗活着吗
launchctl print "gui/$(id -u)/com.simstock.watchdog" | head -5     # macOS
systemctl --user status simstock-watchdog.service --no-pager       # Linux

# 2) 手动前台起一次，把真实报错打出来
cd "$SIMSTOCK_HOME" && python3 serve_dashboard.py

# 3) 后台兜底（没有 launchd/systemd 时）
nohup python3 "$SIMSTOCK_HOME/serve_dashboard.py" >> "$SIMSTOCK_HOME/data/dash.out.log" 2>&1 &
```

### 1.2 端口被别的进程占了

**现象**：`serve_dashboard.py` 前台启动立刻退出，stderr 里 `OSError: [Errno 48] Address already in use`；看门狗日志里反复出现「检测到 serve_dashboard 未运行，正在重启」；`curl` 该端口可能返回 **404 或别的服务的页面**（因为监听者是别人）。

**关键区分**：端口「能连上」不等于「看板在跑」。判断方法——

```bash
# 返回 200 且页面是看板 → 正常
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8131/dashboard.html
# 返回 404/其他页面 → 占用者是别的程序，你的 serve_dashboard 已经 Bind 失败
lsof -nP -iTCP:8131 -sTCP:LISTEN        # 看 COMMAND 是不是 python3 … serve_dashboard.py
tail -n 20 "$SIMSTOCK_HOME/data/watchdog.err.log" | grep -i "Errno 48"
```

**原因**：8131 被占。可能是上一次的 `serve_dashboard.py` 没退干净，也可能是别的服务。

**处理**：

```bash
lsof -nP -iTCP:8131 -sTCP:LISTEN            # 看占用者 PID 与进程名
# 确认是本项目的旧进程再杀：
kill "$(lsof -ti tcp:8131)"
# 换端口：改 config.json 的 port，然后杀掉旧进程让看门狗按新端口重拉
python3 - "$SIMSTOCK_HOME/config.json" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
d = json.loads(p.read_text()); d["port"] = 8132
p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n")
PY
```

> `port` 会通过 `config.py` 的 `SIMSTOCK_PORT` 环境变量 / `config.json` 传给 `serve_dashboard.py`、`health_check.py`、`simstock_watchdog.py` 三处，改一处即可全局生效；但**已经启动的旧进程不会自己改**，必须杀掉重拉（见 §10）。

### 1.3 打开是目录列表不是看板

**现象**：访问 `/` 看到 `dashboard.html`、`portfolio.py` 等文件列表。

**原因**：`serve_dashboard.py` 只是标准库 `SimpleHTTPRequestHandler` 静态服务，`/` 就是目录索引。这是设计如此，不是 bug。

**处理**：直接访问 `http://127.0.0.1:8131/dashboard.html`（部署脚本结束横幅里打印的就是这个 URL）。

---

## 2. 看板能打开，但数据不更新

**现象**：页面右上角「更新于 2026-12-15 09:31:07」一直不变；顶部状态条变成「数据未更新」。

**原因**：`dashboard.json` 靠 `live_monitor.py`（交易时段默认每 10 秒）和 `intraday_monitor.py`（每 300 秒）重建。两个进程都死了，或者都被「单例锁」挡在门外，文件就不会再写。前端每 15 秒 fetch 一次，读的是同一份旧文件，所以看起来「页面活着、数字冻住」。

**处理**：

```bash
# 1) 数据究竟多旧（这是唯一可信的时间戳）
python3 -c "import json;d=json.load(open('$SIMSTOCK_HOME/dashboard.json'));print(d['updated'])"

# 2) 账本时间戳交叉验证
ls -l "$SIMSTOCK_HOME/data/portfolio.json" "$SIMSTOCK_HOME/dashboard.json"

# 3) 两个监控进程的 pid 是否指向活进程
for t in live_monitor intraday_monitor; do
  p=$(cat "$SIMSTOCK_HOME/data/$t.pid" 2>/dev/null)
  kill -0 "$p" 2>/dev/null && echo "$t alive pid=$p" || echo "$t DEAD (pid file=$p)"
done

# 4) 看门狗有没有在重拉、拉起后为什么又没就绪
tail -n 30 "$SIMSTOCK_HOME/data/watchdog.out.log"
tail -n 30 "$SIMSTOCK_HOME/data/watchdog.err.log"

# 5) 手动跑一轮，看真实异常（这一步会把 stdout 直接打给你）
cd "$SIMSTOCK_HOME" && python3 intraday_monitor.py --once
```

如果第 5 步报 `[singleton] 已有 live_monitor 监控在运行 (pid N)，本实例退出。`，说明旧进程还活着——那就**不是**「死了」，而是「活着但不干活」，往下看 §2.1。

### 2.1 进程活着但不再写数据

**原因**：`live_monitor.py` 的主循环把每轮异常都 `print` 掉然后 `sleep`，不会退出；一旦某一轮之后行情源长期失败（网络断了、公司代理拦截），它会照常存活，但 `dashboard.json` 不再更新。

**处理**：

```bash
# 看它最近有没有打印异常（注意：子进程 stdout 被看门狗丢弃，见 §11）
ps -o pid,etime,command -p "$(cat "$SIMSTOCK_HOME/data/live_monitor.pid")"
# 强制重启这一个服务（看门狗 60 秒内会重拉）
kill "$(cat "$SIMSTOCK_HOME/data/live_monitor.pid")"
```

---

## 3. 盘前涨跌幅全是 0 或 `--`

**现象**：早上 9:15 打开看板，指数和自选池的涨跌幅显示 `0.00%` 或 `--`；`premarket_latest.md` 里写「上涨 0 / 下跌 0 / 平 29」。

**原因**：**这是零价防护的正常表现，不是 bug**。集合竞价前行情源回报的 `现价` 常常是 `0`（或等于昨收），`data_fetch` 的处理是：

```python
if not price:            # 盘前/停牌
    price = prev         # 退回昨收，避免用 0 算浮亏得出 -100%
    chg = None
    chg_pct = None       # None = 「无意义」，不是「0%」
```

如果真把 `0` 当现价用，任何持仓的浮亏都会算成 `-100%`，第一轮风控就会全仓止损。所以这里刻意选择「显示未知」。

**处理**：不用处理。开盘后（09:30 之后）第一轮轮询（默认 10 秒一轮）就会带上真实价格。想确认防护是否生效：

```bash
cd "$SIMSTOCK_HOME" && python3 -c "
from data_fetch import get_quotes
q = get_quotes(['600519'])[0]
print('price=', q['price'], 'prev=', q['prev_close'], 'chg_pct=', q['chg_pct'])
"
# chg_pct 为 None → 零价防护正在起作用（盘前正常）
# chg_pct 有数字 → 已经有真实成交价
```

> 盘前 `premarket_latest.md` 里那句「涨跌幅 0.00% 表示『尚无今日成交』，不代表平盘」就是这个意思，`daily_ops.py` 在检测到全部指数无有效涨跌幅时会自动加上这段说明。

---

## 4. 行情取不到 / 取到一半

**现象**：看板「自选池」空了、`dashboard.json` 的 `market` 是 `{}`、日志里没有任何成交。

**原因**，按概率排序：

1. **网络不通或需要代理**：`requests.get` 超时（`timeout=8`），腾讯源直接返回 `None`。
2. **源站限流**：`qt.gtimg.cn` 对高频请求会返回空内容或非 GBK 内容。
3. **新浪降级生效但字段缺失**：新浪源没有 `vol_ratio`/`turnover`/`pe`，所以**降级期间突破加仓整体不触发**（判断不出量比）。这是刻意的保守取舍。

**处理**：

```bash
# 1) 直接问两个源
curl -s --max-time 8 "https://qt.gtimg.cn/q=sh600519" | iconv -f gbk -t utf8 | head -c 200
curl -s --max-time 8 -H "Referer: https://finance.sina.com.cn" "https://hq.sinajs.cn/list=sh600519" | iconv -f gbk -t utf8 | head -c 200

# 2) 走项目自己的封装，看降级到了哪个源
cd "$SIMSTOCK_HOME" && python3 -c "
from data_fetch import get_quotes
for q in get_quotes(['600519','000001']):
    print(q['code'], q['name'], q['price'], q['_src'], 'vol_ratio=', q.get('vol_ratio'))
"
# _src=tencent → 主源正常；_src=sina → 已降级（此时不会突破加仓）
```

如果是代理环境，给执行服务的进程补上 `HTTP_PROXY`/`HTTPS_PROXY`（launchd 的 plist 或 systemd 的 `Environment=` 里加），不要改代码。

---

## 5. 账户数字对不上

### 5.1 「今日盈亏」和昨天日报的累计值对不上

**原因**：口径不同，两者本来就不该相等。

| 字段 | 基准 | 位置 |
|---|---|---|
| `day_pnl` / `day_pct` | **紧邻上一交易日**的结算总资产（`prev_total`） | `portfolio.record_daily()`、`snapshot.build()` |
| `cum_pnl` / `cum_pct` | 初始资金 `initial_capital` | 同上 |

代码里是 `prev_dates = sorted(d for d in self.daily if d < date)` 取最后一天，**从来不用历史最高**。用 `max()` 会把「从高点回落」记成当日亏损。

**处理**：核对基准值，`prev_total` 已经存进账本：

```bash
cd "$SIMSTOCK_HOME" && python3 -c "
import json
d = json.load(open('data/portfolio.json'))['daily']
for k in sorted(d)[-3:]:
    r = d[k]
    print(k, 'total=', r['total'], 'prev_total=', r.get('prev_total'), 'day_pnl=', r['day_pnl'])
"
```

### 5.2 手改了 `data/portfolio.json` 之后数字更乱了

**原因**：账本是唯一真相，看板只是派生视图。改账本后 `dashboard.json` 要等下一轮轮询（≤60 秒）才刷新；`nav_history.csv` 里已经写过的历史行不会被自动重算。

**处理**：

```bash
cd "$SIMSTOCK_HOME" && python3 -c "from portfolio import Portfolio; from intraday import PORTFOLIO_PATH; p=Portfolio(PORTFOLIO_PATH); print(p.total_assets())"
# 让看板立刻反映新账本（会顺带跑一轮风控，注意：这是真实决策）
python3 intraday_monitor.py --once
rm -f "$SIMSTOCK_HOME/dashboard.json"   # 可选：强制重建（下一轮会重新生成）
```

> 改账本前先备份：`cp -a data/portfolio.json data/portfolio.json.bak.$(date +%s)`。

### 5.3 反复跑 `daily_digest.py` 会重复记账吗

不会。`record_daily()` 按日期键覆盖；`append_nav()` 写 `nav_history.csv` 时会先过滤掉同日行再重写。但**每一次跑都会重新执行一遍收盘调仓**，可能产生新的成交——所以别在盘中反复跑它。

---

## 6. 同一持仓被卖了两次 / 成交重复

**现象**：`data/journal_*.jsonl` 里同一 `code` 同一分钟出现两条 `SELL`；`health_check.py` 报 `✗ 无同日同标的重复卖出`。

**原因**（按顺序排查）：

1. **两个进程/两个目录在跑同一份账本**：`fcntl.flock` 只对**同一个文件**有效，跨目录、跨机器（NFS 上 flock 语义还常常不可靠）都不互斥。注意每用户**只有一个** launchd label / systemd unit，所以「装了两份自启服务」的典型表现不是重复成交，而是**只有一份在看护、另一份的进程死了没人管**（见 §12 最后一行）。
2. **`data/*.pid` 被删过**：单例锁失效，起了两份 `live_monitor`。
3. **文件系统不支持 flock**（部分网络盘、FAT/exFAT）。

**处理**：

```bash
# 1) 有几个 live_monitor 在跑
pgrep -af "live_monitor.py"
pgrep -af "intraday_monitor.py"

# 2) pid 文件与实际进程一一对应吗
for t in live_monitor intraday_monitor; do echo "$t: $(cat "$SIMSTOCK_HOME/data/$t.pid" 2>/dev/null)"; done

# 3) 锁文件是否在（存在即说明代码路径用了锁）
ls -l "$SIMSTOCK_HOME/data/portfolio.json.lock"

# 4) 只留一份：杀掉多余的
pkill -f "live_monitor.py" ; # 看门狗 60 秒内重拉一份
```

确认代码侧的防护是三层叠加的，正常情况下不该发生：整段 `portfolio_lock()` 包住「读盘→决策→写盘」；每次卖出前 `pf.reload()` 并重新确认持仓还在；`available_shares()` 用 T+1 扣掉当日买入部分。

---

## 7. macOS：launchd 装不上 / 装了不跑

**现象**：`launchctl bootstrap` 返回非 0；或 `launchctl print gui/$(id -u)/com.simstock.watchdog` 查不到；或服务状态是 `spawn scheduled` 反复重启。

**原因**：plist 里 `ProgramArguments` 的 python 路径不可执行、路径含未转义字符、`WorkingDirectory` 不存在、或权限/归属不对。

**处理**：

```bash
PLIST="$HOME/Library/LaunchAgents/com.simstock.watchdog.plist"

plutil -lint "$PLIST"                                  # 语法检查
launchctl print "gui/$(id -u)/com.simstock.watchdog"    # 加载状态与最近退出码
tail -n 50 "$SIMSTOCK_HOME/data/watchdog.err.log"       # 真实报错

# 重装（幂等）
bash "$SIMSTOCK_HOME/scripts/install_service.sh" --home "$SIMSTOCK_HOME" --python "$(command -v python3)"
# 卸载
bash "$SIMSTOCK_HOME/scripts/install_service.sh" --uninstall
launchctl bootout "gui/$(id -u)/com.simstock.watchdog" 2>/dev/null
```

plist 里写的是**绝对路径 python**，所以别用 pyenv/conda 的临时 shim；换解释器就重跑一次 `install_service.sh`（它不会自动跟随 shell 里的 `python3`）。

> `KeepAlive=true` 意味着**杀掉看门狗会被 launchd 立刻重启**，这是特性不是 bug。要彻底停下必须 `bootout`。

---

## 8. Linux：systemd user unit 装不上

**现象**：`systemctl --user` 报 `Failed to connect to bus`；或 `install_service.sh` 打印「没检测到可用的 systemd user session」。

**原因**：没有 user session（纯 SSH 登录、容器、WSL、老发行版），`XDG_RUNTIME_DIR` 缺失。

**处理**：

```bash
systemctl --user status simstock-watchdog.service --no-pager
journalctl --user -u simstock-watchdog.service -n 50 --no-pager

# 有 user session 但没起：补 XDG_RUNTIME_DIR
export XDG_RUNTIME_DIR="/run/user/$(id -u)"
systemctl --user daemon-reload
systemctl --user enable --now simstock-watchdog.service

# 未登录也要跑（脚本不会替你执行，需要你自己确认后再跑）
loginctl enable-linger "$USER"
```

**无 systemd 时的兜底**（脚本只打印提示、不会自动改系统）：直接 `nohup` 常驻看门狗，或用 cron 每 5 分钟兜一次。

```bash
nohup python3 "$SIMSTOCK_HOME/simstock_watchdog.py" >> "$SIMSTOCK_HOME/data/watchdog.out.log" 2>&1 &

# 或者写进 crontab（-e 里加一行；整行是给 shell 的，注意转义）
# */5 * * * * pgrep -f simstock_watchdog.py >/dev/null || nohup python3 $SIMSTOCK_HOME/simstock_watchdog.py >> $SIMSTOCK_HOME/data/watchdog.out.log 2>&1 &
```

---

## 9. cron 到点不触发

**现象**：`crontab -l` 里有条目，但 `reports/report_YYYY-MM-DD.md` 没生成；`premarket_latest.md` 是昨天的。

**原因**：

1. **时区**：cron 按系统本地时区跑。容器/云主机常是 UTC，`15:35` 会变成北京时间 23:35。
2. **PATH 太短**：cron 环境里通常只有 `/usr/bin:/bin`，`python3` 可能指向系统 python 且没装 `requests`。
3. **工作目录**：cron 默认 `cd $HOME`，而所有脚本都要求「在部署目录下执行」（`config.py` 默认 `home` = 代码所在目录，跨目录时会读错 `config.json`）。
4. **cron 服务没起**（macOS 需给终端「完全磁盘访问」权限才能改 crontab）。

**处理**：

```bash
# 1) 看条目
crontab -l | grep -A20 "simstock-managed"

# 2) 确认时区
date; timedatectl 2>/dev/null | head -3
# --with-cron 写入的块里有 CRON_TZ=Asia/Shanghai；但部分 cron 实现（busybox、老 cronie）不认这个变量，会静默忽略

# 3) 用 cron 的真实环境手动跑一次（这是最有效的验证）
env -i PATH=/usr/bin:/bin HOME="$HOME" /bin/sh -c \
  "cd $SIMSTOCK_HOME && $(command -v python3) daily_ops.py premarket"

# 4) macOS 用 launchd 替代 cron 更可靠；Linux 上 systemd timer 也能替代
```

条目里的 `python3` 建议全部替换成绝对路径（部署脚本会这么做），并在每个命令前加 `cd "$SIMSTOCK_HOME" &&`。

---

## 10. 改完风控参数怎么安全生效

**原因**：`config.py` 在**进程启动时**读一次 `config.json` 并缓存单例（`CFG`）。改文件不影响已在跑的进程，必须重启对应进程。

**处理**：

```bash
# 1) 先备份，再改（只改你要改的键，其余留空沿用代码默认值）
cp "$SIMSTOCK_HOME/config.json" "$SIMSTOCK_HOME/config.json.bak.$(date +%s)"

# 2) 校验 JSON 合法性（改坏了 config.py 会静默回退默认值，很难发现）
python3 -c "import json;json.load(open('$SIMSTOCK_HOME/config.json'));print('json ok')"

# 3) 确认新值真的被读到了
cd "$SIMSTOCK_HOME" && python3 -c "from config import CFG; print(CFG.risk)"

# 4) 重启（首选，看门狗与它管的三个子进程一起按新配置拉起）
launchctl kickstart -k "gui/$(id -u)/com.simstock.watchdog"     # macOS
systemctl --user restart simstock-watchdog.service               # Linux
```

**注意：`deploy.sh` 没有 `--restart` 参数**，重启只有下面三条路，任选一条：

| 方式 | 命令 | 效果 |
|---|---|---|
| 整服务重启（首选） | `launchctl kickstart -k gui/$(id -u)/com.simstock.watchdog` / `systemctl --user restart simstock-watchdog.service` | 看门狗 + 三个子进程全部重启，配置全部重读 |
| 只重启子进程 | 见下面的杀进程代码块 | 不动看门狗，60 秒内按新配置重拉 |
| 重装服务（幂等） | `bash scripts/install_service.sh --home "$SIMSTOCK_HOME" --python "$(command -v python3)" --port 8131` | `bootout → bootstrap`，等效重启 |

只重启子进程的做法（`serve_dashboard.py` 没有 pid 文件，只能按端口找）：

```bash
cd "$SIMSTOCK_HOME"
kill "$(cat data/live_monitor.pid)" 2>/dev/null
kill "$(cat data/intraday_monitor.pid)" 2>/dev/null
lsof -nP -iTCP:8131 -sTCP:LISTEN          # 先确认占用者确实是 serve_dashboard.py
kill "$(lsof -ti tcp:8131)" 2>/dev/null
# 看门狗 60 秒内会把三个都按新配置拉起来
```

**注意**：改 `port` 时必须先杀掉旧的 `serve_dashboard.py`，否则旧进程继续占着老端口，看门狗会以为服务没起、再拉一个新进程。

改风控参数的**语义**先在架构文档里对照一遍（`docs/ARCHITECTURE.md` §5）：`intraday_stop_pct` 与 `hard_stop_pct` 必须是「浅线 < 深线」，`stop_confirm_seconds` 设成 0 等于取消插针过滤；`stop_confirm_polls` 已废弃，改它不生效。

---

## 11. 日志都在哪

| 文件 | 谁写的 | 里面有什么 |
|---|---|---|
| `data/watchdog.out.log` | `simstock_watchdog.py` 自己 | 「看门狗启动」「检测到 X 未运行，正在重启」「已拉起 X」 |
| `data/watchdog.err.log` | 三个子进程的 **stderr** | Python 异常栈、`Errno 48` 端口冲突、traceback |
| `data/journal_YYYY-MM-DD.jsonl` | 成交时 | 每笔成交的 `reason`（`intraday_stop`/`trail_tp`/`breakout`/`close_weak`/`close_strong`） |
| `data/reasoning.jsonl` | 决策时 | 每次决策的 `title`/`detail`/`facts`/`action`，含「当时看到的事实」 |
| `data/worklog.jsonl` | 成交时 | 一行一句的成交流水，适合 `grep` |
| `data/events.jsonl` | `live_monitor` | 价量异动事件，滚动保留最近 500 条，看板「事件流」就是它 |
| `data/nav_history.csv` | `daily_digest.py` | 逐日净值，同日重跑会替换该日行 |
| `reports/report_YYYY-MM-DD.md` | `daily_digest.py` | 每日日报；`reports/report_latest.md` 是最新一份 |
| `premarket_latest.md` / `weekly_latest.md` | `daily_ops.py` | 盘前早报 / 周度复盘，写在**仓库根目录** |
| `dashboard.json` | `snapshot.build()` | 看板数据，写在**仓库根目录** |

**一个必须知道的坑**：看门狗拉起子进程时 `stdout=subprocess.DEVNULL`，所以 `live_monitor.py` / `intraday_monitor.py` 的 `print` 输出**不会进任何日志文件**；只有它们的 stderr（异常栈）会追加到 `data/watchdog.err.log`。想看它们的正常输出，必须前台手动跑：

```bash
cd "$SIMSTOCK_HOME" && python3 -c "from config import CFG; print(CFG.summary())"
cd "$SIMSTOCK_HOME" && python3 intraday_monitor.py --snap    # 一次盘中快照
cd "$SIMSTOCK_HOME" && python3 intraday_monitor.py --once    # 跑一轮风控
```

常用查询：

```bash
tail -f "$SIMSTOCK_HOME/data/worklog.jsonl"                                  # 实时成交流水
grep -c intraday_stop "$SIMSTOCK_HOME/data/journal_$(date +%F).jsonl"        # 今天止损几次
python3 -c "
import json
for ln in open('$SIMSTOCK_HOME/data/reasoning.jsonl'):
    r = json.loads(ln)
    if r['ts'][:10] == '$(date +%F)':
        print(r['ts'], r['kind'], r['title'])
"                                                                             # 今天的决策链
```

---

## 12. 其它常见症状速查

| 症状 | 原因 | 处理 |
|---|---|---|
| 启动即打印 `[singleton] 已有 live_monitor 监控在运行 (pid N)，本实例退出。` | 旧进程没死，pid 文件指向活进程 | `kill N` 或忽略（单例锁在正常工作，不要删 pid 文件硬绕） |
| 看板某列显示 `--` | 该字段是 `null`（`chg_pct` 盘前无意义、`weight` 总资产为 0 等） | 正常，前端对空值有保护 |
| `health_check.py` 报 `✗ dashboard.json 不存在` | 全新账户还没跑过任何一轮监控 | `python3 intraday_monitor.py --once` 生成一份即可 |
| `health_check.py` 报 `✗ live_monitor 存活` 但页面正常 | pid 文件缺失或指向旧 pid，而进程实际在跑 | `pgrep -af live_monitor.py` 核对；重启该服务让 pid 文件重写 |
| 日报里「今日无成交」连续好几天 | 门槛没被触发（不是故障）：高频轮询下没到 -4.2%、没到 +3.5% 放量 | 看 `data/journal_*.jsonl` 为空即可确认；想更敏感就调 `config.json` 的 `breakout` 门槛后重启 |
| 收盘调仓没执行 | `daily_digest.py` 只由定时任务触发，常驻进程不做收盘调仓 | 手动 `cd "$SIMSTOCK_HOME" && python3 daily_digest.py` |
| `ModuleNotFoundError: No module named 'requests'` | cron/launchd 用的是另一个 python | 用绝对路径 python 重装服务：`bash scripts/install_service.sh --python "$(command -v python3)"` |
| 磁盘被日志吃满 | 事件流有 500 条滚动上限，但 `journal`/`reasoning`/`worklog` 是永久追加 | 归档旧文件：`mkdir -p data/archive && mv data/*.jsonl.2* data/archive/`（不要删当日文件） |
| 两个目录都部署过，只有一份会自启 | 每用户只有一个 launchd label `com.simstock.watchdog` / systemd unit `simstock-watchdog.service`，后装的覆盖前一个 | 换目录前先 `bash scripts/uninstall.sh --home <旧目录>`；`uninstall.sh` 有归属守卫，只拆 `WorkingDirectory` 等于该目录的那份 |
| 时钟不对导致成交记到错误日期 | `current_trade_date()` 用行情日期，与系统日期相差 >1 天才回退系统日期 | 校准系统时间；跨时区机器请保持 `TZ=Asia/Shanghai` |

---

## 13. 收集现场信息（报 bug 用）

```bash
cd "$SIMSTOCK_HOME"
{
  echo "## 环境"; date; python3 -V; uname -a
  echo "## 配置"; python3 -c "from config import CFG; import json; print(json.dumps(CFG.summary(), ensure_ascii=False, indent=2))"
  echo "## 自检"; python3 health_check.py; echo "exit=$?"
  echo "## 进程"; pgrep -af "simstock_watchdog|serve_dashboard|live_monitor|intraday_monitor"
  echo "## 看板时间戳"; python3 -c "import json;print(json.load(open('dashboard.json'))['updated'])" 2>/dev/null
  echo "## 看门狗日志"; tail -n 50 data/watchdog.out.log 2>/dev/null
  echo "## 看门狗错误"; tail -n 50 data/watchdog.err.log 2>/dev/null
} > /tmp/simstock-diag-$(date +%Y%m%d%H%M%S).txt
```

发给维护者前**先删掉** `data/portfolio.json` 里的真实持仓金额（如需要）。

---

## 14. 兜底：全部推倒重来（会丢历史）

只有在确认账本已损坏、且用户明确同意时才这么做。**默认永远保留 `data/`**。

```bash
cd "$SIMSTOCK_HOME"
cp -a data "data.bak.$(date +%s)"          # 先备份，不要跳过
bash scripts/uninstall.sh --home "$SIMSTOCK_HOME"          # 停服务，保留 data/ 与 reports/
bash scripts/deploy.sh   --home "$SIMSTOCK_HOME" --yes      # 重新部署（幂等，不会重置账户）
```

`--purge` 会连 `data/` 一起删，等于丢掉全部模拟交易记录；非交互场景必须 `--purge --yes`。
