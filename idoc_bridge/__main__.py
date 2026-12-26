"""python -m idoc_bridge serve | token | revoke"""

from __future__ import annotations

import argparse
import time

import uvicorn

from . import access
from .api import create_app
from .engine import Engine
from .settings import load
from .store import Store


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m idoc_bridge", description="The bridge between ERP and warehouse")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="run the interface, the page and the workers")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8320)
    serve.add_argument("--uds", help="listen on a Unix socket instead")
    token = commands.add_parser("token", help="issue a token; it is shown once")
    token.add_argument("name", help="who will use it; the audit trail shows this name")
    token.add_argument("--role", required=True, choices=list(access.RIGHTS))
    token.add_argument("--partner", default="", help="for the role erp: the partner number it may send for")
    revoke = commands.add_parser("revoke", help="make a token invalid at once")
    revoke.add_argument("name")
    args = parser.parse_args()
    settings = load()
    if args.command == "serve":
        app = create_app(Engine(settings))
        options = {"uds": args.uds} if args.uds else {"host": args.host, "port": args.port}
        uvicorn.run(app, log_level="warning", server_header=False, **options)
        return
    store = Store(settings.database, time.time)
    try:
        if args.command == "token":
            print(access.issue(store, args.name, args.role, args.partner))
        else:
            access.revoke(store, args.name)
            print(f"{args.name} is out")
    except ValueError as error:
        raise SystemExit(f"Not done: {error}") from None


if __name__ == "__main__":
    main()
