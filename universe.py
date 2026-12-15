"""自选池兼容层。

真正的成分存放在 `universes/*.json`（由 config.json 的 `universe_file` 指定）。
本模块只把名字暴露出来，让 `from universe import UNIVERSE, TACTICAL` 继续可用。

旧版本把 29 只股票写死在这个文件里，用户想换池子必须改源码；现在改为配置驱动。
不要在别处再硬编码股票列表。
"""
from config import CFG

UNIVERSE = CFG.universe["core"]
TACTICAL = CFG.universe["tactical"]
