"""账本与代码的每日快照备份。

为什么需要它：私有版本曾在 2026-12-15 遭遇整个部署目录（代码 + 账本 + 日报）被
外部一次性删除，回收站为空、无版本历史、无用户快照，全部历史归零。那次的教训是
「代码和数据住在同一个可被一键清空的目录里、且没有任何副本」不可接受。

设计取舍：
- 默认备份到 `~/simstock-backup`（home 下、部署目录之外）。放进部署目录内部等于
  一起被删，就失去意义了。路径可用 config.json 的 `backup.dir` 改。
- 只保留最近 N 份（默认 30），按时间戳命名，自动清理最旧的。
- 打完立刻用 tarfile 回读校验条目数：备份文件损坏比没有备份更危险，因为它会让人
  以为有备份。
- 由 daily_digest.py 在日结末尾调用；备份失败只告警，绝不影响日结结果。
"""
import os
import sys
import glob
import tarfile
import datetime as dt

from config import CFG

# 要备份的顶层目录（始终包含账本与报告）
ALWAYS_DIRS = {"data", "reports"}
INCLUDE_EXT = (".py", ".html", ".md", ".json", ".csv", ".plist", ".sh", ".txt")
EXCLUDE_DIRS = {"__pycache__", ".git", ".venv", "venv", "node_modules"}
EXCLUDE_SUFFIX = (".pyc", ".tmp", ".lock")


def backup_dir():
    d = os.path.expanduser((CFG.backup.get("dir") or "~/simstock-backup"))
    return os.path.abspath(d)


def keep_count():
    try:
        return max(1, int(CFG.backup.get("keep") or 30))
    except (TypeError, ValueError):
        return 30


def _iter_files(base):
    """产出要打包的 (绝对路径, 归档内相对名)。"""
    for item in sorted(os.listdir(base)):
        path = os.path.join(base, item)
        if os.path.isdir(path):
            if item in EXCLUDE_DIRS:
                continue
            if item not in ALWAYS_DIRS:
                continue
            for root, dirs, files in os.walk(path):
                dirs[:] = [d for d in dirs if d not in EXCLUDE_DIRS]
                for f in files:
                    if f.endswith(EXCLUDE_SUFFIX):
                        continue
                    full = os.path.join(root, f)
                    yield full, os.path.relpath(full, base)
        else:
            if item.endswith(EXCLUDE_SUFFIX):
                continue
            if item.endswith(INCLUDE_EXT):
                yield path, item


def run(quiet=False):
    """执行一次备份。返回 (路径, 字节数, 条目数) 或 None。"""
    base = str(CFG.home)
    dest = backup_dir()
    try:
        os.makedirs(dest, exist_ok=True)
    except Exception as e:
        print(f"[备份失败] 无法创建备份目录 {dest}: {e}", file=sys.stderr)
        return None

    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    out = os.path.join(dest, f"simstock_{stamp}.tar.gz")

    entries = 0
    try:
        with tarfile.open(out, "w:gz") as tar:
            for full, rel in _iter_files(base):
                tar.add(full, arcname=os.path.join("simstock", rel))
                entries += 1
    except Exception as e:
        print(f"[备份失败] 打包中断: {e}", file=sys.stderr)
        try:
            os.remove(out)
        except Exception:
            pass
        return None

    if entries == 0:
        print("[备份失败] 没有打包到任何文件（部署目录是空的？）", file=sys.stderr)
        try:
            os.remove(out)
        except Exception:
            pass
        return None

    # 回读校验：能列出来且条目数一致，才算备份可用
    try:
        with tarfile.open(out, "r:gz") as tar:
            listed = len(tar.getnames())
        if listed != entries:
            raise RuntimeError(f"条目数不符：写入 {entries}，读回 {listed}")
    except Exception as e:
        print(f"[备份失败] 校验不通过: {e}", file=sys.stderr)
        return None

    size = os.path.getsize(out)

    files = sorted(glob.glob(os.path.join(dest, "simstock_*.tar.gz")))
    for old in files[:-keep_count()]:
        try:
            os.remove(old)
        except Exception:
            pass

    if not quiet:
        print(f"[备份完成] {out}  {size/1024:.0f} KB  {entries} 个文件  "
              f"（保留最近 {keep_count()} 份）")
    return out, size, entries


def list_backups():
    dest = backup_dir()
    files = sorted(glob.glob(os.path.join(dest, "simstock_*.tar.gz")))
    if not files:
        print(f"{dest} 下没有备份")
        return []
    print(f"{dest}（{len(files)} 份，配置上限 {keep_count()}）:")
    for f in files:
        print(f"  {os.path.basename(f)}  {os.path.getsize(f)/1024:.0f} KB")
    return files


def restore(tar_path, target_dir):
    """把一份备份解到指定目录（不覆盖现有部署，供人工核对或灾后重建）。"""
    target_dir = os.path.abspath(os.path.expanduser(target_dir))
    os.makedirs(target_dir, exist_ok=True)
    with tarfile.open(tar_path, "r:gz") as tar:
        tar.extractall(target_dir)
    inner = os.path.join(target_dir, "simstock")
    print(f"已解包到 {inner if os.path.isdir(inner) else target_dir}")
    print("核对建议：比对 data/portfolio.json 的 cash 与 nav_history.csv 末行 total")
    return inner if os.path.isdir(inner) else target_dir


if __name__ == "__main__":
    args = sys.argv[1:]
    if "--list" in args:
        list_backups()
    elif "--restore" in args:
        i = args.index("--restore")
        if i + 2 > len(args) - 1:
            print("用法: python3 backup.py --restore <备份文件> <目标目录>", file=sys.stderr)
            sys.exit(2)
        restore(args[i + 1], args[i + 2])
    else:
        sys.exit(0 if run() else 1)
