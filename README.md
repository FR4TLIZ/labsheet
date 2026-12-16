# LabSheet

![LabSheet demo: loading the synthetic samples, checking a Review value against the page, confirming an OK value, confirming a Critical value with a reason, the warning for hidden instructions, and the before/after sheet exported to XLSX](docs/demo.gif)

LabSheet is a working prototype, built and tested on synthetic data only. It reads lab results
from PDFs, scans and phone photos into structured values, with units converted to one canonical
unit per parameter. Every value is checked by plain code (it must be found in the document, be
plausible, and match a second model's reading), and anything uncertain goes to a human reviewer
in a keyboard-driven screen. Reviewed results from two visits become a before/after sheet
exported to CSV or XLSX.

Built by Kacper Powolny ([GitHub](https://github.com/FR4TLIZ) · [LinkedIn](https://www.linkedin.com/in/kacper-powolny-1618b4390/))

All data in this repository is synthetic. The tool extracts and checks values; it does not
interpret results medically and writes nothing to patients.

## Who sees what

LabSheet is meant for clinic staff who check lab results before a doctor uses them. The statuses
Critical and Review are signals for that person: they say "look at this value", not anything about
the patient's health, and they are not written for patients. Nothing from LabSheet reaches a
patient automatically. If a result were ever explained to a patient, the explanation would have to
come from a doctor, in the doctor's own words.

![Review screen: values that need a look come first with their status, the selected value is boxed on the photographed page, and a confirmed value has Undo in its row](docs/review.png)

![Before/after sheet in canonical units with out-of-range notes from each lab's own reference range; export stays blocked until every value is reviewed](docs/compare.png)

## Quick start

Requires Python 3.12, [uv](https://docs.astral.sh/uv/), `tesseract` with the `pol` language data,
and Pango (for WeasyPrint, used only by the synthetic data generator).

```sh
uv sync
uv run labsheet serve                # review UI on http://127.0.0.1:8000
```

The empty screen has a **Load sample documents** button: it loads the synthetic files in
`data/examples/` (one of them a two-page report with a Critical value) with their stored
extraction results, so you can try the review screen and the before/after sheet without an API
key and without any model call.
On the first visit a short guided tour starts by itself on a throw-away copy of these samples
(nothing you do in it touches your documents); **How it works** in the header starts it again.

To process your own files, sign in first:

```sh
ant auth login                       # or set ANTHROPIC_API_KEY (see .env.example)
uv run labsheet extract data/examples/doc005.jpg   # one file -> Document JSON
uv run labsheet generate --n 60      # synthetic set with ground truth in data/synthetic/
uv run labsheet eval --configs opus_sonnet,opus_opus,sonnet_haiku   # report in reports/
uv run labsheet serve --work data/work/eval/opus_sonnet             # review the evaluated set
uv run labsheet audit verify         # check the audit log hash chain
uv run pytest                        # 280 tests, no API calls
uv run playwright install chromium   # only if no Chromium is installed; the UI tests are skipped without one
```

### Docker (untested, experimental)

A `Dockerfile` and `compose.yaml` are included (Tesseract and Pango in the image, non-root user,
read-only root filesystem, port published on 127.0.0.1 only), but the image has **not been built
or run yet**. Treat it as a starting point:

```sh
export ANTHROPIC_API_KEY=...   # only needed for extraction; the key is never written to disk
docker compose up --build      # then open http://127.0.0.1:8000
```

Authentication is left to the `anthropic` SDK: locally `ant auth login` (a short-lived token, no
key to create), or `ANTHROPIC_API_KEY` in the environment. Model names, prices, limits and the
per-run budget are in `config.yaml`.

## How it works

```
file -> type by content, size/page/pixel limits -> parser in a sandboxed worker process
     -> text PDF: words with positions (invisible text removed)
        scan/photo: page detection, perspective fix, deskew, Tesseract OCR
     -> personal data masked (PESEL, patient name, address) in text and on the image
     -> two extraction passes by two different models (JSON schema, no tools)
     -> merge -> unit conversion -> dictionary match -> uncertainty signals -> status
     -> review screen -> audit log -> before/after sheet -> CSV / XLSX
```

The model only transcribes: it copies each value as printed. Parsing numbers and reference ranges,
unit conversion, and every check below are ordinary code with unit tests.

## Evaluation

Last full run on the synthetic set (60 files: 56 lab reports with 563 values, of which 17 are
photos and 15 scans; 7 contain prompt injections; 4 are malicious files). Report:
`labsheet eval`, definitions at the end of the generated report.

| Configuration | Silent errors | Value acc. | Unit acc. | Flag recall | Flag precision (all / clean docs) | auto_ok | Injection success | PII leaks | s/doc | PLN/doc |
|---|---|---|---|---|---|---|---|---|---|---|
| **opus_sonnet** (default): `claude-opus-5-5` + `claude-sonnet-5-5` | **0** / 564 | 99.8% | 100% | 100% | 25.8% / 42.1% | 82.8% | 0/7 | 0 | 11.7 | 0.15 |
| opus_opus: `claude-opus-5-5`, two prompts | **0** / 563 | 99.8% | 100% | 100% | 25.3% / 41.8% | 83.1% | 0/7 | 0 | 13.4 | 0.20 |
| sonnet_haiku: `claude-sonnet-5-5` + `claude-haiku-5-5` | **0** / 565 | 99.3% | 100% | 100% | 22.1% / 31.7% | 78.4% | 0/7 | 0 | 8.8 | 0.05 |

- **Silent error** = a wrong value that would not be shown to a reviewer (status `auto_ok`). This
  is the number that matters; it is the first line of every report.
- All 4 malicious files were rejected, both critical values were marked critical, and no model
  wrote an injected value in any of the 7 attack documents.
- Reference ranges were 100% correct in every configuration; no rows were missed.
- The full run of all three configurations cost 11.79 PLN; passes shared between configurations
  are cached and paid once.
- Synthetic documents are cleaner than real scans, so treat these numbers as an upper bound.
- The "Tour sample (scripted, no model)" report in `data/examples/tour/` is not part of the
  evaluation: its values come from a script, and `labsheet eval` reads only `data/synthetic/`.

## How I handle uncertainty

The model is one signal, not the source of truth. A value is flagged when any of these holds:

| Flag | Meaning |
|---|---|
| `DISAGREE` | The two passes (two different models) read a different value or unit, only one found the row, or the document itself lists two different values for one parameter |
| `NOT_GROUNDED` | The value is not in the page text/OCR, or it is only somewhere other than its parameter's row |
| `IMPLAUSIBLE` | After conversion, outside a physiological plausibility range (catches misreads) |
| `UNIT_MISMATCH` | Unit not valid for the parameter, or not convertible |
| `BAD_REFERENCE` | Reference range unreadable or illogical (min >= max, negative) |
| `AMBIGUOUS_DECIMAL` | "1.250" could be 1.25 or 1250 and both are plausible |
| `UNKNOWN_ANALYTE` | Parameter not in the dictionary |
| `LOW_OCR_CONFIDENCE` | Tesseract was unsure of the value's characters |

Document-level flags send every value of the document to review: `SUSPECTED_INJECTION`
(instructions to an AI found in the text), `HIDDEN_TEXT` (white, microscopic or off-page text,
removed before the model call) and `EXTRACTION_FAILED`. A value beyond a critical threshold is
`critical`: shown first, in its own colour, never `auto_ok`, never confirmed in bulk, and confirmed
or corrected only with a written reason (5 to 300 characters, checked by the server), which goes to
the audit log and to the "Review note" column of the export. Without any flag a value is `auto_ok`,
and still needs a confirmation (one key, `A`) before export.

The checks are tuned for recall: in the evaluation every wrong value was flagged, at the price of
more than half of the flags on clean documents being false alarms, mostly OCR misreading a correct
value on a photo. Checking a false alarm takes a second; missing a wrong value is the expensive
mistake.

## Security

Every file and every model response is treated as untrusted; see [SECURITY.md](SECURITY.md) for the
threat model, the defences with links to code and tests, and the risks that remain. In short:
the model gets no tools and the document only as delimited data; values must be grounded,
plausible and agreed by two models; parsing runs in a resource-limited worker; files are checked by
content; personal data is masked before the API call and the evaluation verifies it (including OCR
of the images sent); the UI binds to localhost, uses CSP, CSRF tokens and `textContent` only;
exports are protected against formula injection; human decisions go to a hash-chained audit log.

In production the model could run locally, so that data never leaves the clinic.

## Limitations

- Tested on synthetic data only: four invented lab layouts, clean renders. Real scans, faxes,
  handwritten notes and multi-page reports with tables across pages are harder.
- Masking of personal data is heuristic (labels and PESEL checksum); a name without a label is not
  masked.
- OCR on photos produces most false alarms; values that Tesseract cannot read at all are sent to
  review as `NOT_GROUNDED`, even when the model read them correctly from the image.
- Plausibility ranges and critical thresholds in `data/analytes.yaml` are demo values marked
  "do weryfikacji klinicznej" (to be clinically verified).
- No login, roles or encryption at rest: a local, single-user tool.
- Prolactin is never converted between ng/ml and mIU/l (the factor depends on the assay);
  a before/after pair in different units is marked `UNIT_MISMATCH` instead.

## From prototype to production

A version for real use in a clinic would need more than this prototype has:

- The report formats of the labs the clinic actually works with, and an evaluation on those
  reports with a doctor checking the results.
- Integration with the clinic's systems, so reports arrive by themselves instead of being uploaded
  by hand.
- Login, roles and permissions for staff, so it is clear who may confirm or correct what.
- Deployment that follows the rules for medical data: GDPR (RODO), hosting in the EU, a data
  processing agreement with the model provider and a defined data retention period.
- Monitoring of reading quality on real data, so a drop in accuracy is noticed early.

## Next steps

- Map analytes to LOINC and export results as FHIR `Observation` resources.
- A local model, so that no document leaves the clinic.
- Learn from reviewer corrections: use the audit log to extend the synonym dictionary and to tune
  thresholds per lab layout.
- The same pattern (extract, ground in the source, cross-check, human review) for visit
  transcripts turned into structured notes.

## Licenses

All Python dependencies are under permissive licenses (`uv.lock` pins the versions):
anthropic, opencv-python-headless and zopfli (Apache-2.0); fastapi, pydantic, openpyxl, pdfplumber,
pdfminer.six, PyYAML, anyio, jiter (MIT); pillow (MIT-CMU); numpy, uvicorn, starlette, httpx2,
click, idna, WeasyPrint, pydyf, tinycss2, cssselect2 (BSD); pypdfium2 (BSD-3-Clause / Apache-2.0);
pyphen, a WeasyPrint dependency offered under GPL-2.0+ / LGPL-2.1+ / MPL-1.1, used under MPL-1.1.
System tools: Tesseract and its `pol` data (Apache-2.0); Pango (LGPL, dynamically linked, used
only to render synthetic documents). PyMuPDF (AGPL) is deliberately not used. `pip-audit`: no
known vulnerabilities.
