"""`operad inspect | check | replay | run | from-intent | studio | openapi`: stdlib-only CLI (imports are lazy)."""

from __future__ import annotations

import argparse
import json
import os
import sys


def _load(path: str, trust: list[str]):
    from operad import Workflow
    from operad.ir.spec import allow_imports

    if trust:
        cwd = os.getcwd()
        if cwd not in sys.path:
            sys.path.insert(0, cwd)
        allow_imports(*trust)
    return Workflow.load(path)


def _inspect(a: argparse.Namespace) -> int:
    wf = _load(a.bundle, a.trust)
    print(wf.summary())
    print(f"\nspec_digest: {wf.spec_digest}")
    print(f"pinned_rules: {wf.pinned_rules_digest()}")
    print(f"envelope: {wf.envelope().model_dump_json(indent=2)}")
    if a.mermaid:
        print(f"\n```mermaid\n{wf.to_mermaid()}\n```")
    return 0


def _check(a: argparse.Namespace) -> int:
    wf = _load(a.bundle, a.trust).build()  # no provider is touched: `build()` is offline
    spec, env = wf.to_spec(), wf.envelope().model_dump(mode="json")
    print(json.dumps({"ok": True, "name": type(wf).__name__, "digest": spec.spec_digest, "nodes": len(spec.nodes),
                      "pinned_rules_digest": wf.pinned_rules_digest(), "envelope": env}))
    return 0


def _replay(a: argparse.Namespace) -> int:
    import asyncio

    from operad.utils.cassette import cassette_context
    from operad.utils.errors import CassetteMiss

    try:
        payload = json.loads(a.input)  # before loading: a bad --input fails fast
    except ValueError as e:
        raise ValueError(f"--input is not valid JSON: {e}") from None
    if not os.path.isfile(a.cassette):
        raise FileNotFoundError(f"cassette file not found: {a.cassette}")
    wf = _load(a.bundle, a.trust)
    try:
        with cassette_context(a.cassette, "replay"):
            out = asyncio.run(wf.invoke(payload))
    except CassetteMiss as e:
        print(f"operad: cassette miss: no recorded {e.args[0]}", file=sys.stderr)
        return 1
    stats = {k: getattr(out, k) for k in ("spec_digest", "cost_microusd", "latency_ms", "input_tokens", "cached_input_tokens")}
    stats["replayed_cost_microusd"] = out.trace.replayed_cost_microusd  # recorded cost served at $0 live spend
    print(json.dumps({"response": out.response.model_dump(mode="json"), **stats}, indent=None if a.json else 2))
    return 0


def _run(a: argparse.Namespace) -> int:
    import asyncio
    import contextlib

    from operad.utils.cassette import cassette_context
    from operad.utils.errors import CassetteMiss

    try:
        payload = json.loads(a.input)
    except ValueError as e:
        raise ValueError(f"--input is not valid JSON: {e}") from None
    if a.cassette and a.mode == "replay" and not os.path.isfile(a.cassette):
        raise FileNotFoundError(f"cassette file not found: {a.cassette}")
    wf = _load(a.bundle, a.trust)
    tape = cassette_context(a.cassette, a.mode) if a.cassette else contextlib.nullcontext()
    try:
        with tape:
            out = asyncio.run(wf.invoke(payload))
    except CassetteMiss as e:
        print(f"operad: cassette miss: no recorded {e.args[0]}", file=sys.stderr)
        return 1
    stats = {k: getattr(out, k) for k in ("spec_digest", "cost_microusd", "latency_ms", "input_tokens", "cached_input_tokens")}
    stats["replayed_cost_microusd"] = out.trace.replayed_cost_microusd
    print(json.dumps({"response": out.response.model_dump(mode="json"), **stats}, indent=None if a.json else 2))
    return 0


def _from_intent(a: argparse.Namespace) -> int:
    import asyncio

    from operad import Workflow

    wf = asyncio.run(Workflow.from_intent(a.goal, knowledge=a.knowledge, approval=a.approval, cascade=a.cascade))
    if a.out:
        wf.save(a.out)
    spec = wf.to_spec()
    res = {"ok": True, "name": type(wf).__name__, "digest": spec.spec_digest, "nodes": len(spec.nodes),
           "out": a.out, "envelope": wf.envelope().model_dump(mode="json")}  # fmt: skip
    print(json.dumps(res, indent=None if a.json else 2))
    return 0


def _studio(a: argparse.Namespace) -> int:
    try:
        from operad_dashboard.cli import main
    except ModuleNotFoundError as e:
        if e.name != "operad_dashboard":  # a broken install, not a missing one
            raise
        print("operad: Studio not installed; run `pip install 'operad[dashboard]'`", file=sys.stderr)
        return 2
    opts = {k: v for k, v in vars(a).items() if k in ("host", "port", "data_dir")}  # only the flags the user set
    main([x for k, v in opts.items() for x in (f"--{k.replace('_', '-')}", v)] + ["--service-only"] * a.service_only)
    return 0


def _openapi(a: argparse.Namespace) -> int:
    import contextlib

    try:
        from operad.platform.service import openapi

        doc = openapi()
    except ModuleNotFoundError as e:
        if e.name not in ("fastapi", "starlette"):  # a broken install, not a missing extra
            raise
        print("operad: `operad openapi` needs FastAPI; run `pip install 'operad[dashboard]'`", file=sys.stderr)
        return 2
    with open(a.out, "w", encoding="utf-8") if a.out else contextlib.nullcontext(sys.stdout) as f:
        f.write(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="operad", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    for name, fn, help_ in (
        ("inspect", _inspect, "summary, digests, envelope and graph of a bundle"),
        ("replay", _replay, "$0 replay of a bundle on a cassette"),
        ("run", _run, "invoke a bundle live or with an optional cassette"),
        ("check", _check, "CI pre-flight: load and build a bundle offline, print one JSON line"),
    ):
        s = sub.add_parser(name, help=help_)
        s.set_defaults(fn=fn)
        s.add_argument("bundle")
        s.add_argument("--trust", action="append", default=[], metavar="PREFIX", help="trust imports under PREFIX (or set OPERAD_TRUSTED_IMPORTS)")
        if name == "inspect":
            s.add_argument("--mermaid", action="store_true")
        elif name == "replay":
            s.add_argument("cassette")
            s.add_argument("--input", required=True, help="JSON input payload")
            s.add_argument("--json", action="store_true", help="compact single-line JSON")
        elif name == "run":
            s.add_argument("--input", required=True, help="JSON input payload")
            s.add_argument("--cassette", metavar="PATH", help="optional cassette JSONL path")
            s.add_argument("--mode", choices=("replay", "record", "record_missing"), default="record_missing")
            s.add_argument("--json", action="store_true", help="compact single-line JSON")
    s = sub.add_parser("from-intent", help="compile a workflow from a natural-language goal")
    s.set_defaults(fn=_from_intent)
    s.add_argument("--goal", required=True, metavar="TEXT", help="natural-language workflow goal")
    s.add_argument("--knowledge", action="append", default=[], metavar="DB", help="knowledge database (repeatable)")
    s.add_argument("--out", metavar="BUNDLE", help="save compiled workflow bundle to BUNDLE")
    s.add_argument("--approval", action="store_true", help="add an ApprovalGate before final output")
    s.add_argument("--cascade", action="store_true", help="wrap final synthesis in a ConfidenceCascade")
    s.add_argument("--json", action="store_true", help="compact single-line JSON")
    s = sub.add_parser("studio", help="serve the Studio API and SPA")
    s.set_defaults(fn=_studio)
    for flag in ("--host", "--port", "--data-dir"):  # unset flags keep the dashboard launcher's own defaults
        s.add_argument(flag, default=argparse.SUPPRESS)
    s.add_argument("--service-only", action="store_true", help="only /workflows/v1 + /healthz /readyz (Foundry)")
    s = sub.add_parser("openapi", help="OpenAPI 3.1 JSON of the /workflows/v1 service (needs operad[dashboard])")
    s.set_defaults(fn=_openapi)
    s.add_argument("--out", metavar="FILE", help="write to FILE instead of stdout")
    a = p.parse_args(argv)
    from operad.utils.errors import BuildError

    try:
        return a.fn(a)
    except BuildError as e:
        hint = "\nhint: pass --trust PREFIX or set OPERAD_TRUSTED_IMPORTS" if "untrusted import" in str(e) else ""
        print(f"operad: {e}{hint}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as e:  # missing/unreadable files, bad JSON, invalid input (ValidationError)
        print(f"operad: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
