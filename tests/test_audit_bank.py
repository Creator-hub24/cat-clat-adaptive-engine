import json
import pathlib

from scripts import audit_bank as ab

ROOT = pathlib.Path(__file__).resolve().parents[1]


def q(**kw):
    base = {"id": "T1", "topic": "CAT Quant", "question_text": "What is 2 + 3 equal to, exactly?",
            "options": {"A": "4", "B": "5", "C": "6", "D": "7"}, "correct_answer": "B",
            "pedagogical_explanation": "2 + 3 = 5."}
    base.update(kw)
    return base


def test_clean_item_has_no_issues():
    assert ab.static_issues(q()) == []
    assert ab.numeric_check(q())["derived"] == "B"


def test_invalid_key_and_options():
    assert any("not a valid option" in s for s in ab.static_issues(q(correct_answer="E")))
    assert any("exactly A-D" in s for s in ab.static_issues(q(options={"A": "1", "B": "2", "C": "3"})))
    assert any("empty option" in s for s in ab.static_issues(q(options={"A": "1", "B": "5", "C": " ", "D": "7"})))


def test_duplicates_and_empty_stem():
    assert any("duplicate option" in s for s in ab.static_issues(q(options={"A": "5", "B": "5 ", "C": "6", "D": "7"})))
    assert any("duplicate numeric" in s for s in ab.static_issues(q(options={"A": "5%", "B": "5", "C": "6", "D": "7"})))
    assert any("question_text" in s for s in ab.static_issues(q(question_text="  ")))


def test_explanation_conflicts_with_key():
    assert any("states answer C" in s for s in ab.static_issues(q(pedagogical_explanation="Work it out. Answer: (C)")))
    assert any("which is option D" in s for s in ab.static_issues(q(pedagogical_explanation="So x = 7.")))
    assert ab.numeric_check(q(pedagogical_explanation="So x = 7."))["derived"] == "D"
    assert ab.numeric_check(q(topic="CAT VARC RC")) is None


def test_disagreements_and_report(tmp_path):
    qs = [q(), q(id="T2", pedagogical_explanation="So x = 7.")]
    results = {x["id"]: {"topic": x["topic"], "key": x["correct_answer"], "static": ab.static_issues(x),
                         "numeric": ab.numeric_check(x)} for x in qs}
    results["T1"]["llm"] = {"answer": "C", "ambiguous": False}
    rows = ab.disagreements(results, qs)
    assert {r["id"] for r in rows} == {"T1", "T2"}
    out = tmp_path / "a.json"
    ab._write(out, results, qs, "run")
    assert json.loads(out.read_text())["summary"]["llm_disagreements"] == 1
    assert "| T1 |" in out.with_suffix(".md").read_text()


def test_script_is_read_only(tmp_path):
    bank = tmp_path / "bank.json"
    bank.write_text(json.dumps({"questions": [q()]}))
    before = bank.read_text()
    ab.main(
            ["--bank", str(bank), "--out", str(tmp_path / "o.json")])
    assert bank.read_text() == before and (tmp_path / "o.md").exists()


# ---------- RC / GK checks (report only)
import datetime as dt  # noqa: E402

PASSAGE = ("Repair productivity has barely changed for decades, while factory productivity keeps rising. "
           "Wages in repair must still keep pace with the wider economy, so repair grows costlier "
           "relative to replacement goods.")


def rc(**kw):
    base = {"id": "R1", "topic": "CAT VARC RC",
            "question_text": PASSAGE + "\n\nWhy has repair become relatively costly?",
            "options": {"A": "Repair productivity stagnates while repair wages keep rising",
                        "B": "Consumers prefer new models with features",
                        "C": "Spare parts are banned by regulators",
                        "D": "Technicians refuse to work on weekends"},
            "correct_answer": "A", "pedagogical_explanation": "The passage says productivity is flat but wages rise."}
    base.update(kw)
    return base


def gk(**kw):
    base = {"id": "G1", "topic": "CLAT Current Affairs & GK", "question_text": "Which body conducts the CLAT exam?",
            "options": {"A": "NTA", "B": "Consortium of NLUs", "C": "UGC", "D": "BCI"}, "correct_answer": "B",
            "pedagogical_explanation": "The Consortium of NLUs conducts CLAT.",
            "source_url": "https://consortiumofnlus.ac.in", "as_of": "2026-06-01"}
    base.update(kw)
    return base


def test_rc_clean_item_has_no_rc_warnings():
    assert ab.rc_issues(rc()) == []
    assert ab.rc_issues(q()) == []          # not an RC topic
    assert ab.static_issues(rc()) == []


def test_rc_correct_option_not_grounded_in_passage():
    bad = rc(options={"A": "Butterflies migrate southward following magnetic fields",
                      "B": "Consumers prefer new models", "C": "Parts are banned", "D": "Technicians strike"})
    assert any("not in the passage" in s for s in ab.rc_issues(bad))
    assert all(s.startswith("warn") for s in ab.rc_issues(bad))   # report only, never an error


def test_rc_lone_much_longer_correct_option():
    long_key = rc(options={"A": "Repair productivity has barely changed while wages in repair must keep pace with "
                                "the wider economy, so repair grows costlier relative to replacement",
                           "B": "Consumers prefer new models", "C": "Parts are banned", "D": "Technicians strike"})
    assert any("much-longer" in s for s in ab.rc_issues(long_key))
    # a long key next to an equally long distractor is fine
    ok = rc(options=dict(long_key["options"], B="Consumers increasingly prefer new models with more features and "
                                             "more design choices than any older appliance could ever offer them"))
    assert not any("much-longer" in s for s in ab.rc_issues(ok))


def test_rc_without_separate_passage_is_flagged():
    assert any("no separate passage" in s for s in ab.rc_issues(rc(question_text=PASSAGE + " Why?")))


def test_letter_balance_per_topic():
    even = [rc(id=f"R{i}", correct_answer="ABCD"[i % 4]) for i in range(40)]
    assert ab.letter_balance(even) == []
    skewed = [rc(id=f"R{i}", correct_answer="A" if i % 2 else "ABCD"[i % 4]) for i in range(40)]
    assert any("unevenly spread" in s and "CAT VARC RC" in s for s in ab.letter_balance(skewed))
    run = [rc(id=f"R{i}", correct_answer=k) for i, k in enumerate("ABCDDDDABC")]
    assert any("4 items in a row keyed D" in s for s in ab.letter_balance(run))
    assert ab.letter_balance([q(), q(id="T2")]) == []   # non-RC topics are not judged


def test_gk_source_and_freshness():
    today = dt.date(2026, 12, 9)
    assert ab.gk_issues(gk(), today) == []
    assert any("missing source_url and as_of" in s for s in ab.gk_issues(gk(source_url="", as_of=None), today))
    assert any("missing as_of" in s for s in ab.gk_issues(gk(as_of=""), today))
    assert any("older than 12 months" in s for s in ab.gk_issues(gk(as_of="2025-06-01"), today))
    assert ab.gk_issues(gk(as_of="2026-03"), today) == []
    assert any("not a date" in s for s in ab.gk_issues(gk(as_of="last year"), today))
    assert any("http" in s for s in ab.gk_issues(gk(source_url="consortiumofnlus.ac.in"), today))
    assert ab.gk_issues(q(), today) == []   # not a GK topic
    assert any("missing" in s for s in ab.static_issues(gk(source_url="")))


def test_default_report_name_is_per_bank():
    assert ab.default_out("data/aptisetu_bank.json").name == "aptisetu_audit.json"   # unchanged legacy name
    assert ab.default_out("data/aptisetu_cuet_bank.json").name == "aptisetu_cuet_audit.json"
    assert ab.default_out("data/claude_bank_cuet.json").name == "claude_bank_cuet_audit.json"
    assert ab.default_out("x/bank.json").name == "bank_audit.json"
    assert ab.default_out("data/aptisetu_bank.json").parent == ROOT / "data/audit"


def test_rc_gk_checks_are_read_only_and_reported(tmp_path):
    bank = tmp_path / "mixed_bank.json"
    items = [rc(id=f"R{i}", correct_answer="A") for i in range(25)] + [gk(id="G1", source_url="")]
    bank.write_text(json.dumps({"questions": items}))
    before = bank.read_text()
    out = tmp_path / "mixed_audit.json"
    ab.main(["--bank", str(bank), "--out", str(out)])
    assert bank.read_text() == before
    rep = json.loads(out.read_text())
    assert rep["summary"]["letter_balance_flags"] >= 1 and rep["letter_balance"]
    md = out.with_suffix(".md").read_text()
    assert md.startswith("# mixed_bank.json audit") and "answer-letter balance" in md and "G1" in md


def test_final_number_ignores_surd_and_pi_multiples():
    assert ab.final_number("r = 2, so the incentre is (2, 2). Distance from the origin = 2√2.") is None
    assert ab.final_number("Area = 3π") is None
    assert ab.final_number("so x = 7.") == 7.0


def test_stale_results_and_llm_cache_are_dropped(tmp_path):
    bank = tmp_path / "b_bank.json"
    out = tmp_path / "b_audit.json"
    item = q(id="T1")
    bank.write_text(json.dumps({"questions": [item]}))
    prev = {"results": {"T1": {"llm": {"answer": "B"}, "llm_hash": ab.item_hash(item)},
                        "GONE": {"llm": {"answer": "A"}}}}
    out.write_text(json.dumps(prev))
    ab.main(["--bank", str(bank), "--out", str(out)])
    rep = json.loads(out.read_text())
    assert set(rep["results"]) == {"T1"} and rep["summary"]["checked"] == 1
    assert rep["results"]["T1"]["llm"]["answer"] == "B"          # unchanged item keeps its cached solve
    bank.write_text(json.dumps({"questions": [q(id="T1", options={"A": "5", "B": "4", "C": "6", "D": "7"}, correct_answer="A")]}))
    ab.main(["--bank", str(bank), "--out", str(out)])
    rep = json.loads(out.read_text())
    assert "llm" not in rep["results"]["T1"] and rep["summary"]["llm_solved"] == 0   # changed item: stale solve dropped
