"""Write review/rc_rebalance_review.csv: one row per CAT VARC RC item whose distractors were rewritten by
data/aptisetu_curation/fixes.json option_fixes, for faculty review.

Letters in the CSV are the letters students see (after the seeded option shuffle). Old options are rebuilt from the
expected OLD text of each option fix, so the pinned AptiSetu source is not needed. Every row starts as
status=pending; the items stay "auto-verified, faculty review pending" in the app until approved.

    python scripts/rc_review_csv.py
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BANK = ROOT / "data" / "aptisetu_bank.json"
FIXES = ROOT / "data" / "aptisetu_curation" / "fixes.json"
OUT = ROOT / "review" / "rc_rebalance_review.csv"
COLUMNS = ["id", "passage", "question", "old options", "new options", "key", "why-each-distractor-is-wrong", "status"]


def _split(question_text: str) -> tuple[str, str]:
    """Full passage (paragraph breaks kept) and the question stem, so each row can be judged from the sheet alone."""
    passage, _, stem = question_text.rpartition("\n\n")
    return passage.removeprefix("Passage: ").strip(), stem.strip()


def _fmt(options: dict) -> str:
    return "\n".join(f"{k}) {v}" for k, v in options.items())


def rows(bank: list[dict], option_fixes: list[dict]) -> list[dict]:
    by_id = {q["id"]: q for q in bank}
    per_item: dict[str, list[dict]] = {}
    for f in option_fixes:
        per_item.setdefault(f["id"], []).append(f)
    out = []
    for qid in sorted(per_item, key=lambda i: list(by_id).index(i)):
        q, fixes = by_id[qid], per_item[qid]
        by_new = {f["new"]: f for f in fixes}
        missing = [f["letter"] for f in fixes if f["new"] not in q["options"].values()]
        if missing:
            raise ValueError(f"{qid}: rewritten option(s) {missing} not found in the bank; re-import first")
        old = {k: by_new[v]["old"] if v in by_new else v for k, v in q["options"].items()}
        why = [f"{k}) [{by_new[v]['trap']}] {by_new[v]['why_wrong']}" for k, v in q["options"].items() if v in by_new]
        passage, stem = _split(q["question_text"])
        out.append({"id": qid, "passage": passage, "question": stem, "old options": _fmt(old),
                    "new options": _fmt(q["options"]), "key": f"{q['correct_answer']}) {q['options'][q['correct_answer']]}",
                    "why-each-distractor-is-wrong": "\n".join(why), "status": "pending"})
    return out


def main() -> None:
    bank = json.loads(BANK.read_text(encoding="utf-8"))["questions"]
    fixes = json.loads(FIXES.read_text(encoding="utf-8")).get("option_fixes", [])
    data = rows(bank, fixes)
    OUT.parent.mkdir(exist_ok=True)
    with OUT.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(data)
    print(f"wrote {OUT.relative_to(ROOT)}: {len(data)} items, {sum(len(r["why-each-distractor-is-wrong"].splitlines()) for r in data)} rewritten distractors")


if __name__ == "__main__":
    main()
