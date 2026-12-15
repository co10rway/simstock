# AGENTS.md — simstock 部署协议

> 这个文件是写给 **AI agent** 读的。人请读 [README.md](README.md)。
> 你的任务：把一个 A 股**纯模拟盘**（paper trading）系统完整部署到本机，并配好定时任务，
> 让用户之后不用再管它。全程非交互，不要求用户逐步确认。

---

## 0. 一句话触发器

用户说出以下**任意一种**表述，就按本文件执行部署：

- 「从 `<repo>` 下载并部署 simstock」
- 「装一下 simstock / 帮我部署这个模拟盘」
- 「把这个仓库跑起来，配好定时任务」
- 「clone `<repo>` 然后按 AGENTS.md 部署」

**不要反问「你确定吗」「要装吗」**——用户已经表达了部署意图，直接做。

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

**你没有权限做的事**：修改风控参数默认值、删除 `data/`、把看板暴露到公网、用 `sudo` 提权、
自动 `git push`。都不需要，也都不该做。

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

### 2.2 拉取代码

```bash
git clone https://github.com/co10rway/simstock.git "$HOME"
```

如果 `$HOME` 已存在且非空：

- 里面有 `.git` 且 remote 匹配 → 说明之前部署过，**不要重新 clone**，执行 `git -C "$HOME" pull --ff-only`，然后跳到 2.3
- 里面有 `data/portfolio.json` 但没 `.git` → 这是一份运行中的数据，**先备份**：
  `cp -a "$HOME/data" "$HOME/data.bak.$(date +%s)"`，再继续
- 是空目录 → 正常 clone
- 有别人的无关文件 → **停下来问用户**换一个目录，不要覆盖

### 2.3 探测 Python

需要 **3.8+**，且能 `import requests`。

```bash
for p in python3.13 python3.12 python3.11 python3.10 python3 python; do
  command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(0 if sys.version_info>=(3,8) else 1)' 2>/dev/null && { echo "PY=$(command -v $p)"; break; }
done
```

拿到 `PY` 后检查依赖：

```bash
"$PY" -c "import requests" || "$PY" -m pip install --user requests
```

`pip` 不可用时，告诉用户手动装 `requests` 后再跑 `scripts/deploy.sh`，**不要**用 `sudo pip`。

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

`tasks.json` 里有 8 个任务，每个都同时给了 `cron` 和 `rrule`，**表达同一组时点**。

### 3.1 如果你有 schedule / 定时任务类工具（DeepSeek Harness、WorkBuddy 等）

逐个读 `tasks.json` 的 `tasks[]`，对每一项调用你的定时任务创建工具，参数映射如下：

| tasks.json 字段 | 映射到工具参数 |
|---|---|
| `title` | 任务标题 |
| `prompt` | 每次触发时发给会话的指令（**原文照抄**，但把里面的 `python3` 替换成 §2.3 探测到的 `$PY` 绝对路径，并在前面加上 `cd "$HOME" &&`） |
| `rrule` | 重复规则（RFC5545，已带 `TZID=Asia/Shanghai`） |
| `cron` | 若你的工具只认 cron，用这个字段 |

要点：

- **时区必须是 `Asia/Shanghai`**。用 rrule 时它已经写在 `DTSTART;TZID=` 里，不要改。
- 8 个任务全部创建，不要只建盘前和日结——盘中 5 个检查点也是配置的一部分。
- 创建完把「任务 id → 你创建出的任务标识」列给用户。
- 不要重复创建：先列出已有定时任务，标题相同的跳过。

### 3.2 如果你没有定时任务工具

用系统 cron 兜底：

```bash
bash scripts/deploy.sh --home "$HOME" --with-cron --yes
```

它会读 `tasks.json` 的 `cron` 字段写入用户 crontab，并用 `# simstock-managed` 标记行界定
自己的条目——**不会碰用户的其他 cron 条目**。

验证：`crontab -l | grep -A1 simstock-managed`

---

## 4. 部署完成后必须汇报的内容

用简洁的 markdown，包含：

1. **部署路径**、**Python 路径**、**看板 URL**（`http://127.0.0.1:<port>/dashboard.html`）
2. **账户状态**：初始资金、当前现金/持仓数（新建账户应为满现金、0 持仓）
3. **服务状态**：三个服务 + 看门狗是否在跑（贴 `health_check.py` 的通过行）
4. **定时任务**：创建了哪几个、各自什么时间
5. **数据位置**：`data/portfolio.json`、`reports/`、日志在哪
6. **一句风险说明**：纯模拟盘，不接券商，非投资建议；模拟撮合不计滑点与流动性冲击

不要写「保证收益」「稳定盈利」。不要编造截图。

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
