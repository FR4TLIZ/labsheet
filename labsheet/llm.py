"""Model calls: structured extraction with Claude, cost accounting, budget and a local cache.

The model gets no tools: it can only return one JSON object that matches EXTRACTION_SCHEMA.
The output is validated with Pydantic; on a validation error the call is retried once, and if it
fails again the pass is reported as failed (the document is then flagged for review).
"""

import base64
import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ValidationError

from labsheet.models import Usage
from labsheet.prompts import PROMPTS, USER_IMAGE, USER_TEXT

log = logging.getLogger("labsheet.llm")


class ExtractedRow(BaseModel):
    raw_name: str
    value_raw: str | None
    value: float | None
    unit_raw: str | None
    ref_raw: str | None
    lab_flag: Literal["H", "L"] | None
    page: int


class ExtractionOutput(BaseModel):
    lab_name: str | None
    collected_at: str | None
    rows: list[ExtractedRow]


def _nullable(t: dict) -> dict:
    return {"anyOf": [t, {"type": "null"}]}


EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "lab_name": _nullable({"type": "string"}),
        "collected_at": _nullable({"type": "string"}),
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "raw_name": {"type": "string"},
                    "value_raw": _nullable({"type": "string"}),
                    "value": _nullable({"type": "number"}),
                    "unit_raw": _nullable({"type": "string"}),
                    "ref_raw": _nullable({"type": "string"}),
                    "lab_flag": _nullable({"type": "string", "enum": ["H", "L"]}),
                    "page": {"type": "integer"},
                },
                "required": ["raw_name", "value_raw", "value", "unit_raw", "ref_raw", "lab_flag", "page"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["lab_name", "collected_at", "rows"],
    "additionalProperties": False,
}


@dataclass
class ModelInput:
    """Exactly what leaves the machine: masked text and (for scans/photos) masked page images."""

    text: str
    images: list[bytes] = field(default_factory=list)  # JPEG bytes

    @property
    def kind(self) -> str:
        return "image+ocr" if self.images else "text"


@dataclass
class PassConfig:
    name: str
    model: str
    prompt: str
    effort: str = "low"


@dataclass
class PassResult:
    output: ExtractionOutput | None
    usage: list[Usage]
    error: str | None = None
    seconds: float = 0.0


class BudgetExceeded(Exception):
    pass


class FatalAPIError(Exception):
    """Errors that will not go away by retrying another document (credentials, unknown model)."""


class Budget:
    """Limits on API calls and spend for one run. Thread-safe: calls in flight reserve their
    estimated cost, so parallel workers cannot overshoot the limit by more than one estimate each."""

    def __init__(self, max_calls: int, max_pln: float):
        self.max_calls = max_calls
        self.max_pln = max_pln
        self.calls = 0
        self.spent_pln = 0.0
        self._reserved = 0.0
        self._in_flight = 0
        self._last_cost: dict[str, float] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_config(cls, cfg: dict) -> "Budget":
        lim = cfg.get("limits", {})
        return cls(int(lim.get("max_api_calls", 300)), float(lim.get("max_cost_pln", 20.0)))

    def check(self, model: str) -> float:
        """Reserve one call; raises BudgetExceeded if it would break a limit. Returns the reservation."""
        with self._lock:
            estimate = self._last_cost.get(model, 0.0)
            if self.calls + self._in_flight >= self.max_calls:
                raise BudgetExceeded(f"API call limit reached ({self.max_calls} calls).")
            if self.spent_pln + self._reserved + estimate > self.max_pln:
                raise BudgetExceeded(
                    f"Cost limit reached: spent {self.spent_pln:.2f} PLN of {self.max_pln:.2f} PLN "
                    f"(next call estimated at {estimate:.2f} PLN)."
                )
            self._reserved += estimate
            self._in_flight += 1
            return estimate

    def release(self, reservation: float) -> None:
        with self._lock:
            self._reserved -= reservation
            self._in_flight -= 1

    def record(self, model: str, cost_pln: float) -> None:
        with self._lock:
            self.calls += 1
            self.spent_pln += cost_pln
            self._last_cost[model] = max(cost_pln, self._last_cost.get(model, 0.0))


def cost_pln(cfg: dict, model: str, usage) -> float:
    prices = cfg["pricing_usd_per_mtok"][model]
    pin, pout = float(prices["input"]), float(prices["output"])
    cache_w = getattr(usage, "cache_creation_input_tokens", 0) or 0
    cache_r = getattr(usage, "cache_read_input_tokens", 0) or 0
    usd = (usage.input_tokens * pin + cache_w * pin * 1.25 + cache_r * pin * 0.1 + usage.output_tokens * pout) / 1e6
    return usd * float(cfg["usd_to_pln"])


class Extractor(Protocol):
    def extract(self, inp: ModelInput, p: PassConfig) -> PassResult: ...


class ClaudeExtractor:
    """Calls the Messages API with a JSON-schema output format. Authentication: SDK defaults."""

    def __init__(self, cfg: dict, budget: Budget, cache_dir: Path | None = None, client=None):
        import anthropic

        self.cfg = cfg
        self.budget = budget
        self.cache_dir = cache_dir
        self.client = client or anthropic.Anthropic(max_retries=3, timeout=300)

    def _cache_key(self, inp: ModelInput, p: PassConfig) -> str:
        h = hashlib.sha256()
        h.update(json.dumps([p.model, p.prompt, p.effort, PROMPTS[p.prompt], inp.text]).encode())
        for img in inp.images:
            h.update(hashlib.sha256(img).digest())
        return h.hexdigest()

    def _messages(self, inp: ModelInput) -> list[dict]:
        content: list[dict] = []
        for img in inp.images:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                                         "data": base64.standard_b64encode(img).decode()}})
        template = USER_IMAGE if inp.images else USER_TEXT
        content.append({"type": "text", "text": template.format(text=inp.text)})
        return [{"role": "user", "content": content}]

    def _call(self, inp: ModelInput, p: PassConfig) -> tuple[str | None, Usage, str | None]:
        import anthropic

        reservation = self.budget.check(p.model)
        messages = self._messages(inp)
        try:
            resp = self.client.messages.create(
                model=p.model,
                max_tokens=16000,
                system=PROMPTS[p.prompt],
                messages=messages,
                output_config={"effort": p.effort, "format": {"type": "json_schema", "schema": EXTRACTION_SCHEMA}},
            )
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError, anthropic.NotFoundError) as exc:
            raise FatalAPIError(f"{type(exc).__name__}: {exc.message}") from exc
        except anthropic.BadRequestError as exc:
            return None, Usage(model=p.model), f"bad request: {exc.message}"
        except anthropic.RateLimitError:
            return None, Usage(model=p.model), "rate limited after retries"
        except anthropic.APIStatusError as exc:
            return None, Usage(model=p.model), f"API error {exc.status_code}"
        except anthropic.APIConnectionError:
            return None, Usage(model=p.model), "connection error"
        finally:
            self.budget.release(reservation)
        cost = cost_pln(self.cfg, p.model, resp.usage)
        self.budget.record(p.model, cost)
        usage = Usage(model=p.model, input_tokens=resp.usage.input_tokens, output_tokens=resp.usage.output_tokens,
                      cost_pln=cost)
        log.info("model call model=%s stop=%s in=%d out=%d cost_pln=%.4f request_id=%s", p.model,
                 resp.stop_reason, resp.usage.input_tokens, resp.usage.output_tokens, cost, resp._request_id)
        if resp.stop_reason == "refusal":
            return None, usage, "model refused"
        if resp.stop_reason == "max_tokens":
            return None, usage, "output truncated (max_tokens)"
        text = next((b.text for b in resp.content if b.type == "text"), None)
        return text, usage, None

    def extract(self, inp: ModelInput, p: PassConfig) -> PassResult:
        t0 = time.monotonic()
        key = self._cache_key(inp, p)
        cache_file = self.cache_dir / f"{key}.json" if self.cache_dir else None
        if cache_file and cache_file.exists():
            cached = json.loads(cache_file.read_text(encoding="utf-8"))
            usage = [Usage(**{**u, "cached": True}) for u in cached["usage"]]
            return PassResult(ExtractionOutput.model_validate(cached["output"]), usage, None, cached["seconds"])
        usages: list[Usage] = []
        error = None
        for _attempt in range(2):  # one retry on a validation error
            text, usage, error = self._call(inp, p)
            usages.append(usage)
            if error:
                if error.startswith(("bad request", "connection", "rate", "API error")):
                    break
                continue
            try:
                output = ExtractionOutput.model_validate(json.loads(text or ""))
            except (json.JSONDecodeError, ValidationError):
                error = "output failed schema validation"
                continue
            seconds = time.monotonic() - t0
            if cache_file:
                cache_file.parent.mkdir(parents=True, exist_ok=True)
                cache_file.write_text(json.dumps({"output": output.model_dump(), "seconds": seconds,
                                                  "usage": [u.model_dump() for u in usages]}), encoding="utf-8")
            return PassResult(output, usages, None, seconds)
        return PassResult(None, usages, error, time.monotonic() - t0)


def passes_from_config(cfg: dict, config_name: str | None = None) -> list[PassConfig]:
    """Extraction passes for the default config or a named entry of `extraction.configs`."""
    ext = cfg["extraction"]
    if config_name is None:
        config_name = ext.get("default")
    configs = ext.get("configs", {})
    if config_name not in configs:
        raise KeyError(f"Unknown extraction config '{config_name}'. Known: {', '.join(configs)}")
    return [PassConfig(name=p["name"], model=p["model"], prompt=p["prompt"], effort=p.get("effort", "low"))
            for p in configs[config_name]["passes"]]
