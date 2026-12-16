"""Build the synthetic document used by the guided tour (`data/examples/tour/`).

The sample documents in `data/examples/results/` have no Critical value and only one page each, but the
tour shows how a Critical value is confirmed and how pages are switched. This script makes one more
synthetic report (two pages, a glucose value below the critical threshold, a parameter outside the
dictionary) and its result.

No model is called. The "extraction" is a transcription of the generator's ground truth; the second
pass misreads one value on purpose, so the document also has a value where two readings disagree.
The result says so in its usage record (model "ground-truth transcription, no model call").

    uv run python scripts/build_tour_sample.py
"""

import json
import random
import shutil
import tempfile
from pathlib import Path

from PIL import Image

from labsheet.analytes import load_dictionary
from labsheet.config import load_config
from labsheet.generate import LABS, DocPlan, build_rows, make_patient, baseline_values, render_html, render_pdf
from labsheet.llm import ExtractedRow, ExtractionOutput, ModelInput, PassConfig, PassResult
from labsheet.models import TruthDocument, TruthPII, Usage
from labsheet.pipeline import process_file

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "examples" / "tour"
DOC_NAME = "tour-two-pages.pdf"
# The name shown in the document list: the result comes from a script, not from a model.
DISPLAY_NAME = "Tour sample (scripted, no model)"
NO_MODEL = "ground-truth transcription, no model call"


class TruthTranscriber:
    """Returns the ground truth as the "model output"; the second pass misreads one value."""

    def __init__(self, truth: TruthDocument, misread: str):
        self.truth, self.misread = truth, misread

    def extract(self, inp: ModelInput, p: PassConfig) -> PassResult:
        rows = []
        for m in self.truth.measurements:
            value_raw, value = m.value_raw, m.value
            if p.name == "secondary" and m.raw_name == self.misread:
                value_raw, value = value_raw.replace(",", ""), float(value_raw.replace(",", ""))  # lost comma
            rows.append(ExtractedRow(raw_name=m.raw_name, value_raw=value_raw, value=value, unit_raw=m.unit_raw,
                                     ref_raw=m.ref_raw, lab_flag=m.lab_flag, page=1))
        out = ExtractionOutput(lab_name=self.truth.lab_name, collected_at=self.truth.collected_at, rows=rows)
        return PassResult(out, [Usage(model=NO_MODEL)])


def build_document(rng: random.Random) -> tuple[DocPlan, TruthDocument, bytes]:
    d = load_dictionary()
    while True:
        patient = make_patient(90, "glp1", rng)
        values = baseline_values(patient, rng)
        values["glucose"] = 2.1  # below the configured critical threshold
        lab = next(lab for lab in LABS if lab.key == "kwarc")
        plan = DocPlan(doc_id="tour", patient=patient, lab=lab, kind="pdf_text",
                       collected=__import__("datetime").date(2026, 3, 9), values=values)
        build_rows(plan, d, rng)
        unknown = [r for r in plan.rows if r.truth.analyte is None]
        decimals = [r for r in plan.rows if r.truth.analyte and "," in r.truth.value_raw and not r.truth.hard
                    and r.truth.analyte != "glucose"]
        if unknown and decimals and len(plan.rows) >= 12:
            break
    html = render_html(plan)
    # Second page: break the results table before its eighth row (the header row repeats).
    parts = html.split("<tr><td")
    cut = 9  # parts[0] is everything before the first row; section rows count as rows too
    html = "<tr><td".join(parts[:cut]) + '<tr style="break-before: page"><td' + "<tr><td".join(parts[cut:])
    p = patient
    truth = TruthDocument(id="tour", source_file=DOC_NAME, kind="pdf_text", patient_id=p.pid, profile=p.profile,
                          lab_name=lab.name, collected_at=plan.collected.isoformat(),
                          pii=TruthPII(name=p.name, pesel=p.pesel, address=p.address),
                          measurements=[r.truth for r in plan.rows])
    return plan, truth, render_pdf(html)


def main() -> None:
    rng = random.Random(2026)
    _plan, truth, pdf = build_document(rng)
    misread = next(m.raw_name for m in truth.measurements
                   if m.analyte and "," in m.value_raw and not m.hard and m.analyte != "glucose")
    if OUT.exists():
        shutil.rmtree(OUT)
    (OUT / "results").mkdir(parents=True)
    (OUT / DOC_NAME).write_bytes(pdf)
    (OUT / "tour-two-pages.truth.json").write_text(
        json.dumps(truth.model_dump(mode="json"), ensure_ascii=False, indent=1), encoding="utf-8")
    cfg = load_config(ROOT / "config.yaml")
    with tempfile.TemporaryDirectory() as tmp:
        cfg["paths"] = {**cfg["paths"], "work_dir": tmp}
        passes = [PassConfig("primary", NO_MODEL, "primary"), PassConfig("secondary", NO_MODEL, "alternate")]
        doc = process_file(OUT / DOC_NAME, cfg, TruthTranscriber(truth, misread), passes, display_name=DISPLAY_NAME)
        dest = OUT / "results" / doc.id
        dest.mkdir()
        shutil.copyfile(Path(tmp) / doc.id / "document.json", dest / "document.json")
        for page in sorted((Path(tmp) / doc.id).glob("page-*.png")):
            im = Image.open(page).convert("RGB")
            if im.width > 1800:
                im = im.resize((1800, round(im.height * 1800 / im.width)), Image.LANCZOS)
            im.quantize(colors=256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE).save(
                dest / page.name, optimize=True)
    counts: dict[str, int] = {}
    for m in doc.measurements:
        counts[m.status] = counts.get(m.status, 0) + 1
    print(f"{DOC_NAME}: {doc.pages} pages, {counts}, misread on purpose: {misread}")


if __name__ == "__main__":
    main()
