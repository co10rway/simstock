#!/usr/bin/env bash
# simstock 常驻服务注册器：macOS launchd / Linux systemd --user。
# 只注册看门狗（simstock_watchdog.py），三个子服务由看门狗负责拉起。
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_HOME="$(cd -- "$SCRIPT_DIR/.." && pwd)"

plist_workdir() {
  local p="$1"
  if command -v plutil >/dev/null 2>&1; then
    if plutil -extract WorkingDirectory raw -o - "$p" 2>/dev/null; then
      return 0
    fi
  fi
  sed -n '/<key>WorkingDirectory<\/key>/{n;s/.*<string>\(.*\)<\/string>.*/\1/p;}' "$p" 2>/dev/null | head -n 1
}

LABEL="com.simstock.watchdog"
UNIT_NAME="simstock-watchdog.service"

HOME_DIR=""
PYTHON_BIN=""
PORT="8131"
DO_UNINSTALL=0
NO_START=0

usage() {
  cat <<'EOF'
用法: install_service.sh --home <dir> --python <path> [--port <port>] [--uninstall] [--no-start]

  --home <dir>       部署目录（默认：本脚本上级目录）
  --python <path>    python 解释器绝对路径（默认：python3）
  --port <port>      看板端口，仅写入环境变量（默认 8131）
  --uninstall        卸载服务并删除 plist / unit 文件
  --no-start         只落盘注册文件，不立即加载（下次登录/开机生效）
  -h, --help         显示本帮助
EOF
}

die() { printf '[错误] %s\n' "$*" >&2; exit 1; }
warn() { printf '[警告] %s\n' "$*" >&2; }
say() { printf '%s\n' "$*"; }

# XML 文本转义（路径里可能有 & < >）
xml_esc() {
  local s="$1"
  s="${s//&/&amp;}"
  s="${s//</&lt;}"
  s="${s//>/&gt;}"
  printf '%s' "$s"
}

# systemd 需要把 % 转义成 %%（否则被当 specifier）
unit_esc() {
  local s="$1"
  s="${s//%/%%}"
  printf '%s' "$s"
}

while [[ $# -gt 0 ]]; do
  arg="$1"
  case "$arg" in
    --home|--python|--port)
      [[ $# -ge 2 ]] || die "$arg 需要一个值"
      case "$arg" in
        --home) HOME_DIR="$2" ;;
        --python) PYTHON_BIN="$2" ;;
        --port) PORT="$2" ;;
      esac
      shift 2
      ;;
    --home=*) HOME_DIR="${arg#*=}"; shift ;;
    --python=*) PYTHON_BIN="${arg#*=}"; shift ;;
    --port=*) PORT="${arg#*=}"; shift ;;
    --uninstall) DO_UNINSTALL=1; shift ;;
    --no-start) NO_START=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) die "未知参数: ${arg}（--help 查看用法）" ;;
  esac
done

HOME_DIR="${HOME_DIR:-$DEFAULT_HOME}"
[[ -d "$HOME_DIR" ]] || die "home 目录不存在: $HOME_DIR"
HOME_DIR="$(cd -- "$HOME_DIR" && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"
if [[ "$PYTHON_BIN" == */* ]]; then
  [[ -x "$PYTHON_BIN" ]] || die "python 不可执行: $PYTHON_BIN"
else
  PYTHON_BIN="$(command -v "$PYTHON_BIN" || true)"
  [[ -n "$PYTHON_BIN" ]] || die "在 PATH 里找不到 python3，请用 --python 指定绝对路径"
fi
[[ "$PORT" =~ ^[0-9]+$ ]] || die "--port 必须是数字: $PORT"

WATCHDOG="$HOME_DIR/simstock_watchdog.py"
DATA_DIR="$HOME_DIR/data"
mkdir -p "$DATA_DIR"
OUT_LOG="$DATA_DIR/watchdog.out.log"
ERR_LOG="$DATA_DIR/watchdog.err.log"
PY_DIR="$(dirname -- "$PYTHON_BIN")"
SVC_PATH="$PY_DIR:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

OS="$(uname -s)"
UID_NUM="$(id -u)"

# ---------------------------------------------------------------- macOS
plist_path() { printf '%s/Library/LaunchAgents/%s.plist' "$HOME" "$LABEL"; }

mac_uninstall() {
  local plist
  plist="$(plist_path)"
  launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
  if [[ -f "$plist" ]]; then
    launchctl unload -w "$plist" 2>/dev/null || true
    rm -f "$plist"
    say "已卸载 launchd 服务并删除 $plist"
  else
    say "launchd 服务未安装（$plist 不存在），无需卸载"
  fi
}

mac_install() {
  local plist agents_dir
  [[ -f "$WATCHDOG" ]] || die "找不到 ${WATCHDOG}，无法注册服务"
  agents_dir="$HOME/Library/LaunchAgents"
  mkdir -p "$agents_dir"
  plist="$agents_dir/$LABEL.plist"
  if [[ -f "$plist" ]] && ! grep -q -- "$HOME_DIR" "$plist"; then
    warn "已存在指向其他目录的 ${LABEL}，将被改写为本次的 ${HOME_DIR}："
    warn "  原指向: $(plist_workdir "$plist")"
    warn "  单用户只能装一个 simstock 看门狗服务，多份部署请用 --home 指到想自启的那一份"
  fi

  cat >"$plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$(xml_esc "$LABEL")</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml_esc "$PYTHON_BIN")</string>
    <string>$(xml_esc "$WATCHDOG")</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$(xml_esc "$HOME_DIR")</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>PATH</key>
    <string>$(xml_esc "$SVC_PATH")</string>
    <key>SIMSTOCK_HOME</key>
    <string>$(xml_esc "$HOME_DIR")</string>
    <key>SIMSTOCK_PORT</key>
    <string>$(xml_esc "$PORT")</string>
    <key>SIMSTOCK_PYTHON</key>
    <string>$(xml_esc "$PYTHON_BIN")</string>
  </dict>
  <key>RunAtLoad</key>
  <true/>
  <key>KeepAlive</key>
  <true/>
  <key>ThrottleInterval</key>
  <integer>10</integer>
  <key>StandardOutPath</key>
  <string>$(xml_esc "$OUT_LOG")</string>
  <key>StandardErrorPath</key>
  <string>$(xml_esc "$ERR_LOG")</string>
</dict>
</plist>
EOF
  say "已写入 plist: $plist"

  if [[ "$NO_START" -eq 1 ]]; then
    launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
    say "[--no-start] 未加载服务；下次登录后自动拉起。手动加载："
    say "  launchctl bootstrap gui/$UID_NUM $plist"
    return 0
  fi

  launchctl bootout "gui/$UID_NUM/$LABEL" 2>/dev/null || true
  if launchctl bootstrap "gui/$UID_NUM" "$plist" 2>/dev/null; then
    say "launchd 已加载: $LABEL"
  elif launchctl load -w "$plist" 2>/dev/null; then
    say "launchd 已加载（load -w 回退路径）: $LABEL"
  else
    warn "launchctl bootstrap 与 load -w 都失败，服务未启动。请依次检查："
    warn "  1) plist 语法: plutil -lint \"$plist\""
    warn "  2) python 路径可执行: ls -l \"$PYTHON_BIN\" && \"$PYTHON_BIN\" -V"
    warn "  3) 看门狗脚本存在: ls -l \"$WATCHDOG\""
    warn "  4) 加载状态: launchctl print gui/$UID_NUM/$LABEL"
    warn "  5) 错误日志: tail -n 50 \"$ERR_LOG\""
    warn "手动重试: launchctl bootout gui/$UID_NUM/$LABEL 2>/dev/null; launchctl bootstrap gui/$UID_NUM \"$plist\""
    return 1
  fi
  sleep 1
  if launchctl print "gui/$UID_NUM/$LABEL" >/dev/null 2>&1; then
    say "服务状态正常，日志: $OUT_LOG / $ERR_LOG"
  else
    warn "plist 已加载但 launchctl print 查不到该 label，请检查 $ERR_LOG"
  fi
}

# ---------------------------------------------------------------- Linux
unit_path() { printf '%s/.config/systemd/user/%s' "$HOME" "$UNIT_NAME"; }

linux_uninstall() {
  local unit
  unit="$(unit_path)"
  systemctl --user disable --now "$UNIT_NAME" 2>/dev/null || true
  if [[ -f "$unit" ]]; then
    rm -f "$unit"
    systemctl --user daemon-reload 2>/dev/null || true
    say "已停用 systemd user 服务并删除 $unit"
  else
    say "systemd unit 未安装（$unit 不存在），无需卸载"
  fi
}

linux_fallback() {
  warn "没检测到可用的 systemd user session（systemctl --user 不可用），跳过服务注册。"
  warn "健康检查与服务自启将不可用，请手动跑看门狗，或用 cron 定时拉起："
  say ""
  say "  手动常驻（推荐先这样跑起来）:"
  say "    nohup \"$PYTHON_BIN\" \"$WATCHDOG\" >> \"$OUT_LOG\" 2>&1 &"
  say ""
  say "  或用 cron 每 5 分钟兜底拉起（crontab -e 里加一行）:"
  say "    */5 * * * * pgrep -f \"$WATCHDOG\" >/dev/null || nohup \"$PYTHON_BIN\" \"$WATCHDOG\" >> \"$OUT_LOG\" 2>&1 &"
  say ""
  say "  想恢复 systemd 自启，需要登录会话带 user manager；WSL/容器/纯 SSH 老系统常见此情况。"
  say "  可尝试: export XDG_RUNTIME_DIR=/run/user/\$(id -u) 后再跑一次本脚本。"
  return 0
}

linux_install() {
  local unit
  [[ -f "$WATCHDOG" ]] || die "找不到 ${WATCHDOG}，无法注册服务"
  if ! command -v systemctl >/dev/null 2>&1; then
    linux_fallback
    return 0
  fi
  if ! systemctl --user show-environment >/dev/null 2>&1; then
    linux_fallback
    return 0
  fi

  unit="$(unit_path)"
  mkdir -p "$(dirname -- "$unit")"
  if [[ -f "$unit" ]] && ! grep -q -- "$HOME_DIR" "$unit"; then
    warn "已存在指向其他目录的 ${UNIT_NAME}，将被改写为本次的 ${HOME_DIR}："
    warn "  原指向: $(grep -m1 '^WorkingDirectory=' "$unit" | cut -d= -f2-)"
    warn "  单用户只能装一个 simstock 看门狗服务，多份部署请用 --home 指到想自启的那一份"
  fi
  cat >"$unit" <<EOF
[Unit]
Description=simstock watchdog (A-share paper trading, localhost only)
After=default.target

[Service]
Type=simple
WorkingDirectory=$(unit_esc "$HOME_DIR")
ExecStart=$(unit_esc "$PYTHON_BIN") $(unit_esc "$WATCHDOG")
Restart=always
RestartSec=10
Environment=PATH=$(unit_esc "$SVC_PATH")
Environment=SIMSTOCK_HOME=$(unit_esc "$HOME_DIR")
Environment=SIMSTOCK_PORT=$(unit_esc "$PORT")
Environment=SIMSTOCK_PYTHON=$(unit_esc "$PYTHON_BIN")
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=default.target
EOF
  say "已写入 unit: $unit"

  if ! systemctl --user daemon-reload; then
    warn "systemctl --user daemon-reload 失败。请检查 $unit 内容与 XDG_RUNTIME_DIR，然后手动执行："
    warn "  systemctl --user daemon-reload && systemctl --user enable --now $UNIT_NAME"
    return 1
  fi

  if [[ "$NO_START" -eq 1 ]]; then
    systemctl --user enable "$UNIT_NAME" >/dev/null 2>&1 || {
      warn "systemctl --user enable 失败，请手动执行: systemctl --user enable $UNIT_NAME"
      return 1
    }
    say "[--no-start] 已设为开机自启但未启动。手动启动："
    say "  systemctl --user start $UNIT_NAME"
    return 0
  fi

  if ! systemctl --user enable --now "$UNIT_NAME"; then
    warn "systemctl --user enable --now $UNIT_NAME 失败。请依次检查："
    warn "  1) unit 状态: systemctl --user status $UNIT_NAME --no-pager"
    warn "  2) 日志: journalctl --user -u $UNIT_NAME -n 50 --no-pager"
    warn "  3) python 可执行: ls -l \"$PYTHON_BIN\" && \"$PYTHON_BIN\" -V"
    warn "  4) 脚本存在: ls -l \"$WATCHDOG\""
    return 1
  fi
  say "systemd user 服务已启用并启动: $UNIT_NAME"
  say "查看日志: journalctl --user -u $UNIT_NAME -f   （看门狗自身日志: ${OUT_LOG}）"
  say ""
  say "[提示] 想让服务在未登录时就启动，需手动执行一次（本脚本不自动改系统状态）:"
  say "  loginctl enable-linger \$USER"
}

# ---------------------------------------------------------------- 主逻辑
case "$OS" in
  Darwin)
    if [[ "$DO_UNINSTALL" -eq 1 ]]; then mac_uninstall; else mac_install; fi
    ;;
  Linux)
    if [[ "$DO_UNINSTALL" -eq 1 ]]; then linux_uninstall; else linux_install; fi
    ;;
  *)
    warn "不支持的系统: ${OS}（本脚本只处理 macOS/Darwin 与 Linux）"
    warn "请手动常驻看门狗: nohup \"$PYTHON_BIN\" \"$WATCHDOG\" >> \"$OUT_LOG\" 2>&1 &"
    ;;
esac

exit 0
