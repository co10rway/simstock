"""行情抓取：腾讯 qt.gtimg.cn 为主源，新浪 hq.sinajs.cn 自动降级。

两条不可动摇的约束：
1) 盘前/停牌时现价可能返回 0，绝不能用它算浮亏，否则会算出 -100% 并误触发全仓止损。
   遇到零价一律退回昨收，且把涨跌幅置 None（表示"无意义"而不是"0%"）。
2) 批量取价必须一次请求打包，避免 N+1——盘中 30 秒一轮，请求数是硬约束。
"""
import requests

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
def money_flow(code):
    """新浪资金流（尽力而为，失败返回 None）。仅作决策辅助，缺失不阻断。"""
    try:
        url = ("https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
               f"MoneyFlow.ssc?sctyp=fundflow&daima={full_code(code)}")
        r = requests.get(url, headers=UA, timeout=8)
        j = r.json()
        if isinstance(j, list) and j:
            return j[0]
    except Exception:
        pass
    return None
