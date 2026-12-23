"""`operad-dashboard --host --port --data-dir`: serve the unified Studio API and SPA."""

from __future__ import annotations

import argparse

import uvicorn

from operad_dashboard.app import create_app


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="operad-dashboard", description=__doc__)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=7860)
    p.add_argument("--data-dir", default=None, help="default: $OPERAD_DATA_DIR or .operad-studio")
    a = p.parse_args(argv)
    uvicorn.run(create_app(a.data_dir), host=a.host, port=a.port)


if __name__ == "__main__":
    main()
