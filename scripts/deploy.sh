#!/usr/bin/env bash
# simstock 一键部署：环境检查 → 依赖 → config.json → 账户初始化 → 系统服务 → 健康检查 → 横幅。
# 非交互优先：非 tty 或带 --yes 时绝不读 stdin。
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd -- "$SCRIPT_DIR/.." && pwd)"

HOME_DIR="$REPO_ROOT"
PYTHON_BIN=""
PORT=8131
CAPITAL=1000000
UNIVERSE_FILE="universes/default.json"
ASSUME_YES=0
NO_SERVICE=0
NO_START=0
WITH_CRON=0
DO_UNINSTALL=0
FORCE=0

usage() {
  cat <<'EOF'
用法: deploy.sh [选项]

  --home PATH        部署目录（默认：仓库根，即脚本上级目录）
  --python PATH      python 解释器（默认自动探测 >=3.8）
  --port N           看板端口（默认 8131）
  --capital N        初始模拟资金（默认 1000000）
  --universe FILE    自选池文件（默认 universes/default.json）
  --yes, -y          跳过所有确认；非 tty 时自动等效
  --no-service       只初始化，不装系统服务
  --no-start         装服务但不立即启动
  --with-cron        额外把 tasks.json 的 cron 写进用户 crontab
  --force            重置账本（透传 bootstrap.py，会丢历史）
  --uninstall        转调 uninstall.sh
  -h, --help         显示本帮助

示例:
  bash scripts/deploy.sh --yes
  bash scripts/deploy.sh --home ~/simstock --python /usr/bin/python3 --port 8132 --yes
  bash scripts/deploy.sh --with-cron --yes
EOF
}

die() { printf '[错误] %s\n' "$*" >&2; exit 1; }
warn() { printf '[警告] %s\n' "$*" >&2; }
say() { printf '%s\n' "$*"; }
step() { printf '\n[%s] %s\n' "$1" "$2"; }

confirm() {
  local prompt="$1" ans=""
  if [[ "$ASSUME_YES" -eq 1 || ! -t 0 ]]; then
    return 0
  fi
  read -r -p "$prompt [y/N] " ans || true
  case "$ans" in
    y|Y|yes|YES) return 0 ;;
    *) return 1 ;;
  esac
}

set_opt() {
  case "$1" in
    --home) HOME_DIR="$2" ;;
    --python) PYTHON_BIN="$2" ;;
    --port) PORT="$2" ;;
    --capital) CAPITAL="$2" ;;
    --universe) UNIVERSE_FILE="$2" ;;
    *) die "内部错误：未知选项 $1" ;;
  esac
}

while [[ $# -gt 0 ]]; do
  arg="$1"
  case "$arg" in
    --home|--python|--port|--capital|--universe)
      [[ $# -ge 2 ]] || die "$arg 需要一个值"
      set_opt "$arg" "$2"
      shift 2
      ;;
    --home=*|--python=*|--port=*|--capital=*|--universe=*)
      set_opt "${arg%%=*}" "${arg#*=}"
      shift
      ;;
    --yes|-y) ASSUME_YES=1; shift ;;
    --no-service) NO_SERVICE=1; shift ;;
    --no-start) NO_START=1; shift ;;
    --with-cron) WITH_CRON=1; shift ;;
    --force) FORCE=1; shift ;;
    --uninstall) DO_UNINSTALL=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数: ${arg}（--help 查看用法）" ;;
  esac
done

[[ "$PORT" =~ ^[0-9]+$ ]] || die "--port 必须是数字: $PORT"
[[ "$CAPITAL" =~ ^[0-9]+([.][0-9]+)?$ ]] || die "--capital 必须是数字: $CAPITAL"

if [[ "$DO_UNINSTALL" -eq 1 ]]; then
  exec bash "$SCRIPT_DIR/uninstall.sh" --home "$HOME_DIR"
fi

py_version_ok() {
  "$1" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 8) else 1)' >/dev/null 2>&1
}

py_candidates() {
  local cand
  for cand in python3.12 python3.11 python3 /opt/homebrew/bin/python3; do
    if command -v "$cand" >/dev/null 2>&1; then
      command -v "$cand"
    elif [[ -x "$cand" ]]; then
      printf '%s\n' "$cand"
    fi
  done
}

# 按优先级取第一个 >=3.8 的解释器；若其中某个已带 requests，优先用它（少一步 pip 安装）
detect_python() {
  local p first=""
  while IFS= read -r p; do
    [[ -n "$p" ]] || continue
    py_version_ok "$p" || continue
    if "$p" -c 'import requests' >/dev/null 2>&1; then
      printf '%s' "$p"
      return 0
    fi
    [[ -n "$first" ]] || first="$p"
  done < <(py_candidates)
  [[ -n "$first" ]] || return 1
  printf '%s' "$first"
}

if [[ -z "$PYTHON_BIN" ]]; then
  if ! PYTHON_BIN="$(detect_python)"; then
    die "$(printf '自动探测失败：没找到 >=3.8 的 python。\n  请用 --python 指定，例如: --python %s' "$(command -v python3 || echo /usr/bin/python3)")"
  fi
fi

DATA_DIR="$HOME_DIR/data"
REPORTS_DIR="$HOME_DIR/reports"
CONFIG_PATH="$HOME_DIR/config.json"
TMP_DIR="$(mktemp -d "${TMPDIR:-/tmp}/simstock-deploy.XXXXXX")"
trap 'rm -rf "$TMP_DIR"' EXIT

run_py() { "$PYTHON_BIN" "$@"; }

# ---------------------------------------------------------------- 0 目标目录
if [[ ! -d "$HOME_DIR" ]]; then
  mkdir -p "$HOME_DIR" || die "无法创建部署目录: $HOME_DIR"
  say "已创建部署目录: $HOME_DIR"
fi
if ! HOME_DIR="$(cd -- "$HOME_DIR" && pwd)"; then
  die "无法进入部署目录: ${HOME_DIR}（是文件而不是目录？权限不足？）"
fi

if [[ "$HOME_DIR" != "$REPO_ROOT" ]]; then
  say "目标目录 $HOME_DIR 与仓库 $REPO_ROOT 不同，同步运行文件（不动 data/、reports/、config.json）"
  shopt -s nullglob
  for f in "$REPO_ROOT"/*.py; do cp -f "$f" "$HOME_DIR/"; done
  for f in "$REPO_ROOT"/dashboard.html "$REPO_ROOT"/tasks.json; do
    [[ -f "$f" ]] && cp -f "$f" "$HOME_DIR/"
  done
  shopt -u nullglob
  if [[ -d "$REPO_ROOT/universes" ]]; then
    mkdir -p "$HOME_DIR/universes"
    cp -f "$REPO_ROOT"/universes/*.json "$HOME_DIR/universes/" 2>/dev/null || true
  fi
fi

# ---------------------------------------------------------------- 1 环境检查
step 1/7 "环境检查"
[[ -x "$PYTHON_BIN" ]] || die "python 不可执行: $PYTHON_BIN"
PY_VER="$("$PYTHON_BIN" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')" \
  || die "无法运行 ${PYTHON_BIN}，请用 --python 指定可用的解释器"
"$PYTHON_BIN" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3, 8) else 1)' \
  || die "python 版本过低: ${PY_VER}（需要 >=3.8）"
say "python      : $PYTHON_BIN ($PY_VER)"

command -v curl >/dev/null 2>&1 || die "缺少 curl，健康检查无法进行。请先安装 curl（macOS 自带；Debian/Ubuntu: apt install curl）"
say "curl        : $(command -v curl)"

for f in config.py portfolio.py simstock_watchdog.py; do
  [[ -f "$HOME_DIR/$f" ]] || die "仓库文件缺失: $HOME_DIR/${f}（请在完整仓库内运行本脚本）"
done
say "核心文件    : config.py portfolio.py simstock_watchdog.py 齐全"

if [[ ! -f "$HOME_DIR/dashboard.html" ]]; then
  warn "缺少 $HOME_DIR/dashboard.html，看板将返回 404"
fi

mkdir -p "$DATA_DIR" "$REPORTS_DIR"

# ---------------------------------------------------------------- 2 依赖
step 2/7 "依赖检查（requests）"
if run_py -c 'import requests' >/dev/null 2>&1; then
  say "requests    : 已安装"
else
  say "requests    : 缺失，尝试 $PYTHON_BIN -m pip install --user requests"
  if ! run_py -m pip --version >/dev/null 2>&1; then
    die "$(printf '该 python 没有可用的 pip，请手动安装 requests 后重跑：\n  %s -m ensurepip --upgrade\n  %s -m pip install --user requests\n或用已带 requests 的解释器: bash scripts/deploy.sh --python /usr/bin/python3' "$PYTHON_BIN" "$PYTHON_BIN")"
  fi
  run_py -m pip install --user requests >"$TMP_DIR/pip.log" 2>&1 || true
  if run_py -c 'import requests' >/dev/null 2>&1; then
    say "requests    : 安装成功"
  else
    tail -n 15 "$TMP_DIR/pip.log" >&2 || true
    die "$(printf 'requests 安装失败（%s）。常见原因与处理：\n  1) PEP 668 externally-managed（Debian 12+ / Homebrew / uv 管理的 python）:\n     %s -m pip install --user --break-system-packages requests\n  2) 无网络或需要代理: 配好 pip 源后重跑\n  3) 改用系统包管理器: apt install python3-requests / brew install python-requests\n  4) 换一个已带 requests 的解释器: bash scripts/deploy.sh --python /opt/homebrew/bin/python3' "$PY_VER" "$PYTHON_BIN")"
  fi
fi

# ---------------------------------------------------------------- 3 config.json
step 3/7 "生成 config.json"
if [[ -f "$CONFIG_PATH" ]]; then
  BAK="$CONFIG_PATH.bak.$(date +%Y%m%d%H%M%S)"
  cp -f "$CONFIG_PATH" "$BAK"
  say "已备份旧配置: $BAK"
fi
run_py - "$CONFIG_PATH" "$PORT" "$CAPITAL" "$UNIVERSE_FILE" <<'PYCODE'
import json
import sys

path, port, capital, universe = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), sys.argv[4]
cfg = {
    "host": "127.0.0.1",
    "port": port,
    "timezone": "Asia/Shanghai",
    "initial_capital": capital,
    "universe_file": universe,
}
with open(path, "w", encoding="utf-8") as f:
    f.write(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
PYCODE
say "已写入 ${CONFIG_PATH}（其余字段由 config.py 的 DEFAULTS 合并）"

if command -v lsof >/dev/null 2>&1; then
  BUSY="$(lsof -ti "tcp:$PORT" 2>/dev/null | head -n 3 || true)"
  if [[ -n "$BUSY" ]]; then
    warn "端口 $PORT 已被占用（pid: $(printf '%s' "$BUSY" | tr '\n' ' ')），新服务可能起不来。"
    warn "查占用者: lsof -nP -iTCP:${PORT}；换端口重跑: --port $((PORT + 1))"
  fi
fi

# ---------------------------------------------------------------- 4 账户初始化
step 4/7 "初始化账户"
if [[ "$FORCE" -eq 1 && -f "$DATA_DIR/portfolio.json" ]]; then
  if ! confirm "== --force 会重置账本 data/portfolio.json（旧文件会先备份成 .bak.<时间戳>），继续？"; then
    die "已取消（未改动账本）。去掉 --force 可保留现有账户。"
  fi
fi
BOOT_ARGS=(--home "$HOME_DIR" --capital "$CAPITAL")
if [[ "$FORCE" -eq 1 ]]; then
  BOOT_ARGS+=(--force)
fi
run_py "$SCRIPT_DIR/bootstrap.py" "${BOOT_ARGS[@]}" || die "bootstrap.py 失败，账本未初始化"

# ---------------------------------------------------------------- 5 系统服务
step 5/7 "注册常驻服务"
SERVICE_STATE="已注册（开机自启 + 崩溃自动拉起）"
if [[ "$NO_SERVICE" -eq 1 ]]; then
  SERVICE_STATE="跳过（--no-service，需手动常驻）"
  say "[--no-service] 跳过服务注册。手动常驻："
  say "  cd \"$HOME_DIR\" && nohup \"$PYTHON_BIN\" simstock_watchdog.py >> data/watchdog.out.log 2>&1 &"
elif [[ "$NO_START" -eq 1 ]]; then
  if bash "$SCRIPT_DIR/install_service.sh" --home "$HOME_DIR" --python "$PYTHON_BIN" --port "$PORT" --no-start; then
    SERVICE_STATE="已登记，未启动（--no-start，下次登录自动拉起）"
    say "[--no-start] 服务已登记但未启动，下次登录/开机自动拉起"
  else
    SERVICE_STATE="登记失败（见上方提示）"
    warn "服务登记未完成，请按上面的提示排查后重跑本脚本"
  fi
else
  if bash "$SCRIPT_DIR/install_service.sh" --home "$HOME_DIR" --python "$PYTHON_BIN" --port "$PORT"; then
    say "服务注册完成"
  else
    SERVICE_STATE="注册失败（当前为手动模式，见上方提示）"
    warn "服务注册失败，请按上面的提示排查；本次部署转为手动模式"
  fi
fi

# ---------------------------------------------------------------- 6 健康检查
step 6/7 "健康检查"
URL="http://127.0.0.1:$PORT/dashboard.html"
JSON_URL="http://127.0.0.1:$PORT/dashboard.json"

# 只认「自己的看板」：HTTP 200 会被端口上恰好存在的别的服务骗过（真实踩过：
# 端口被占时 serve_dashboard 直接 Bind 失败，而 curl 拿到的是别人的 200/404）。
# 因此额外要求 dashboard.json 能取回且含 account/updated 字段。
probe_dashboard() {
  local body
  body="$(curl -s -m 2 "$JSON_URL" 2>/dev/null || true)"
  [[ -n "$body" ]] || return 1
  printf '%s' "$body" | grep -q '"account"' || return 1
  printf '%s' "$body" | grep -q '"updated"' || return 1
  return 0
}

tail_logs() {
  local f
  for f in "$DATA_DIR/watchdog.err.log" "$DATA_DIR/live.out.log" "$DATA_DIR/watchdog.out.log"; do
    if [[ -f "$f" ]]; then
      say "--- tail -n 20 $f ---"
      tail -n 20 "$f" || true
    fi
  done
  [[ -f "$DATA_DIR/watchdog.err.log" ]] || say "（三个日志都还不存在：服务可能没启动）"
}

if [[ "$NO_SERVICE" -eq 1 || "$NO_START" -eq 1 ]]; then
  code="$(curl -s -o /dev/null -m 2 -w '%{http_code}' "$URL" 2>/dev/null || true)"
  if [[ "$code" == "200" ]] && probe_dashboard; then
    say "端口 $PORT 上已有看板响应（HTTP 200）——可能是别的部署实例，本次未启动新服务"
  else
    say "本次未启动服务，跳过健康检查。启动后自测："
    say "  curl -s -o /dev/null -w '%{http_code}\\n' $URL   # 期望 200"
  fi
else
  say "轮询 ${URL}（最多 30 秒）"
  HTTP_OK=0
  for i in $(seq 1 30); do
    code="$(curl -s -o /dev/null -m 2 -w '%{http_code}' "$URL" 2>/dev/null || true)"
    if [[ "$code" == "200" ]] && probe_dashboard; then
      HTTP_OK=1
      say "看板已就绪（${i}s，HTTP 200）"
      break
    fi
    sleep 1
  done
  if [[ "$HTTP_OK" -ne 1 ]]; then
    if [[ "$code" == "200" ]]; then
      warn "端口 $PORT 返回 200，但 ${JSON_URL} 取不到看板数据——该端口上跑的不是 simstock 看板"
      warn "（常见原因：端口被别的东西占着，serve_dashboard 启动时 Bind 失败）"
      warn "处理：换一个端口重跑，例如 --port $((PORT + 1))"
    else
      warn "30 秒内未拿到 HTTP 200（最后一次: ${code:-000}）"
    fi
    tail_logs
    say ""
    say "排查顺序："
    say "  1) 端口是否被占: lsof -nP -iTCP:$PORT | head"
    say "  2) 服务状态: launchctl print gui/$(id -u)/com.simstock.watchdog 或 systemctl --user status simstock-watchdog.service"
    say "  3) 手动前台跑一次: cd \"$HOME_DIR\" && \"$PYTHON_BIN\" simstock_watchdog.py"
    exit 1
  fi

  if [[ -f "$HOME_DIR/health_check.py" ]]; then
    say ""
    say "运行 health_check.py"
    if ( cd "$HOME_DIR" && "$PYTHON_BIN" health_check.py ); then
      say "health_check 通过"
    else
      warn "health_check 返回非零（全新账户在首轮行情返回前会出现：dashboard.json 未生成 / 进程 pid 不存在）"
      warn "这不阻塞部署；等 1-2 分钟后再跑一次: cd \"$HOME_DIR\" && \"$PYTHON_BIN\" health_check.py"
    fi
  fi
fi

# ---------------------------------------------------------------- 7 定时任务 + 横幅
step 7/7 "定时任务与完成信息"
CRON_STATE="未安装（需要系统 cron 兜底时加 --with-cron 重跑）"
if [[ "$WITH_CRON" -eq 1 ]]; then
  if ! command -v crontab >/dev/null 2>&1; then
    warn "找不到 crontab 命令，跳过 cron 安装"
    CRON_STATE="跳过（无 crontab）"
  elif [[ ! -f "$HOME_DIR/tasks.json" ]]; then
    warn "$HOME_DIR/tasks.json 不存在，跳过 cron 安装"
    CRON_STATE="跳过（无 tasks.json）"
  else
    run_py - "$HOME_DIR" "$PYTHON_BIN" >"$TMP_DIR/cron.block" <<'PYCODE'
import json
import os
import re
import shlex
import sys

home, py = sys.argv[1], sys.argv[2]
tasks_path = os.path.join(home, "tasks.json")
try:
    with open(tasks_path, encoding="utf-8") as f:
        doc = json.load(f)
except Exception as exc:
    sys.stderr.write("[警告] tasks.json 解析失败: %s\n" % exc)
    doc = {}

tz = doc.get("timezone") or "Asia/Shanghai"
lines = [
    "# simstock-managed begin (deploy.sh 生成，勿手改；删除本块即可停用)",
    "CRON_TZ=%s" % tz,
    "PATH=%s:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" % os.path.dirname(py),
]
count = 0
for t in doc.get("tasks") or []:
    cron = (t.get("cron") or "").strip()
    cmd = (t.get("command") or "").strip()
    if not cron or not cmd:
        continue
    tid = (t.get("id") or t.get("title") or "task").strip()
    # cron 的 PATH 很短，把开头的 python3/python 换成解释器绝对路径
    cmd = re.sub(r"^(python3|python)(?=\s)", shlex.quote(py), cmd)
    lines.append("%s cd %s && %s  # simstock:%s" % (cron, shlex.quote(home), cmd, tid))
    count += 1
lines.append("# simstock-managed end")
sys.stderr.write("[cron] 准备写入 %d 条任务\n" % count)
print("\n".join(lines))
PYCODE
    if [[ -s "$TMP_DIR/cron.block" ]]; then
      crontab -l 2>/dev/null | awk '
        /^# simstock-managed begin/ { skip = 1 }
        skip == 1 && /^# simstock-managed end/ { skip = 0; next }
        skip == 1 { next }
        { print }
      ' >"$TMP_DIR/cron.new" || true
      cat "$TMP_DIR/cron.block" >>"$TMP_DIR/cron.new"
      if crontab "$TMP_DIR/cron.new"; then
        N_TASKS="$(crontab -l 2>/dev/null | grep -c '# simstock:' || true)"
        CRON_STATE="已写入 $N_TASKS 条（crontab -l | grep simstock 查看）"
        say "cron 已更新：$CRON_STATE"
        say "提示: 若系统 cron 不支持 CRON_TZ 会被忽略，届时按系统本地时区触发。"
      else
        warn "crontab 写入失败，请手动执行: crontab \"$TMP_DIR/cron.new\""
        CRON_STATE="写入失败"
      fi
    fi
  fi
fi

say ""
say "============================================================"
say " simstock 部署完成"
say "============================================================"
say " 看板        : http://127.0.0.1:$PORT/dashboard.html"
say " 部署路径    : $HOME_DIR"
say " python      : $PYTHON_BIN ($PY_VER)"
say " 初始资金    : $CAPITAL"
say " 账本        : $DATA_DIR/portfolio.json"
say " 报告        : $REPORTS_DIR"
say " 日志        : $DATA_DIR/watchdog.out.log / $DATA_DIR/watchdog.err.log"
say " 定时任务    : $CRON_STATE"
say " 服务状态    : $SERVICE_STATE"
say ""
say " 定时任务清单（来自 $HOME_DIR/tasks.json）："
run_py - "$HOME_DIR" <<'PYCODE'
import json
import os
import sys

home = sys.argv[1]
path = os.path.join(home, "tasks.json")
if not os.path.exists(path):
    print("   (tasks.json 不存在，未配置定时任务；有 schedule 工具的 agent 可读 tasks.json 的 rrule 自建)")
    raise SystemExit(0)
try:
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
except Exception as exc:
    print("   (tasks.json 解析失败: %s)" % exc)
    raise SystemExit(0)
print("   时区: %s" % (doc.get("timezone") or "Asia/Shanghai"))
rows = doc.get("tasks") or []
if not rows:
    print("   (tasks 为空)")
for t in rows:
    print("   - [%s] %s | %s | %s" % (
        t.get("id", "?"), t.get("cron", "?"), t.get("title", ""), t.get("command", "")))
PYCODE
say ""
say " 下一步：浏览器打开上面的看板 URL；要停用就 bash scripts/uninstall.sh --home \"$HOME_DIR\""
if [[ "$NO_SERVICE" -eq 1 ]]; then
  say " 注意：你指定了 --no-service，服务未注册，当前为手动模式（关机会停）。"
  say "       想改为开机自启：重跑 deploy.sh 且去掉 --no-service。"
elif [[ "$NO_START" -eq 1 ]]; then
  say " 注意：你指定了 --no-start，服务已登记但未启动；下次登录后自动拉起。"
elif [[ "$SERVICE_STATE" == *失败* ]]; then
  say " 注意：服务注册失败，当前为手动模式，详见上方警告。"
fi
exit 0
