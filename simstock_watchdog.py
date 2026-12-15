"""看门狗：按 config 的间隔确认三个服务在跑，挂了就拉起。

只管内网服务，不启动任何隧道——看板只允许 127.0.0.1 访问。
"""
import os
import sys
import time
import socket
import shutil
import datetime as dt
import subprocess

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from config import CFG

BASE = str(CFG.home)
WATCHDOG_INTERVAL = int(CFG.schedule["watchdog_interval_s"])


def _pick_python():
    """优先环境变量，其次当前解释器，最后按 PATH 探测——不硬编码 homebrew 路径。"""
    for cand in (os.environ.get("SIMSTOCK_PYTHON"), sys.executable, "/opt/homebrew/bin/python3"):
        if cand and os.path.exists(cand):
            return cand
    for name in ("python3.12", "python3.11", "python3", "python"):
        p = shutil.which(name)
        if p:
            return p
    return "python3"


PY = _pick_python()

ENV = dict(os.environ)
_py_dir = os.path.dirname(PY)
ENV["PATH"] = ":".join([_py_dir, "/opt/homebrew/bin", "/usr/local/bin",
                        "/usr/bin", "/bin", "/usr/sbin", "/sbin"])

LOG = os.path.join(BASE, "data", "watchdog.out.log")
ERR = os.path.join(BASE, "data", "watchdog.err.log")

SERVICES = [
    # (名称, 脚本, 是否用 pid 锁文件检测)
    ("serve_dashboard", "serve_dashboard.py", False),
    ("live_monitor", "live_monitor.py", True),
    ("intraday_monitor", "intraday_monitor.py", True),
]


def log(msg):
    line = f"[{dt.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass
    # 只在交互终端才额外 print。launchd/systemd/nohup 已经把 stdout 重定向到同一个
    # LOG 文件，此时再 print 会让每行日志出现两次。
    if sys.stdout.isatty():
        print(line, flush=True)


def port_open(host=None, port=None):
    host = host or CFG.host
    port = port or CFG.port
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return True
    except OSError:
        return False


def pid_alive(tag):
    p = os.path.join(BASE, "data", f"{tag}.pid")
    if not os.path.exists(p):
        return False
    try:
        pid = int(open(p).read().strip())
        os.kill(pid, 0)
        return True
    except Exception:
        return False


def spawn(script):
    try:
        with open(ERR, "a") as ef:
            subprocess.Popen([PY, os.path.join(BASE, script)], cwd=BASE,
                             env=ENV, stdout=subprocess.DEVNULL, stderr=ef,
                             start_new_session=True)
        return True
    except Exception as e:
        log(f"拉起 {script} 失败: {e}")
        return False


def is_running(name, script, use_pid):
    if use_pid:
        return pid_alive(name)
    return port_open()


def main():
    os.makedirs(os.path.join(BASE, "data"), exist_ok=True)
    # 单实例保护：历史上日志里出现过同一秒两条「看门狗启动」，说明曾同时
    # 跑过两个实例；两个看门狗会重复拉起同一批服务，互相打架。
    lock = os.path.join(BASE, "data", "watchdog.lock")
    try:
        if os.path.exists(lock):
            try:
                other = int(open(lock).read().strip())
                if other != os.getpid():
                    os.kill(other, 0)
                    log(f"已有看门狗在跑（pid {other}），本进程退出")
                    return
            except (ValueError, OSError):
                pass
        open(lock, "w").write(str(os.getpid()))
    except Exception:
        pass

    log(f"看门狗启动（pid {os.getpid()}）")
    while True:
        for name, script, use_pid in SERVICES:
            if is_running(name, script, use_pid):
                continue
            log(f"检测到 {name} 未运行，正在重启")
            if spawn(script):
                # 给进程一点启动时间，避免同一轮重复拉起
                time.sleep(3)
                if is_running(name, script, use_pid):
                    log(f"已拉起 {name}")
                else:
                    log(f"{name} 拉起后仍未就绪，下一轮重试")
        time.sleep(WATCHDOG_INTERVAL)


if __name__ == "__main__":
    main()
