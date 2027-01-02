"""Compare the reference labels with the AI's labels.

Usage (from the inner DriftWatch folder):
    .venv/bin/python eval/agreement.py        # compare with the v8 labels (default)
    .venv/bin/python eval/agreement.py v6     # compare with the older v6 labels

Reads eval/hand_check_<id>.csv (reference labels, column my_label) and
theme_cache/<version>/<model>/entity_<id>.json (the AI's labels).
"""
import csv
import json
import os
import sys
from pathlib import Path

EVAL_DIR = Path(__file__).parent
MODEL = os.environ.get("LLM_MODEL", "qwen3.5-9b-mlx")
VERSION = sys.argv[1] if len(sys.argv) > 1 else "v8"
CACHE = EVAL_DIR.parent / "theme_cache" / VERSION / MODEL


def norm(label: str) -> str:
    """Compare labels without caring about case or extra spaces."""
    return " ".join(label.lower().split())


def main() -> None:
    total_same = total_rows = 0
    misses = []
    sheets = sorted(EVAL_DIR.glob("hand_check_*.csv"))
    if not sheets:
        raise SystemExit("No eval/hand_check_*.csv files. Copy them in first.")

    for sheet in sheets:
        entity_id = sheet.stem.split("_")[-1]
        ai_labels = json.loads((CACHE / f"entity_{entity_id}.json").read_text())["labels"]
        rows = list(csv.DictReader(sheet.open(encoding="utf-8-sig")))
        rows = [r for r in rows if r["my_label"].strip()]  # skip empty rows
        same = 0
        for r in rows:
            ai = ai_labels.get(r["id"], ["(missing)"])[0]
            if norm(ai) == norm(r["my_label"]):
                same += 1
            else:
                misses.append((entity_id, r["title"][:70], r["my_label"].strip(), ai))
        total_same += same
        total_rows += len(rows)
        pct = 100 * same / len(rows) if rows else 0
        print(f"entity {entity_id}: {same}/{len(rows)} agree ({pct:.0f}%)")

    if total_rows:
        print(f"\nOverall: {total_same}/{total_rows} agree "
              f"({100 * total_same / total_rows:.0f}%)  model={MODEL}  labels={VERSION}")
    print(f"\nDisagreements ({len(misses)}):")
    for entity_id, title, mine, ai in misses:
        print(f"  [{entity_id}] {title}\n        ref: {mine}  |  AI: {ai}")


if __name__ == "__main__":
    main()
