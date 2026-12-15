#!/usr/bin/env bash
# simstock 卸载：停服务、清 cron、杀残留进程；默认保留 data/ 与 reports/。
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_HOME="$(cd -- "$SCRIPT_DIR/.." && pwd)"

LABEL="com.simstock.watchdog"
UNIT_NAME="simstock-watchdog.service"

HOME_DIR=""
PURGE=0
ASSUME_YES=0

usage() {
  cat <<'EOF'
用法: uninstall.sh [--home <dir>] [--purge [--yes]]

  --home <dir>   部署目录（默认：本脚本上级目录）
  --purge        同时删除 data/ 与 reports/（默认保留：账本是资产）
  --yes          非交互确认（非 tty 下 --purge 必须带它）
  -h, --help     显示本帮助

默认行为：停服务 + 清 simstock 的 cron 条目 + 杀残留进程，保留 data/ reports/ config.json。
EOF
}

die() { printf '[错误] %s\n' "$*" >&2; exit 1; }
warn() { printf '[警告] %s\n' "$*" >&2; }
say() { printf '%s\n' "$*"; }

while [[ $# -gt 0 ]]; do
  arg="$1"
  case "$arg" in
    --home)
      [[ $# -ge 2 ]] || die "--home 需要一个值"
      HOME_DIR="$2"; shift 2 ;;
    --home=*) HOME_DIR="${arg#*=}"; shift ;;
    --purge) PURGE=1; shift ;;
    --yes|-y) ASSUME_YES=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数: ${arg}（--help 查看用法）" ;;
  esac
done

HOME_DIR="${HOME_DIR:-$DEFAULT_HOME}"
[[ -d "$HOME_DIR" ]] || die "home 目录不存在: $HOME_DIR"
HOME_DIR="$(cd -- "$HOME_DIR" && pwd)"

DATA_DIR="$HOME_DIR/data"
REPORTS_DIR="$HOME_DIR/reports"
PYTHON_BIN="$(command -v python3 || true)"
UID_NUM="$(id -u)"
OS="$(uname -s)"

plist_workdir() {
  local p="$1"
  if command -v plutil >/dev/null 2>&1; then
    if plutil -extract WorkingDirectory raw -o - "$p" 2>/dev/null; then
      return 0
    fi
  fi
  sed -n '/<key>WorkingDirectory<\/key>/{n;s/.*<string>\(.*\)<\/string>.*/\1/p;}' "$p" 2>/dev/null | head -n 1
}

say "== simstock 卸载 =="
say "home: $HOME_DIR"

# ---------------------------------------------------------------- 1 停服务
say ""
say "[1/4] 停常驻服务"
case "$OS" in
  Darwin)
    PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
    if [[ -f "$PLIST" ]] && ! grep -q -- "$HOME_DIR" "$PLIST"; then
      # 单用户只有一个 label：已装的服务指向别的部署目录，不能替它拆
      warn "已安装的 launchd 服务指向其他目录，本 home 不处理它（避免拆掉别人的服务）"
      warn "  该 plist: $PLIST"
      warn "  指向目录: $(plist_workdir "$PLIST")"
      warn "  确认要拆它: launchctl bootout gui/$UID_NUM/$LABEL && rm -f \"$PLIST\""
    elif [[ -f "$PLIST" ]]; then
      launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
      launchctl unload -w "$PLIST" 2>/dev/null || true
      rm -f "$PLIST"
      say "已停止并删除 $PLIST"
      if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
        warn "launchctl print 仍能看到 ${LABEL}，可能还在卸载中；稍后再查: launchctl print gui/$UID_NUM/$LABEL"
      fi
    else
      PLISTED=""
      if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
        PLISTED=1
      fi
      if [[ -n "$PLISTED" ]]; then
        warn "服务 $LABEL 已加载但没有对应的 plist 文件，未强行卸载"
        warn "  要卸载: launchctl bootout gui/$UID_NUM/$LABEL"
      else
        say "未安装 launchd 服务（$PLIST 不存在）"
      fi
    fi
    ;;
  Linux)
    UNIT="$HOME/.config/systemd/user/$UNIT_NAME"
    if [[ -f "$UNIT" ]] && ! grep -q -- "$HOME_DIR" "$UNIT"; then
      warn "已安装的 systemd unit 指向其他目录，本 home 不处理它（避免停掉别人的服务）"
      warn "  该 unit: $UNIT"
      warn "  要停掉它: systemctl --user disable --now $UNIT_NAME"
    elif [[ -f "$UNIT" ]]; then
      systemctl --user disable --now "$UNIT_NAME" 2>/dev/null || true
      rm -f "$UNIT"
      say "已停止并删除 $UNIT"
    else
      say "未安装 systemd user 服务（$UNIT 不存在）"
    fi
    systemctl --user daemon-reload 2>/dev/null || true
    systemctl --user reset-failed "$UNIT_NAME" 2>/dev/null || true
    ;;
  *)
    warn "未知系统 ${OS}，跳过服务卸载"
    ;;
esac

# ---------------------------------------------------------------- 2 杀残留进程
say ""
say "[2/4] 收尾残留进程"

pid_alive() {
  local pid="$1"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null
}

kill_pid() {
  local pid="$1" name="$2" i
  if ! pid_alive "$pid"; then
    say "  $name: pid $pid 已不在运行"
    return 0
  fi
  kill "$pid" 2>/dev/null || true
  for i in 1 2 3; do
    sleep 1
    pid_alive "$pid" || break
  done
  if pid_alive "$pid"; then
    kill -9 "$pid" 2>/dev/null || true
    sleep 1
  fi
  if pid_alive "$pid"; then
    warn "  $name: pid $pid 杀不掉（可能需要人工处理: kill -9 ${pid}）"
  else
    say "  $name: 已停止 pid $pid"
  fi
}

for tag in live_monitor intraday_monitor; do
  PIDFILE="$DATA_DIR/$tag.pid"
  if [[ -f "$PIDFILE" ]]; then
    PID="$(tr -dc '0-9' <"$PIDFILE" || true)"
    if [[ -n "$PID" ]]; then
      kill_pid "$PID" "$tag"
    fi
    rm -f "$PIDFILE"
  else
    say "  $tag: 无 pid 文件"
  fi
done

PORT="8131"
if [[ -n "$PYTHON_BIN" && -f "$HOME_DIR/config.py" ]]; then
  PORT="$(
    cd "$HOME_DIR" && "$PYTHON_BIN" -c 'from config import CFG; print(CFG.port)' 2>/dev/null || true
  )"
  PORT="${PORT:-8131}"
fi
say "  看板端口: $PORT"

proc_in_home() {
  local pid="$1" cmd cwd
  cmd="$(ps -o command= -p "$pid" 2>/dev/null || true)"
  case "$cmd" in
    *"$HOME_DIR"*) return 0 ;;
  esac
  if command -v lsof >/dev/null 2>&1; then
    cwd="$(lsof -a -p "$pid" -d cwd -Fn 2>/dev/null | sed -n 's/^n//p' | head -n 1)"
    if [[ -n "$cwd" && "$cwd" == "$HOME_DIR" ]]; then
      return 0
    fi
  fi
  return 1
}

# 占用本 home 端口的看板服务
PIDS=""
if command -v lsof >/dev/null 2>&1; then
  PIDS="$(lsof -ti "tcp:$PORT" 2>/dev/null || true)"
fi
if [[ -z "$PIDS" ]] && command -v pgrep >/dev/null 2>&1; then
  PIDS="$(pgrep -f "$HOME_DIR/serve_dashboard.py" 2>/dev/null || true)"
fi
if [[ -n "$PIDS" ]]; then
  for pid in $PIDS; do
    cmd="$(ps -o command= -p "$pid" 2>/dev/null || true)"
    case "$cmd" in
      *serve_dashboard.py*)
        if proc_in_home "$pid"; then
          kill_pid "$pid" "serve_dashboard"
        else
          warn "  端口 ${PORT} 上的 serve_dashboard (pid ${pid}) 属于其他部署目录，未动它"
          warn "    命令: ${cmd}"
          warn "    确实要清理: kill -9 ${pid}"
        fi
        ;;
      *) say "  跳过 pid ${pid}（占用该端口的不是 serve_dashboard）" ;;
    esac
  done
else
  say "  看板服务: 端口 ${PORT} 上没有进程"
fi

# 只处理属于本 home 的看门狗，避免误杀其他部署目录的实例
if command -v pgrep >/dev/null 2>&1; then
  for pid in $(pgrep -f "simstock_watchdog.py" 2>/dev/null || true); do
    if proc_in_home "$pid"; then
      kill_pid "$pid" "watchdog"
    else
      say "  跳过 watchdog pid ${pid}（属于其他部署目录）"
    fi
  done
fi

# ---------------------------------------------------------------- 3 清 cron
say ""
say "[3/4] 清理 crontab 里的 simstock 条目"
if command -v crontab >/dev/null 2>&1 && crontab -l 2>/dev/null | grep -q '# simstock-managed begin'; then
  TMP_CRON="$(mktemp "${TMPDIR:-/tmp}/simstock-cron.XXXXXX")"
  crontab -l 2>/dev/null | awk '
    /^# simstock-managed begin/ { skip = 1 }
    skip == 1 && /^# simstock-managed end/ { skip = 0; next }
    skip == 1 { next }
    { print }
  ' >"$TMP_CRON" || true
  if crontab "$TMP_CRON"; then
    say "已删除 crontab 中的 simstock 标记块（其他条目原样保留）"
  else
    warn "写回 crontab 失败，请手动编辑: crontab -e（删除 # simstock-managed 之间的行）"
  fi
  rm -f "$TMP_CRON"
else
  say "没有 simstock 相关的 crontab 条目"
fi

# ---------------------------------------------------------------- 4 数据
say ""
say "[4/4] 数据处理"
KEEP_DATA=1
if [[ "$PURGE" -eq 1 ]]; then
  DO_PURGE=1
  if [[ "$ASSUME_YES" -ne 1 ]]; then
    if [[ ! -t 0 ]]; then
      DO_PURGE=0
      warn "非交互环境 + --purge 需要配合 --yes 才会真删。已跳过删除。"
      warn "确认要删就这样跑: bash scripts/uninstall.sh --home \"$HOME_DIR\" --purge --yes"
    else
      say "即将永久删除：${DATA_DIR}（含账本 portfolio.json）、${REPORTS_DIR}、dashboard.json"
      read -r -p "确认删除？输入 yes 继续: " ans || true
      case "$ans" in
        yes|YES|y|Y) DO_PURGE=1 ;;
        *) DO_PURGE=0; say "已取消删除，数据保留。" ;;
      esac
    fi
  fi

  if [[ "$DO_PURGE" -eq 1 ]]; then
    KEEP_DATA=0
    rm -rf "$DATA_DIR" "$REPORTS_DIR"
    rm -f "$HOME_DIR/dashboard.json"
    say "已删除 ${DATA_DIR}、${REPORTS_DIR}、$HOME_DIR/dashboard.json"
  fi
fi

if [[ "$KEEP_DATA" -eq 1 ]]; then
  say "已保留（账本是资产，默认不删）："
  for d in "$DATA_DIR" "$REPORTS_DIR"; do
    if [[ -d "$d" ]]; then
      say "  - ${d} ($(find "$d" -type f 2>/dev/null | wc -l | tr -d ' ') 个文件)"
    else
      say "  - ${d} (不存在)"
    fi
  done
  if [[ -f "$HOME_DIR/config.json" ]]; then
    say "  - $HOME_DIR/config.json（保留，重装可直接复用）"
  fi
  say "  真要连数据一起删: bash scripts/uninstall.sh --home \"$HOME_DIR\" --purge --yes"
else
  say "数据已按要求清除。config.json 保留（重装可直接复用）。"
fi

say ""
say "卸载完成。脚本文件本身保留在 ${HOME_DIR}，需要的话手动删目录。"
exit 0
