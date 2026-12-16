"""Tour sandbox: a throw-away copy of the sample results, used through the same endpoints and rules."""

import hashlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from labsheet import audit
from labsheet.server import SAMPLES, TOUR_SAMPLES, create_app

TOUR_SAMPLE = "Tour sample (scripted, no model)"


def snapshot(*roots: Path) -> dict[str, str]:
    """Every file under the roots with its SHA-256, to prove they did not change."""
    files = {}
    for root in roots:
        if root.is_file():
            files[str(root)] = hashlib.sha256(root.read_bytes()).hexdigest()
        elif root.is_dir():
            for p in sorted(root.rglob("*")):
                if p.is_file():
                    files[str(p)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return files


class NoModel:
    def __call__(self):
        raise AssertionError("the tour must never build an extractor (no model calls)")


@pytest.fixture
def tour(cfg):
    work = Path(cfg["paths"]["work_dir"])
    work.mkdir(parents=True, exist_ok=True)
    log = Path(cfg["paths"]["audit_log"])
    audit.append(log, "seed", "x", 0, "seed", None, None)  # the real audit log exists before the tour
    client = TestClient(create_app(cfg, extractor_factory=NoModel()))
    token = client.get("/api/session").json()["csrf_token"]
    return client, {"X-CSRF-Token": token}, work, log


def start(client, h) -> dict:
    r = client.post("/api/tour/start", headers=h)
    assert r.status_code == 200
    return {**h, "X-Tour-Session": r.json()["id"]}


def critical_of(client, th):
    docs = client.get("/api/documents", headers=th).json()
    for d in docs:
        full = client.get(f"/api/documents/{d['id']}", headers=th).json()
        for i, m in enumerate(full["measurements"]):
            if m["status"] == "critical":
                return d["id"], i
    raise AssertionError("the tour sample has a Critical value")


def test_start_needs_the_csrf_token(tour):
    client, _h, work, _log = tour
    assert client.post("/api/tour/start").status_code == 403
    assert not (work / "tour").exists()


def test_tour_sees_only_its_own_copy_of_the_samples(tour):
    client, h, work, log = tour
    before = snapshot(work, log)
    th = start(client, h)
    real = client.get("/api/documents").json()
    sandbox = client.get("/api/documents", headers=th).json()
    assert real == []  # the real work directory has no documents
    names = {d["source_file"] for d in sandbox}
    expected = {p.parent.name for p in SAMPLES.glob("*/document.json")} | {p.parent.name for p in TOUR_SAMPLES.glob("*/document.json")}
    assert {d["id"] for d in sandbox} == expected and TOUR_SAMPLE in names
    # The response never says where the copy is stored.
    r = client.post("/api/tour/start", headers=h)
    assert set(r.json()) == {"id"} and "/" not in r.json()["id"]
    assert client.get("/api/documents", headers=th).status_code == 409  # the second start replaced the first
    client.post("/api/tour/end", headers={**h, "X-Tour-Session": r.json()["id"]})
    assert snapshot(work, log) == before


def test_rules_are_the_same_in_the_sandbox_and_real_data_stays_untouched(tour):
    client, h, work, log = tour
    before = snapshot(work, log)
    th = start(client, h)
    doc_id, i = critical_of(client, th)
    url = f"/api/documents/{doc_id}/measurements/{i}/confirm"
    assert client.post(url, headers=th, json={}).status_code == 422  # Critical still needs a reason
    assert client.post(url, headers=th, json={"reason": "Checked against original document"}).status_code == 200
    m = client.get(f"/api/documents/{doc_id}", headers=th).json()["measurements"][i]
    assert m["status"] == "confirmed" and m["review_note"] == "Checked against original document"
    bulk = client.post(f"/api/documents/{doc_id}/confirm-auto-ok", headers=th)
    assert bulk.status_code == 200 and len(bulk.json()["confirmed"]) > 0
    root = next((work / "tour").iterdir())
    sandbox_log = root / "audit.jsonl"
    assert sandbox_log.is_file() and audit.verify(sandbox_log)[0]
    assert {k: v for k, v in snapshot(work, log).items() if "/tour/" not in k} == before
    client.post("/api/tour/end", headers=th)
    assert snapshot(work, log) == before and not (work / "tour").exists()


def test_end_removes_the_sandbox_and_the_old_session_is_refused(tour):
    client, h, work, _log = tour
    th = start(client, h)
    assert (work / "tour").is_dir()
    assert client.post("/api/tour/end", headers=th).json() == {"ended": True}
    assert not (work / "tour").exists()
    assert client.get("/api/documents", headers=th).status_code == 409
    assert client.post("/api/tour/end", headers=th).status_code == 200  # ending twice is harmless
    assert client.get("/api/documents", headers={"X-Tour-Session": "../../etc"}).status_code == 409


def test_page_images_come_from_the_sandbox(tour):
    client, h, _work, _log = tour
    th = start(client, h)
    doc = next(d for d in client.get("/api/documents", headers=th).json() if d["source_file"] == TOUR_SAMPLE)
    assert client.get(f"/api/documents/{doc['id']}/pages/2", headers=th).status_code == 200
    assert client.get(f"/api/documents/{doc['id']}/pages/2").status_code == 404  # not in the real work directory


def test_tour_never_uploads_or_loads_samples(tour):
    client, h, work, _log = tour
    th = start(client, h)
    r = client.post("/api/documents", headers={**th, "X-File-Name": "a.pdf"}, content=b"%PDF-1.4 test")
    assert r.status_code == 409  # refused before an extractor is built (NoModel would fail the test)
    assert client.post("/api/samples", headers=th).status_code == 409
    assert not any(p.name == "document.json" for p in work.glob("*/document.json"))


def test_leftover_sandboxes_are_removed_when_the_server_starts(cfg):
    work = Path(cfg["paths"]["work_dir"])
    old = work / "tour" / "0123456789abcdef"
    old.mkdir(parents=True)
    (old / "audit.jsonl").write_text("{}\n")
    create_app(cfg)
    assert not (work / "tour").exists()


def test_page_images_and_exports_name_the_sandbox_in_the_query(tour):
    client, h, _work, _log = tour
    th = start(client, h)
    doc = next(d for d in client.get("/api/documents", headers=th).json() if d["source_file"] == TOUR_SAMPLE)
    assert client.get(f"/api/documents/{doc['id']}/pages/1?tour={th['X-Tour-Session']}").status_code == 200
    assert client.get(f"/api/documents/{doc['id']}/pages/1?tour=0000000000000000").status_code == 409
    # A POST never takes the session from the query string: it goes to the real work directory,
    # where this document does not exist.
    assert client.post(f"/api/documents/{doc['id']}/confirm-auto-ok?tour={th['X-Tour-Session']}", headers=h).status_code == 404


def test_end_without_the_csrf_token_is_refused_and_keeps_the_sandbox(tour):
    client, h, work, _log = tour
    th = start(client, h)
    session = {"X-Tour-Session": th["X-Tour-Session"]}
    assert client.post("/api/tour/end", headers=session).status_code == 403
    assert client.post("/api/tour/end", headers={**session, "X-CSRF-Token": "wrong"}).status_code == 403
    assert (work / "tour").is_dir() and client.get("/api/documents", headers=th).status_code == 200
    assert client.post("/api/tour/end", headers=th).status_code == 200
    assert not (work / "tour").exists()


def test_the_tour_sample_is_never_part_of_the_evaluation(cfg):
    """labsheet eval reads only the *.truth.json files directly in its dataset folder, and the tour
    sample lives in data/examples/tour/ (its values come from a script, not from a model)."""
    from labsheet.generate import load_truths
    from tests.conftest import ROOT

    tour_truth = ROOT / "data" / "examples" / "tour" / "tour-two-pages.truth.json"
    assert tour_truth.is_file()
    for folder in (ROOT / cfg["paths"]["synthetic_dir"], ROOT / "data" / "examples"):
        assert all(t.source_file != "tour-two-pages.pdf" for t in load_truths(folder))
    import json

    doc = json.loads(next(TOUR_SAMPLES.glob("*/document.json")).read_text(encoding="utf-8"))
    assert doc["source_file"] == TOUR_SAMPLE
    assert {u["model"] for u in doc["usage"]} == {"ground-truth transcription, no model call"}
