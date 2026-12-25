# AGENTS.md — simstock 部署协议

> 这个文件是写给 **AI agent** 读的。人请读 [README.md](README.md)。
> 你的任务：把一个 A 股**纯模拟盘**（paper trading）系统完整部署到本机，并配好定时任务，
> 让用户之后不用再管它。全程非交互，不要求用户逐步确认。

---

## 0. 一句话触发器

用户只需要说一句，例如：

> 「从 `https://github.com/co10rway/simstock.git` 部署 simstock，按 AGENTS.md 执行」

或者更短：「部署 simstock，按 AGENTS.md 执行」/「装一下这个模拟盘」/「把这个仓库跑起来」。

**这一句话就是全部指令**。用户不会再解释细节，你也不要向他索取参数——本文件已经写全了：

| 你可能想问的 | 答案就在 |
|---|---|
| 装在哪、什么端口、多少资金 | §2.1（有默认值，直接用） |
| python 用哪个、依赖怎么装 | §2.3 |
| 怎么装、怎么启动、开机自启 | §2.4 |
| 定时任务建哪些、怎么建、参数怎么映射 | §3（8 个，`tasks.json` 为准） |
| 怎么算装成功 | §2.5 + §3.3 |
| 有问题怎么修 | §5 |
| 哪些事不许做 | §1 末尾 + §7 |
| 最后怎么汇报 | §4 |

**不要反问「你确定吗」「要装吗」「用什么端口」**——用户已经表达了部署意图，直接按本文件做完。

「部署完成」的定义（三项齐全才算完）：**常驻服务在跑 + 8 个定时任务已创建 + §2.5 验证通过**。
只 clone 能跑、没配定时任务，等于没交付。

---

## 1. 这个系统是什么（决定你该做什么、不该做什么）

| 事实 | 含义 |
|---|---|
| **纯模拟盘**，初始资金默认 ¥1,000,000 | 不接券商、不下真实订单、不产生任何真实资金流动 |
| 数据来自公开行情接口（腾讯主源 → 新浪降级） | 不需要任何 API key 或账号 |
| 唯一第三方依赖是 `requests` | 不需要数据库、不需要 Node、不需要 Docker |
| 内网看板只监听 `127.0.0.1` | **绝不允许**改成 `0.0.0.0`，也**绝不**创建任何公网隧道（ngrok/cloudflared/frp 一律不要） |
| 三个常驻服务 + 一个看门狗 | 需要装系统级自启（launchd / systemd user） |
| 账本在 `data/portfolio.json` | **这是用户资产，任何情况下不删除、不重置、不覆盖** |
| 支持 **macOS / Linux / Windows 10+** | POSIX 能力已收进 `compat.py`（锁/判活/僵尸检测）。macOS·Linux 走 `scripts/deploy.sh`；**Windows 走 `scripts/deploy.ps1`（实验性，未在真机长期验证）**，如实告知限制，不要承诺与 macOS 同等稳定 |
| 需要能访问 `qt.gtimg.cn`、`hq.sinajs.cn` | 行情源。装的时候不需要联网签名，但**跑起来要有网**；没有外网就告诉用户「能装不能出数据」 |

**你没有权限做的事**：修改风控参数默认值、删除 `data/`、把看板暴露到公网、用 `sudo` 提权。
都不需要，也都不该做。

> 例外（用户 2026-12-25 授权）：每日优化窗口（16:30 那一轮）完成产品化提交后**自动 `git push origin main`**，
> 无需再征求确认；只推本仓库（产品仓库），不推其它仓库。其余时段仍不主动 push。

---

## 2. 部署（按顺序执行，不要跳步）

### 2.1 确定参数

先问自己三个值，缺省就用默认：

| 参数 | 默认 | 说明 |
|---|---|---|
| `HOME` | `~/simstock` | 部署目录，也是运行目录。用户指定了别的路径就用用户的 |
| `PORT` | `8131` | 看板端口。若被占用，换 `8132`/`8133`… 并在最后告诉用户实际端口 |
| `CAPITAL` | `1000000` | 初始模拟资金 |

如果用户只说了「部署」，**不要问这些**——用默认值，部署完在汇报里写清楚用了什么。

**先查重**：本机是否已经装过一份（同一个用户只能有一份自启服务，launchd label / systemd unit 名固定）：

```bash
launchctl print "gui/$(id -u)/com.simstock.watchdog" >/dev/null 2>&1 && echo "macOS 已有服务"
systemctl --user is-enabled simstock-watchdog.service >/dev/null 2>&1 && echo "Linux 已有服务"
ls ~/Library/LaunchAgents/com.simstock.watchdog.plist 2>/dev/null
```

已有服务且指向**另一个目录**时，重跑 `deploy.sh` 会把 plist/unit 改指向新目录，**旧部署会失去自启**。
这不是报错，但必须做二选一后再动手：升级原目录（推荐，走 §2.2 的 pull 分支），或明确告诉用户
「新装会接管自启，旧目录的常驻进程需要手动停掉」。不要静默覆盖。

### 2.2 拉取代码

```bash
git clone https://github.com/co10rway/simstock.git "$HOME"
```

**没有 git 就用压缩包**（不要为此装系统包管理器、不要 sudo）：

```bash
curl -fL https://github.com/co10rway/simstock/archive/refs/heads/main.tar.gz \
  | tar -xz -C /tmp && mv /tmp/simstock-main "$HOME"
```

（这种方式以后升级要重新下载，没有 `git pull`；装完在汇报里说明一句。）

如果 `$HOME` 已存在且非空：

- 里面有 `.git` 且 remote 匹配 → 说明之前部署过，**不要重新 clone**，执行 `git -C "$HOME" pull --ff-only`，然后跳到 2.3
- 里面有 `data/portfolio.json` 但没 `.git` → 这是一份运行中的数据，**先备份**：
  `cp -a "$HOME/data" "$HOME/data.bak.$(date +%s)"`，再继续
- 是空目录 → 正常 clone
- 有别人的无关文件 → **停下来问用户**换一个目录，不要覆盖

### 2.3 探测 Python

需要 **3.8+**，且能 `import requests`。**必须分两轮选**——直接按版本号从高到低取第一个 ≥3.8 会踩坑：
很多机器上 `python3.12`/`python3.13` 是 uv / pyenv / Homebrew 托管的独立解释器，没有 `requests`，
而 `pip install --user` 在 PEP 668 下会被拒绝（`externally-managed-environment`）。

**第一轮：优先用「已经能 import requests」的解释器**（零安装、零风险）：

```bash
PY=""
for p in python3.13 python3.12 python3.11 python3.10 python3 python; do
  c="$(command -v "$p" 2>/dev/null)" || continue
  if "$c" -c 'import sys, requests; sys.exit(0 if sys.version_info >= (3,8) else 1)' 2>/dev/null; then
    PY="$c"; break
  fi
done
echo "PY=${PY:-<无>}"
```

拿到 `PY` 就跳过安装。**第二轮（仅当第一轮为空）**：选一个 ≥3.8 的，装依赖并**当场验证**：

```bash
if [ -z "$PY" ]; then
  for p in python3 python3.12 python3.11 python3.10 python; do
    c="$(command -v "$p" 2>/dev/null)" || continue
    "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,8) else 1)' 2>/dev/null || continue
    if "$c" -m pip install --user requests >/dev/null 2>&1 && "$c" -c 'import requests' 2>/dev/null; then
      PY="$c"; break
    fi
    echo "候选 $c 装不上 requests，试下一个"
  done
fi
```

判定规则（照这个判断，别自己猜）：

| 情况 | 处理 |
|---|---|
| 第一轮命中 | 直接用，**不要**再改它的环境 |
| 第二轮命中 | 用命中的那个，`deploy.sh` 会再确认一遍 |
| 两轮都空，且报 `externally-managed-environment` | 换解释器（优先系统自带 `/usr/bin/python3` 或 `brew install python`），**不要** `pip install --break-system-packages`，**不要** `sudo pip` |
| 还是没有 | 停下来告诉用户「需要 python3.8+ 且能装 requests」，把错误原文贴出来 |

**用验过的那条路径**跑一次，确认 `deploy.sh` 拿到的和你验的是同一个：

```bash
"$PY" -V && "$PY" -c "import requests; print(requests.__version__)"
```

### 2.4 一键部署

```bash
cd "$HOME"
bash scripts/deploy.sh --home "$HOME" --python "$PY" --port "$PORT" --capital "$CAPITAL" --yes
```

这个脚本会：生成 `config.json` → 初始化账户 → 装系统服务（launchd/systemd）→ 启动 →
健康检查。**它自己就是幂等的**，重复跑不会重置账户、不会重复装服务。

- 若脚本不存在或报语法错 → 停止，把错误原文报给用户，不要自己造替代流程
- 若健康检查失败 → 看 `data/watchdog.err.log`、`data/live.out.log` 尾部，按 §5 排查
- 若用户不想要开机自启 → 加 `--no-service`，改为手动 `nohup "$PY" simstock_watchdog.py &`

### 2.5 验证（必须做，不许跳过）

```bash
# 硬判据：看板能打开
curl -s -o /dev/null -w "%{http_code}\n" "http://127.0.0.1:$PORT/dashboard.html"   # 期望 200

# 软判据：等常驻进程写完 pid 与 dashboard.json 再跑（最多等 90 秒）
for i in $(seq 1 9); do
  "$PY" health_check.py >/dev/null 2>&1 && break
  sleep 10
done
"$PY" health_check.py
```

**关于 `health_check.py` 的退出码**：刚部署完的头几十秒里它可能报「live_monitor 存活 ✗」
或「dashboard.json 不存在」——因为常驻进程还没写出 pid 文件和首份看板数据。这是**正常**的，
不是部署失败。上面的循环已经处理了这一点：等它自然通过。
**唯一不可放宽的判据是看板 HTTP 200**；若 200 但 `health_check` 在 90 秒后仍失败，
才按 §5 排查。

再确认两件容易出问题的事：

```bash
# 1) 看板是内网还是公网
curl -s "http://127.0.0.1:$PORT/dashboard.json" | "$PY" -c "import json,sys; d=json.load(sys.stdin); print(d['updated'], len(d['positions']))"
# 2) 确实没有公网隧道进程
ps aux | grep -Ei "cloudflared|ngrok|frpc" | grep -v grep || echo "无隧道，符合预期"
```

`dashboard.json` 的 `updated` 必须是**当前时间附近的几十秒内**。如果是几分钟前或字段缺失，
说明常驻进程没真正跑起来——**不要就此汇报成功**，去 §5 排查。

---

## 3. 定时任务（这是「部署完成」的最后一环）

`tasks.json` 里有 **8 个任务**，每个都同时给了 `cron` 和 `rrule`，**表达同一组时点**。
任选一种落地方式（3.1 或 3.2），**不要两种都建**——同一时点跑两遍会重复触发盘中检查。

### 3.0 不管用哪种方式，任务内容都要改写这三处

`tasks.json` 的 `prompt` 是**写给人看的草稿**，直接塞进调度器会跑不动，必须改：

| 要改的 | 改成什么 | 为什么 |
|---|---|---|
| `python3` | §2.3 探测到的 `$PY` **绝对路径** | 调度器的运行环境 PATH 很短，`python3` 可能解析到另一个解释器甚至不存在 |
| 隐含的当前目录 | 命令前显式 `cd "<$HOME 绝对路径>" &&` | 新会话/新 shell 的 cwd 是**你自己的会话目录，不是部署目录**（已实测） |
| `<date>` 之类的占位 | 保留原样（这是给执行者读的提示，不是变量） | 它指今天日期，由执行时自己判断 |

改写后的命令形态：

```bash
cd "/Users/<user>/simstock" && /usr/bin/python3 daily_ops.py premarket
```

**自检**：把改好的整条命令手动跑一次，能出结果才算改写正确：

```bash
cd "$HOME" && "$PY" daily_ops.py premarket      # 应输出盘前简报，不报 ModuleNotFoundError / No such file
```

### 3.1 如果 agent 有 schedule / 定时任务工具（DeepSeek Harness、WorkBuddy、龙虾 等）

逐个读 `tasks.json` 的 `tasks[]`，对每一项调用你的定时任务创建工具：

| tasks.json 字段 | 工具参数 | 备注 |
|---|---|---|
| `title` | 任务标题 | 多数工具有长度上限（DSH 是 120 字符），原样够用 |
| `prompt` | 每次触发时发给会话的指令 | **按 §3.0 改写**：替换解释器路径 + 前置 `cd`，其余原文照抄 |
| `rrule` | 重复规则 | RFC5545，已带 `TZID=Asia/Shanghai`，**不要动时区** |
| `cron` | 仅当工具只认 cron 时用 | 与 rrule 二选一 |

**DeepSeek Harness（DSH）精确映射** —— 用 `schedule_create`：

```
title  : tasks.json 的 title
prompt : 改写后的 prompt（含 cd 与绝对解释器路径）
rrule  : tasks.json 的 rrule（原样，两行：DTSTART;TZID=... 换行 RRULE:...）
target : "new"     ← 每次触发开一个新会话，不污染用户当前对话
```

- `target` 选 `new`（或 `new_once`），**不要**选 `this_session`：`this_session` 会把简报灌进用户正在聊的会话，且部署会话一关任务就失效。
- DSH 返回里带 `scheduledAtLocal`，拿它核对时点（盘前应为次日 09:15+08:00）。
- 已实测：`DTSTART;TZID=Asia/Shanghai:20260101T091500` + `RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR` 可被接受，`scheduledAtLocal` 正确落在工作日 09:15。

**WorkBuddy / 龙虾 / 其它 agent**：找它们「定时任务 / 自动化 / 定时提醒」那类能力，按上表映射。
差别只有三点，按你的平台照办：

| 平台能力 | 怎么落地 |
|---|---|
| 支持 RFC5545 rrule | 直接用 `rrule` 字段（DSH 就是这种） |
| 只支持 cron 表达式 | 用 `cron` 字段；注意平台是否自带 `CRON_TZ`，没有就在任务里靠绝对时间表达 |
| 只接受自然语言时间 | 写成「每个工作日 09:15、10:05、10:30、13:30、14:00、14:30 和 15:35，周六 10:00，时区 Asia/Shanghai」 |
| 只能设「每天 HH:MM」不能按星期 | 建每天 7 条，并在 prompt 开头加「若今天不是交易日（周末/节假日），直接回复『非交易日，跳过』并结束」 |
| 完全没有定时能力 | 走 §3.2 的 cron 兜底，**不要假装建好了** |

**如果平台要求「每次触发走哪个会话」**：选「新会话 / 独立会话」，不要绑到用户当前正在聊的这个会话
（绑了之后用户一关窗口任务就失效，简报还会插进他的对话）。

要点：

- **时区必须是 `Asia/Shanghai`**。rrule 里已写在 `DTSTART;TZID=` 中，cron 走 `CRON_TZ=`。
- 8 个任务全部创建，不要只建盘前和日结——盘中 5 个检查点是配置的一部分。
- **不要创建 `tasks.json` 之外的任务**。仓库里没有「自动调参 / 策略自优化」这类任务，
  不要自己发明，也不要替用户加「每天让 agent 改代码」的循环。
- 不要重复创建：创建前先列出已有定时任务，标题相同的跳过。

### 3.2 如果没有定时任务工具

用系统 cron 兜底：

```bash
bash scripts/deploy.sh --home "$HOME" --with-cron --yes
```

它会读 `tasks.json` 的 `cron` 字段写入用户 crontab，带 `# simstock-managed begin/end` 标记块和
`CRON_TZ=Asia/Shanghai`，**不会碰用户的其他 cron 条目**。

验证：

```bash
crontab -l | sed -n '/simstock-managed begin/,/simstock-managed end/p'   # 应有 8 条 + 标记行
```

### 3.3 定时任务验收（不许跳过）

| 检查 | 判据 |
|---|---|
| 数量 | 正好 8 条，id 与 `tasks.json` 一致（premarket / intraday_1005 / intraday_1030 / intraday_1330 / intraday_1400 / intraday_1430 / digest / weekly） |
| 时点 | 工作日 09:15、10:05、10:30、13:30、14:00、14:30、15:35；周六 10:00（全部 Asia/Shanghai） |
| 内容 | 每条命令里都能看到**部署目录绝对路径**和**解释器绝对路径** |
| 不重复 | 只有一套（要么 agent 调度器，要么 crontab，不能两套都在） |

任一条不满足就修好再汇报；修不了就如实说明哪一条没做到。

---

## 4. 部署完成后必须汇报的内容

用简洁的 markdown，包含：

1. **部署路径**、**Python 路径**、**看板 URL**（`http://127.0.0.1:<port>/dashboard.html`）
2. **账户状态**：初始资金、当前现金/持仓数（新建账户应为满现金、0 持仓）
3. **服务状态**：三个服务 + 看门狗是否在跑（贴 `health_check.py` 的通过行）
4. **定时任务**：8 个都建了没、用的哪种方式（agent 调度器 / 系统 cron）、各自**下次触发时间**（按 Asia/Shanghai 写）
5. **数据位置**：`data/portfolio.json`、`reports/`、日志在哪
6. **一句风险说明**：纯模拟盘，不接券商，非投资建议；模拟撮合不计滑点与流动性冲击

不要写「保证收益」「稳定盈利」。不要编造截图。**没建全 8 个任务就不要写「部署完成」**——那只是装了一半。

---

## 5. 故障排查（按症状查）

| 症状 | 原因 | 处理 |
|---|---|---|
| `curl` 返回 `000` | 服务没起 / 端口被占 | `lsof -nP -iTCP:$PORT` 看占用者；`data/dash.out.log` 里若有 `Errno 48` 就是端口冲突，换端口重跑 deploy.sh |
| 看板 200 但 `updated` 不动 | `live_monitor` 死了 | `cat data/live_monitor.pid` 后 `kill -0 <pid>`；看门狗应在 60 秒内拉起，看 `data/watchdog.out.log` |
| 盘前涨跌幅全是 `0.00%` | **正常现象**，行情源回报昨收价 | 不是 bug。零价防护会退回昨收并把涨跌幅置空，避免算出 -100% 触发全仓止损 |
| 行情全部取不到 | 源站限流 / 网络 / 需要降级 | `python3 -c "from data_fetch import get_quotes; print(get_quotes(['600519']))"`；腾讯失败会自动切新浪 |
| 账户数字对不上 | 日结基准口径 | `day_pnl` 基准是**紧邻上一交易日**总资产，不是历史最高。查 `data/nav_history.csv` |
| 同一持仓被卖两次 | flock 没生效 | 确认没有两个进程跑同一目录（`data/*.pid` 各只有一个）；`portfolio_lock()` 用 `fcntl.flock`，仅对**同一文件**有效，跨目录部署不会互斥 |
| 同一服务跑了两份 | 单例锁被绕过 | `python3 health_check.py` 会列重复 pid；根因多为 `rm data/*.pid`（删了 flock 载体）或跨目录部署。别删这些文件，杀进程即可 |
| launchd 装不上 | plist 里 python 路径不可执行 | `plutil -lint ~/Library/LaunchAgents/com.simstock.watchdog.plist`；确认 `$PY` 存在且可执行 |
| systemd 装不上 | 无 user session | `systemctl --user status`；没有就用 `--no-service` + `nohup`，或 `loginctl enable-linger $USER`（提示用户执行，不要代替） |
| cron 不触发 | 时区 / PATH | crontab 里 `CRON_TZ=Asia/Shanghai`；cron 环境 PATH 很短，命令里用 python 绝对路径 |

---

## 6. 卸载

```bash
bash scripts/uninstall.sh --home "$HOME"          # 停服务，保留 data/ 与 reports/
bash scripts/uninstall.sh --home "$HOME" --purge  # 连数据一起删（需二次确认）
```

**默认必须保留 `data/`**——那是用户的模拟盘账本，不是缓存。
未经用户明确说「连数据一起删」，不要加 `--purge`。

---

## 7. 给 agent 的硬性纪律

1. **不反问、不逐步征求同意**——用户说了部署就部署，遇到必须用户决策的分支（目录非空且含无关文件）才停下来问。
2. **不改风控参数**。用户想调，让他改 `config.json` 后重启服务，不要替他改默认值。
3. **不暴露公网**。`host` 永远是 `127.0.0.1`；任何隧道方案一律拒绝并说明理由。
4. **不用 sudo**。任何需要提权的步骤都只提示用户。
5. **不动 `data/`**。除 `bootstrap.py` 首次初始化外，不写不删账本文件。
6. **不谎报成功**。§2.5 的两项验证有一项不过，就如实说失败在哪一步、贴错误原文。
7. **不留后台垃圾**。临时 clone 到 `/tmp` 做测试的，用完删掉。
8. **不发明任务**。定时任务只建 `tasks.json` 里那 8 个；仓库不含策略自优化/自动改代码的功能，不要替用户加。
9. **只建一套调度**。agent 自带调度器或系统 cron 二选一，两套并存会在同一时点重复触发盘中检查。
