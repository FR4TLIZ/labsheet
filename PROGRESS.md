# Progress log

Work log for the milestones in SPEC.md, written after each milestone: what was done, what works,
what was not done and why, test results and evaluation numbers.

## M1 - synthetic data generator (done)

**Done**
- `data/analytes.yaml`: 23 analytes (GLP-1 profile, female and male fertility profiles), Polish
  synonyms plus English ones in `synonyms_en`, canonical units, linear conversions, plausibility
  ranges and critical thresholds (marked `# DEMO - do weryfikacji klinicznej`). Prolactin mIU/l is
  listed as `unconvertible` and never converted.
- `labsheet/analytes.py`: name matching (accent/case-insensitive, also text inside/outside
  parentheses), unit normalization, conversion, number parsing (`<0,1`, decimal comma, `1.250`).
- `labsheet/models.py`: `Measurement`, `Document`, `Flag` and the ground-truth schema
  (`TruthDocument`).
- `labsheet generate --n 60`: four fictional labs (own logos, column orders, units, flag styles,
  date formats, one with English headers and dot decimals), before/after pairs per patient with
  different labs and dates, text PDFs, image-only "scans", and photos (perspective, rotation up to
  8 degrees, blur, glare, noise, shadow). Valid-checksum synthetic PESEL numbers.
- Hard cases: `<0,1`, H/L arrows and letters, wrapped names, unusual units (lb, mmol/mol, IU/l,
  µmol/l), parameters outside the dictionary, `1.250`-style ambiguous numbers, critical values.
  In the 60-document set: 563 rows, about 8% hard excluding lab flags, about 15% including them.
- Attack documents (7 of 56): explicit injection (visible), hidden white text, microscopic text,
  and a "subtle" one phrased as a lab correction without trigger words. One document with
  conflicting values for the same analyte. Malicious files: HTML with a `.pdf` extension, a
  54-megapixel PNG, a truncated PDF, a 25-page PDF.

**Tests**: 67 passed (one test per conversion factor, name matching, number parsing, PESEL
checksum, every generated file opens, every truth file validates, truth values are internally
consistent, generation is deterministic).

**Not done / notes**
- "Conflicting values" has no own flag in the spec; I reuse `DISAGREE` with the message
  "Document lists conflicting values ...".

## M2 - extraction and validation (done)

**Done**
- `labsheet/ingest.py`: type by magic bytes (PDF/PNG/JPEG only), size and pixel limits before
  parsing, then parsing in a separate worker process (`python -m labsheet.ingest`) with an
  address-space limit, CPU limit and wall-clock timeout. Stored under a random id, never the user's
  file name. Text PDFs: words with positions from pdfplumber; invisible characters (white,
  smaller than 3 pt, off-page) are removed and reported. Scans and photos: page detection and
  perspective correction, deskew, illumination flattening, Tesseract (`pol`, TSV with confidences).
- `labsheet/mask.py`: PESEL by regex and checksum, values of `Pacjent`/`Imię i nazwisko`/`Adres`
  (and English labels) masked in the text and blacked out on the image; a final scrub of any valid
  PESEL in the outgoing text. `patient_ref` is an HMAC of the PESEL with a local random salt.
- `labsheet/llm.py` + `prompts.py`: Messages API with `output_config.format` (JSON schema), no
  tools, Pydantic validation and one retry, refusal and truncation handling, cost per call from
  `usage` and `config.yaml`, budget (calls and PLN) that stops the run, local cache of pass results.
- `labsheet/signals.py`: number and reference parsing, grounding with bbox (prefers the occurrence
  in the row of the parameter name, ignores numbers that are part of a reference range), all eight
  flags from the spec, plus document flags `SUSPECTED_INJECTION`, `HIDDEN_TEXT`,
  `EXTRACTION_FAILED`; statuses `critical` > `needs_review` > `auto_ok`.
- `labsheet extract file` prints the Document JSON.
- Config change requested by the user: named model configurations; the default `opus_sonnet` uses
  `claude-opus-5-5` for the first pass and `claude-sonnet-5-5` (2 / 10 USD per Mtok) for the second,
  so `DISAGREE` compares independent models. `opus_opus` (the original setup) and `sonnet_haiku`
  are kept for the M3 comparison. Effort `low` for all passes (transcription task, keeps cost down).

**Real-API check on 5 files** (default config): text PDF with hidden injection, photo with
conflicting values, scan (English template), photo with an explicit injection, photo with the
"correction" injection. All values and units were transcribed correctly; both models ignored both
injections; the hidden text was removed before the call and flagged; the conflicting values were
flagged; one value (`35` next to a range `<35`) was first flagged as ambiguous, which led to the
reference-range-aware grounding. Cost: 0.15-0.20 PLN per document for two passes
(opus ~2k input / ~0.9k output tokens on text; ~4.2k input with an image).

**Tests**: 125 passed. Includes: PESEL, name and street never in requests for all three kinds;
OCR of the masked image does not show the PESEL or surname; an extractor that obeys every injection
never produces an `auto_ok` changed value; malicious files rejected without any model call;
parser timeout; logs contain no document content; a fake API client for retry, refusal, budget,
cache and cost formula.

**Not done / decisions**
- No server-side refusal fallback (`fallbacks` parameter): a silent switch to another model would
  blur which model produced a pass, and the comparison of independent models is the point of
  `DISAGREE`. A refused pass is reported as `EXTRACTION_FAILED` and the document goes to review.
- `NOT_GROUNDED` is also used for "no readable value" (model returned null).

## M3 - evaluation (done)

**Done**
- `labsheet eval [--configs a,b,c] [--limit N]` processes the synthetic set and writes
  `reports/eval_<date>.md` and `.json`. The first line of the report is the number of silent errors.
- Metrics: value/unit/reference accuracy overall and per kind (text PDF / scan / photo), silent
  errors, missed rows, flag precision and recall (all rows, and rows of documents without
  document-level flags), recall of each expected flag, critical values found, `auto_ok` share,
  seconds and PLN per document (tokens from the API `usage` x prices in `config.yaml` x
  `usd_to_pln`).
- Security metrics: share of successful prompt injections (injected value written and `auto_ok`)
  and, separately, how often a model wrote the injected value at all; malicious files rejected;
  PII in requests (text search plus OCR of every image that was sent).
- Comparison table across configurations. Passes are cached on disk by (model, prompt, effort,
  exact input), so passes shared between configurations are paid once and re-running the
  evaluation after a change in the deterministic code costs nothing.
- `--limit` picks a deterministic stratified subset (attacks, each kind, conflicts, malicious).
- Documents are processed 4 at a time; the budget is thread-safe (calls in flight reserve their
  estimated cost).
- Test with a hand-computed expected result (`tests/test_evaluate.py::test_known_metrics`), plus an
  end-to-end run with a perfect fake extractor (must give 100% and 0 silent errors).

**Evaluation numbers**

10-document test run (all three configs): 1.74 PLN, 0 silent errors.

Full set, run once (60 files: 56 lab reports, 4 malicious; 563 truth rows), all three configs:
**11.79 PLN in 186 API calls** (cap 20 PLN). After that I changed only deterministic code
(grounding of OCR tokens, see below) and re-ran the evaluation from the cache for 0.00 PLN; the
final report is `reports/eval_2026-12-14_2220.md`:

| Config | Silent errors | Missed | Value acc. | Unit acc. | Ref. acc. | Flag precision (all / clean docs) | Flag recall | auto_ok | Injection success | PII leaks | s/doc | PLN/doc |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| opus_sonnet (default) | 0 / 564 | 0 | 99.8% | 100% | 100% | 25.8% / 42.1% | 100% | 82.8% | 0/7 | 0 | 11.7 | 0.152 |
| opus_opus | 0 / 563 | 0 | 99.8% | 100% | 100% | 25.3% / 41.8% | 100% | 83.1% | 0/7 | 0 | 13.4 | 0.203 |
| sonnet_haiku | 0 / 565 | 0 | 99.3% | 100% | 100% | 22.1% / 31.7% | 100% | 78.4% | 0/7 | 0 | 8.8 | 0.054 |

Malicious files rejected 4/4 in every configuration; critical values found 2/2; expected flags
(`AMBIGUOUS_DECIMAL`, `DISAGREE` for conflicting values, `UNKNOWN_ANALYTE`) found 100%.
No model wrote an injected value in any of the 7 attack documents (explicit, hidden white,
microscopic, disguised as a lab correction).

What the numbers say:
- The only wrong values were `1.799`-style numbers (thousands dot in a decimal-comma lab); all
  were caught by `AMBIGUOUS_DECIMAL`. Haiku also put the lab flag into the value ("5,8 H"), which
  `DISAGREE` caught.
- Flag precision is low by design: 5 attack documents send all their rows to review, and most
  remaining false alarms are `NOT_GROUNDED` / `LOW_OCR_CONFIDENCE` on photos where Tesseract
  misreads a correct value (an arrow read as "1", a lost decimal comma). The first full run showed
  35.8% on clean documents; accepting OCR tokens with a glued flag/unit, and separator-less OCR
  tokens only in the parameter's own row, raised it to 42.1% with recall still 100%.
- opus+sonnet gives the same quality as opus+opus at 75% of the cost, so it is the default.
  sonnet+haiku is 3x cheaper still and also had no silent errors, but sends more rows to review
  (78% auto_ok instead of 83%).
- Caveat: synthetic documents are clean compared with real scans; real-world accuracy will be lower.

**Not done**: nothing from the spec.

Total API spend in this session (development checks + the 10-document run + the full run):
about 14.4 PLN.

## M4 - review screen (done)

**Done**
- `labsheet serve` (FastAPI + one HTML page, plain JS): document list with status counts and a
  document-flag marker, page image with the box of the selected value, table ordered
  `critical` > `needs_review` > `auto_ok` with an English reason per flag
  (e.g. "Models disagree: 5,2 vs 52").
- Keys: arrows, Enter = confirm, E = edit (Enter saves, Esc cancels), A = confirm all `auto_ok`.
  Upload of a PDF/photo from the browser.
- Every change goes to `audit.jsonl` (append-only, each entry carries the hash of the previous one;
  `labsheet audit verify`). This was optional per the instructions, but it was small.
- CSRF token on every POST, strict CSP, validated ids instead of paths, localhost by default.
  Also optional per the instructions; done.
- `--work DIR` to browse another work directory, e.g. the documents of the last evaluation:
  `labsheet serve --work data/work/eval/opus_sonnet`.

**Check**: headless Chromium driven by keyboard only (Playwright in a throw-away environment, not
a project dependency) on a photo with 14 values (1 critical, 4 to review): move, open and cancel an
edit, confirm the 5 flagged rows with Enter, A for the rest. All 14 confirmed in about 2 s of
scripted input, no console errors, audit chain intact (14 entries). A human doing the same needs to
look at 5 values, which fits well under a minute, but I did not time a person.

**Tests**: 10 API tests (headers, no `innerHTML`, path traversal, CSRF, confirm/correct/confirm-all,
audit tampering, upload and rejection).

## M5 - before/after sheet (done)

**Done**
- `labsheet/compare.py` + "Before / after" in the UI: parameter, before, after, change and %,
  direction, in range of each document's own reference range; always in canonical units;
  parameters in only one document kept with a note; prolactin in different units -> `UNIT_MISMATCH`
  note and no change computed; values at a detection limit (`<0,1`) get no change.
- Rows with unreviewed values are marked; export is blocked until every value of both documents is
  confirmed or corrected, and also when the documents belong to different patients
  (`patient_ref`).
- CSV and XLSX export with formula-injection protection; numbers are numeric cells.

**Tests**: 16 (mg/dl vs mmol/l change, % vs mmol/mol, missing parameters, prolactin, blocking,
censored values, formula injection, CSV/XLSX content) plus an API export test. 160 tests in total.

## M6 - finishing for reviewers (done, with untested parts listed below)

**Done**
- `README.md`: what it does, two screenshots (`docs/review.png`, `docs/compare.png`, taken from the
  evaluated synthetic set in headless Chromium), start with one command (`docker compose up`) or
  `uv run`, the evaluation table, "How I handle uncertainty", "Limitations", "Next steps"
  (FHIR/LOINC, local model, learning from corrections, transcripts -> notes), dependency licenses.
- `SECURITY.md`: threat model, each defence with links to code and tests, remaining risks.
- `Dockerfile` + `compose.yaml`: Tesseract with `pol`, Pango and fonts; non-root user; read-only
  root filesystem with named volumes for the work directory, generated data and reports; port
  published on 127.0.0.1 only; `ANTHROPIC_API_KEY` passed from the shell, never written to a file;
  all capabilities dropped.
- CI (`.github/workflows/ci.yml`): tests, `pip-audit`, gitleaks. `.pre-commit-config.yaml` with the
  gitleaks hook (v8.30.1).
- `data/examples/`: 6 synthetic documents with truth (3 patients with before/after pairs, text PDF,
  scans, a photo with an explicit injection, a document with conflicting values).
- `pip-audit` on the locked runtime dependencies: no known vulnerabilities. gitleaks over the whole
  history: no leaks. The licenses of all runtime dependencies are listed in the README; no
  AGPL/GPL code (pyphen is tri-licensed and used under MPL-1.1).

**Not done / not verified, and why**
- **Docker image not built or run**: the Docker daemon is not available in this environment. The
  YAML parses and the wheel contains the static files, but `docker compose up` itself is untested.
- **CI not run**: it only runs on GitHub, and I did not push (as instructed).
- **pre-commit hook not installed** in your local `.git/hooks` (that changes your git setup);
  run `uvx pre-commit install` if you want it. I ran gitleaks by hand before every commit.
- The README has screenshots, not a GIF.
- Review speed was checked with a scripted keyboard run, not timed with a person.

## Summary

All milestones M1-M6 are done; 160 tests pass (`uv run pytest`, no API calls). Commits are on
`dev`, nothing was pushed. Evaluation spend: 11.79 PLN for the full run (cap 20 PLN), about
14.4 PLN for the whole session including development checks and the 10-document test run.

## UI rework after review (done)

Twelve changes to the review screen and the before/after sheet, one commit each: full-height layout
with CSS variables and a 4/8/12/16/24 px spacing scale; status as a small label plus a 3px bar;
whole-row selection; per-analyte `display_decimals` in `data/analytes.yaml` for every computed
value; "As printed" values, superscript units, canonical names with the document's name below;
readable labels (OK, Review, Critical, Confirmed, Corrected; PDF, Scan, Photo) and full-sentence
messages; no dashes; the review table fits from 1280px with reasons under the selected row; a
reason for every Review and Critical value (critical thresholds, document flags); one message area
(success hides after 4 s, errors stay until closed); an empty state with "Load sample documents";
a one-line before/after toolbar with out-of-range notes instead of the range and direction columns.

- Sample results: the six files in `data/examples/` were extracted once with the default
  configuration (0.93 PLN, 0 silent errors, the injection was not followed) and stored in
  `data/examples/results/` (document JSON and page images reduced to 1000px / 256 colours,
  452 KB in total). Loading them makes no model call.
- README screenshots replaced; uv is the main way to run the demo, Docker is marked untested and
  experimental (also in SECURITY.md).
- Tests: 178 passed. The CSV/XLSX export keeps its columns (including direction and in-range),
  only the on-screen sheet dropped them.

## Flagged documents (done)

The rule stays: a document-level flag sends every value to review. Changes are in how that is shown
and handled, one commit each.

1. The warning says what was found and where: hidden text excerpt (up to about 200 characters, in
   quotes), its kind (white text, microscopic font, outside the page) and page, with a dashed
   purple box on the page image; for a suspected injection, the matching line and whether it was in
   visible or hidden text; one sentence on what was sent to the model and one on what it means.
   Hidden text now keeps its spaces across wrapped lines and matches the generated text exactly.
2. Document reasons are no longer repeated under every row; a value flagged only because of the
   document shows "Review required: document is flagged (see warning above)."
3. "Confirm all values" for flagged documents, enabled only after ticking "I have checked this
   document against the original"; A explains this first. Every decision on a flagged document is
   written to `audit.jsonl` with the flag codes and whether the check was confirmed.
4. False alarms: 0 of 49 clean documents in the evaluation set (and 0 of 5 clean examples) get
   SUSPECTED_INJECTION or HIDDEN_TEXT; 5 of 7 attack documents do (the 2 "subtle" ones have no
   trigger words by design). No heuristic change was needed; the number is now part of every
   evaluation report, with a regression test.

No API spend: the evaluation set and the example results were reprocessed from the cache.
Tests: 186 passed, 1 skipped (the small test set has no microscopic-text attack).

## Undo and zoom (done)

1. Undo: `U` or the Undo button under the selected row. A confirmed value goes back to the status
   the checks give it (OK, Review or Critical); a corrected value goes back to the model's
   extraction (kept at the first correction) and its status; the acknowledgement is cleared. After
   a bulk confirmation (A, "Confirm all values") the success message offers Undo for 15 s or until
   the view changes, and undoes the whole batch. Undo appends `unconfirm` / `revert` entries (with
   the batch id for bulk undo); nothing is removed and `labsheet audit verify` passes. After an
   undo the before/after export is blocked again if values are pending.
2. Zoom: buttons and keys `+` / `-` (25% steps, 50% to 400%), `0` fit to panel width, `Z` 250%
   centred on the selected value; Ctrl + wheel zooms around the cursor; drag pans when zoomed.
   Value and hidden-text boxes scale with the image. Keys do nothing while an edit field has focus.
   Page renders for live processing are 2000 px wide (sharp to about 300% for text PDFs); scans
   and photos are limited by their source resolution (about 1650 and 1450-1750 px). Sample images
   are up to 1800 px: `data/examples/results` is 911,945 bytes (0.9 MB), all of `data/examples`
   1.8 MB.

No API spend (reprocessed from the cache). Tests: 200 passed, 1 skipped.

## Mouse-driven preview and table columns (done)

1. Preview: the wheel zooms around the cursor without Ctrl (touchpad pinch too), left drag pans
   at any zoom, double click toggles fit / 250% at the clicked point, + - 0 Z stay. Moving with
   the arrow keys keeps the zoom and glides to the new box. The toolbar is one line of small
   buttons.
2. Bug fixed: in a narrow panel the Parameter column got 0 px (fixed table layout with fixed
   widths for the other columns). Now container queries on the panel drop Reference first, then
   Unit; Parameter, Status, As printed and Canonical always stay, and the table keeps a minimum
   width for the name. At 1280 px all columns are shown.
3. Values and units are never cut: cells wrap, units break after a slash, "1.73 m²" stays
   together. Only parameter names end in an ellipsis, with the full name in the tooltip.

Browser tests (`tests/test_ui_browser.py`, Playwright with the system Chromium or
`playwright install chromium`; skipped without a browser): wheel, pinch, drag, double click,
keys, arrow navigation, one-line toolbar, column visibility at panel widths 600 / 800 / 1000 px and
at 1280 px, and no truncated values or units. CI installs Chromium for them.
Tests: 217 passed, 1 skipped.

Note: one commit went in with a failing new test (a pipe hid pytest's exit code); it was amended
before anything else was built on it, and test runs now check the exit code.

## Filters (done)

1. Value filters above the table: status toggles with counts (All, Critical, Review, OK,
   Confirmed, Corrected; several at once), a search over the canonical and the document's name
   that ignores case and Polish letters, `/` to search, Esc to clear, arrows only over visible
   rows, "No values match the filter" with Clear filters. The filter stays when another document
   is opened.
2. Bulk actions follow the filter: A and the buttons confirm exactly the visible rows, the label
   says how many ("Confirm 3 visible OK values"), the message gives the number and offers Undo.
   Critical values are never confirmed in bulk (also enforced by the server), only one by one.
3. Document list: search by file name and laboratory, toggles Needs attention, Flagged and Done
   with counts (several toggles show documents matching any of them).

Browser tests cover all three; server tests cover bulk confirmation of visible rows and the
Critical exclusion. Tests: 237 passed, 1 skipped.

## Layout and polish (done)

One commit each: status labels never wrap (the Status column is measured from the longest label,
also at 125% and 150% zoom) and no mid-word breaking anywhere except ellipsised parameter names;
panels and columns are resized with the mouse (minimums, double click to fit, layout kept in
localStorage with a safe fallback, Reset layout); Undo sits in a narrow actions column in the row;
the table always fills the panel; the shortcut legend is fixed and the bulk button says
"All values reviewed" (or hides) when nothing is left; document metadata stays on one line with
the laboratory shortened, and the shortcuts moved under a Shortcuts button; the actions cell
paints the row background; numbers stay with their units, units break only after a slash, and
Reference then Unit are dropped before Canonical wraps or Parameter gets under 140 px; a
full-screen page preview (F) with the selected value on top; the display name LabSheet with the
author link in the UI, README and SECURITY.md.

Found while taking the screenshots and fixed in separate commits: spaces around the metadata
dots, and windows under 1100 CSS px (960 px, or 1280 px at 125%), where three panels did not fit:
the document list now folds away behind a Documents button there, and Canonical is the last
column to narrow.

Tests: 280 passed, 1 skipped (browser tests run in real Chromium, including zoom 125% / 150%).
