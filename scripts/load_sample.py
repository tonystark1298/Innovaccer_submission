"""Load the bundled sample export into a running instance.

Usage:
    python scripts/load_sample.py [BASE_URL] [TOKEN]

Defaults to http://localhost:8000 and the dev token. Safe to run repeatedly
(ingest is idempotent).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000"
TOKEN = sys.argv[2] if len(sys.argv) > 2 else "quillon-dev-token"
SAMPLE = Path(__file__).resolve().parent.parent / "sample_data"


def _load(name: str) -> dict:
    return json.loads((SAMPLE / name).read_text())


def main() -> None:
    payload = {
        "member_pages": [_load("members_page_1.json"), _load("members_page_2.json")],
        "claims": _load("recent_claims.json"),
        "source": "sample_data",
    }
    resp = httpx.post(
        f"{BASE}/ingest",
        json=payload,
        headers={"Authorization": f"Bearer {TOKEN}"},
        timeout=30,
    )
    resp.raise_for_status()
    print(json.dumps(resp.json(), indent=2))


if __name__ == "__main__":
    main()
