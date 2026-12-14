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
