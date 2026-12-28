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

from compat import (ensure_utf8_stdout, is_zombie, hold_process_lock,
                    pid_alive as _compat_pid_alive, spawn_kwargs)
from config import CFG

BASE = os.path.dirname(os.path.abspath(__file__))
PY = "/opt/homebrew/bin/python3"
if not os.path.exists(PY):
    PY = sys.executable

ENV = dict(os.environ)
ENV["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

LOG = os.path.join(BASE, "data", "watchdog.out.log")
ERR = os.path.join(BASE, "data", "watchdog.err.log")

WATCHDOG_INTERVAL = int(CFG.schedule.get("watchdog_interval_s", 60))   # 常态检查间隔（秒）
QUICK_PASSES = 3        # 启动后的头几轮用短间隔再查一遍（见 main 里的说明）
QUICK_SLEEP = 5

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


# 子进程 stdout 落到各自的 out.log（AGENTS.md §5 排查时要看这些文件）。
# 旧实现 stdout=DEVNULL：看门狗拉起的 live_monitor / intraday_monitor 的启动横幅、
# 每轮结果、轮询异常全部被丢掉，data/*.out.log 停在「手工跑的那一次」——
# 2026-12-23 自检实测 live.out.log 停在 12-21、intraday.out.log 停在 12-15，
# 而当时进程是 12-23 08:57 刚拉起的，日志看着正常其实全是旧内容。
CHILD_LOGS = {
    "live_monitor.py": "live.out.log",
    "intraday_monitor.py": "intraday.out.log",
    "serve_dashboard.py": "dash.out.log",
}
CHILD_LOG_MAX = 1_000_000      # 单文件 1MB 上限，超了轮转成 .1


def _child_log_path(script):
    name = CHILD_LOGS.get(script, script.replace(".py", ".out.log"))
    return os.path.join(BASE, "data", name)


def spawn(script):
    try:
        out_path = _child_log_path(script)
        try:
            if os.path.exists(out_path) and os.path.getsize(out_path) > CHILD_LOG_MAX:
                os.replace(out_path, out_path + ".1")
        except OSError:
            pass
        with open(out_path, "a") as of, open(ERR, "a") as ef:
            proc = subprocess.Popen([PY, os.path.join(BASE, script)], cwd=BASE,
                                    env=ENV, stdout=of, stderr=ef,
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
    # 单实例保护：两个看门狗会重复拉起同一批服务，互相打架，还会留下
    # 孤儿子进程各跑一份风控。旧实现是「读 pid → 判存活 → 写 pid」，三步
    # 之间没有原子性，2026-12-21 16:40 就发生过两个实例同时通过检查
    # （pid 66650 与 66658），事后 live_monitor / intraday_monitor 各剩两份。
    # 改用 compat.hold_process_lock：内核 flock，检查即占用，退出自动释放。
    lock = os.path.join(BASE, "data", "watchdog.lock")
    if not hold_process_lock(lock):
        try:
            other = open(lock).read().strip()
        except OSError:
            other = "?"
        log(f"已有看门狗在跑（pid {other}），本进程退出")
        return

    log(f"看门狗启动（pid {os.getpid()}）")
    # 刚启动的头几轮用短间隔：整套服务被重启时，旧进程可能还没退干净，
    # serve_dashboard 是按端口判活的，port_open() 会误判「已在运行」，接着睡满
    # 60 秒——2026-12-28 16:31 实测看板因此多宕了约 1 分钟（16:31:09 看门狗启动，
    # 16:32:15 下一轮才发现 8131 没在听，16:32:18 才拉起）。短间隔复查把这窗口压到几秒。
    quick = QUICK_PASSES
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
        time.sleep(QUICK_SLEEP if quick > 0 else WATCHDOG_INTERVAL)
        if quick > 0:
            quick -= 1


if __name__ == "__main__":
    main()
