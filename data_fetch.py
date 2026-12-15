"""行情抓取：腾讯 qt.gtimg.cn 为主源，新浪 hq.sinajs.cn 自动降级；全市场广度走东方财富。

两条不可动摇的约束：
1) 盘前/停牌时现价可能返回 0，绝不能用它算浮亏，否则会算出 -100% 并误触发全仓止损。
   遇到零价一律退回昨收，且把涨跌幅置 None（表示"无意义"而不是"0%"）。
2) 批量取价必须一次请求打包，避免 N+1——盘中 30 秒一轮，请求数是硬约束。
"""
import json
import os
import re
import datetime as dt
import requests
import time
from concurrent.futures import ThreadPoolExecutor

UA = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"}

TENCENT_URL = "https://qt.gtimg.cn/q="
SINA_URL = "https://hq.sinajs.cn/list="
BATCH = 50          # 单次请求最多代码数


def _f(x):
    """安全转 float，失败或空则 None。"""
    try:
        if x is None or x == "" or x == "-":
            return None
        return float(x)
    except (TypeError, ValueError):
        return None


def market_of(code):
    """按代码推断交易所前缀：6/9 开头为沪市，其余为深市。"""
    c = str(code)
    if c[0] in ("6", "9"):
        return "sh"
    return "sz"


def full_code(code):
    c = str(code)
    if c[:2] in ("sh", "sz"):
        return c
    return market_of(c) + c


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


# ---------------------------------------------------------------- 腾讯主源
def _get_quotes_tencent(codes):
    out = []
    for grp in _chunks(codes, BATCH):
        url = TENCENT_URL + ",".join(full_code(c) for c in grp)
        try:
            r = requests.get(url, headers=UA, timeout=8)
            r.encoding = "gbk"
            text = r.text
        except Exception:
            return None
        if "v_" not in text:
            return None
        for line in text.split(";"):
            if "=" not in line or "v_" not in line:
                continue
            try:
                head, body = line.split("=", 1)
                mc = head.split("v_")[-1].strip()
                p = body.strip().strip('"').split("~")
                if len(p) < 40 or not p[0]:
                    continue
                price = _f(p[3])
                prev = _f(p[4])
                # 零价防护：盘前/停牌不能把 0 当成交价
                if not price:
                    price = prev
                    chg = None
                    chg_pct = None
                else:
                    chg = (price - prev) if prev else None
                    chg_pct = (chg / prev * 100) if (chg is not None and prev) else None
                if not price:
                    continue
                d = (p[30] or "")[:8]
                out.append({
                    "market_code": mc, "code": mc[2:], "name": p[1],
                    "price": price, "prev_close": prev, "open": _f(p[5]),
                    "high": _f(p[33]), "low": _f(p[34]),
                    "volume_shares": (_f(p[6]) or 0) * 100,
                    "amount": _f(p[37]),              # 万元
                    "turnover": _f(p[38]),            # 换手率 %
                    "vol_ratio": _f(p[49]),           # 量比
                    "pe": _f(p[39]), "amp": _f(p[43]),
                    "mcap": _f(p[44]), "tot_mcap": _f(p[45]), "pb": _f(p[46]),
                    "chg": chg, "chg_pct": chg_pct,
                    "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else "",
                    "time": (p[30] or "")[8:14] if len(p[30] or "") >= 14 else "",
                    "_src": "tencent",
                })
            except Exception:
                continue
    return out or None


# ---------------------------------------------------------------- 新浪降级
def _get_quotes_sina(codes):
    out = []
    for grp in _chunks(codes, BATCH):
        url = SINA_URL + ",".join(full_code(c) for c in grp)
        hdr = dict(UA)
        hdr["Referer"] = "https://finance.sina.com.cn"
        try:
            r = requests.get(url, headers=hdr, timeout=8)
            r.encoding = "gbk"
            text = r.text
        except Exception:
            return []
        for line in text.split(";"):
            if "=" not in line or "hq_str_" not in line:
                continue
            try:
                head, body = line.split("=", 1)
                mc = head.split("hq_str_")[-1].strip()
                p = body.strip().strip('"').split(",")
                if len(p) < 32 or not p[0] or not mc:
                    continue
                price = _f(p[3])
                prev = _f(p[2])
                if not price:
                    price = prev
                    chg = None
                    chg_pct = None
                else:
                    chg = (price - prev) if prev else None
                    chg_pct = (chg / prev * 100) if (chg is not None and prev) else None
                if not price:
                    continue
                d = (p[30] or "").replace("-", "")
                out.append({
                    "market_code": mc, "code": mc[2:], "name": p[0],
                    "price": price, "prev_close": prev, "open": _f(p[1]),
                    "high": _f(p[4]), "low": _f(p[5]),
                    "volume_shares": _f(p[8]),
                    "amount": (_f(p[9]) / 1e4) if _f(p[9]) is not None else None,
                    "turnover": None, "vol_ratio": None, "pe": None,
                    "amp": None, "mcap": None, "tot_mcap": None, "pb": None,
                    "chg": chg, "chg_pct": chg_pct,
                    "date": f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 else "",
                    "time": p[31] or "",
                    "_src": "sina",
                })
            except Exception:
                continue
    return out


def get_quotes(codes):
    """批量取实时行情。返回 list，失败返回空 list。腾讯失败自动切新浪。"""
    codes = [c for c in codes if c]
    if not codes:
        return []
    got = _get_quotes_tencent(codes)
    if got:
        return got
    return _get_quotes_sina(codes)


def get_quote(code):
    qs = get_quotes([code])
    return qs[0] if qs else None


# ---------------------------------------------------------------- 指数
INDEXES = [("sh000001", "上证指数"), ("sz399001", "深证成指"), ("sz399006", "创业板指")]


def get_index_quotes():
    codes = [c for c, _ in INDEXES]
    qs = {x["market_code"]: x for x in get_quotes(codes) if x}
    return {mc: qs.get(mc) for mc in codes if qs.get(mc)}


def get_index_quote(code, market="sh"):
    """兼容旧调用：get_index_quote("000001", "sh")。"""
    mc = code if code[:2] in ("sh", "sz") else market + code
    for x in get_quotes([mc]):
        if x:
            return x
    return None


# ---------------------------------------------------------------- 资金流
# 新浪那个 MoneyFlow.ssc 接口已经下线（返回空数组，实测 2026-12-15）。
# 改用东财个股资金流：一次请求给最近一根日线的五档净流入（元）。
# 接口按单只股票取，8 只持仓就是 8 次请求，所以按代码缓存 30 分钟，
# 只在盘前/日结各跑一遍，绝不放进 30 秒的风控轮询里。
MONEY_FLOW_TTL = 1800
_FLOW_CACHE = {}
EM_FFLOW = "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get"


def money_flow(code, force=False):
    """个股当日五档资金净流入（单位：元）。失败返回 None，调用方必须容忍缺失。"""
    code = str(code)[-6:]
    now = time.time()
    hit = _FLOW_CACHE.get(code)
    if not force and hit and now - hit[0] < MONEY_FLOW_TTL:
        return hit[1]

    secid = f"{1 if market_of(code) == 'sh' else 0}.{code}"
    params = {"lmt": 1, "klt": 101, "secid": secid,
              "fields1": "f1,f2,f3,f7",
              "fields2": "f51,f52,f53,f54,f55,f56"}
    out = None
    try:
        r = requests.get(EM_FFLOW, params=params,
                         headers={**UA, "Referer": "https://quote.eastmoney.com/"}, timeout=8)
        data = (r.json() or {}).get("data") or {}
        klines = data.get("klines") or []
        if klines:
            p = str(klines[-1]).split(",")
            if len(p) >= 6:
                f = lambda i: _f(p[i])
                out = {"code": code, "date": p[0], "name": data.get("name"),
                       "main": f(1), "small": f(2), "mid": f(3),
                       "big": f(4), "super": f(5), "src": "eastmoney"}
    except Exception:
        out = None
    if out:
        _FLOW_CACHE[code] = (now, out)
    return out


# ---------------------------------------------------------------- 大盘广度
# 全市场涨跌家数是「今天到底有没有机会」的总开关：指数由权重股撑着而
# 三千只下跌时，自选池里挑强势股等于逆水摸鱼。这里按全 A 逐页取涨跌幅，
# 只取 f3 一个字段（每页 100 行，约 56 页）。
#
# 东财对短时高并发很敏感：一次性 8 线程打满后整个 push2 域名会连不上
# （实测 curl 直接 000，腾讯/新浪同刻正常）。所以这里 3 线程、页间退避、
# 缓存 30 分钟，并把最近一次有效快照落盘——抓不到时用落盘快照并标注时间，
# 绝不把「昨天的大盘」当今天讲。
EM_CLIST = "https://push2.eastmoney.com/api/qt/clist/get"
EM_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"   # 沪深主板+创业板+科创板
BREADTH_TTL = 1800
BREADTH_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            "data", "breadth_latest.json")
_BREADTH_CACHE = {"ts": 0.0, "data": None}


def _em_page(pn):
    params = {"pn": pn, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
              "fid": "f3", "fs": EM_FS, "fields": "f3"}
    for attempt in range(2):
        try:
            r = requests.get(EM_CLIST, params=params, headers=UA, timeout=8)
            data = (r.json() or {}).get("data") or {}
            return data.get("total") or 0, [x.get("f3") for x in (data.get("diff") or [])]
        except Exception:
            if attempt == 0:
                time.sleep(1.5)
    return 0, []


def _load_breadth_snapshot():
    try:
        with open(BREADTH_FILE) as f:
            snap = json.load(f)
        return snap if isinstance(snap, dict) and snap.get("total") else None
    except Exception:
        return None


def _save_breadth_snapshot(data):
    try:
        os.makedirs(os.path.dirname(BREADTH_FILE), exist_ok=True)
        with open(BREADTH_FILE, "w") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception:
        pass


def _fallback_breadth(now):
    """接口不可用时退回最近一次有效快照，并打上 stale 标记。"""
    snap = _load_breadth_snapshot()
    if not snap:
        return None
    snap = dict(snap)
    snap["stale"] = True
    _BREADTH_CACHE.update({"ts": now, "data": snap})
    return snap


def market_breadth(force=False):
    """全市场涨跌家数/涨跌停/中位数。失败返回 None，调用方必须能容忍缺失。"""
    now = time.time()
    if not force and _BREADTH_CACHE["data"] and now - _BREADTH_CACHE["ts"] < BREADTH_TTL:
        return _BREADTH_CACHE["data"]

    total, first = _em_page(1)
    if not total:
        return _fallback_breadth(now)
    pages = (total + 99) // 100
    chunks = [first]
    if pages > 1:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for _, rows in pool.map(_em_page, range(2, pages + 1)):
                chunks.append(rows)

    vals = [v for rows in chunks for v in rows if isinstance(v, (int, float))]
    if len(vals) < total * 0.8:          # 抓取显著不全时宁可报缺失，也不给半截结论
        return _fallback_breadth(now)
    vals.sort()
    up = sum(1 for v in vals if v > 0)
    dn = sum(1 for v in vals if v < 0)
    flat = len(vals) - up - dn
    data = {
        "total": len(vals),
        "up": up, "down": dn, "flat": flat,
        # 涨停/跌停按幅度近似：主板 10%、创业/科创 20%、ST 5% 各不同，
        # 这里给的是「涨幅≥9.9% / ≤-9.9%」的家数，用于感受赚钱效应，不做精确统计
        "limit_up": sum(1 for v in vals if v >= 9.9),
        "limit_down": sum(1 for v in vals if v <= -9.9),
        "up3": sum(1 for v in vals if v >= 3),
        "down3": sum(1 for v in vals if v <= -3),
        "median": vals[len(vals) // 2],
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    data["ratio"] = round(up / dn, 2) if dn else None
    data["stale"] = False
    _BREADTH_CACHE.update({"ts": now, "data": data})
    _save_breadth_snapshot(data)
    return data


# ---------------------------------------------------------------- 财经快讯
# 新浪 7x24 全球财经快讯（zhibo_id=152）是唯一一个不需要签名、不需要 cookie、
# 且时间戳真实的免费源。东财快讯要 fastColumn 参数、财联社要签名，都不可靠。
# 只做「盘前/盘后各看几条」的用途：抓不到就返回空，绝不阻断日结。
SINA_ZB = "https://zhibo.sina.com.cn/api/zhibo/feed"
SINA_ZB_ID = 152
NEWS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                         "data", "news_latest.json")
_TAG_RE = re.compile(r"<[^>]+>")
# A 股交易真正会看的关键词：政策、流动性、外部冲击、产业链
NEWS_KEYWORDS = ("A股", "沪指", "深证", "创业板", "科创板", "北向", "外资", "央行",
                 "证监会", "国务院", "财政部", "降准", "降息", "LPR", "逆回购",
                 "关税", "美联储", "美股", "汇率", "人民币", "新能源", "半导体",
                 "白酒", "医药", "军工", "地产", "涨停", "跌停", "退市", "分红")


def _clean(text):
    return _TAG_RE.sub("", text or "").replace("&nbsp;", " ").strip()


def market_news(limit=8, hours=18):
    """最近若干小时的财经快讯，按「与 A 股相关」优先、其余按时间补齐。"""
    params = {"page": 1, "page_size": 40, "zhibo_id": SINA_ZB_ID,
              "tag_id": 0, "dire": "f", "dpc": 1}
    try:
        r = requests.get(SINA_ZB, params=params, headers={
            **UA, "Referer": "https://finance.sina.com.cn"}, timeout=8)
        items = ((r.json() or {}).get("result") or {}).get("data", {})
        items = ((items.get("feed") or {}).get("list")) or []
    except Exception:
        items = []

    now = dt.datetime.now()
    out, seen = [], set()
    for it in items:
        text = _clean(it.get("rich_text"))
        stamp = (it.get("create_time") or "").strip()
        if len(text) < 10:
            continue
        try:
            when = dt.datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        if (now - when).total_seconds() > hours * 3600 or when > now:
            continue
        key = text[:40]
        if key in seen:
            continue
        seen.add(key)
        out.append({"time": stamp[5:16], "text": text,
                    "hot": any(k in text for k in NEWS_KEYWORDS)})

    if not out:
        snap = _load_news_snapshot()
        if snap:
            for s in snap:
                s["stale"] = True
            return snap
        return []

    picked = [x for x in out if x["hot"]][:limit]
    if len(picked) < limit:
        picked += [x for x in out if not x["hot"]][:limit - len(picked)]
    for x in picked:
        x["stale"] = False
    _save_news_snapshot(picked)
    return picked


def _load_news_snapshot():
    try:
        with open(NEWS_FILE) as f:
            data = json.load(f)
        return data if isinstance(data, list) and data else None
    except Exception:
        return None


def _save_news_snapshot(items):
    try:
        os.makedirs(os.path.dirname(NEWS_FILE), exist_ok=True)
        with open(NEWS_FILE, "w") as f:
            json.dump(items, f, ensure_ascii=False)
    except Exception:
        pass


def market_breadth(force=False):
    """全市场涨跌家数/涨跌停/中位数。失败返回 None，调用方必须能容忍缺失。"""
    now = time.time()
    if not force and _BREADTH_CACHE["data"] and now - _BREADTH_CACHE["ts"] < BREADTH_TTL:
        return _BREADTH_CACHE["data"]

    total, first = _em_page(1)
    if not total:
        return _fallback_breadth(now)
    pages = (total + 99) // 100
    chunks = [first]
    if pages > 1:
        with ThreadPoolExecutor(max_workers=3) as pool:
            for _, rows in pool.map(_em_page, range(2, pages + 1)):
                chunks.append(rows)

    vals = [v for rows in chunks for v in rows if isinstance(v, (int, float))]
    if len(vals) < total * 0.8:          # 抓取显著不全时宁可报缺失，也不给半截结论
        return _fallback_breadth(now)
    vals.sort()
    up = sum(1 for v in vals if v > 0)
    dn = sum(1 for v in vals if v < 0)
    flat = len(vals) - up - dn
    data = {
        "total": len(vals),
        "up": up, "down": dn, "flat": flat,
        # 涨停/跌停按幅度近似：主板 10%、创业/科创 20%、ST 5% 各不同，
        # 这里给的是「涨幅≥9.9% / ≤-9.9%」的家数，用于感受赚钱效应，不做精确统计
        "limit_up": sum(1 for v in vals if v >= 9.9),
        "limit_down": sum(1 for v in vals if v <= -9.9),
        "up3": sum(1 for v in vals if v >= 3),
        "down3": sum(1 for v in vals if v <= -3),
        "median": vals[len(vals) // 2],
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    data["ratio"] = round(up / dn, 2) if dn else None
    data["stale"] = False
    _BREADTH_CACHE.update({"ts": now, "data": data})
    _save_breadth_snapshot(data)
    return data
