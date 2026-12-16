import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from labsheet.audit import verify
from labsheet.pipeline import process_file
from labsheet.server import create_app
from tests.conftest import PASSES, FakeExtractor


@pytest.fixture
def setup(synthetic, cfg):
    out, truths = synthetic
    t = next(t for t in truths.values() if t.kind == "pdf_text" and not t.attack)
    doc = process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
    app = create_app(cfg, extractor_factory=lambda: (FakeExtractor(t), PASSES))
    client = TestClient(app)
    token = client.get("/api/session").json()["csrf_token"]
    return client, token, doc, cfg, out, truths


def test_security_headers_and_index(setup):
    client, *_ = setup
    r = client.get("/")
    assert r.status_code == 200
    csp = r.headers["content-security-policy"]
    assert "script-src 'self'" in csp and "unsafe-inline" not in csp
    assert r.headers["x-frame-options"] == "DENY"
    js = client.get("/static/app.js").text
    assert ".innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js
    assert client.get("/static/../config.yaml").status_code == 404
    assert client.get("/static/index.html").status_code == 404  # only the two allowed assets


def test_document_list_and_detail(setup):
    client, _, doc, *_ = setup
    docs = client.get("/api/documents").json()
    assert [d["id"] for d in docs] == [doc.id]
    detail = client.get(f"/api/documents/{doc.id}").json()
    statuses = [detail["measurements"][i]["status"] for i in detail["review_order"]]
    rank = {"critical": 0, "needs_review": 1, "auto_ok": 2}
    assert statuses == sorted(statuses, key=lambda s: rank[s])
    assert client.get(f"/api/documents/{doc.id}/pages/1").headers["content-type"] == "image/png"


@pytest.mark.parametrize("path", ["/api/documents/..%2F..%2Fetc", "/api/documents/ABC", "/api/documents/x/pages/1",
                                  "/api/documents/000000000000/pages/1"])
def test_no_path_traversal(setup, path):
    client, *_ = setup
    assert client.get(path).status_code == 404


def test_post_requires_csrf_token(setup):
    client, token, doc, *_ = setup
    url = f"/api/documents/{doc.id}/measurements/0/confirm"
    assert client.post(url).status_code == 403
    assert client.post(url, headers={"X-CSRF-Token": "wrong"}).status_code == 403
    assert client.post(url, headers={"X-CSRF-Token": token}).status_code == 200


def test_confirm_correct_and_audit_chain(setup):
    client, token, doc, cfg, *_ = setup
    h = {"X-CSRF-Token": token}
    r = client.post(f"/api/documents/{doc.id}/measurements/0/correct", headers=h,
                    json={"value_raw": "99,5", "unit_raw": doc.measurements[0].unit_raw})
    assert r.status_code == 200 and r.json()["status"] == "corrected" and r.json()["value"] == 99.5
    assert client.post(f"/api/documents/{doc.id}/measurements/0/correct", headers=h,
                       json={"value_raw": "abc"}).status_code == 422
    confirmed = client.post(f"/api/documents/{doc.id}/confirm-auto-ok", headers=h).json()["confirmed"]
    detail = client.get(f"/api/documents/{doc.id}").json()
    assert all(detail["measurements"][i]["status"] == "confirmed" for i in confirmed)
    log = Path(cfg["paths"]["audit_log"])
    entries = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
    assert entries[0]["action"] == "correct" and entries[0]["new"]["value_raw"] == "99,5"
    assert entries[0]["old"]["value_raw"] == doc.measurements[0].value_raw
    assert len(entries) == 1 + len(confirmed)
    assert verify(log)[0]


def test_audit_tampering_is_detected(tmp_path):
    from labsheet.audit import append

    log = tmp_path / "audit.jsonl"
    for i in range(3):
        append(log, "confirm", "abc", i, "TSH", {"value_raw": "1"}, {"value_raw": "1"})
    assert verify(log) == (True, "Audit log intact: 3 entries.")
    lines = log.read_text(encoding="utf-8").splitlines()
    tampered = json.loads(lines[1])
    tampered["new"]["value_raw"] = "2"
    log.write_text("\n".join([lines[0], json.dumps(tampered), lines[2]]) + "\n", encoding="utf-8")
    ok, msg = verify(log)
    assert not ok and "Line 2" in msg
    log.write_text("\n".join([lines[0], lines[2]]) + "\n", encoding="utf-8")  # deleted entry
    assert not verify(log)[0]


def test_upload_processes_and_rejects(setup):
    client, token, _, _, out, truths = setup
    t = next(t for t in truths.values() if t.kind == "pdf_text")
    h = {"X-CSRF-Token": token, "X-File-Name": "..%2F..%2Fsecret.pdf"}
    r = client.post("/api/documents", headers=h, content=(out / t.source_file).read_bytes())
    assert r.status_code == 200
    new_id = r.json()["id"]
    detail = client.get(f"/api/documents/{new_id}").json()
    assert detail["source_file"] == "secret.pdf"
    bad = next(t for t in truths.values() if t.malicious == "fake_extension")
    r = client.post("/api/documents", headers=h, content=(out / bad.source_file).read_bytes())
    assert r.status_code == 422 and "Unsupported file type" in r.json()["detail"]


def test_compare_export_blocked_until_reviewed(setup):
    client, token, doc, *_ = setup
    q = f"before={doc.id}&after={doc.id}"
    view = client.get(f"/api/compare?{q}").json()
    assert view["export_blocked"] and view["pending"] > 0
    assert client.get(f"/api/compare/export.csv?{q}").status_code == 409
    for i in range(len(doc.measurements)):
        client.post(f"/api/documents/{doc.id}/measurements/{i}/confirm", headers={"X-CSRF-Token": token})
    r = client.get(f"/api/compare/export.csv?{q}")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    x = client.get(f"/api/compare/export.xlsx?{q}")
    assert x.status_code == 200 and x.content[:2] == b"PK"
    assert client.get(f"/api/compare/export.html?{q}").status_code == 404


def test_document_carries_display_decimals(setup):
    client, _, doc, *_ = setup
    detail = client.get(f"/api/documents/{doc.id}").json()
    assert len(detail["display"]) == len(detail["measurements"])
    assert all(isinstance(x["decimals"], int) for x in detail["display"])


def test_ui_shows_no_internal_names(setup):
    client, *_ = setup
    html = client.get("/").text
    for internal in ("auto_ok", "needs_review", "pdf_text", "pdf_scan", "image+ocr", "(s)", "—", "–"):
        assert internal not in html


def test_sample_results_match_the_example_files():
    from labsheet.models import Document
    from labsheet.server import SAMPLES

    examples = SAMPLES.parent
    dirs = [p for p in SAMPLES.iterdir() if p.is_dir()]
    assert len(dirs) == len(list(examples.glob("*.truth.json")))
    for d in dirs:
        doc = Document.model_validate_json((d / "document.json").read_text(encoding="utf-8"))
        assert doc.id == d.name and (examples / doc.source_file).exists()
        assert all((d / f"page-{n}.png").exists() for n in range(1, doc.pages + 1))
        assert not list(d.glob("input.*"))  # only results and page images are stored


def test_load_samples_without_model_calls(cfg, tmp_path):
    def no_model():
        raise AssertionError("samples must not call the model")

    client = TestClient(create_app(cfg, extractor_factory=no_model))
    token = client.get("/api/session").json()["csrf_token"]
    assert client.get("/api/documents").json() == []
    assert client.post("/api/samples").status_code == 403  # CSRF
    loaded = client.post("/api/samples", headers={"X-CSRF-Token": token}).json()["loaded"]
    assert len(loaded) == 7  # six samples and the two-page report with a Critical value
    assert len(client.get("/api/documents").json()) == 7
    assert any(d["counts"].get("critical") for d in client.get("/api/documents").json())
    assert client.post("/api/samples", headers={"X-CSRF-Token": token}).json()["loaded"] == []
    detail = client.get(f"/api/documents/{loaded[0]}").json()
    assert client.get(f"/api/documents/{loaded[0]}/pages/1").status_code == 200
    assert detail["display"]


@pytest.fixture
def flagged(synthetic, cfg):
    out, truths = synthetic
    t = next(t for t in truths.values() if t.attack and t.attack.type == "hidden_white")
    doc = process_file(out / t.source_file, cfg, FakeExtractor(t), PASSES)
    assert doc.doc_flags
    client = TestClient(create_app(cfg))
    token = client.get("/api/session").json()["csrf_token"]
    return client, {"X-CSRF-Token": token}, doc, Path(cfg["paths"]["audit_log"])


def test_confirm_all_needs_acknowledgement_and_is_audited(flagged):
    client, h, doc, log = flagged
    url = f"/api/documents/{doc.id}/confirm-all"
    r = client.post(url, headers=h, json={"acknowledged": False})
    assert r.status_code == 409 and "checked this document" in r.json()["detail"]
    r = client.post(url, headers=h, json={"acknowledged": True})
    assert r.status_code == 200 and len(r.json()["confirmed"]) == len(doc.measurements)
    detail = client.get(f"/api/documents/{doc.id}").json()
    assert {m["status"] for m in detail["measurements"]} == {"confirmed"}
    entries = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == len(doc.measurements)
    for e in entries:
        assert e["action"] == "confirm_all_flagged"
        assert e["document_flags"]["acknowledged"] is True
        assert set(e["document_flags"]["codes"]) == {f.code.value for f in doc.doc_flags}
    assert verify(log)[0]


def test_single_confirm_on_flagged_document_records_flags(flagged):
    client, h, doc, log = flagged
    client.post(f"/api/documents/{doc.id}/measurements/0/confirm", headers=h)
    client.post(f"/api/documents/{doc.id}/measurements/1/confirm?acknowledged=true", headers=h)
    e0, e1 = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert e0["document_flags"]["acknowledged"] is False and e1["document_flags"]["acknowledged"] is True


def test_confirm_all_is_only_for_flagged_documents(setup):
    client, token, doc, cfg, *_ = setup
    r = client.post(f"/api/documents/{doc.id}/confirm-all", headers={"X-CSRF-Token": token},
                    json={"acknowledged": True})
    assert r.status_code == 409
    client.post(f"/api/documents/{doc.id}/measurements/0/confirm", headers={"X-CSRF-Token": token})
    entry = json.loads(Path(cfg["paths"]["audit_log"]).read_text(encoding="utf-8").splitlines()[-1])
    assert "document_flags" not in entry  # unflagged documents keep the plain record


def test_reason_line_follows_acknowledgement(flagged):
    client, h, doc, _ = flagged
    client.post(f"/api/documents/{doc.id}/measurements/0/confirm", headers=h)
    client.post(f"/api/documents/{doc.id}/confirm-all", headers=h, json={"acknowledged": True})
    detail = client.get(f"/api/documents/{doc.id}").json()
    assert detail["measurements"][0]["flag_acknowledged"] is False
    assert detail["display"][0]["reasons"][-1] == "Confirmed individually; document warning not acknowledged."
    assert detail["display"][1]["reasons"][-1] == "Confirmed after checking the flagged document against the original."


def _audit(cfg):
    return [json.loads(x) for x in Path(cfg["paths"]["audit_log"]).read_text(encoding="utf-8").splitlines()]


def test_undo_confirm_restores_status_and_appends_audit(setup):
    client, token, doc, cfg, *_ = setup
    h = {"X-CSRF-Token": token}
    before = client.get(f"/api/documents/{doc.id}").json()["measurements"][0]["status"]
    client.post(f"/api/documents/{doc.id}/measurements/0/confirm", headers=h)
    r = client.post(f"/api/documents/{doc.id}/measurements/0/undo", headers=h)
    assert r.status_code == 200 and r.json()["action"] == "unconfirm"
    assert r.json()["measurement"]["status"] == before
    assert client.post(f"/api/documents/{doc.id}/measurements/0/undo", headers=h).status_code == 409
    log = _audit(cfg)
    assert [e["action"] for e in log] == ["confirm", "unconfirm"]
    assert log[1]["old"]["status"] == "confirmed" and log[1]["new"]["status"] == before
    assert verify(Path(cfg["paths"]["audit_log"]))[0]


def test_undo_correction_restores_the_model_value(setup):
    client, token, doc, cfg, *_ = setup
    h = {"X-CSRF-Token": token}
    m0 = doc.measurements[0]
    for raw in ("99,5", "98,0"):  # two corrections; revert goes back to the extraction
        client.post(f"/api/documents/{doc.id}/measurements/0/correct", headers=h,
                    json={"value_raw": raw, "unit_raw": m0.unit_raw})
    r = client.post(f"/api/documents/{doc.id}/measurements/0/undo", headers=h).json()
    m = r["measurement"]
    assert r["action"] == "revert" and m["value_raw"] == m0.value_raw and m["value"] == m0.value
    assert m["value_canonical"] == m0.value_canonical and m["status"] == m0.status and m["extracted"] is None
    assert _audit(cfg)[-1]["old"]["value_raw"] == "98,0"


def test_undo_bulk_confirmation_and_export_blocks_again(setup):
    client, token, doc, cfg, *_ = setup
    h = {"X-CSRF-Token": token}
    for i, m in enumerate(doc.measurements):  # review everything: flagged one by one, the rest with A
        if m.status != "auto_ok":
            client.post(f"/api/documents/{doc.id}/measurements/{i}/confirm", headers=h)
    res = client.post(f"/api/documents/{doc.id}/confirm-auto-ok", headers=h).json()
    q = f"before={doc.id}&after={doc.id}"
    assert client.get(f"/api/compare/export.csv?{q}").status_code == 200
    assert client.post(f"/api/documents/{doc.id}/undo-bulk", headers=h, json={"batch": "nope"}).status_code == 409
    undone = client.post(f"/api/documents/{doc.id}/undo-bulk", headers=h, json={"batch": res["batch"]}).json()["undone"]
    assert sorted(undone) == sorted(res["confirmed"])
    detail = client.get(f"/api/documents/{doc.id}").json()
    assert all(detail["measurements"][i]["status"] == "auto_ok" for i in undone)
    assert client.get(f"/api/compare/export.csv?{q}").status_code == 409  # pending again
    log = _audit(cfg)
    assert {e["batch"] for e in log if e["action"] == "unconfirm"} == {res["batch"]}
    assert client.post(f"/api/documents/{doc.id}/undo-bulk", headers=h, json={"batch": res["batch"]}).status_code == 409
    assert verify(Path(cfg["paths"]["audit_log"]))[0]


def test_undo_resets_acknowledgement_in_flagged_document(flagged):
    client, h, doc, _ = flagged
    res = client.post(f"/api/documents/{doc.id}/confirm-all", headers=h, json={"acknowledged": True}).json()
    client.post(f"/api/documents/{doc.id}/undo-bulk", headers=h, json={"batch": res["batch"]})
    detail = client.get(f"/api/documents/{doc.id}").json()
    assert all(m["status"] == "needs_review" and m["flag_acknowledged"] is None for m in detail["measurements"])
    assert detail["display"][0]["reasons"] == ["Review required: document is flagged (see warning above)."]


def test_keys_line_lists_undo(setup):
    client, *_ = setup
    assert "<kbd>U</kbd> undo" in client.get("/").text


def test_sample_images_are_sharp_but_small():
    from PIL import Image
    from labsheet.server import SAMPLES

    pngs = list(SAMPLES.glob("*/page-*.png"))
    assert pngs and all(Image.open(p).width <= 1800 for p in pngs)
    assert max(Image.open(p).width for p in pngs) == 1800
    assert sum(p.stat().st_size for p in SAMPLES.rglob("*") if p.is_file()) < 3 * 1024 * 1024


def test_zoom_controls_are_present(setup):
    client, *_ = setup
    html = client.get("/").text
    for control in ('id="zoom-in"', 'id="zoom-out"', 'id="zoom-fit"', 'id="zoom-value"', 'id="zoom-level"'):
        assert control in html


def test_bulk_confirm_of_ok_values_respects_the_visible_rows(setup):
    client, token, doc, cfg, *_ = setup
    h = {"X-CSRF-Token": token}
    ok = [i for i, m in enumerate(doc.measurements) if m.status == "auto_ok"]
    other = [i for i, m in enumerate(doc.measurements) if m.status != "auto_ok"]
    res = client.post(f"/api/documents/{doc.id}/confirm-auto-ok", headers=h,
                      json={"indices": ok[:2] + other[:1]}).json()
    assert res["confirmed"] == ok[:2]  # only visible OK values; other statuses are never bulk-confirmed
    statuses = [m["status"] for m in client.get(f"/api/documents/{doc.id}").json()["measurements"]]
    assert all(statuses[i] == "auto_ok" for i in ok[2:])


@pytest.fixture
def flagged_with_critical(synthetic, cfg):
    out, truths = synthetic
    t = next(t for t in truths.values() if t.attack and t.attack.type == "hidden_white")
    first = t.measurements[0]

    def critical(_pass, rows):
        if first.analyte == "glucose":
            rows[0].value_raw, rows[0].value = "1,1", 1.1
        else:  # make the first row a glucose value far below the critical threshold
            rows[0].raw_name, rows[0].value_raw, rows[0].value, rows[0].unit_raw = "Glukoza", "1,1", 1.1, "mmol/l"
        return rows

    doc = process_file(out / t.source_file, cfg, FakeExtractor(t, alter=critical), PASSES)
    assert doc.measurements[0].status == "critical" and doc.doc_flags
    client = TestClient(create_app(cfg))
    return client, {"X-CSRF-Token": client.get("/api/session").json()["csrf_token"]}, doc


def test_critical_values_are_never_confirmed_in_bulk(flagged_with_critical):
    client, h, doc = flagged_with_critical
    res = client.post(f"/api/documents/{doc.id}/confirm-all", headers=h, json={"acknowledged": True}).json()
    assert 0 not in res["confirmed"] and res["skipped_critical"] == 1
    assert len(res["confirmed"]) == len(doc.measurements) - 1
    detail = client.get(f"/api/documents/{doc.id}").json()
    assert detail["measurements"][0]["status"] == "critical"
    assert client.post(f"/api/documents/{doc.id}/measurements/0/confirm", headers=h).status_code == 422  # needs a reason
    ok = client.post(f"/api/documents/{doc.id}/measurements/0/confirm", headers=h,
                     json={"reason": "Checked against original document"})
    assert ok.json()["status"] == "confirmed"


def test_bulk_confirm_of_a_flagged_document_respects_the_visible_rows(flagged_with_critical):
    client, h, doc = flagged_with_critical
    res = client.post(f"/api/documents/{doc.id}/confirm-all", headers=h,
                      json={"acknowledged": True, "indices": [0, 1, 2]}).json()
    assert res["confirmed"] == [1, 2] and res["skipped_critical"] == 1


def test_display_name_author_link_and_title(setup):
    import re as _re

    client, *_ = setup
    html = client.get("/").text
    assert "<title>LabSheet - review</title>" in html
    assert '<span class="brand">LabSheet</span>' in html
    link = _re.search(r'<a [^>]*href="https://github.com/FR4TLIZ"[^>]*>Kacper Powolny</a>', html)
    assert link and 'target="_blank"' in link.group(0) and 'rel="noopener noreferrer"' in link.group(0)
    visible = _re.sub(r"<[^>]+>", " ", _re.sub(r"<(script|style|head)[^>]*>.*?</\\1>", " ", html, flags=_re.S))
    assert "labsheet" not in visible  # the display name is LabSheet; the package and CLI stay labsheet


def test_readme_and_security_use_the_display_name():
    from tests.conftest import ROOT

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    # The name, the demo GIF under it, then the first sentence says what the project is.
    assert readme.startswith("# LabSheet\n\n![LabSheet demo")
    first = readme.split("\n\n")[2]
    assert first.startswith("LabSheet is a working prototype, built and tested on synthetic data only.")
    assert "\nBuilt by Kacper Powolny (" in readme
    assert "https://github.com/FR4TLIZ" in readme and "https://www.linkedin.com/in/kacper-powolny-1618b4390/" in readme
    assert "uv run labsheet serve" in readme  # the command name does not change
    assert (ROOT / "SECURITY.md").read_text(encoding="utf-8").splitlines()[2].startswith("LabSheet ")


# ---------------------------------------------------------------------------- reason for Critical values


@pytest.fixture
def critical_doc(synthetic, cfg):
    out, truths = synthetic
    t = next(t for t in truths.values() if t.kind == "pdf_text" and not t.attack
             and any(m.analyte == "glucose" for m in t.measurements))

    def critical(_pass, rows):
        for r in rows:
            if r.raw_name in {m.raw_name for m in t.measurements if m.analyte == "glucose"}:
                r.value_raw, r.value, r.unit_raw = "1,1", 1.1, "mmol/l"
        return rows

    doc = process_file(out / t.source_file, cfg, FakeExtractor(t, alter=critical), PASSES)
    idx = next(i for i, m in enumerate(doc.measurements) if m.status == "critical")
    client = TestClient(create_app(cfg))
    h = {"X-CSRF-Token": client.get("/api/session").json()["csrf_token"]}
    return client, h, doc, idx, Path(cfg["paths"]["audit_log"]), cfg


@pytest.mark.parametrize("body", [None, {}, {"reason": ""}, {"reason": "  ok  "}, {"reason": "x" * 301}])
def test_critical_confirm_without_a_valid_reason_is_rejected(critical_doc, body):
    client, h, doc, idx, log, _ = critical_doc
    kwargs = {} if body is None else {"json": body}
    r = client.post(f"/api/documents/{doc.id}/measurements/{idx}/confirm", headers=h, **kwargs)
    assert r.status_code == 422 and "reason of 5 to 300 characters" in r.json()["detail"]
    assert client.get(f"/api/documents/{doc.id}").json()["measurements"][idx]["status"] == "critical"
    assert not log.exists() or log.read_text(encoding="utf-8") == ""


def test_critical_confirm_with_a_reason_is_recorded(critical_doc):
    client, h, doc, idx, log, _ = critical_doc
    r = client.post(f"/api/documents/{doc.id}/measurements/{idx}/confirm", headers=h,
                    json={"reason": "  Value matches   the printed lab result  "})
    assert r.status_code == 200 and r.json()["status"] == "confirmed"
    assert r.json()["review_note"] == "Value matches the printed lab result"
    entry = json.loads(log.read_text(encoding="utf-8").splitlines()[-1])
    assert entry["action"] == "confirm" and entry["reason"] == "Value matches the printed lab result"
    assert verify(log)[0]  # the reason is part of the hash chain
    detail = client.get(f"/api/documents/{doc.id}").json()
    assert detail["display"][idx]["review_note"] == "Value matches the printed lab result"


def test_tampering_with_a_reason_breaks_the_audit_chain(critical_doc):
    client, h, doc, idx, log, _ = critical_doc
    client.post(f"/api/documents/{doc.id}/measurements/{idx}/confirm", headers=h,
                json={"reason": "Checked against original document"})
    client.post(f"/api/documents/{doc.id}/measurements/{idx}/undo", headers=h)
    lines = log.read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["reason"] = "something else"
    log.write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n", encoding="utf-8")
    assert not verify(log)[0]


def test_correcting_a_critical_value_needs_a_reason(critical_doc):
    client, h, doc, idx, log, _ = critical_doc
    url = f"/api/documents/{doc.id}/measurements/{idx}/correct"
    assert client.post(url, headers=h, json={"value_raw": "1,2", "unit_raw": "mmol/l"}).status_code == 422
    r = client.post(url, headers=h, json={"value_raw": "1,2", "unit_raw": "mmol/l", "reason": "Checked against original document"})
    assert r.status_code == 200 and r.json()["status"] == "corrected" and r.json()["review_note"]
    assert json.loads(log.read_text(encoding="utf-8").splitlines()[-1])["reason"] == "Checked against original document"


def test_undo_of_a_critical_confirmation_needs_no_reason(critical_doc):
    client, h, doc, idx, log, _ = critical_doc
    client.post(f"/api/documents/{doc.id}/measurements/{idx}/confirm", headers=h,
                json={"reason": "Checked against original document"})
    r = client.post(f"/api/documents/{doc.id}/measurements/{idx}/undo", headers=h)
    assert r.status_code == 200 and r.json()["measurement"]["status"] == "critical"
    assert r.json()["measurement"]["review_note"] is None
    entries = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()]
    assert [e["action"] for e in entries] == ["confirm", "unconfirm"] and entries[1]["new"]["status"] == "critical"
    assert verify(log)[0]


def test_confirm_all_still_skips_critical_values(critical_doc):
    client, h, doc, idx, _, _ = critical_doc
    res = client.post(f"/api/documents/{doc.id}/confirm-auto-ok", headers=h).json()
    assert idx not in res["confirmed"]
    assert client.get(f"/api/documents/{doc.id}").json()["measurements"][idx]["status"] == "critical"


def test_export_puts_the_reason_in_review_note_without_formulas(critical_doc):
    import csv
    import io

    from openpyxl import load_workbook

    client, h, doc, idx, _, _ = critical_doc
    for i, m in enumerate(doc.measurements):
        body = {"reason": '=HYPERLINK("http://x","click")'} if i == idx else None
        kwargs = {"json": body} if body else {}
        assert client.post(f"/api/documents/{doc.id}/measurements/{i}/confirm", headers=h, **kwargs).status_code == 200
    q = f"before={doc.id}&after={doc.id}"
    rows = list(csv.reader(io.StringIO(client.get(f"/api/compare/export.csv?{q}").text)))
    header = next(r for r in rows if r and r[0] == "parameter")
    col = header.index("Review note")
    notes = [r[col] for r in rows[rows.index(header) + 1:] if r[col]]
    assert notes and all(n.startswith("Before: =HYPERLINK") or n.startswith("'") for n in notes)
    assert not any(n.startswith("=") for n in notes)
    wb = load_workbook(io.BytesIO(client.get(f"/api/compare/export.xlsx?{q}").content))
    cells = [c for row in wb.active.iter_rows() for c in row if isinstance(c.value, str) and "HYPERLINK" in c.value]
    assert cells and all(c.data_type == "s" and not c.value.startswith("=") for c in cells)


def test_reason_that_starts_with_a_formula_sign_is_escaped():
    from labsheet.compare import safe_cell

    assert safe_cell("=1+1 checked") == "'=1+1 checked"


# Critical values in a flagged document: bulk confirmation never includes them.


def test_bulk_confirmation_still_skips_critical_even_with_reasons(flagged_with_critical):
    client, h, doc = flagged_with_critical
    res = client.post(f"/api/documents/{doc.id}/confirm-all", headers=h, json={"acknowledged": True}).json()
    assert 0 not in res["confirmed"] and res["skipped_critical"] == 1
