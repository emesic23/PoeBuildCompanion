"""Craft planner web page: an APIRouter (``/craft`` and ``/api/craft/*``) that any FastAPI app can mount.

Standalone: ``poecraft-craft`` then open http://127.0.0.1:8766/craft.
To add it to another app: ``app.include_router(poecraft.craftweb.create_router())``.
"""
from __future__ import annotations

import argparse
import os
import threading
import traceback
import uuid
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from .. import pob
from ..gamedata import GameData, default_cache_dir, load_gamedata
from ..itemtext import parse_item_text
from ..planner import plan_item
from ..prices import load_snapshot

STATIC = Path(__file__).with_name("static")


class ItemsReq(BaseModel):
    build: str


class PlanReq(BaseModel):
    build: str | None = None  # a build already sent to /api/craft/items (its id) or a new code/link
    itemId: str | None = None  # PoB item id within that build
    itemText: str | None = None  # or item text pasted from PoB or the game (Ctrl+C)
    slack: int = 0
    allowMissing: int = 0
    basePrice: float | None = None


class _State:
    def __init__(self, league: str | None, prices: str | None):
        self.league = league
        self.prices = prices
        self.lock = threading.Lock()
        self.data: GameData | None = None
        self.builds: dict[str, pob.Build] = {}
        self.jobs: dict[str, dict] = {}

    def gamedata(self) -> GameData:
        with self.lock:
            if self.data is None:
                self.data = load_gamedata()
            return self.data

    def snapshot(self) -> dict:
        # load_snapshot caches poe.ninja for 15 minutes on disk.
        return load_snapshot(Path(self.prices) if self.prices else None, self.league, default_cache_dir())


def _build_items(build: pob.Build) -> list[dict]:
    out = []
    for it in build.equipped:
        if it.rarity != "RARE":
            continue
        lines = [ln for ln in it.text.splitlines() if ln.strip()]
        out.append({"id": it.id, "slots": it.slots, "name": lines[1] if len(lines) > 1 else it.id,
                    "base": lines[2] if len(lines) > 2 else ""})
    return out


def create_router(league: str | None = None, prices: str | None = None) -> APIRouter:
    """league: trade league (default: the price snapshot's). prices: a saved snapshot JSON instead of poe.ninja."""
    router = APIRouter()
    state = _State(league, prices)
    run_lock = threading.Lock()  # one solve at a time; each can use a lot of memory

    @router.get("/craft")
    def page():
        return FileResponse(STATIC / "craft.html")

    @router.post("/api/craft/items")
    def items(req: ItemsReq):
        try:
            build = pob.parse_build(pob.load_build_xml(req.build))
        except Exception as exc:
            raise HTTPException(400, f"Couldn't read that build: {exc}")
        bid = uuid.uuid4().hex[:12]
        state.builds[bid] = build
        return {"build": bid, "summary": build.summary, "items": _build_items(build)}

    @router.post("/api/craft/plan")
    def plan(req: PlanReq):
        text = req.itemText
        if not text:
            build = state.builds.get(req.build or "")
            if build is None and req.build:
                try:
                    build = pob.parse_build(pob.load_build_xml(req.build))
                except Exception as exc:
                    raise HTTPException(400, f"Couldn't read that build: {exc}")
            if build is None or req.itemId not in build.items:
                raise HTTPException(400, "Pick an item from a loaded build, or paste item text.")
            text = build.items[req.itemId].text
        job_id = uuid.uuid4().hex[:12]
        job = {"status": "running", "progress": "Waiting for another plan to finish", "report": None, "error": None}
        state.jobs[job_id] = job

        def run():
            try:
                with run_lock:
                    job["progress"] = "Loading game data"
                    data = state.gamedata()
                    item = parse_item_text(text, data)
                    job["progress"] = "Loading prices"
                    snap = state.snapshot()
                    rep = plan_item(item, data, snap, league=state.league, slack=max(0, req.slack),
                                    allow_missing=max(0, req.allowMissing), base_price=req.basePrice,
                                    progress=lambda m: job.__setitem__("progress", m))
                job["report"] = rep.to_dict()
                job["status"] = "done"
            except Exception as exc:
                traceback.print_exc()
                job["error"] = str(exc)
                job["status"] = "error"

        threading.Thread(target=run, daemon=True).start()
        return {"job": job_id}

    @router.get("/api/craft/jobs/{job_id}")
    def job(job_id: str):
        if job_id not in state.jobs:
            raise HTTPException(404, "no such job")
        return state.jobs[job_id]

    return router


def main(argv: list[str] | None = None) -> None:
    import uvicorn
    from fastapi import FastAPI
    from fastapi.responses import RedirectResponse

    ap = argparse.ArgumentParser(description="Run the craft planner web page.")
    ap.add_argument("--league", default=os.environ.get("POECRAFT_LEAGUE"))
    ap.add_argument("--prices", default=os.environ.get("POECRAFT_PRICES_SNAPSHOT"),
                    help="use a saved price snapshot (poecraft prices --out ...) instead of fetching poe.ninja")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8766)
    args = ap.parse_args(argv)
    app = FastAPI(title="PoE craft planner")
    app.include_router(create_router(args.league, args.prices))

    @app.get("/")
    def root():
        return RedirectResponse("/craft")

    print(f"Craft planner on http://{args.host}:{args.port}/craft")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
