# AptiSetu ids that need the same fixes upstream

These engine-bank fixes were made only in this repo (`data/aptisetu_curation/fixes.json`). The AptiSetu repo was not changed.
Ids are AptiSetu `data/cat.json` ids (engine id = `AS-QA-` / `AS-VR-` + AptiSetu id; see each item's `source_ref`).
The bank was rebuilt from AptiSetu commit e7d06ce4 `data/cat.json`, which reproduces the shipped bank; option letters in
`option_fixes` are AptiSetu's own (pre-shuffle) letters, so they apply upstream as written.

## CAT Quant (explanation fixes / verify codes)

- CQ106: explanation reworded to end on the answer 8 (key A unchanged)
- CQ126: explanation reworded to end on the answer 4 (key A unchanged)
- CQ155: no text change (audit false positive on 2√2); verify_code added

## CAT VARC RC (distractor rewrites: 163 items, 436 distractors)

CV2, CV4, CV5, CV6, CV7, CV9, CV10, CV12, CV13, CV14, M1-01, M1-03, M1-04, M1-05, M1-06, M1-07, M1-09, M1-11, M1-13, M1-15, M1-16, M2-01, M2-03, M2-04, M2-05, M2-06, M2-07, M2-09, M2-12, M2-13, M2-14, M2-16, M3-01, M3-03, M3-04, M3-05, M3-06, M3-07, M3-08, M3-09, M3-10, M3-11, M3-12, M3-14, M3-15, M3-16, M4-02, M4-03, M4-04, M4-05, M4-06, M4-07, M4-08, M4-09, M4-10, M4-11, M4-12, M4-13, M4-14, M4-15, M4-16, M5-01, M5-02, M5-03, M5-04, M5-05, M5-06, M5-07, M5-08, M5-10, M5-11, M5-12, M5-13, M5-14, M5-15, M5-16, EZV-01, EZV-03, EZV-13, EZV-14, EZV-23, EZV-24, EZV-31, EZV-33, EZV-34, EZV-41, EZV-42, EZV-43, EZV-44, PR1-01, PR1-02, PR1-03, PR1-04, PR1-05, PR1-06, PR1-08, PR1-09, PR1-10, PR1-11, PR1-12, PR1-13, PR1-14, PR1-15, PR1-16, PR2-01, PR2-02, PR2-03, PR2-04, PR2-05, PR2-06, PR2-07, PR2-08, PR2-09, PR2-10, PR2-11, PR2-12, PR2-13, PR2-14, PR2-15, PR2-16, PR3-01, PR3-02, PR3-03, PR3-04, PR3-05, PR3-06, PR3-07, PR3-08, PR3-09, PR3-10, PR3-11, PR3-12, PR3-13, PR3-14, PR3-15, PR3-16, S1-04, S1-05, S1-06, S1-07, S1-08, S1-09, S1-10, S1-11, S1-13, S1-14, S1-15, S1-16, S2-01, S2-02, S2-03, S2-04, S2-05, S2-06, S2-07, S2-08, S2-09, S2-10, S2-12, S2-13, S2-14, S2-15, S2-16
