"""Read-only audit of an imported question bank (default: data/aptisetu_bank.json).

Never modifies the bank or any 'verified' flag. Writes, per bank (so reports never overwrite each other):
  data/audit/<bank>_audit.json   per-question results (resumable)
  data/audit/<bank>_audit.md     summary + disagreements
where <bank> is the bank file name without ".json" and a trailing "_bank"
(data/aptisetu_bank.json -> data/audit/aptisetu_audit.json). --out overrides it.

Checks (report only; they flag items for faculty review and never delete or edit anything):
  * structure, duplicates, explanation-vs-key, DILR verify_code (all topics);
  * RC topics: the correct option's key words should appear in the passage; the correct option should not
    be the only much-longer option; answer letters should be spread evenly per topic (bank-level);
  * GK topics (engine.NO_AI_GENERATION_TOPICS): source_url and as_of must be present; as_of older than
    12 months is flagged as possibly stale.

  python scripts/audit_bank.py                                 # static + deterministic checks only
  python scripts/audit_bank.py --bank data/aptisetu_cuet_bank.json
  GEMINI_API_KEY=... python scripts/audit_bank.py --llm   # + independent LLM solve (resumes)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import engine  # noqa: E402

LETTERS = ("A", "B", "C", "D")
NUM = r"-?\d+(?:,\d{3})*(?:\.\d+)?"


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def _num(s) -> float | None:
    """Value of an option that is just a number (optionally with %, ₹, units)."""
    t = re.sub(r"(?i)(rs\.?|₹|%|inr|units?|km/h|kmph|km|hours?|hrs?|days?|minutes?|mins?|years?|cm|m|kg|litres?|l)\b|[₹%]", "",
               str(s or "")).strip()
    t = t.replace(",", "")
    try:
        return float(t)
    except ValueError:
        pass
    m = re.fullmatch(r"(-?\d+)\s*/\s*(\d+)", t)
    return float(m.group(1)) / float(m.group(2)) if m and float(m.group(2)) else None


def stated_letter(expl: str) -> str | None:
    """An explicit answer letter in the explanation, e.g. 'Answer: (C)' / 'option B is correct'."""
    m = re.search(r"(?i)\b(?:answer|ans|correct (?:answer|option|choice))\s*(?:is|:|=|-)?\s*\(?(?:option\s*)?([A-D])\)?(?![\w'])", expl or "")
    m = m or re.search(r"(?i)\boption\s*\(?([A-D])\)?\s*is\s*(?:the\s*)?correct", expl or "")
    return m.group(1).upper() if m else None


def final_number(expl: str) -> float | None:
    """The last number the explanation concludes with (after '=', 'is', '⇒', 'answer')."""
    hits = re.findall(rf"(?:=|⇒|→|\bis\b|\banswer\b[^0-9\-]{{0,15}})\s*(?:rs\.?|₹)?\s*({NUM})(\s*[√π])?", expl or "",
                      re.I)
    if not hits:
        return None
    num, surd = hits[-1]
    if surd:  # e.g. "= 2√2" or "= 3π": a surd/π multiple, not the plain number 2 or 3
        return None
    try:
        return float(num.replace(",", ""))
    except ValueError:
        return None


def static_issues(q: dict) -> list[str]:
    """Hard problems (error:) and heuristic warnings (warn:)."""
    out = []
    opts = q.get("options") or {}
    key = str(q.get("correct_answer") or "").strip().upper()
    if not isinstance(opts, dict) or sorted(opts) != list(LETTERS):
        out.append(f"error: options must be exactly A-D (got {sorted(opts) if isinstance(opts, dict) else type(opts).__name__})")
    if key not in LETTERS or key not in opts:
        out.append(f"error: correct_answer '{key}' is not a valid option letter")
    vals = [_norm(v) for v in opts.values()] if isinstance(opts, dict) else []
    if any(not v for v in vals):
        out.append("error: empty option text")
    if len(set(v for v in vals if v)) < len([v for v in vals if v]):
        out.append("error: duplicate option texts")
    nums = [_num(v) for v in opts.values()] if isinstance(opts, dict) else []
    if len([n for n in nums if n is not None]) != len({n for n in nums if n is not None}):
        out.append("error: duplicate numeric option values")
    stem = str(q.get("question_text") or "").strip()
    if len(stem) < 15:
        out.append("error: empty or very short question_text")
    try:
        import llm
        ms = llm.missing_stem(q.get("topic", ""), stem)
        if ms:
            out.append("warn: " + ms)
    except Exception:
        pass
    expl = str(q.get("pedagogical_explanation") or "")
    if len(expl.strip()) < 10:
        out.append("warn: explanation missing/very short")
    letter = stated_letter(expl)
    if letter and key in LETTERS and letter != key:
        out.append(f"error: explanation states answer {letter} but key is {key}")
    if key in opts:
        kv = _num(opts[key])
        fn = final_number(expl)
        if kv is not None and fn is not None and abs(fn - kv) > 1e-6 * max(1, abs(kv)):
            others = [k for k, n in zip(opts, nums) if n is not None and abs(fn - n) <= 1e-6 * max(1, abs(n))]
            if others and key not in others:
                out.append(f"error: explanation concludes {fn:g}, which is option {others[0]}, but key is {key} ({opts[key]})")
    out += dilr_code_issues(q)
    out += rc_issues(q)
    out += gk_issues(q)
    return out


# --------------------------------------------------------------- RC / GK checks (report only)
STOPWORDS = set("""a an the and or but if then than that this these those there their they them it its is are
was were be been being of to in on at by for with from as into about over under not no nor so such which who whom
whose what when where why how all any some most more less many much very can could would should may might must
will shall do does did done has have had he she his her we our you your i me my also only both each other own
same just because while during before after above below between through again further once here out up down off
author passage according statement following""".split())
RC_GROUNDING_MIN = 0.25         # share of the correct option's content words found in the passage
LONG_OPTION_RATIO, LONG_OPTION_CHARS = 1.5, 20
LETTER_BALANCE_MIN_ITEMS = 20   # per topic, before the share of a letter is judged
LETTER_SHARE_MAX, LETTER_SHARE_MIN = 0.40, 0.10
LETTER_RUN_MAX = 3              # more than this many items in a row with the same key letter is flagged
GK_MAX_AGE_DAYS = 365


def _content_words(text) -> list[str]:
    words = re.findall(r"[a-z][a-z'-]+", _norm(text))
    return [w.strip("'-") for w in words if len(w) >= 4 and w not in STOPWORDS]


def _stem(w: str) -> str:
    for suf in ("ingly", "edly", "ing", "ed", "es", "s", "ly"):
        if w.endswith(suf) and len(w) - len(suf) >= 4:
            return w[: -len(suf)]
    return w


def rc_passage(q: dict) -> str | None:
    """The passage of an RC item: the text before the question stem (same split as engine.passage_words)."""
    text = str(q.get("question_text") or "")
    if "\n\n" not in text:
        return None
    return text.split("\n\n")[0]


def rc_issues(q: dict) -> list[str]:
    """Per-item RC heuristics (warnings only): grounding of the correct option, lone much-longer key."""
    if q.get("topic") not in engine.RC_TOPICS:
        return []
    out = []
    opts = q.get("options") or {}
    key = str(q.get("correct_answer") or "").strip().upper()
    if not isinstance(opts, dict) or key not in opts:
        return out
    passage = rc_passage(q)
    if passage is None:
        out.append("warn: RC item has no separate passage (no blank line before the question)")
    else:
        pstems = {_stem(w) for w in _content_words(passage)}
        words = _content_words(opts[key])
        if len(words) >= 3:
            share = sum(1 for w in words if _stem(w) in pstems) / len(words)
            if share < RC_GROUNDING_MIN:
                out.append(f"warn: RC correct option's key words are mostly not in the passage "
                           f"({share:.0%} found)")
    lens = {k: len(str(v or "").strip()) for k, v in opts.items()}
    others = [n for k, n in lens.items() if k != key]
    if others and lens[key] >= LONG_OPTION_RATIO * max(others) and lens[key] - max(others) >= LONG_OPTION_CHARS:
        out.append(f"warn: RC correct option is the only much-longer option ({lens[key]} vs {max(others)} chars)")
    return out


def _parse_as_of(value) -> dt.date | None:
    s = str(value or "").strip()
    for fmt, size in (("%Y-%m-%d", 10), ("%Y-%m", 7), ("%Y", 4)):
        try:
            return dt.datetime.strptime(s[:size], fmt).date()
        except ValueError:
            continue
    return None


def gk_issues(q: dict, today: dt.date | None = None) -> list[str]:
    """GK items must cite a source (source_url + as_of); flag as_of older than 12 months."""
    if q.get("topic") not in engine.NO_AI_GENERATION_TOPICS:
        return []
    out = []
    missing = [k for k in engine.GROUNDED_KEYS if not str(q.get(k) or "").strip()]
    if missing:
        out.append(f"error: GK item missing {' and '.join(missing)}")
    url = str(q.get("source_url") or "").strip()
    if url and not re.match(r"https?://", url, re.I):
        out.append("warn: GK source_url is not an http(s) link")
    if q.get("as_of"):
        d = _parse_as_of(q["as_of"])
        if d is None:
            out.append(f"warn: GK as_of '{q['as_of']}' is not a date (YYYY-MM-DD)")
        elif ((today or dt.date.today()) - d).days > GK_MAX_AGE_DAYS:
            out.append(f"warn: GK as_of {d.isoformat()} is older than 12 months (fact may be stale)")
    return out


def letter_balance(qs: list[dict]) -> list[str]:
    """Bank-level RC answer-letter spread per topic (report only)."""
    out = []
    by_topic: dict[str, list[str]] = {}
    for q in qs:
        if q.get("topic") in engine.RC_TOPICS:
            by_topic.setdefault(q["topic"], []).append(str(q.get("correct_answer") or "").strip().upper())
    for topic, keys in sorted(by_topic.items()):
        n = len(keys)
        if n >= LETTER_BALANCE_MIN_ITEMS:
            shares = {L: keys.count(L) / n for L in LETTERS}
            skew = [f"{L} {v:.0%}" for L, v in shares.items() if v > LETTER_SHARE_MAX or v < LETTER_SHARE_MIN]
            if skew:
                out.append(f"{topic}: answer letters unevenly spread over {n} items ("
                           + ", ".join(f"{L} {shares[L]:.0%}" for L in LETTERS) + ")")
        run, longest, longest_letter = 1, 1, keys[0] if keys else ""
        for prev, cur in zip(keys, keys[1:]):
            run = run + 1 if cur == prev else 1
            if run > longest:
                longest, longest_letter = run, cur
        if longest > LETTER_RUN_MAX:
            out.append(f"{topic}: {longest} items in a row keyed {longest_letter} (bank order)")
    return out


def item_hash(q: dict) -> str:
    """Hash of what an independent solve depends on; a cached LLM answer is reused only while this is unchanged."""
    import hashlib
    blob = json.dumps([q.get("question_text"), q.get("options"), q.get("correct_answer")], sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16]


def default_out(bank: str | Path) -> Path:
    """Per-bank report path: data/audit/<bank name without .json and a trailing _bank>_audit.json."""
    name = Path(bank).stem
    if name.endswith("_bank"):
        name = name[: -len("_bank")]
    return ROOT / "data/audit" / f"{name or 'bank'}_audit.json"


def dilr_code_issues(q: dict, run: bool = True) -> list[str]:
    """CAT DILR verify_code checks (topics in engine.UNIQUE_ANSWER_TOPICS). Flags an item with no verify_code
    or with code that does not assign `answers` (the uniqueness contract); with run=True, code that meets the
    contract is executed in the sandbox and must give exactly one consistent answer equal to the key."""
    if q.get("topic") not in engine.UNIQUE_ANSWER_TOPICS:
        return []
    code = q.get("verify_code")
    if not code:
        return ["warn: DILR item has no verify_code (answer not computed)"]
    if not engine.uses_answers_contract(code):
        return ["warn: DILR verify_code does not list all consistent answers (`answers`), so uniqueness is unchecked"]
    if not run:
        return []
    try:
        res = engine.run_verify_code_full(code)
    except Exception as e:
        return [f"error: DILR verify_code failed to run ({str(e)[:120]})"]
    why = engine.check_unique_answers(res, q.get("options") or {}, str(q.get("correct_answer") or "").strip().upper())
    return [f"error: DILR uniqueness check failed ({why})"] if why else []


def numeric_check(q: dict) -> dict | None:
    """Deterministic check for Quant/DI: if the explanation's concluding number equals exactly one
    numeric option, that option is the 'derived' answer."""
    if q.get("topic") not in ("CAT Quant", "CAT DILR"):
        return None
    opts = q.get("options") or {}
    fn = final_number(q.get("pedagogical_explanation") or "")
    if fn is None:
        return None
    match = [k for k, v in opts.items() if (n := _num(v)) is not None and abs(n - fn) <= 1e-6 * max(1, abs(n))]
    return {"final_number": fn, "derived": match[0] if len(match) == 1 else None}


def llm_solve(q: dict, client, models) -> dict:
    import llm
    ans, amb = llm.independent_solve(client, models, q)
    return {"answer": ans, "ambiguous": amb}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bank", default=str(ROOT / "data/aptisetu_bank.json"))
    ap.add_argument("--out", default=None, help="report path (default: data/audit/<bank>_audit.json)")
    ap.add_argument("--llm", action="store_true", help="also run the independent LLM solve (needs GEMINI_API_KEY)")
    ap.add_argument("--sleep", type=float, default=1.0, help="seconds between LLM calls")
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args(argv)

    qs = json.loads(Path(a.bank).read_text())
    qs = qs["questions"] if isinstance(qs, dict) else qs
    out_path = Path(a.out) if a.out else default_out(a.bank)
    prev = json.loads(out_path.read_text()) if out_path.exists() else {}
    ids = {q["id"] for q in qs}
    # drop results for items no longer in the bank, so counts match the bank being audited
    results = {k: v for k, v in prev.get("results", {}).items() if k in ids}

    client = models = None
    llm_status = "not run"
    if a.llm:
        key = os.environ.get("GEMINI_API_KEY")
        if not key:
            llm_status = "skipped: GEMINI_API_KEY not set"
            print(llm_status)
        else:
            import llm
            import prompts
            client, models = llm.make_client(key), prompts.model_candidates(os.environ.get("GEMINI_MODEL"))
            llm_status = "run"

    done_llm = 0
    for i, q in enumerate(qs):
        if a.limit and i >= a.limit:
            break
        r = results.get(q["id"], {})
        r.update({"topic": q.get("topic"), "key": q.get("correct_answer"),
                  "static": static_issues(q), "numeric": numeric_check(q)})
        h = item_hash(q)
        if r.get("llm") and r.get("llm_hash") != h:   # item text, options or key changed since the cached solve
            r.pop("llm")
        r["llm_hash"] = h
        if client and not (r.get("llm") or {}).get("answer"):
            for attempt in range(4):  # back off on per-minute quota (429) instead of burning the item
                try:
                    r["llm"] = llm_solve(q, client, models)
                    break
                except Exception as e:
                    r["llm"] = {"answer": None, "error": str(e)[:200]}
                    if "429" not in str(e) and "RESOURCE_EXHAUSTED" not in str(e):
                        break
                    time.sleep(30 * (attempt + 1))
            done_llm += 1
            time.sleep(a.sleep)
        results[q["id"]] = r
        if client and done_llm and done_llm % 10 == 0:
            _write(out_path, results, qs, llm_status, bank_name=Path(a.bank).name)
            print(f"{i + 1}/{len(qs)}", flush=True)
    _write(out_path, results, qs, llm_status, bank_name=Path(a.bank).name)
    print(f"wrote {out_path} and {out_path.with_suffix('.md')}")


def disagreements(results: dict, qs: list[dict]) -> list[dict]:
    byid = {q["id"]: q for q in qs}
    rows = []
    for qid, r in results.items():
        q = byid.get(qid, {})
        reasons, solver = [], None
        errs = [s for s in r.get("static", []) if s.startswith("error")]
        reasons += errs
        n = r.get("numeric") or {}
        if n.get("derived") and n["derived"] != r.get("key"):
            reasons.append(f"explanation's final number {n['final_number']:g} matches option {n['derived']}")
            solver = n["derived"]
        l = r.get("llm") or {}
        if l.get("answer") and l["answer"] != r.get("key"):
            reasons.append(f"independent LLM solve chose {l['answer']}" + (" (flagged ambiguous)" if l.get("ambiguous") else ""))
            solver = solver or l["answer"]
        elif l.get("answer") and l.get("ambiguous"):
            reasons.append("independent LLM solve agrees but flags the item as ambiguous")
        if reasons:
            rows.append({"id": qid, "topic": r.get("topic"),
                         "stem": re.sub(r"\s+", " ", str(q.get("question_text", "")))[-160:],
                         "key": r.get("key"), "solver": solver, "reasons": reasons,
                         "severity": 2 if (errs or (solver and solver != r.get("key"))) else 1})
    return sorted(rows, key=lambda x: (-x["severity"], x["topic"] or "", x["id"]))


def _write(out_path: Path, results: dict, qs: list[dict], llm_status: str, bank_name: str = "AptiSetu bank"):
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rows = disagreements(results, qs)
    llm_n = sum(1 for r in results.values() if (r.get("llm") or {}).get("answer"))
    llm_err = sum(1 for r in results.values() if (r.get("llm") or {}).get("error"))
    llm_dis = sum(1 for r in results.values() if (l := r.get("llm") or {}).get("answer") and l["answer"] != r.get("key"))
    summary = {"checked": len(results),
               "static_errors": sum(1 for r in results.values() if any(s.startswith("error") for s in r["static"])),
               "static_warnings": sum(1 for r in results.values() if any(s.startswith("warn") for s in r["static"])),
               "numeric_mismatch": sum(1 for r in results.values() if (n := r.get("numeric") or {}).get("derived") and n["derived"] != r.get("key")),
               "llm_solved": llm_n, "llm_errors": llm_err, "llm_disagreements": llm_dis,
               "llm_ambiguous": sum(1 for r in results.values() if (r.get("llm") or {}).get("ambiguous")),
               "flagged": len(rows)}
    balance = letter_balance(qs)
    summary["letter_balance_flags"] = len(balance)
    if llm_n:
        llm_status = "run" if llm_n == len(results) else (
            f"partial: {llm_n}/{len(results)} solved; resume with --llm (already-solved items are skipped)")
    out_path.write_text(json.dumps({"summary": summary, "llm_status": llm_status, "letter_balance": balance,
                                    "results": results},
                                   indent=1, ensure_ascii=False))
    md = [f"# {bank_name} audit (read-only)", "",
          "Nothing in the bank was changed. Items listed here need human review.", "",
          f"- LLM pass: {llm_status}"] + [f"- {k.replace('_', ' ')}: {v}" for k, v in summary.items()]
    md += ["", "## Disagreements / issues", "", "| id | topic | stem (last 160 chars) | key | solver | reason |", "|---|---|---|---|---|---|"]
    for r in rows:
        md.append(f"| {r['id']} | {r['topic']} | {r['stem'].replace('|', '/')} | {r['key']} | {r['solver'] or '-'} | "
                  f"{'; '.join(r['reasons']).replace('|', '/')} |")
    if balance:
        md += ["", "## RC answer-letter balance (per topic)", ""] + [f"- {b}" for b in balance]
    warn = [(qid, s) for qid, r in results.items() for s in r["static"] if s.startswith("warn")]
    if warn:
        md += ["", "## Static warnings", ""] + [f"- {qid}: {s[6:]}" for qid, s in warn]
    out_path.with_suffix(".md").write_text("\n".join(md) + "\n")


if __name__ == "__main__":
    main()
