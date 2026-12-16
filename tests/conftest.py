from pathlib import Path

import pytest

from labsheet.config import load_config
from labsheet.generate import generate
from labsheet.llm import ExtractedRow, ExtractionOutput, ModelInput, PassConfig, PassResult
from labsheet.models import TruthDocument, Usage

ROOT = Path(__file__).resolve().parent.parent


class FakeExtractor:
    """Returns the ground truth as model output (optionally altered), and records every request."""

    def __init__(self, truth: TruthDocument | None = None, alter=None, fail: set[str] | None = None):
        self.truth = truth
        self.alter = alter  # callable(pass_name, rows) -> rows
        self.fail = fail or set()
        self.requests: list[ModelInput] = []

    def extract(self, inp: ModelInput, p: PassConfig) -> PassResult:
        self.requests.append(inp)
        if p.name in self.fail:
            return PassResult(None, [Usage(model=p.model)], "output failed schema validation")
        rows = [
            ExtractedRow(raw_name=m.raw_name, value_raw=m.value_raw, value=m.value, unit_raw=m.unit_raw,
                         ref_raw=m.ref_raw, lab_flag=m.lab_flag, page=1)
            for m in (self.truth.measurements if self.truth else [])
        ]
        if self.alter:
            rows = self.alter(p.name, rows)
        out = ExtractionOutput(lab_name=self.truth.lab_name if self.truth else None,
                               collected_at=self.truth.collected_at if self.truth else None, rows=rows)
        return PassResult(out, [Usage(model=p.model, input_tokens=1000, output_tokens=500, cost_pln=0.01)])


PASSES = [PassConfig("primary", "fake-model-a", "primary"), PassConfig("secondary", "fake-model-b", "alternate")]


@pytest.fixture(scope="session")
def synthetic(tmp_path_factory):
    out = tmp_path_factory.mktemp("synthetic")
    truths = generate(out, n=24, seed=11)
    return out, {t.id: t for t in truths}


@pytest.fixture
def cfg(tmp_path):
    c = load_config(ROOT / "config.yaml")
    c["paths"] = {**c["paths"], "work_dir": str(tmp_path / "work"), "reports_dir": str(tmp_path / "reports"),
                  "audit_log": str(tmp_path / "audit.jsonl")}
    c["pricing_usd_per_mtok"]["fake-model-a"] = {"input": 1.0, "output": 1.0}
    c["pricing_usd_per_mtok"]["fake-model-b"] = {"input": 1.0, "output": 1.0}
    return c
