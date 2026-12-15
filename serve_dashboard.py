"""内网看板静态服务：只监听 127.0.0.1:8131，不做任何公网暴露。

刻意不用 0.0.0.0：模拟盘账号数据不该出现在局域网或公网。
"""
import os
import sys
import functools
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

from config import CFG

BASE = str(CFG.home)
HOST, PORT = CFG.host, CFG.port


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        # 看板数据每 15 秒轮询，禁止缓存
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        super().end_headers()

    def log_message(self, fmt, *args):
        pass        # 静默：轮询日志会把文件刷爆


def main():
    os.chdir(BASE)
    handler = functools.partial(Handler, directory=BASE)
    with ThreadingHTTPServer((HOST, PORT), handler) as httpd:
        print(f"看板服务 http://{HOST}:{PORT}/dashboard.html", flush=True)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
