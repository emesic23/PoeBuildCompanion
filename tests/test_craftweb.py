"""The craft page's API, on the test price snapshot (needs fastapi; downloads PoB data on first run)."""
import time
from pathlib import Path

import pytest

fastapi = pytest.importorskip("fastapi")
from fastapi import FastAPI
from fastapi.testclient import TestClient

from poecraft.craftweb import create_router

FIX = Path(__file__).parent / "fixtures"


def test_plan_pasted_item():
    app = FastAPI()
    app.include_router(create_router("Covens", str(FIX / "prices_covens_2026-12-03.json")))
    c = TestClient(app)
    assert c.get("/craft").status_code == 200
    job = c.post("/api/craft/plan", json={"itemText": (FIX / "shaper_shield.txt").read_text(),
                                          "slack": 1, "allowMissing": 1}).json()["job"]
    for _ in range(600):
        j = c.get(f"/api/craft/jobs/{job}").json()
        if j["status"] != "running":
            break
        time.sleep(0.5)
    assert j["status"] == "done", j
    r = j["report"]
    assert r["plan"]["expectedCost"] > 0 and r["requirements"] and r["tradeLink"].startswith("https://")
