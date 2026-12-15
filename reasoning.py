"""决策留痕：把每一次买卖的理由、依据、事实写入 data/reasoning.jsonl。

设计原则：留痕要能复盘——记录"当时看到了什么"（facts）与"据此做了什么"（action），
而不是事后追认。禁止为了好看而美化理由。
"""
import json
import os
import datetime as dt

BASE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(BASE, "data", "reasoning.jsonl")


def record(kind, title, detail="", facts=None, action="", action_type="none",
           code=None, name=None, price=None):
    """追加一条决策记录。kind: intraday / close / premarket / weekly / risk 等。"""
    rec = {
        "ts": dt.datetime.now().isoformat(timespec="seconds"),
        "kind": kind,
        "title": title,
        "detail": detail,
        "facts": facts or [],
        "action": action,
        "action_type": action_type,
        "code": code,
        "name": name,
        "price": price,
    }
    try:
        os.makedirs(os.path.dirname(PATH), exist_ok=True)
        with open(PATH, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rec


def log_work(text, code=None, side=None, reason=None, pnl_pct=None):
    """运维/成交流水，写入 data/worklog.jsonl。"""
    path = os.path.join(BASE, "data", "worklog.jsonl")
    rec = {"ts": dt.datetime.now().isoformat(timespec="seconds"), "text": text,
           "code": code, "side": side, "reason": reason, "pnl_pct": pnl_pct}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    return rec
