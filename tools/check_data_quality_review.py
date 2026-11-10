"""Print experiment and desktop anomaly reviews without creating or modifying databases."""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from dayline_research.research.data_quality_review import backlog

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=ROOT / "var/desktop",
        help="Desktop state directory; opened read-only if present",
    )
    args = parser.parse_args()
    print(
        json.dumps(
            backlog(
                ROOT / "var/research/longonly_v1",
                ROOT / "docs/data_quality_reviews.json",
                args.data_dir / "research.sqlite3",
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
