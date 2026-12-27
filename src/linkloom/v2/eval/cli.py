"""Command line entry for the ablation suite.

Exit codes: 0 success, 2 dataset error, 3 cross-project isolation failure (blocks
release), 4 gold unavailable (scoring failed loudly).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from .dataset import GOLD_DIR, DatasetError, GoldUnavailableError, build_manifest
from .report import write_report
from .suite import MODES, run_evaluation

EXIT_DATASET_ERROR = 2
EXIT_ISOLATION_FAIL = 3
EXIT_GOLD_UNAVAILABLE = 4


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m benchmarks.v2_dreaming_ablation",
        description="Offline v2 Dreaming ablation. Synthetic mode needs no network and no model.",
    )
    parser.add_argument("--mode", choices=MODES, default="synthetic")
    parser.add_argument("--out", type=Path, default=None, help="output root; writes <out>/<mode>/report.{json,md}")
    parser.add_argument("--fixtures", type=Path, default=None, help="fixtures directory")
    parser.add_argument("--gold", type=Path, default=None, help="gold directory (read only by the scoring stage)")
    parser.add_argument("--retrieval-backend", choices=("auto", "real-157", "fallback"), default="auto")
    parser.add_argument(
        "--runner", default=None, help="real-model runner factory 'module:callable' (else LINKLOOM_EVAL_RUNNER)"
    )
    parser.add_argument(
        "--longmemeval", type=Path, default=None, help="optional local LongMemEval JSON; its checksum is recorded"
    )
    parser.add_argument("--update-manifest", action="store_true", help="rewrite manifest.json from the fixtures and exit")
    return parser


def main(argv: Sequence[str] | None = None, *, fixtures_root: Path, default_out: Path) -> int:
    """``fixtures_root`` and ``default_out`` are supplied by the benchmark package."""
    args = build_parser().parse_args(argv)
    fixtures = Path(args.fixtures or fixtures_root)
    try:
        if args.update_manifest:
            manifest = build_manifest(fixtures)
            (fixtures.parent / "manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            return 0
        report = run_evaluation(
            fixtures,
            args.gold or fixtures / GOLD_DIR,
            mode=args.mode,
            backend_preference=args.retrieval_backend,
            runner_spec=args.runner,
            longmemeval_path=args.longmemeval,
        )
    except GoldUnavailableError as exc:
        print(f"gold unavailable, scoring failed: {exc}", file=sys.stderr)
        return EXIT_GOLD_UNAVAILABLE
    except DatasetError as exc:
        print(f"dataset error: {exc}", file=sys.stderr)
        return EXIT_DATASET_ERROR
    json_path, md_path = write_report(report, args.out or default_out)
    print(f"mode={report['mode']}\njson={json_path}\nmarkdown={md_path}")
    if report.get("stage1", {}).get("isolation", {}).get("blocks_release"):
        print("cross-project isolation FAILED: release blocked", file=sys.stderr)
        return EXIT_ISOLATION_FAIL
    return 0
