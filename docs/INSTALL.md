# 安装部署

> 本文是**人手装**的详细文档。如果你是 AI agent，请直接读仓库根目录的 [`AGENTS.md`](../AGENTS.md)，那份是给自动化用的部署协议。
>
> 装完之后怎么用、怎么排障：见 [`README.md`](../README.md) 与 [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md)。

---

## 1. 前置要求

| 项 | 要求 | 说明 |
|---|---|---|
| 系统 | macOS / Linux / **Windows 10+** | POSIX 能力已收敛到 `compat.py`（文件锁、进程判活、僵尸检测）；Windows 为**实验性支持**，见 §4.4 |
| Python | 3.8 及以上 | 只用标准库 + `requests` |
| 第三方包 | `requests` | 唯一依赖，脚本会用 `pip install --user` 自动装 |
| `curl` | 任意版本 | 部署脚本用它做健康检查（macOS 自带） |
| `bash` | 3.2+ | macOS/Linux 部署脚本用 bash；Windows 用 `scripts/deploy.ps1`（PowerShell 5.1+） |
| `lsof` | 可选 | 仅用于端口占用检测与杀进程，没有则跳过 |
| 网络 | 能访问 `qt.gtimg.cn` 与 `hq.sinajs.cn` | 行情源；不需要任何 API key |
| 权限 | **普通用户即可** | 全程不用 `sudo`，不写系统目录 |
| 体积 | 无外部服务 | 不需要数据库、Docker、Node、Redis |

可选：`crontab`（用 `--with-cron` 写定时任务时）、`systemctl --user`（Linux 自启）。

装之前确认：

```bash
python3 -V          # 期望 3.8+
command -v curl
```

---

## 2. 三步装完

```bash
# 1) 克隆
git clone https://github.com/co10rway/simstock.git ~/simstock && cd ~/simstock

# 2) 一键部署（幂等，可重复跑；重复跑不会重置账户）
bash scripts/deploy.sh --yes

# 3) 打开看板
open http://127.0.0.1:8131/dashboard.html          # macOS
# xdg-open http://127.0.0.1:8131/dashboard.html    # Linux 桌面
```

`deploy.sh` 会依次做 7 件事，每一步都有 `[n/7]` 的标题行：

| 步骤 | 做的事 | 失败时 |
|---|---|---|
| 1/7 环境检查 | 校验 python ≥3.8 可执行、`curl` 存在、`config.py`/`portfolio.py`/`simstock_watchdog.py` 齐全、建 `data/` `reports/` | `die` 退出（错误原文照抄） |
| 2/7 依赖检查 | `import requests`；缺就 `pip install --user requests` | 打印 pip 日志尾部 + PEP 668 的处理建议后退出 |
| 3/7 生成 `config.json` | 写入 `host/port/timezone/initial_capital/universe_file` 五个键（其余字段由 `config.py` 的 `DEFAULTS` 合并）；旧文件先备份成 `config.json.bak.<时间戳>`；顺手用 `lsof` 提示端口占用 | 端口占用只 `warn`，不中断 |
| 4/7 初始化账户 | 调 `scripts/bootstrap.py`：建 `data/` `reports/`、写初始账本 `data/portfolio.json`、建 `data/nav_history.csv` 表头 | `die` |
| 5/7 注册常驻服务 | 调 `scripts/install_service.sh`：macOS 写 launchd plist，Linux 写 systemd user unit（**只注册看门狗**，三个子服务由看门狗拉起）；若已有指向**别的目录**的 plist/unit，覆盖前会打印旧指向 | `warn` 并转「手动模式」，不中断 |
| 6/7 健康检查 | **唯一硬判据**：轮询 `http://127.0.0.1:<port>/dashboard.html` 最多 30 秒要 HTTP 200。随后跑一次 `health_check.py`，它的非零退出**只当警告、不影响部署成败** | 30 秒拿不到 200 → 打印三个日志尾部并 `exit 1` |
| 7/7 定时任务 + 横幅 | 仅 `--with-cron` 时写 crontab；最后打印看板 URL、部署路径、python 路径、初始资金、账本路径、报告目录、日志路径、定时任务状态、服务状态，并列出 `tasks.json` 的 8 条任务 | — |

> `--yes` 的实际作用：跳过所有 `[y/N]` 确认。非 tty（管道、CI、agent 调用）时**自动等效于 `--yes`**，不会读 stdin 卡住。

---

## 3. `scripts/deploy.sh` 全部参数

`--key value` 与 `--key=value` 两种写法都支持。

| 参数 | 取值 | 默认 | 作用 |
|---|---|---|---|
| `--home PATH` | 目录 | 仓库根（脚本上级目录） | 部署/运行目录。与仓库不同时会同步 `*.py`、`dashboard.html`、`tasks.json`、`universes/*.json` 过去，**不动**目标目录里的 `data/`、`reports/`、`config.json`。注意 `scripts/`、`docs/`、`AGENTS.md` **不会**被同步——`deploy.sh`/`uninstall.sh` 仍然要回到仓库里执行（或手动拷过去） |
| `--python PATH` | 解释器 | 自动探测：`python3.12` → `python3.11` → `python3` → `/opt/homebrew/bin/python3`，取第一个 ≥3.8 的 | 指定运行用 python，会写进 plist / unit 的 `ExecStart` |
| `--port N` | 整数 | `8131` | 看板端口，写进 `config.json`，同时通过 `SIMSTOCK_PORT` 注入服务环境（plist 的 `EnvironmentVariables` / systemd 的 `Environment=`）。**任意空闲端口都可用**（实测 `port: 8297` → `serve_dashboard.py` 自报 `看板服务 http://127.0.0.1:8297/dashboard.html`，`curl` 返回 200）；若该端口已被占用会打印 `[警告] 端口 N 已被占用（pid: …）` 并建议 `--port N+1`（只是警告，不中断） |
| `--capital N` | 数字 | `1000000` | 初始模拟资金，写进 `config.json` 的 `initial_capital` |
| `--universe FILE` | 相对/绝对路径 | `universes/default.json` | 自选池文件，写进 `config.json` 的 `universe_file` |
| `--yes` / `-y` | — | 关 | 跳过全部确认；非 tty 时自动生效 |
| `--no-service` | — | 关 | 只初始化（配置 + 账户），不注册系统服务，且跳过健康检查等待 |
| `--no-start` | — | 关 | 服务文件落盘但不立即启动（launchd 不 `bootstrap`、systemd 只 `enable` 不带 `--now`） |
| `--with-cron` | — | 关 | 额外把 `tasks.json` 的 cron 写进当前用户 crontab（详见 §5） |
| `--force` | — | 关 | 透传给 `bootstrap.py --force`：**重置账本**（旧账本备份为 `portfolio.json.bak.<时间戳>`）。会丢历史，慎用 |
| `--uninstall` | — | 关 | 转调 `scripts/uninstall.sh --home "$HOME_DIR"`（注意：**不会**转发 `--purge`，要清数据得直接调 `uninstall.sh`） |
| `-h` / `--help` | — | — | 打印用法后 `exit 0` |

常用组合：

```bash
bash scripts/deploy.sh --yes                                  # 默认装到仓库根、8131、100 万
bash scripts/deploy.sh --home ~/simstock --yes                # 装到别处（会把代码同步过去）
bash scripts/deploy.sh --port 8132 --capital 500000 --yes     # 换端口 + 改初始资金
bash scripts/deploy.sh --no-service --yes                     # 只初始化，不装自启
bash scripts/deploy.sh --with-cron --yes                      # 没有 schedule 工具的 agent 用这个
```

**部署到仓库以外（`--home` ≠ 仓库目录）时会发生什么**：脚本会先把运行文件复制到目标目录——`*.py`、`dashboard.html`、`tasks.json`、`universes/*.json`，再在目标目录里生成 `config.json` 并建好 `data/`、`reports/`。所以 `/tmp/xxx` 这种地方也能直接跑起来。注意它**不动**目标目录里已有的 `data/`、`reports/`、`config.json`（那是运行数据与个性化配置），也**不复制** `scripts/`、`docs/`、`AGENTS.md`——`deploy.sh`/`uninstall.sh` 仍然在仓库里执行。

### 3.1 其它脚本的参数

| 脚本 | 参数 | 说明 |
|---|---|---|
| `scripts/bootstrap.py` | `--home PATH`、`--capital N`、`--force` | 只建目录/写账本。`--force` 会先备份旧账本再重置。账本已存在且无 `--force` 时打印「已存在，跳过初始化」 |
| `scripts/install_service.sh` | `--home PATH`、`--python PATH`、`--port N`、`--uninstall`、`--no-start`、`-h` | 单独注册/卸载常驻服务 |
| `scripts/uninstall.sh` | `--home PATH`、`--purge`、`--yes`、`-h` | 停服务 + 杀残留 + 清 cron 标记块；`--purge` 才删数据 |

---

## 4. macOS 与 Linux 的差别

### 4.1 macOS（launchd）

```bash
bash scripts/deploy.sh --yes
```

写出的文件：

```
~/Library/LaunchAgents/com.simstock.watchdog.plist
```

内容要点（由 `install_service.sh` 生成）：

| plist 键 | 值 |
|---|---|
| `Label` | `com.simstock.watchdog` |
| `ProgramArguments` | `[<python 绝对路径>, <home>/simstock_watchdog.py]` |
| `WorkingDirectory` | `<home>` |
| `EnvironmentVariables` | `PATH`（含 python 所在目录）、`SIMSTOCK_HOME`、`SIMSTOCK_PORT` |
| `RunAtLoad` / `KeepAlive` | 都是 `true`（登录即起、**被杀自动重启**） |
| `ThrottleInterval` | `10` 秒 |
| `StandardOutPath` / `StandardErrorPath` | `<home>/data/watchdog.out.log` / `.err.log` |

装载流程：`launchctl bootout gui/$(id -u)/com.simstock.watchdog`（清旧的）→ `launchctl bootstrap gui/$(id -u) <plist>` → 失败回退 `launchctl load -w <plist>`。

检查：

```bash
plutil -lint ~/Library/LaunchAgents/com.simstock.watchdog.plist
launchctl print "gui/$(id -u)/com.simstock.watchdog" | head -10
tail -n 20 ~/simstock/data/watchdog.out.log
```

### 4.2 Linux（systemd user unit）

```bash
bash scripts/deploy.sh --yes
```

写出的文件：

```
~/.config/systemd/user/simstock-watchdog.service
```

关键行：`WorkingDirectory=<home>`、`ExecStart=<python> <home>/simstock_watchdog.py`、`Restart=always`、`RestartSec=10`、`Environment=SIMSTOCK_HOME=... SIMSTOCK_PORT=...`，`WantedBy=default.target`。装载：`systemctl --user daemon-reload && systemctl --user enable --now simstock-watchdog.service`。

检查：

```bash
systemctl --user status simstock-watchdog.service --no-pager
journalctl --user -u simstock-watchdog.service -n 50 --no-pager
```

**脚本不会替你执行 `loginctl enable-linger`**（那是改系统状态）。想让服务在未登录时也跑，自己确认后执行：

```bash
loginctl enable-linger "$USER"
```

### 4.3 一个用户只能装一份自启服务（重要）

launchd 的 label 是 `com.simstock.watchdog`、systemd 的 unit 是 `simstock-watchdog.service`——**每个用户全局只有一个**。所以：

- **不要给同一个用户装两份**（比如 `~/simstock` 和 `~/simstock2` 各跑一次 `deploy.sh`）。后装的那份会覆盖前一份的 plist/unit，结果只有一个目录有看门狗，另一个目录的看板/监控再也不自愈。
- 想换部署目录：**先卸旧的，再装新的**。

```bash
bash scripts/uninstall.sh --home ~/simstock        # 先停掉旧的
bash scripts/deploy.sh   --home ~/simstock2 --yes  # 再装新的
```

- `install_service.sh` 在覆盖指向别的目录的 plist/unit 之前会**打印旧指向**；`uninstall.sh --home <某个目录>` 只在 plist/unit 的 `WorkingDirectory` **等于该目录时**才动它，否则只警告并给出手动命令——所以「卸 A 目录」不会顺手拆掉「B 目录」的服务。

多份部署本身不禁止（数据各管各的），但**只有一个能开机自启**；其余的需要手动 `nohup`（见 §9.1）。

**脚本不会替你执行 `loginctl enable-linger`**（那是改系统状态）。想让服务在未登录时也跑，自己确认后执行：

```bash
loginctl enable-linger "$USER"
```

---

### 4.4 Windows（计划任务 / 实验性支持）

Windows 走独立脚本，不用 bash：

```powershell
# 默认装到 %USERPROFILE%\simstock，端口 8131
powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1

# 换目录与端口
powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1 -Home "D:\simstock" -Port 8132

# 只装不注册计划任务
powershell -ExecutionPolicy Bypass -File scripts\deploy.ps1 -NoService
```

它做的事与 `deploy.sh` 对齐：探测 Python → `pip install requests` → 复制文件（跳过 `data/`
`reports/`）→ 写 `config.json` → 初始化账本 → 注册计划任务 `simstock-watchdog`（**只注册
看门狗**，三个子服务由看门狗拉起）→ 轮询看板 60 秒 → 跑 `health_check.py`。

**平台差异的处理方式**（都收在 `compat.py`）：

| 能力 | macOS / Linux | Windows |
|---|---|---|
| 跨进程锁 | `fcntl.flock` | `msvcrt.locking` + 重试循环（模拟阻塞语义） |
| 进程判活 | `os.kill(pid, 0)` | `OpenProcess` + `GetExitCodeProcess` |
| 僵尸检测 | `/proc/<pid>/stat` 或 `ps -o stat=` | 无僵尸概念，恒 False |
| 子进程脱离 | `start_new_session=True` | `DETACHED_PROCESS \| CREATE_NEW_PROCESS_GROUP` |
| 控制台编码 | UTF-8 默认 | 入口 `reconfigure(encoding="utf-8")` |

**已知限制（读之前先知道）**：
- Windows 分支**未在真实 Windows 机器上长期验证**，`[待验证]` 标注处优先怀疑。
- 计划任务只有「登录时启动 + 崩溃重启 3 次」，没有 launchd 的 `KeepAlive` 等价物；
  机器重启后需要用户登录才会拉起。
- 定时任务（8 条）仍需 agent 读 `tasks.json` 创建；没有 agent 平台时用 Windows
  任务计划程序手工建，语法与 `rrule` 不同，不要照抄 cron。
- 看板绑定在 `127.0.0.1`，Windows 防火墙一般不会拦本机回环，但若开了第三方防火墙需放行。

## 5. `--with-cron`：什么时候用，有什么风险

### 5.1 用它之前先想清楚

`tasks.json` 里那 8 个定时任务有**两种落地方式**，选一种，不要重复：

| 你的环境 | 用哪种 |
|---|---|
| 有 schedule / 定时任务类工具（DeepSeek Harness、WorkBuddy 等 agent 平台） | 让 agent 读 `tasks.json` 的 `rrule` 创建任务，**不要**再写 cron |
| 纯命令行、没有 agent | `--with-cron` 或自己 `crontab -e` |

### 5.2 它会写什么

```bash
bash scripts/deploy.sh --with-cron --yes
```

写入当前用户 crontab，**用标记块界定自己的条目**：

```
# simstock-managed begin (deploy.sh 生成，勿手改；删除本块即可停用)
CRON_TZ=Asia/Shanghai
PATH=<python 所在目录>:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
15 9 * * 1-5 cd /Users/you/simstock && /opt/homebrew/bin/python3 daily_ops.py premarket  # simstock:premarket
5 10 * * 1-5 cd /Users/you/simstock && /opt/homebrew/bin/python3 intraday_monitor.py --once  # simstock:intraday_1005
...（共 8 条，时点与命令来自 tasks.json；命令开头的 python3 会被替换成部署时探测到的解释器绝对路径）
# simstock-managed end
```

写入前用 `awk` **只删除标记块内的行**，块外的用户条目原样保留。`uninstall.sh` 也按同样的标记块清理。

对应的时间点（`tasks.json`）：

| id | cron | 时间 | 命令 |
|---|---|---|---|
| `premarket` | `15 9 * * 1-5` | 09:15 工作日 | `daily_ops.py premarket` |
| `intraday_1005` | `5 10 * * 1-5` | 10:05 | `intraday_monitor.py --once` |
| `intraday_1030` | `30 10 * * 1-5` | 10:30 | `intraday_monitor.py --once` |
| `intraday_1330` | `30 13 * * 1-5` | 13:30 | `intraday_monitor.py --once` |
| `intraday_1400` | `0 14 * * 1-5` | 14:00 | `intraday_monitor.py --once` |
| `intraday_1430` | `30 14 * * 1-5` | 14:30 | `intraday_monitor.py --once` |
| `digest` | `35 15 * * 1-5` | 15:35 | `daily_digest.py` |
| `weekly` | `0 10 * * 6` | 周六 10:00 | `daily_ops.py weekly` |

> 盘中这 5 个检查点只是**显式汇报点**；真正的高频风控节拍由常驻进程 `live_monitor` 承担（默认 10 秒一轮），不依赖 cron。

### 5.3 风险（都会实际发生，别忽略）

1. **`CRON_TZ` 不一定被支持**。Vixie cron / cronie 认它，busybox cron、部分老系统会**静默忽略**，按系统本地时区触发——容器里通常是 UTC，`15:35` 会变成北京时间 23:35。验证：`date` 与 `timedatectl`。
2. **cron 的 `PATH` 极短**。脚本已经在块里写了 `PATH=<python 目录>:...`，但如果你手动改条目，务必用 python 绝对路径，否则会用系统 python 且缺 `requests`。
3. **cron 的工作目录是 `$HOME`**。所有脚本都要求「在部署目录下执行」（`config.py` 默认 `home` = 代码所在目录），所以每条命令都带 `cd <home> &&`。
4. **`crontab -l | crontab -` 的经典事故**：如果 `crontab -l` 本身失败（无权限、cron 服务没起），`awk` 拿到空输入，写回后就清空了你的全部 crontab。`deploy.sh` 用 `crontab -l 2>/dev/null | awk ... || true` 且随后追加标记块，已经尽量规避，但**第一次跑之前建议先 `crontab -l > ~/crontab.backup`**。
5. **macOS 上 cron 需要给终端「完全磁盘访问权限」**，否则 `crontab` 命令会失败。macOS 更推荐 launchd（`deploy.sh` 默认就是它）。

---

## 6. 验证安装是否成功

先记住两种判据的区别，别互相混淆：

| 判据 | 谁用 | 标准 |
|---|---|---|
| 看板 `HTTP 200` | `deploy.sh` 第 6 步，**唯一硬判据** | 30 秒内拿到 200 就算部署成功 |
| `health_check.py` 退出码 | 人手验证 / agent 二次验证 | 期望 `0`；但**全新账户首轮行情返回前必然非零**，所以 `deploy.sh` 只把它当警告 |

按顺序做四件事（第 2 步若失败，等 1~2 分钟再跑一次）：

```bash
# 1) 看板返回 200
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8131/dashboard.html
# 期望：200

# 2) 系统自检（退出码 0 = 全通过）
cd ~/simstock && python3 health_check.py; echo "exit=$?"
# 期望：[自检通过] / exit=0

# 3) dashboard.json 的时间戳是「刚刚」
python3 -c "import json;d=json.load(open('/Users/you/simstock/dashboard.json'));print(d['updated'], len(d['positions']), '只持仓')"
# 期望：当前时间附近（几十秒内）；全新账户 0 只持仓

# 4) 账本状态正确
python3 -c "import json;d=json.load(open('/Users/you/simstock/data/portfolio.json'));print('初始',d['initial_capital'],'现金',d['cash'],'持仓',len(d['positions']))"
# 期望：初始 1000000.0 现金 1000000.0 持仓 0
```

`health_check.py` 会逐项打印 `✓` / `✗`，分五段：进程（`live_monitor`/`intraday_monitor` 的 pid 是否指向活进程）、看板服务（HTTP 200）、看板数据（`dashboard.json` 含 `positions`/`all_trades`/`account`/`nav`、持仓含 `pnl_amt`）、账目一致性（总资产自洽、无同日同标的重复卖出、现金非负、整手）、结论。

**全新账户第一次跑必然有 `✗`**（`dashboard.json` 还没生成、pid 文件还没写），因为行情要等第一轮轮询。`deploy.sh` 因此只把它当警告。等 1~2 分钟再跑一次即可。

想立刻生成第一份数据：

```bash
cd ~/simstock && python3 intraday_monitor.py --once
```

---

## 7. 升级

```bash
cd ~/simstock
git pull --ff-only
bash scripts/deploy.sh --yes      # 幂等：重写 config.json、跳过已有账本、重装服务（bootout → bootstrap）
```

不需要先 `uninstall.sh`——`deploy.sh` 重装服务时会先 `bootout` / `disable` 旧的再装新的，不会出现两份。

升级后让新代码/新配置生效（`deploy.sh` **没有** `--restart` 参数，重启靠系统服务管理器）：

```bash
# macOS：整服务重启（看门狗 + 它管的三个子进程按新配置重新拉起）
launchctl kickstart -k "gui/$(id -u)/com.simstock.watchdog"

# Linux
systemctl --user restart simstock-watchdog.service
```

`deploy.sh` 重复跑的行为：

- 已有 `config.json` → 备份成 `config.json.bak.<时间戳>` 后重写（**会覆盖你手改进 config.json 的风控参数**，手改过就先把 `risk`/`breakout` 段抄回去，或 `cp config.json config.my.json` 落一份）。
- 已有账本 → `bootstrap.py` 打印「已存在，跳过初始化」，账户不变。
- 服务已装 → 先 `bootout` / `disable` 旧的再装新的，不会出现两份。

---

## 8. 卸载

```bash
bash scripts/uninstall.sh --home ~/simstock                 # 默认：保留 data/ 与 reports/
bash scripts/uninstall.sh --home ~/simstock --purge --yes   # 连数据一起删（不可恢复）
```

`uninstall.sh` 做四件事：

1. **停服务**：macOS `launchctl bootout` + 删 plist；Linux `systemctl --user disable --now` + 删 unit。
2. **杀残留**：按 `data/*.pid` 杀 `live_monitor`/`intraday_monitor`；按 `config.py` 里的端口找 `serve_dashboard.py` 杀（**只杀命令行里确实是 `serve_dashboard.py` 的进程**，别的占用者跳过）；再 `pgrep -f simstock_watchdog.py` 收一遍。

> **不要 `rm data/*.pid` 或 `data/watchdog.lock`**。这些文件是 flock 的载体：进程持有的是 inode，删掉文件后新进程会在同一路径新建一个，两份就都以为自己是唯一实例了（2026-12-22 排查时踩过一次）。要重启就杀进程，锁由内核自动释放；文件里的 pid 只是给 `health_check` 看的，不参与互斥判定。
3. **清 cron**：删 `# simstock-managed begin/end` 之间的行，其他条目保留。
4. **数据处理**：默认保留 `data/`、`reports/`、`config.json`；`--purge` 才删 `data/`、`reports/`、`dashboard.json`。**非 tty 下 `--purge` 必须配 `--yes`**，否则跳过删除并给出手动命令。

脚本文件本身留在部署目录，要彻底清干净就手动 `rm -rf` 那个目录：

```bash
rm -rf ~/simstock
```

---

## 9. 没有 systemd 的 Linux：cron + nohup 兜底

容器、WSL、纯 SSH 老系统上 `systemctl --user` 常常不可用（`Failed to connect to bus`）。`install_service.sh` 检测到这种情况会**打印提示并跳过注册**，`deploy.sh` 继续走完，退出码仍是 0——也就是「装好了，但不会自启」。

那种情况下自己兜底，两步：

### 9.1 先把看门狗常驻起来

```bash
cd ~/simstock
nohup python3 simstock_watchdog.py >> data/watchdog.out.log 2>&1 &
```

看门狗每 60 秒检查三个子服务（看板按端口探测、两个监控按 pid 文件探测），挂了就拉起。它自己不会退出，所以只需要保它一个。

### 9.2 再用 cron 保看门狗（可选，但不做就重启即失守）

```bash
crontab -e
```

加两行（路径换成你的）：

```cron
# 每 5 分钟确认看门狗还活着，挂了就重拉
*/5 * * * * pgrep -f simstock_watchdog.py >/dev/null || nohup python3 /home/you/simstock/simstock_watchdog.py >> /home/you/simstock/data/watchdog.out.log 2>&1 &
```

再验证一遍：

```bash
pgrep -af simstock_watchdog.py
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8131/dashboard.html
cd ~/simstock && python3 health_check.py; echo "exit=$?"
```

### 9.3 也可以只靠 cron 跑一次性任务

没有 systemd timer 时，业务定时任务就用 `--with-cron`（或手写 crontab）：`daily_ops.py premarket`、`intraday_monitor.py --once`、`daily_digest.py`、`daily_ops.py weekly` 都是一次性脚本，跑完即退，不依赖常驻服务。

---

## 10. 安装常见失败

| 报错 | 原因 | 处理 |
|---|---|---|
| `自动探测失败：没找到 >=3.8 的 python` | PATH 里没有合格解释器 | `bash scripts/deploy.sh --python "$(command -v python3)" --yes` |
| `requests 安装失败` + `PEP 668 externally-managed` | Debian 12+ / Homebrew python 的 externally-managed 限制 | `python3 -m pip install --user --break-system-packages requests`，或 `apt install python3-requests` |
| `缺少 curl` | 极简镜像 | `apt install curl` |
| **Windows**: `schannel: AcquireCredentialsHandle failed: SEC_E_NO_CREDENTIALS (0x8009030e)` | Git for Windows 默认用 Schannel（走 Windows SSPI/CAPI）。clone **公开仓库**时本该不需要任何凭据，所以这个错说明进程**建不出 TLS 客户端凭证句柄**，不是 GitHub 认证问题。常见诱因：进程没有用户 profile（服务/SYSTEM 账户、受限沙箱里跑）、`http.sslCert` 配了失效证书、杀软 HTTPS 扫描拦截 SSPI | 先换后端绕开 SSPI：`git -c http.sslBackend=openssl clone https://github.com/co10rway/simstock.git simstock`；长期：`git config --global http.sslBackend openssl`。排查残留证书：`git config --show-origin --get-regexp ssl`，有 `http.sslCert` 就 `git config --global --unset http.sslCert`。仍是 schannel 报错且必须用它时，检查是否在非交互账户下运行（换成登录用户身份），并关掉杀软的 HTTPS 扫描 |
| `端口 8131 已被占用` | 旧进程或别的服务 | `lsof -nP -iTCP:8131`；杀掉旧进程或 `--port 8132` 重跑 |
| `30 秒内未拿到 HTTP 200` | 服务没起来 | 脚本已打印三个日志尾部；按 [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) §1 走 |
| `health_check` 返回非零 | 全新账户还没行情数据 | 正常，等 1~2 分钟或先跑 `python3 intraday_monitor.py --once` |
| launchd 装不上 | python 路径不可执行 / plist 语法 | `plutil -lint ~/Library/LaunchAgents/com.simstock.watchdog.plist`，或 `bash scripts/install_service.sh --home ~/simstock --python "$(command -v python3)"` |
| systemd 装不上 | 没有 user session | 见 §9，或 `loginctl enable-linger "$USER"` |

---

## 11. 装完的目录长什么样

```
~/simstock/
├── config.json                 ← deploy.sh 生成（5 个键；其余走代码默认值）
├── config.example.json         ← 完整字段示例，想调风控参数抄这里
├── dashboard.json              ← 看板数据，运行时生成，可安全删除（会重建）
├── dashboard.html              ← 看板前端，零外部依赖
├── AGENTS.md                   ← 给 AI agent 的部署协议
├── tasks.json                  ← 8 个定时任务（cron + rrule 双份）
├── data/                       ← ★ 账本目录，卸载默认保留
│   ├── portfolio.json          ← 唯一真相：现金、持仓、成交、逐日结算
│   ├── portfolio.json.lock     ← flock 锁文件（空文件，别删）
│   ├── nav_history.csv         ← 逐日净值
│   ├── journal_YYYY-MM-DD.jsonl← 当日成交流水
│   ├── reasoning.jsonl         ← 决策留痕
│   ├── worklog.jsonl           ← 成交流水文本
│   ├── events.jsonl            ← 事件流（滚动 500 条）
│   ├── live_monitor.pid        ← 单例锁（flock 持有，文件内 pid 仅供观察）
│   ├── intraday_monitor.pid    ← 单例锁（同上）
│   ├── watchdog.lock           ← 看门狗单例锁（同上）
│   ├── watchdog.out.log        ← 看门狗自己的日志
│   ├── watchdog.err.log        ← 子进程 stderr（异常栈）
│   ├── live.out.log            ← live_monitor 的 stdout（看门狗拉起后写这里）
│   ├── intraday.out.log        ← intraday_monitor 的 stdout
│   └── dash.out.log            ← serve_dashboard 的 stdout
├── reports/
│   ├── report_YYYY-MM-DD.md    ← 每日日报
│   └── report_latest.md
├── premarket_latest.md         ← 盘前早报
├── weekly_latest.md            ← 周度复盘
├── universes/
│   └── default.json            ← 自选池（25 核心 + 4 战术）
└── scripts/
    ├── deploy.sh               ← 一键部署
    ├── bootstrap.py            ← 账户初始化
    ├── install_service.sh      ← 注册/卸载系统服务
    └── uninstall.sh            ← 卸载
```

看板只监听 `127.0.0.1`，不出本机。要在另一台机器上看，用 SSH 端口转发，不要改 `host`：

```bash
ssh -L 8131:127.0.0.1:8131 you@server
```
