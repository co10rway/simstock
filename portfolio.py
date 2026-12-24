"""模拟盘账本：持仓、成交、日结、并发锁。

三条硬规则（不要放宽）：
1) T+1：当日买入的股数当日不可卖。
2) 100 股整手；买入佣金 0.025%（最低 5 元）；卖出另收印花税 0.05%。
3) 日盈亏基准取"紧邻上一交易日"的总资产，不用历史最高——用 max 会把回撤算成亏损。
"""
import os
import json
from compat import file_lock as _compat_file_lock
import contextlib
import datetime as dt

from config import CFG

_FEE = CFG.fees
INITIAL_CAPITAL = CFG.initial_capital
COMMISSION_RATE = _FEE["commission_rate"]
COMMISSION_MIN = _FEE["commission_min"]
STAMP_TAX_RATE = _FEE["stamp_tax_rate"]     # 仅卖出
LOT = int(_FEE.get("lot", 100))


def _today():
    return dt.date.today().isoformat()


@contextlib.contextmanager
def portfolio_lock(path):
    """跨进程排他锁：把"读盘-决策-写盘"整段串行化，从根上消除重复成交。"""
    lock_path = str(path) + ".lock"
    f = None
    locked = False
    _release_lock = None
    try:
        os.makedirs(os.path.dirname(os.path.abspath(lock_path)), exist_ok=True)
        f = open(lock_path, "w")
        _release_lock = _compat_file_lock(f)
        locked = True
    except Exception:
        locked = False
    try:
        yield locked
    finally:
        if f:
            try:
                if locked and _release_lock:
                    _release_lock()
                f.close()
            except Exception:
                pass


class Portfolio:
    def __init__(self, path):
        self.path = path
        self.initial_capital = INITIAL_CAPITAL
        self.cash = INITIAL_CAPITAL
        self.positions = {}
        self.trades = []
        self.daily = {}
        self.load()

    # ------------------------------------------------------------ 持久化
    def load(self):
        if not os.path.exists(self.path):
            self.save()
            return self
        with open(self.path) as f:
            d = json.load(f)
        self.initial_capital = d.get("initial_capital", INITIAL_CAPITAL)
        self.cash = d.get("cash", self.initial_capital)
        self.positions = d.get("positions", {}) or {}
        self.trades = d.get("trades", []) or []
        self.daily = d.get("daily", {}) or {}
        return self

    def reload(self):
        """丢弃内存态，以磁盘为准。并发卖出前必须调用。"""
        return self.load()

    def to_dict(self):
        out = {
            "initial_capital": self.initial_capital,
            "cash": round(self.cash, 2),
            "positions": self.positions,
            "trades": self.trades,
            "daily": self.daily,
        }
        # 保留重建说明等附加键
        if os.path.exists(self.path):
            try:
                with open(self.path) as f:
                    old = json.load(f)
                for k, v in old.items():
                    if k not in out and k.startswith("_"):
                        out[k] = v
            except Exception:
                pass
        return out

    def save(self):
        # 首次部署时 data/ 可能还不存在：先建目录，否则原子写的 tmp 文件会失败
        parent = os.path.dirname(os.path.abspath(str(self.path)))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = str(self.path) + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.to_dict(), f, ensure_ascii=False, indent=2)
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ 估值
    def market_value(self, prices=None):
        mv = 0.0
        for code, pos in self.positions.items():
            px = pos.get("avg_cost", 0)
            if prices and prices.get(code):
                px = prices[code]
            elif pos.get("last_price"):
                px = pos["last_price"]
            mv += pos.get("shares", 0) * px
        return mv

    def total_assets(self, prices=None):
        return self.cash + self.market_value(prices)

    # ------------------------------------------------------------ 交易
    def _fee_buy(self, amount):
        return max(COMMISSION_MIN, amount * COMMISSION_RATE)

    def _fee_sell(self, amount):
        return max(COMMISSION_MIN, amount * COMMISSION_RATE) + amount * STAMP_TAX_RATE

    def available_shares(self, code, date):
        """T+1 可卖股数：总股数减去当日买入部分。"""
        pos = self.positions.get(code)
        if not pos:
            return 0
        held = pos.get("shares", 0)
        tb = pos.get("today_bought") or {}
        if tb.get("date") == date:
            return max(0, held - int(tb.get("shares", 0)))
        return held

    def buy(self, code, name, date, price, shares, note="", price_time=None):
        """按整手买入。现金不足时自动缩量到可负担的整手数，买不到一手返回 None。

        price_time：这笔成交价的所属时刻。收盘价调仓在 15:35 日结时才记账，
        若把记账时刻写进 time，历史成交里就会看到 15:35/15:49 这类盘后时间，
        看着像盘后交易。传入 price_time="15:00:00" 时：time 记成交价时刻，
        booked_at 记实际记账时刻，fill_basis="close" 标为收盘价成交。
        """
        if not price or price <= 0:
            return None
        shares = int(shares // LOT * LOT)
        while shares >= LOT:
            amount = price * shares
            fee = self._fee_buy(amount)
            if amount + fee <= self.cash + 1e-6:
                break
            shares -= LOT
        if shares < LOT:
            return None
        amount = price * shares
        fee = self._fee_buy(amount)
        self.cash -= (amount + fee)
        pos = self.positions.get(code)
        if pos:
            old_sh = pos["shares"]
            new_sh = old_sh + shares
            pos["avg_cost"] = (pos["avg_cost"] * old_sh + amount) / new_sh
            pos["shares"] = new_sh
        else:
            pos = {"name": name, "shares": shares, "avg_cost": price,
                   "last_price": price, "last_date": date, "tod_high": price,
                   "stop_streak": 0}
            self.positions[code] = pos
        tb = pos.get("today_bought") or {}
        if tb.get("date") == date:
            tb["shares"] = int(tb.get("shares", 0)) + shares
        else:
            tb = {"date": date, "shares": shares}
        pos["today_bought"] = tb
        pos["last_price"] = price
        pos["last_date"] = date
        t = {"date": date, "time": dt.datetime.now().strftime("%H:%M:%S"),
             "code": code, "name": name, "side": "BUY", "shares": shares,
             "price": round(price, 3), "amount": round(amount, 2),
             "fee": round(fee, 2), "note": note}
        if price_time:
            t["booked_at"] = t["time"]
            t["time"] = price_time
            t["fill_basis"] = "close"
        self.trades.append(t)
        return t

    def sell(self, code, name, date, price, shares=None, note="", price_time=None):
        """卖出。shares 为 None 时清仓当日可卖部分。

        price_time 语义同 buy()：收盘价调仓传 "15:00:00"，避免把 15:35 的
        记账时刻当成成交时间写进历史成交。
        """
        pos = self.positions.get(code)
        if not pos or not price or price <= 0:
            return None
        can = self.available_shares(code, date)
        if can <= 0:
            return None
        if shares is None:
            shares = can
        shares = min(int(shares), can)
        if shares <= 0:
            return None
        amount = price * shares
        fee = self._fee_sell(amount)
        self.cash += (amount - fee)
        cost_basis = pos["avg_cost"]
        realized = (price - cost_basis) * shares - fee
        pos["shares"] -= shares
        # 已实现盈亏（用于复盘，不影响现金）
        pos["realized_pnl"] = round(pos.get("realized_pnl", 0.0) + realized, 2)
        if pos["shares"] <= 0:
            self.positions.pop(code, None)
        else:
            pos["last_price"] = price
            pos["last_date"] = date
        # 成交记录带上「这笔卖出的已实现盈亏 + 成本」：以前 realized_pnl 只挂在
        # 持仓对象上，卖光后持仓被 pop 掉，已实现盈亏就跟着消失了，日报里
        # 只能看到浮动盈亏，看不清亏在哪些止损/调出上（12-17 那种单日 -0.96%
        # 的亏损天，报告里找不到「已实现」这一栏）。
        t = {"date": date, "time": dt.datetime.now().strftime("%H:%M:%S"),
             "code": code, "name": name, "side": "SELL", "shares": shares,
             "price": round(price, 3), "amount": round(amount, 2),
             "fee": round(fee, 2), "note": note,
             "cost": round(cost_basis, 3), "realized_pnl": round(realized, 2)}
        if price_time:
            t["booked_at"] = t["time"]
            t["time"] = price_time
            t["fill_basis"] = "close"
        self.trades.append(t)
        return t

    def sold_today(self, date):
        return {t["code"] for t in self.trades
                if t.get("date") == date and t.get("side") == "SELL"}

    def bought_today(self, date):
        return {t["code"] for t in self.trades
                if t.get("date") == date and t.get("side") == "BUY"}

    # ------------------------------------------------------------ 日结
    def record_daily(self, date, prices=None):
        """记录当日结算。day_pnl 的基准是紧邻上一交易日，不是历史最高。"""
        total = self.total_assets(prices)
        prev_dates = sorted(d for d in self.daily if d < date)
        if prev_dates:
            prev_total = self.daily[prev_dates[-1]].get("total") or self.initial_capital
        else:
            prev_total = self.initial_capital
        day_pnl = total - prev_total
        mv = self.market_value(prices)
        rec = {
            "total": round(total, 2),
            "cash": round(self.cash, 2),
            "market_value": round(mv, 2),
            "day_pnl": round(day_pnl, 2),
            "day_pct": round(day_pnl / prev_total * 100, 3) if prev_total else None,
            "cum_pnl": round(total - self.initial_capital, 2),
            "cum_pct": round((total - self.initial_capital) / self.initial_capital * 100, 3),
            "n_positions": len(self.positions),
            "prev_total": round(prev_total, 2),
        }
        self.daily[date] = rec
        return rec

    def append_nav(self, date, nav_csv):
        """把当日结算写入 nav_history.csv（存在则替换同日行）。"""
        rec = self.daily.get(date) or {}
        if not rec:
            return
        rows = []
        if os.path.exists(nav_csv):
            with open(nav_csv) as f:
                rows = [ln.rstrip("\n") for ln in f if ln.strip()]
        header = "date,total,cash,market_value,day_pnl,day_pct,cum_pnl,cum_pct,n_positions,positions"
        body = [r for r in rows if not r.startswith("date,") and not r.startswith(date + ",")]
        pos_json = json.dumps({c: {"name": p["name"], "shares": p["shares"],
                                   "cost": p["avg_cost"], "price": p.get("last_price")}
                               for c, p in self.positions.items()}, ensure_ascii=False)
        pos_json = '"' + pos_json.replace('"', '""') + '"'
        line = ",".join([date, f"{rec['total']:.2f}", f"{rec['cash']:.2f}",
                         f"{rec['market_value']:.2f}", f"{rec['day_pnl']:.2f}",
                         str(rec["day_pct"]), f"{rec['cum_pnl']:.2f}", str(rec["cum_pct"]),
                         str(rec["n_positions"]), pos_json])
        with open(nav_csv, "w") as f:
            f.write(header + "\n")
            for r in body:
                f.write(r + "\n")
            f.write(line + "\n")
