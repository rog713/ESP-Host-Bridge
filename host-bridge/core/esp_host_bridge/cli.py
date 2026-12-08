from __future__ import annotations

import argparse
import sys
from typing import Optional

from .agent import agent_arg_parser, run_agent
from .webui import run_webui, webui_arg_parser


def parse_mode_and_args(argv: list[str]) -> tuple[str, argparse.Namespace]:
    if len(argv) <= 1:
        return "webui", webui_arg_parser().parse_args([])

    mode = argv[1].lower()
    if mode == "agent":
        return "agent", agent_arg_parser().parse_args(argv[2:])
    if mode == "webui":
        return "webui", webui_arg_parser().parse_args(argv[2:])
    if mode == "reset-password":
        ap = argparse.ArgumentParser(prog="esp-host-bridge reset-password",
                                     description="Clears the web page's password: the next visit sets a new one.")
        ap.add_argument("--config", default=None, help="config.json (default: WEBUI_CONFIG or the usual place)")
        return "reset-password", ap.parse_args(argv[2:])

    if any(a.startswith("--") for a in argv[1:]):
        return "agent", agent_arg_parser().parse_args(argv[1:])

    raise SystemExit("Usage: esp-host-bridge [webui|agent|reset-password] [options]")


def reset_password(args: argparse.Namespace) -> int:
    """For a forgotten password: run it on the machine (as the user Host Bridge runs as), then open the page and set a
    new one. Everything else in the config stays."""
    from pathlib import Path

    from .config import atomic_write_json, default_webui_config_path, load_cfg

    path = Path(args.config) if args.config else default_webui_config_path()
    if not path.exists():
        print(f"No config at {path}")
        return 1
    cfg = load_cfg(path)
    cfg["webui_password_hash"] = ""
    atomic_write_json(path, cfg)
    print(f"Password cleared in {path}. Open the web page to set a new one.")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    mode, args = parse_mode_and_args(argv)
    if mode == "agent":
        return run_agent(args)
    if mode == "reset-password":
        return reset_password(args)
    return run_webui(args)


__all__ = ["main", "parse_mode_and_args"]
