"""跨平台兼容层：把 POSIX 专属能力收敛到一处。

背景：simstock 原本只支持 macOS / Linux，硬依赖三样东西——
  1. fcntl.flock     跨进程排他锁（防重复成交的核心）
  2. os.kill(pid, 0) 进程存活探测
  3. ps -o stat=     僵尸进程识别
在 Windows 上分别是 ImportError / 语义不同 / 命令不存在。

本模块提供统一接口，业务代码只调用这里，平台差异不外泄。
POSIX 分支与改造前行为完全一致；Windows 分支走 ctypes 原生 API。
未在 Windows 实机验证的地方标注 `[待验证]`，改动时请保留标注。
"""
import os
import sys
import subprocess

IS_WINDOWS = os.name == "nt"

__all__ = ["IS_WINDOWS", "file_lock", "pid_alive", "is_zombie",
           "spawn_kwargs", "ensure_utf8_stdout"]


# ---------------------------------------------------------------- 文件锁
def file_lock(f, exclusive=True):
    """对已打开的文件对象加锁，返回一个释放函数。

    用法（对应原先 fcntl.flock 的位置）：
        release = file_lock(f)
        try:
            ...临界区...
        finally:
            release()

    POSIX: fcntl.flock(LOCK_EX)。
    Windows: msvcrt.locking 锁 1 字节，用重试循环模拟 flock 的阻塞语义。[待验证]
    """
    if not IS_WINDOWS:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        def _release():
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        return _release

    import msvcrt
    import time
    deadline = time.time() + 30.0
    while True:
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            break
        except OSError:
            if time.time() > deadline:
                raise TimeoutError("获取文件锁超时（Windows msvcrt.locking）")
            time.sleep(0.05)

    def _release():
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    return _release


# ---------------------------------------------------------------- 进程状态
if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259

    def _open_process(pid):
        return _K32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))

    def pid_alive(pid):
        """Windows 无僵尸态，STILL_ACTIVE 即等价存活。"""
        try:
            h = _open_process(pid)
            if not h:
                return False
            try:
                code = wintypes.DWORD()
                if not _K32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return False
                return code.value == _STILL_ACTIVE
            finally:
                _K32.CloseHandle(h)
        except Exception:
            return False

    def is_zombie(pid):
        """Windows 无 POSIX 僵尸进程，恒 False。"""
        return False

else:
    def pid_alive(pid):
        """POSIX 信号 0 探测。僵尸进程对该信号仍返回成功，
        调用方需配合 is_zombie()（见 simstock_watchdog）。"""
        try:
            os.kill(int(pid), 0)
            return True
        except OSError:
            return False

    def is_zombie(pid):
        """POSIX 僵尸判定，返回 True / False / None（无法判定）。

        先读 /proc（Linux 零开销），再退 ps（macOS）。
        **无法判定时返回 None 而不是 False**——旧实现异常就 return False，
        等于「把僵尸当活人」，正是 2026-12-21 那次服务被杀后永不重启的成因；
        信号 0 探测对僵尸也返回成功，所以这里绝不能静默失败。
        """
        pid = int(pid)
        try:
            with open(f"/proc/{pid}/stat", "rb") as f:
                data = f.read().decode("utf-8", "replace")
            state = data.rsplit(")", 1)[-1].split()[0] if ")" in data else ""
            return state == "Z"
        except FileNotFoundError:
            pass                     # 没有 /proc（macOS）或进程已消失，继续
        except OSError:
            pass
        try:
            out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                                 capture_output=True, text=True, timeout=5)
            if out.returncode != 0 or not out.stdout.strip():
                return False         # ps 明确表示查不到该 pid
            return out.stdout.strip().startswith("Z")
        except Exception:
            return None              # ps 不可用（受限环境），交给调用方决定


# ---------------------------------------------------------------- 子进程
def spawn_kwargs():
    """脱离父进程会话的启动参数。
    POSIX: start_new_session；Windows: DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP。[待验证]"""
    if not IS_WINDOWS:
        return {"start_new_session": True}
    return {"creationflags": 0x00000008 | 0x00000200}


# ---------------------------------------------------------------- 控制台编码
def ensure_utf8_stdout():
    """Windows 控制台默认 cp936，打印中文会 UnicodeEncodeError；入口调一次即可。
    POSIX 上无副作用。"""
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            pass
