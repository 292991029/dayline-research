"""Print final model validation status without training, writes or source-price reads."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from dayline_research.research.learning import model_validation
from dayline_research.research.alpha.runtime import registry, load_release, LEGACY

if __name__ == "__main__":
    experiment = ROOT / "var/research/longonly_v1"
    choices = json.loads((experiment / "selection.json").read_text("utf8"))["choices"]
    active = registry(ROOT)["active"]
    current = {"version": active, "scope": "original_H30_reference"}
    if active != LEGACY:
        release = load_release(ROOT)
        meta = release["metadata"]
        current = dict(
            version=active,
            horizon=20,
            kind=meta["chosen"],
            benchmark="sh.510300",
            scope="frozen_384_stock_pool",
            adoption="explicit_user_selected_default",
            evidence=meta["research_evidence"],
            research_qualified=False,
            final_label_end=meta["final_label_end"],
        )
    print(
        json.dumps(
            {
                "active_stock_reference": current,
                "legacy_fields_note": "stock/etf below describe preserved H30 validation, not the new H20 model",
                **{
                    kind: model_validation(
                        experiment, experiment / "final_models.json", kind, choice["horizon"]
                    )
                    for kind, choice in choices.items()
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
