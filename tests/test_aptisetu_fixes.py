"""Curation fix types in data/aptisetu_curation/fixes.json: key_fixes, explanation_fixes, option_fixes and
verify_codes. Each must apply, fail loudly on a mismatched old value, and survive a re-import."""
import copy

import pytest

import bank
from scripts import import_aptisetu as imp
from tests.test_aptisetu import SAMPLE

CUR = imp.load_curation()
FX = CUR["fixes"]
SHIPPED = {q["id"]: q for q in bank.load_json_bank(bank.APTISETU_PATH)["questions"]}


def _cur(**fixes):
    return {"verified": {"ids": [], "verification": {}}, "exclusions": {"items": []},
            "duplicates": {"pairs": []}, "fixes": fixes}


def _import(cur):
    items, _ = imp.convert(copy.deepcopy(SAMPLE))
    items, _ = imp.curate(items, cur)
    return {q["id"]: q for q in items}


# ---------- key_fixes
def test_key_fix_applies_and_marks_pending():
    by = _import(_cur(key_fixes=[{"id": "AS-QA-Q1", "old": "A", "new": "C"}]))
    assert by["AS-QA-Q1"]["correct_answer"] == "C"
    assert by["AS-QA-Q1"]["review_status"] == "pending" and by["AS-QA-Q1"]["curation_fixes"] == ["key"]
    assert "review_status" not in by["AS-DI-D1"]


def test_key_fix_with_wrong_old_value_fails():
    with pytest.raises(ValueError, match="expected old key"):
        _import(_cur(key_fixes=[{"id": "AS-QA-Q1", "old": "B", "new": "C"}]))
    with pytest.raises(ValueError, match="not in the import"):
        _import(_cur(key_fixes=[{"id": "AS-QA-NOPE", "old": "A", "new": "C"}]))


# ---------- explanation_fixes
def test_explanation_fix_applies_before_shuffle_and_refs_are_remapped():
    old = _import(_cur())["AS-QA-Q1"]["pedagogical_explanation"]
    fx = [{"id": "AS-QA-Q1", "old": old, "new": "Option A is right; Option D is the trap."}]
    shuffle = {"seed": "t", "series": ["AS-QA-"]}
    by = _import(_cur(explanation_fixes=fx, option_shuffle=shuffle))
    q = by["AS-QA-Q1"]
    assert q["options"][q["correct_answer"]] == "x < 2 or x > 5"
    assert q["pedagogical_explanation"].startswith(f"Option {q['correct_answer']} is right")
    assert q["curation_fixes"] == ["explanation"]


def test_explanation_fix_with_wrong_old_value_fails():
    with pytest.raises(ValueError, match="does not match the expected old text"):
        _import(_cur(explanation_fixes=[{"id": "AS-QA-Q1", "old": "something else", "new": "x"}]))


# ---------- option_fixes
def test_option_fix_applies_before_shuffle():
    fx = [{"id": "AS-VR-V1", "letter": "A", "old": "a", "new": "a much longer, specific distractor",
           "trap": "distortion", "why_wrong": "the passage says the opposite"}]
    by = _import(_cur(option_fixes=fx, option_shuffle={"seed": "t", "series": ["AS-VR-"]}))
    q = by["AS-VR-V1"]
    assert "a much longer, specific distractor" in q["options"].values() and "a" not in q["options"].values()
    assert q["options"][q["correct_answer"]] == "d"          # the key text is unchanged and still keyed
    assert q["review_status"] == "pending" and q["curation_fixes"] == ["options"]


def test_option_fix_with_wrong_old_value_or_duplicate_fails():
    with pytest.raises(ValueError, match="does not match the expected old text"):
        _import(_cur(option_fixes=[{"id": "AS-VR-V1", "letter": "A", "old": "zzz", "new": "q"}]))
    with pytest.raises(ValueError, match="no longer distinct"):
        _import(_cur(option_fixes=[{"id": "AS-VR-V1", "letter": "A", "old": "a", "new": "b"}]))


# ---------- verify_codes
def test_verify_code_must_reproduce_the_key():
    sample = copy.deepcopy(SAMPLE)
    sample["sections"]["qa"]["questions"][0]["options"] = ["4", "5", "6", "7"]
    items, _ = imp.convert(sample)
    items, _ = imp.curate(items, _cur(verify_codes=[{"id": "AS-QA-Q1", "code": "answer = 2 + 2"}]))
    assert next(q for q in items if q["id"] == "AS-QA-Q1")["verify_code"] == "answer = 2 + 2"
    items, _ = imp.convert(sample)
    with pytest.raises(ValueError, match="does not match key"):
        imp.curate(items, _cur(verify_codes=[{"id": "AS-QA-Q1", "code": "answer = 5"}]))


# ---------- the shipped curation survives a re-import
def test_reimport_is_deterministic_with_all_fix_types():
    old = _import(_cur())["AS-QA-Q1"]["pedagogical_explanation"]
    cur = _cur(key_fixes=[{"id": "AS-DI-D1", "old": "C", "new": "B"}],
               explanation_fixes=[{"id": "AS-QA-Q1", "old": old, "new": "Option A."}],
               option_fixes=[{"id": "AS-VR-V1", "letter": "B", "old": "b", "new": "bee"}],
               option_shuffle={"seed": "t", "series": ["AS-VR-"]})
    assert _import(copy.deepcopy(cur)) == _import(copy.deepcopy(cur))


def test_shipped_bank_contains_every_curation_fix():
    for f in FX.get("key_fixes", []):
        assert SHIPPED[f["id"]]["review_status"] == "pending" and "key" in SHIPPED[f["id"]]["curation_fixes"]
    for f in FX.get("explanation_fixes", []):
        q = SHIPPED[f["id"]]
        assert "explanation" in q["curation_fixes"] and q["review_status"] == "pending"
        assert q["pedagogical_explanation"] != f["old"]
    for f in FX.get("option_fixes", []):
        q = SHIPPED[f["id"]]
        assert f["new"] in q["options"].values() and f["old"] not in q["options"].values(), (f["id"], f["letter"])
        assert "options" in q["curation_fixes"] and q["review_status"] == "pending"
        assert f.get("trap") and f.get("why_wrong"), (f["id"], f["letter"])   # every rewrite names its trap
    for c in FX.get("verify_codes", []):
        assert SHIPPED[c["id"]]["verify_code"] == c["code"]


def test_quant_items_fixed_and_served_again():
    import engine
    from scripts import audit_bank as ab
    served = {q["id"] for q in bank.serving_pool([], [], list(SHIPPED.values()))}
    for i in ("AS-QA-CQ106", "AS-QA-CQ126", "AS-QA-CQ155"):
        q = SHIPPED[i]
        assert i in served and not q.get("excluded")
        assert engine.answer_matches_key(engine.run_verify_code(q["verify_code"]), q["options"], q["correct_answer"])
        assert not [s for s in ab.static_issues(q) if s.startswith("error")]
        n = ab.numeric_check(q)
        assert not (n and n["derived"] and n["derived"] != q["correct_answer"]), i


def test_badge_for_curated_items_is_auto_verified_pending():
    assert bank.verification_badge({"verified": True, "verification": ["independent solve"]}) == "✅ Verified (independent solve)"
    pend = bank.verification_badge({"verified": True, "verification": ["independent solve"], "review_status": "pending"})
    assert pend == "✅ Auto-verified (independent solve), faculty review pending"
    assert bank.verification_badge({"verified": False}) == "⚠️ Unverified"


def test_every_curated_item_served_with_pending_badge():
    served = {q["id"]: q for q in bank.serving_pool([], [], list(SHIPPED.values()))}
    fixed = {f["id"] for k in ("key_fixes", "explanation_fixes", "option_fixes") for f in FX.get(k, [])}
    assert fixed
    for i in fixed:
        b = bank.verification_badge(served[i])
        assert "faculty review pending" in b and not b.startswith("✅ Verified"), i


def test_rc_review_csv_matches_bank_and_is_pending():
    import csv
    from scripts import rc_review_csv as rr
    rows = rr.rows(list(SHIPPED.values()), FX.get("option_fixes", []))
    assert len(rows) == len({f["id"] for f in FX["option_fixes"]})
    with rr.OUT.open(encoding="utf-8", newline="") as fh:
        shipped_csv = list(csv.DictReader(fh))
    assert shipped_csv == rows   # review/rc_rebalance_review.csv is regenerated from the current bank
    for r in rows:
        assert r["status"] == "pending" and set(r) == set(rr.COLUMNS)
        q = SHIPPED[r["id"]]
        assert r["key"].startswith(q["correct_answer"] + ")")
        assert r["old options"] != r["new options"]
        passage = q["question_text"].rpartition("\n\n")[0].removeprefix("Passage: ").strip()
        assert r["passage"] == passage and r["question"] and r["question"] in q["question_text"]   # full passage, not an excerpt
        assert len(r["why-each-distractor-is-wrong"].splitlines()) == sum(f["id"] == r["id"] for f in FX["option_fixes"])
