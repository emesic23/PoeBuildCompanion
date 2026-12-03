"""Local web page for the build advisor: ``poecraft-advisor`` then open http://127.0.0.1:8765."""
from __future__ import annotations

import argparse
import os
import threading
import traceback
import uuid
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from ..pob import load_build_xml
from ..pobcalc import PobCalc
from .engine import Advisor
from .goals import GOALS
from .prices import Prices, load_prices

STATIC = Path(__file__).with_name("static")


class LoadReq(BaseModel):
    build: str


class AdviseReq(BaseModel):
    goal: str = "dps"
    loadout: str | None = None
    include_uniques: bool = True


class State:
    def __init__(self, league: str, snapshot: str | None):
        self.league = league
        self.snapshot = snapshot
        self.lock = threading.Lock()
        self.advisor: Advisor | None = None
        self.prices_note = ""
        self.jobs: dict[str, dict] = {}

    def get_advisor(self) -> Advisor:
        with self.lock:
            if self.advisor is None:
                try:
                    prices = load_prices(self.league, snapshot=Path(self.snapshot) if self.snapshot else None)
                except Exception as exc:  # no network or poe.ninja down
                    prices = Prices.empty(self.league)
                    self.prices_note = f"Couldn't load prices from poe.ninja ({exc}); items to buy are skipped."
                self.advisor = Advisor(PobCalc(), prices)
            return self.advisor


def create_app(league: str = "Covens", snapshot: str | None = None) -> FastAPI:
    app = FastAPI(title="PoE build companion")
    state = State(league, snapshot)

    # Craft planner tab (/craft, /api/craft/*). It uses its own price snapshot format, so it fetches its own prices.
    from ..craftweb import create_router as craft_router

    app.include_router(craft_router(league, None))
    run_lock = threading.Lock()  # one PoB instance: one job at a time

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/api/goals")
    def goals():
        return [{"key": g.key, "label": g.label} for g in GOALS.values()]

    @app.post("/api/load")
    def load(req: LoadReq):
        try:
            xml = load_build_xml(req.build)
        except Exception as exc:
            raise HTTPException(400, f"Couldn't read that build: {exc}")
        adv = state.get_advisor()
        with run_lock:
            try:
                info = adv.load(xml)
            except Exception as exc:
                raise HTTPException(400, f"Path of Building couldn't load the build: {exc}")
        return {"info": info, "league": adv.prices.league, "pricesAsOf": adv.prices.fetched_utc,
                "pricesNote": state.prices_note}

    @app.post("/api/advise")
    def advise(req: AdviseReq):
        if req.goal not in GOALS:
            raise HTTPException(400, "unknown goal")
        adv = state.get_advisor()
        job_id = uuid.uuid4().hex[:12]
        job = {"status": "running", "progress": "Starting", "report": None, "error": None}
        state.jobs[job_id] = job

        def run():
            try:
                with run_lock:
                    rep = adv.advise(req.goal, loadout=req.loadout, include_uniques=req.include_uniques,
                                     progress=lambda m: job.__setitem__("progress", m))
                if state.prices_note:
                    rep.notes.append(state.prices_note)
                job["report"] = rep.to_dict()
                job["status"] = "done"
            except Exception as exc:
                traceback.print_exc()
                job["error"] = str(exc)
                job["status"] = "error"

        threading.Thread(target=run, daemon=True).start()
        return {"job": job_id}

    @app.get("/api/jobs/{job_id}")
    def job(job_id: str):
        if job_id not in state.jobs:
            raise HTTPException(404, "no such job")
        return state.jobs[job_id]

    return app


def main(argv: list[str] | None = None) -> None:
    import uvicorn

    ap = argparse.ArgumentParser(description="Run the build advisor web page.")
    ap.add_argument("--league", default=os.environ.get("POECRAFT_LEAGUE", "Covens"))
    ap.add_argument("--prices-snapshot", default=os.environ.get("POECRAFT_PRICES_SNAPSHOT"),
                    help="use a saved poe.ninja snapshot instead of fetching live prices")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args(argv)
    print(f"Build advisor on http://{args.host}:{args.port}  (league: {args.league})")
    uvicorn.run(create_app(args.league, args.prices_snapshot), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
