"""看门狗：每 60 秒确认三个服务在跑，挂了就拉起。

只管内网服务（serve_dashboard / live_monitor / intraday_monitor），
一律不碰任何隧道：2026-12-15 起明确不允许把看板映射到公网，
本地 127.0.0.1:8131 是唯一入口。
"""
import os
import sys
import time
import socket
import datetime as dt
import subprocess

from compat import ensure_utf8_stdout, is_zombie, pid_alive as _compat_pid_alive, spawn_kwargs

BASE = os.path.dirname(os.path.abspath(__file__))
PY = "/opt/homebrew/bin/python3"
if not os.path.exists(PY):
    PY = sys.executable

ENV = dict(os.environ)
ENV["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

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
    # 只在交互终端才 print。launchd/nohup 已把 stdout 重定向到同一个 LOG 文件，
    # 此时再 print 会让每行日志出现两次。
    if sys.stdout.isatty():
        print(line, flush=True)


def port_open(host="127.0.0.1", port=8131):
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return True
    except OSError:
        return False


_CHILDREN = {}          # pid -> Popen，仅用于回收并判断存活


_WARNED = set()


def _warn_once(msg):
    """同类告警只写一次，避免 60 秒一轮把日志刷爆。"""
    if msg in _WARNED:
        return
    _WARNED.add(msg)
    log(msg)


def _reap():
    """回收已退出的子进程，避免留下 defunct（僵尸）。

    僵尸进程的 os.kill(pid, 0) 仍返回成功，这正是 2026-12-21 那次
    「intraday_monitor 被杀后 4 小时没人拉起」的原因：pid 文件里的 pid
    变成了僵尸，看门狗一直以为它还活着。
    """
    for pid, proc in list(_CHILDREN.items()):
        if proc.poll() is not None:
            _CHILDREN.pop(pid, None)
    try:
        while True:
            pid, _ = os.waitpid(-1, os.WNOHANG)
            if pid == 0:
                break
    except (ChildProcessError, OSError):
        pass


def pid_alive(tag):
    p = os.path.join(BASE, "data", f"{tag}.pid")
    if not os.path.exists(p):
        return False
    try:
        pid = int(open(p).read().strip())
    except (ValueError, OSError):
        return False
    proc = _CHILDREN.get(pid)
    if proc is not None:
        return proc.poll() is None       # 已退出则顺手回收
    if not _compat_pid_alive(pid):
        return False
    z = is_zombie(pid)                   # True/False/None
    if z is None:
        _warn_once("僵尸检测不可用（ps 受限），按存活处理，可能漏重启")
        return True
    return not z                         # POSIX 僵尸对信号 0 仍返回成功，必须二次判定


def spawn(script):
    try:
        with open(ERR, "a") as ef:
            proc = subprocess.Popen([PY, os.path.join(BASE, script)], cwd=BASE,
                                    env=ENV, stdout=subprocess.DEVNULL, stderr=ef,
                                    **spawn_kwargs())
            _CHILDREN[proc.pid] = proc
        return True
    except Exception as e:
        log(f"拉起 {script} 失败: {e}")
        return False


def is_running(name, script, use_pid):
    if use_pid:
        return pid_alive(name)
    return port_open()


def main():
    ensure_utf8_stdout()
    os.makedirs(os.path.join(BASE, "data"), exist_ok=True)
    # 单实例保护：历史上日志里出现过同一秒两条「看门狗启动」，说明曾同时
    # 跑过两个实例；两个看门狗会重复拉起同一批服务，互相打架。
    lock = os.path.join(BASE, "data", "watchdog.lock")
    try:
        if os.path.exists(lock):
            try:
                other = int(open(lock).read().strip())
                if other != os.getpid():
                    if _compat_pid_alive(other) and not is_zombie(other):
                        log(f"已有看门狗在跑（pid {other}），本进程退出")
                        return
            except (ValueError, OSError):
                pass
        open(lock, "w").write(str(os.getpid()))
    except Exception:
        pass

    log(f"看门狗启动（pid {os.getpid()}）")
    while True:
        _reap()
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
        time.sleep(60)


if __name__ == "__main__":
    main()
