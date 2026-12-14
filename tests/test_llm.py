import json
from types import SimpleNamespace

import pytest

from labsheet.llm import (EXTRACTION_SCHEMA, Budget, BudgetExceeded, ClaudeExtractor, ModelInput, PassConfig,
                          cost_pln, passes_from_config)

GOOD = {"lab_name": "Lab", "collected_at": "2026-01-02", "rows": [
    {"raw_name": "TSH", "value_raw": "1,52", "value": 1.52, "unit_raw": "µIU/ml", "ref_raw": "0,27-4,2",
     "lab_flag": None, "page": 1}]}


def response(text: str, stop="end_turn", inp=1000, out=500):
    return SimpleNamespace(
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)],
        stop_reason=stop, usage=SimpleNamespace(input_tokens=inp, output_tokens=out), _request_id="req_test",
    )


class FakeClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []
        self.messages = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return self.responses.pop(0)


P = PassConfig("primary", "claude-opus-5-5", "primary", "low")


def make(cfg, *responses, budget=None, cache_dir=None):
    client = FakeClient(*responses)
    return ClaudeExtractor(cfg, budget or Budget(100, 100.0), cache_dir=cache_dir, client=client), client


def test_valid_output_is_parsed_and_costed(cfg):
    ex, client = make(cfg, response(json.dumps(GOOD)))
    r = ex.extract(ModelInput(text="Glukoza 5,2"), P)
    assert r.error is None and r.output.rows[0].value_raw == "1,52"
    expected = (1000 * 4 + 500 * 20) / 1e6 * cfg["usd_to_pln"]
    assert r.usage[0].cost_pln == pytest.approx(expected)
    call = client.calls[0]
    assert "tools" not in call  # the model gets no tools at all
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": EXTRACTION_SCHEMA}
    assert call["model"] == "claude-opus-5-5"
    assert "<document>\nGlukoza 5,2\n</document>" in call["messages"][0]["content"][-1]["text"]


def test_invalid_output_is_retried_once(cfg):
    ex, client = make(cfg, response("{not json"), response(json.dumps(GOOD)))
    r = ex.extract(ModelInput(text="x"), P)
    assert r.error is None and len(client.calls) == 2 and len(r.usage) == 2


def test_second_invalid_output_fails_the_pass(cfg):
    bad = dict(GOOD, rows=[{"raw_name": "TSH"}])
    ex, client = make(cfg, response(json.dumps(bad)), response("[]"))
    r = ex.extract(ModelInput(text="x"), P)
    assert r.output is None and r.error == "output failed schema validation" and len(client.calls) == 2


def test_refusal_is_reported(cfg):
    ex, _ = make(cfg, response("", stop="refusal"), response("", stop="refusal"))
    r = ex.extract(ModelInput(text="x"), P)
    assert r.output is None and r.error == "model refused"


def test_images_are_sent_before_text(cfg):
    ex, client = make(cfg, response(json.dumps(GOOD)))
    ex.extract(ModelInput(text="ocr", images=[b"\xff\xd8\xffjpeg"]), P)
    content = client.calls[0]["messages"][0]["content"]
    assert content[0]["type"] == "image" and content[0]["source"]["media_type"] == "image/jpeg"
    assert content[1]["type"] == "text"


def test_budget_stops_the_run(cfg):
    budget = Budget(max_calls=1, max_pln=100.0)
    ex, _ = make(cfg, response(json.dumps(GOOD)), response(json.dumps(GOOD)), budget=budget)
    ex.extract(ModelInput(text="a"), P)
    with pytest.raises(BudgetExceeded, match="call limit"):
        ex.extract(ModelInput(text="b"), P)


def test_cost_budget_uses_last_call_estimate():
    b = Budget(max_calls=100, max_pln=1.0)
    b.record("m", 0.6)
    with pytest.raises(BudgetExceeded, match="Cost limit"):
        b.check("m")
    b.check("other-model")  # no estimate yet for this model


def test_cache_avoids_second_call(cfg, tmp_path):
    ex, client = make(cfg, response(json.dumps(GOOD)), cache_dir=tmp_path)
    r1 = ex.extract(ModelInput(text="same"), P)
    r2 = ex.extract(ModelInput(text="same"), P)
    assert len(client.calls) == 1
    assert r2.output == r1.output and r2.usage[0].cached and r2.usage[0].cost_pln == r1.usage[0].cost_pln


def test_cost_formula_matches_config(cfg):
    u = SimpleNamespace(input_tokens=1_000_000, output_tokens=1_000_000)
    assert cost_pln(cfg, "claude-sonnet-5-5", u) == pytest.approx((2 + 10) * cfg["usd_to_pln"])


def test_named_configs(cfg):
    assert [p.model for p in passes_from_config(cfg, "sonnet_haiku")] == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    default = passes_from_config(cfg)
    assert default[0].model != default[1].model  # DISAGREE compares independent models
    with pytest.raises(KeyError):
        passes_from_config(cfg, "nope")
