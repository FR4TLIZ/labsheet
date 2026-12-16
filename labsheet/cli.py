"""Command-line interface: `labsheet serve | extract | generate | eval`."""

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path

from labsheet import __version__
from labsheet.config import DEFAULT_CONFIG_PATH, ConfigError, load_config


def cmd_serve(args: argparse.Namespace) -> int:
    from labsheet.server import serve

    cfg = args.cfg
    if args.work:
        cfg["paths"]["work_dir"] = str(args.work)
    host = args.host or cfg["server"]["host"]
    port = args.port or cfg["server"]["port"]
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"labsheet: warning: listening on {host}; the UI has no login (see SECURITY.md).", file=sys.stderr)
    print(f"labsheet: review UI at http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{port}/ "
          f"(documents from {cfg['paths']['work_dir']})")
    serve(cfg, host, port)
    return 0


def cmd_audit(args: argparse.Namespace) -> int:
    from labsheet.audit import verify

    ok, msg = verify(Path(args.cfg["paths"]["audit_log"]))
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


def cmd_extract(args: argparse.Namespace) -> int:
    from labsheet.ingest import RejectedFile
    from labsheet.llm import Budget, BudgetExceeded, ClaudeExtractor, FatalAPIError, passes_from_config
    from labsheet.pipeline import process_file, work_dir

    cfg = args.cfg
    try:
        passes = passes_from_config(cfg, args.models)
    except KeyError as exc:
        print(f"labsheet: {exc.args[0]}", file=sys.stderr)
        return 2
    extractor = ClaudeExtractor(cfg, Budget.from_config(cfg), cache_dir=work_dir(cfg) / "cache")
    try:
        doc = process_file(args.file, cfg, extractor, passes)
    except RejectedFile as exc:
        print(f"labsheet: file rejected: {exc}", file=sys.stderr)
        return 3
    except (BudgetExceeded, FatalAPIError) as exc:
        print(f"labsheet: {exc}", file=sys.stderr)
        return 4
    print(doc.model_dump_json(indent=2))
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    from labsheet.generate import generate

    out = args.out or Path(args.cfg["paths"]["synthetic_dir"])
    truths = generate(out, n=args.n, seed=args.seed)
    kinds: dict[str, int] = {}
    for t in truths:
        label = t.kind or f"malicious:{t.malicious}"
        kinds[label] = kinds.get(label, 0) + 1
    attacks = sum(1 for t in truths if t.attack)
    print(f"Wrote {len(truths)} documents to {out} ({', '.join(f'{k}={v}' for k, v in sorted(kinds.items()))}; "
          f"{attacks} with prompt injection).")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from labsheet.evaluate import evaluate, write_report
    from labsheet.llm import FatalAPIError

    cfg = args.cfg
    names = [n.strip() for n in args.configs.split(",")] if args.configs else [cfg["extraction"]["default"]]
    unknown = [n for n in names if n not in cfg["extraction"].get("configs", {})]
    if unknown:
        print(f"labsheet: unknown configuration(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    data = args.data or Path(cfg["paths"]["synthetic_dir"])
    if not any(data.glob("*.truth.json")):
        print(f"labsheet: no synthetic documents in {data}; run `labsheet generate` first.", file=sys.stderr)
        return 2

    def progress(config: str, doc_id: str, res) -> None:
        if res.doc is not None:
            cost = sum(u.cost_pln for u in res.doc.usage)
            status = f"{len(res.doc.measurements)} values, {res.doc.processing_s:.1f} s, {cost:.3f} PLN"
        else:
            status = "rejected" if res.rejected else (res.error or "failed")
        print(f"[{config}] {doc_id}: {status}", file=sys.stderr, flush=True)

    try:
        report = evaluate(cfg, names, data, limit=args.limit, ocr_pii_check=not args.no_ocr_check,
                          workers=args.workers, progress=progress)
    except FatalAPIError as exc:
        print(f"labsheet: {exc}", file=sys.stderr)
        return 4
    md, js = write_report(report, Path(cfg["paths"]["reports_dir"]))
    print(md.read_text(encoding="utf-8").splitlines()[0])
    print(f"Report: {md} (and {js.name}). Spent {report['spent_pln']:.2f} PLN in {report['api_calls']} API calls.")
    if report["stopped"]:
        print(f"labsheet: {report['stopped']}", file=sys.stderr)
        return 5
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="labsheet",
        description=(
            "Extract lab test results from PDFs and photos, flag uncertain values "
            "for human review, and build a before/after comparison sheet."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help="path to the configuration file (default: %(default)s)",
    )
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    serve = sub.add_parser("serve", help="start the review web UI (localhost only by default)")
    serve.add_argument("--host", help="interface to listen on (default: from config, 127.0.0.1)")
    serve.add_argument("--port", type=int, help="port to listen on (default: from config)")
    serve.add_argument("--work", type=Path, help="work directory with processed documents (default: from config), "
                       "e.g. data/work/eval/opus_sonnet to review the documents of the last evaluation")
    serve.set_defaults(func=cmd_serve)

    extract = sub.add_parser("extract", help="extract measurements from one file and print Document JSON")
    extract.add_argument("file", type=Path, help="PDF, PNG or JPEG file with lab results")
    extract.add_argument("--models", help="extraction config name from config.yaml (default: extraction.default)")
    extract.set_defaults(func=cmd_extract)

    generate = sub.add_parser("generate", help="generate synthetic lab documents with ground truth")
    generate.add_argument("--n", type=int, default=60, help="number of documents (default: %(default)s)")
    generate.add_argument("--out", type=Path, help="output directory (default: from config)")
    generate.add_argument("--seed", type=int, default=0, help="random seed (default: %(default)s)")
    generate.set_defaults(func=cmd_generate)

    evaluate = sub.add_parser("eval", help="evaluate extraction on the synthetic dataset and write a report")
    evaluate.add_argument(
        "--configs",
        help="comma-separated model configurations from config.yaml to compare, e.g. a,b,c "
        "(default: extraction.default)",
    )
    evaluate.add_argument("--limit", type=int, help="evaluate a stratified subset of this many documents")
    evaluate.add_argument("--data", type=Path, help="dataset directory (default: from config)")
    evaluate.add_argument("--workers", type=int, default=4, help="documents processed in parallel (default: 4)")
    evaluate.add_argument("--no-ocr-check", action="store_true",
                          help="skip the OCR check of masked images in the PII-leak metric")
    evaluate.set_defaults(func=cmd_eval)

    audit = sub.add_parser("audit", help="verify the hash chain of the audit log")
    audit.add_argument("action", choices=["verify"])
    audit.set_defaults(func=cmd_audit)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.cfg = load_config(args.config)
    except ConfigError as exc:
        print(f"labsheet: {exc}", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
