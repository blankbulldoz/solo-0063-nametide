import argparse
from pathlib import Path

from .web.server import create_server


def main():
    parser = argparse.ArgumentParser(description="名汐 · 权威 DNS 发布演练台")
    parser.add_argument("--db", type=Path, default=Path(".nametide/bench.sqlite3"))
    parser.add_argument("--port", type=int, default=8063)
    parser.add_argument("--empty", action="store_true", help="跳过内置演练的自动安装")
    args = parser.parse_args()
    with create_server(args.db, args.port, demo=not args.empty) as server:
        print(f"名汐已启动：http://127.0.0.1:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
