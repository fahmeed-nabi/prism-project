"""Command-line entry point: ``prism <command>``."""

from __future__ import annotations

import argparse
import logging
import sys

from prism.core.config import PrismConfig
from prism.core.store import Store


def _gateway(args: argparse.Namespace) -> int:
    from prism.gateway.proxy import run_gateway

    cfg = PrismConfig.load(args.config)
    store = Store(args.db or cfg.db)
    run_gateway(args.host, args.port, store, cfg, args.upstream)
    return 0


def _mock(args: argparse.Namespace) -> int:
    from prism.bench.mock_llm import MockLLM

    server = MockLLM().serve(args.host, args.port)
    print(f"mock LLM on http://{args.host}:{server.server_port}", flush=True)
    server.serve_forever()
    return 0


def _hook(args: argparse.Namespace) -> int:
    from prism.adapters.claude_code.hook import main as hook_main

    return hook_main()


def _mcp(args: argparse.Namespace) -> int:
    from prism.adapters.mcp_generic.server import main as mcp_main

    return mcp_main()


def _capabilities(args: argparse.Namespace) -> int:
    from prism.adapters.base import PROFILES, capability_matrix
    from prism.core.module import REGISTRY
    from prism.core.runtime import load_builtin_modules

    load_builtin_modules()
    names = args.modules or sorted(n for n in REGISTRY if not n.startswith("_"))
    matrix = capability_matrix(names)
    width = max(len(n) for n in names)
    print(" " * width + "  " + "  ".join(f"{p:<12}" for p in PROFILES))
    for n in names:
        cells = ["ok" if not matrix[p][n] else "no: " + ",".join(matrix[p][n]) for p in PROFILES]
        print(f"{n:<{width}}  " + "  ".join(f"{c:<12}" for c in cells))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="prism")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("gateway", help="run the Layer A proxy")
    g.add_argument("--host", default="127.0.0.1")
    g.add_argument("--port", type=int, default=8787)
    g.add_argument("--config", help="TOML/JSON config (default: $PRISM_CONFIG)")
    g.add_argument("--db", help="SQLite path (default: config prism.db)")
    g.add_argument("--upstream", default="https://api.anthropic.com")
    g.set_defaults(fn=_gateway)

    m = sub.add_parser("mock", help="run the offline mock Anthropic upstream")
    m.add_argument("--host", default="127.0.0.1")
    m.add_argument("--port", type=int, default=8788)
    m.set_defaults(fn=_mock)

    h = sub.add_parser("hook", help="Claude Code PreToolUse/PostToolUse hook (stdin JSON)")
    h.set_defaults(fn=_hook)
    sub.add_parser("mcp", help="stdio MCP server exposing prism_expand").set_defaults(fn=_mcp)
    c = sub.add_parser("capabilities", help="print the module x harness capability matrix")
    c.add_argument("modules", nargs="*")
    c.set_defaults(fn=_capabilities)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.WARNING)
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
