"""Append-only audit log of human decisions (`audit.jsonl`).

Each entry stores who/when/what (old -> new) and the SHA-256 of the previous entry, so editing or
deleting a line in the middle of the history breaks the chain (`labsheet audit verify`).
"""

import getpass
import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

GENESIS = "0" * 64
_lock = threading.Lock()


def _digest(entry: dict) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _last_hash(path: Path) -> str:
    if not path.exists() or path.stat().st_size == 0:
        return GENESIS
    with open(path, "rb") as f:
        f.seek(0, 2)
        size = f.tell()
        f.seek(max(0, size - 65536))
        tail = f.read().decode("utf-8").strip().splitlines()
    return json.loads(tail[-1])["hash"]


def append(path: Path, action: str, doc_id: str, index: int | None, raw_name: str | None,
           old: dict | None, new: dict | None, extra: dict | None = None) -> dict:
    with _lock:
        entry = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "user": getpass.getuser(),
            "action": action,
            "doc_id": doc_id,
            "index": index,
            "raw_name": raw_name,
            "old": old,
            "new": new,
            **(extra or {}),
            "prev": _last_hash(path),
        }
        entry["hash"] = _digest(entry)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:  # append only
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry


def verify(path: Path) -> tuple[bool, str]:
    """Check the hash chain. Returns (ok, message)."""
    if not path.exists():
        return True, "No audit log yet."
    prev = GENESIS
    n = 0
    with open(path, encoding="utf-8") as f:
        for n, line in enumerate(f, start=1):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                return False, f"Line {n} is not valid JSON."
            if entry.get("prev") != prev:
                return False, f"Line {n}: chain broken (previous entry changed or removed)."
            if _digest(entry) != entry.get("hash"):
                return False, f"Line {n}: entry was modified after it was written."
            prev = entry["hash"]
    return True, f"Audit log intact: {n} entries."
