"""统一配置加载。

设计约束：所有模块的参数与路径都必须从这里取，任何文件都不许硬编码端口、
资金、风控阈值或绝对路径——否则这个工具就没法被别人部署到自己的机器上。

配置优先级：环境变量 > config.json > 内置默认值。
"""
import os
import json
import pathlib

# 内置默认：即使没有任何配置文件也能直接跑起来
DEFAULTS = {
    "host": "127.0.0.1",
    "port": 8131,
    "timezone": "Asia/Shanghai",
    "initial_capital": 1000000,
    "universe_file": "universes/default.json",
    "fees": {
        "commission_rate": 0.00025,     # 佣金 0.025%
        "commission_min": 5.0,          # 单笔最低 5 元
        "stamp_tax_rate": 0.0005,       # 印花税 0.05%，仅卖出
        "lot": 100,                     # 100 股整手
    },
    "risk": {
        "intraday_stop_pct": 0.042,     # 盘中硬止损 -4.2%
        "hard_stop_pct": 0.06,          # 深度止损 -6%，免确认
        "stop_confirm_seconds": 60,     # 浅止损区间连续确认秒数（时间维度，与轮询频率解耦）
        "stop_confirm_polls": 2,        # 已废弃：仅兼容读取，判定用 stop_confirm_seconds
        "trail_trigger_pct": 0.05,      # 浮盈 +5% 起启动移动止盈
        "trail_pullback_pct": 0.025,    # 自当日高点回撤 2.5% 锁盈
        "max_positions": 10,
        "max_position_pct": 0.65,       # 总仓位硬上限
        "single_max_pct": 0.09,         # 单只最大占比
        "min_new_pos_pct": 0.03,        # 新开仓最小占比：额度不足就不开零碎仓
        "max_add_per_poll": 2,
        "max_add_daily": 3,
    },
    "breakout": {
        "move_pct": 0.035,              # 突破涨幅门槛
        "vol_ratio": 1.5,               # 量比门槛
        "weak_market_chg": -0.8,        # 上证 ≤ 该值视为走弱
        "weak_vol_ratio": 2.5,          # 走弱日量比门槛
        "weak_move_mult": 1.6,          # 走弱日涨幅门槛倍数
    },
    "close": {
        "weak_underperf": 2.0,          # 跑输指数超过该百分点视为弱势
        "sell_weak_min_loss": -0.01,    # 弱势且浮亏超过 1% 才砍
        "buy_top_n": 2,                 # 收盘最多新开几只
        "buy_min_chg_pct": 1.5,         # 收盘调入的最低当日涨幅（%）
        "buy_min_vol_ratio": 1.2,       # 收盘调入的最低量比
        "buy_min_breadth_ratio": 0.8,   # 全A涨跌比低于该值视为弱市：收盘不再新开仓；设 0 关闭闸门
    },
    "schedule": {
        "session_poll_s": 10,           # 交易时段轮询（真实风控节拍；浅止损按秒确认，故可压到 10s）
        "idle_poll_s": 60,              # 非交易时段轮询
        "intraday_poll_s": 300,         # 保险线轮询
        "watchdog_interval_s": 60,      # 看门狗检查间隔
        "event_cooldown_s": 600,        # 同类事件去重窗口
    },
    "backup": {
        "enabled": True,
        # 备份目录默认在部署目录之外：代码与账本住在同一个可被一键清空的目录里，
        # 备份也放里面就会跟着一起没，那这份备份失去意义。
        "dir": "~/simstock-backup",
        "keep": 30,                     # 保留最近多少份
    },
    "sessions": [["09:30", "11:30"], ["13:00", "15:00"]],
}


def _deep_merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def _default_home():
    """默认 home = 本文件所在目录，即"克隆到哪就在哪跑"。"""
    return os.path.dirname(os.path.abspath(__file__))


class Config:
    def __init__(self, home=None):
        self.home = pathlib.Path(
            home or os.environ.get("SIMSTOCK_HOME") or _default_home()
        ).expanduser().resolve()
        self.data_dir = self.home / "data"
        self.reports_dir = self.home / "reports"
        raw = {}
        cfg_path = self.home / "config.json"
        if cfg_path.exists():
            try:
                raw = json.loads(cfg_path.read_text())
            except Exception:
                raw = {}
        self.raw = _deep_merge(DEFAULTS, raw)
        self._apply_env()
        self.universe = self._load_universe()

    # ---------------------------------------------------------- 环境变量覆盖
    def _apply_env(self):
        env = os.environ
        if env.get("SIMSTOCK_PORT"):
            try:
                self.raw["port"] = int(env["SIMSTOCK_PORT"])
            except ValueError:
                pass
        if env.get("SIMSTOCK_HOST"):
            self.raw["host"] = env["SIMSTOCK_HOST"]
        if env.get("SIMSTOCK_CAPITAL"):
            try:
                self.raw["initial_capital"] = float(env["SIMSTOCK_CAPITAL"])
            except ValueError:
                pass
        if env.get("SIMSTOCK_UNIVERSE"):
            self.raw["universe_file"] = env["SIMSTOCK_UNIVERSE"]

    # ---------------------------------------------------------- 自选池
    def _load_universe(self):
        p = pathlib.Path(self.raw.get("universe_file") or "universes/default.json")
        if not p.is_absolute():
            p = self.home / p
        core, tactical, name = [], [], "default"
        if p.exists():
            try:
                d = json.loads(p.read_text())
                name = d.get("name", p.stem)
                core = [(x["code"], x["name"]) for x in d.get("core", [])]
                tactical = [(x["code"], x["name"]) for x in d.get("tactical", [])]
            except Exception:
                pass
        return {"name": name, "path": str(p), "core": core, "tactical": tactical}

    # ---------------------------------------------------------- 便捷访问
    @property
    def host(self):
        return self.raw["host"]

    @property
    def port(self):
        return int(self.raw["port"])

    @property
    def initial_capital(self):
        return float(self.raw["initial_capital"])

    @property
    def fees(self):
        return self.raw["fees"]

    @property
    def risk(self):
        return self.raw["risk"]

    @property
    def breakout(self):
        return self.raw["breakout"]

    @property
    def close(self):
        return self.raw["close"]

    @property
    def schedule(self):
        return self.raw["schedule"]

    @property
    def backup(self):
        return self.raw.get("backup") or {"enabled": False,
                                          "dir": "~/simstock-backup", "keep": 30}

    @property
    def sessions(self):
        return self.raw["sessions"]

    @property
    def portfolio_path(self):
        return str(self.data_dir / "portfolio.json")

    @property
    def nav_path(self):
        return str(self.data_dir / "nav_history.csv")

    @property
    def dashboard_path(self):
        return str(self.home / "dashboard.json")

    @property
    def events_path(self):
        return str(self.data_dir / "events.jsonl")

    @property
    def reasoning_path(self):
        return str(self.data_dir / "reasoning.jsonl")

    @property
    def worklog_path(self):
        return str(self.data_dir / "worklog.jsonl")

    @property
    def all_codes(self):
        return [c for c, _ in self.universe["core"]] + [c for c, _ in self.universe["tactical"]]

    def ensure_dirs(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        return self

    def summary(self):
        return {
            "home": str(self.home),
            "host": self.host, "port": self.port,
            "initial_capital": self.initial_capital,
            "universe": {"name": self.universe["name"],
                         "core": len(self.universe["core"]),
                         "tactical": len(self.universe["tactical"]),
                         "total": len(self.all_codes)},
            "dashboard_url": f"http://{self.host}:{self.port}/dashboard.html",
        }


_instances = {}


def get_config(home=None):
    """进程内单例，避免反复读盘。"""
    key = str(home or os.environ.get("SIMSTOCK_HOME") or _default_home())
    if key not in _instances:
        _instances[key] = Config(home)
    return _instances[key]


CFG = get_config()
