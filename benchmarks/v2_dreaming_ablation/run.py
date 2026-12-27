"""Script form: ``python benchmarks/v2_dreaming_ablation/run.py --mode synthetic --out <dir>``."""

import sys
from pathlib import Path

from linkloom.v2.eval.cli import main

HERE = Path(__file__).resolve().parent

if __name__ == "__main__":
    sys.exit(main(fixtures_root=HERE / "fixtures", default_out=HERE / "results"))
