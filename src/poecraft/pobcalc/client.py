"""Talk to the headless Path of Building worker process."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from typing import Any


class PobError(RuntimeError):
    pass


class PobCalc:
    """One Path of Building instance in a child process. Calls are serialised with a lock."""

    def __init__(self, *, engine_ref: str | None = None, stderr=None):
        env = dict(os.environ)
        if engine_ref:
            env["POECRAFT_POB_ENGINE_REF"] = engine_ref
        self._proc = subprocess.Popen(
            [sys.executable, "-m", "poecraft.pobcalc.worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=stderr if stderr is not None else subprocess.DEVNULL,
            text=True, encoding="utf-8", bufsize=1, env=env,
        )
        self._lock = threading.Lock()
        self._read()  # "ready" (or a startup error)

    def _read(self) -> Any:
        line = self._proc.stdout.readline()
        if not line:
            raise PobError(f"PoB worker exited (code {self._proc.poll()})")
        msg = json.loads(line)
        if not msg.get("ok"):
            raise PobError(msg.get("error", "unknown error"))
        return msg.get("result")

    def call(self, op: str, **args: Any) -> Any:
        with self._lock:
            self._proc.stdin.write(json.dumps({"op": op, "args": args}) + "\n")
            self._proc.stdin.flush()
            return self._read()

    # Convenience wrappers -------------------------------------------------
    def load(self, xml: str, name: str = "advisor") -> dict:
        return self.call("load", xml=xml, name=name)

    def set_loadout(self, loadout: str) -> dict:
        return self.call("setLoadout", loadout=loadout)

    def info(self) -> dict:
        return self.call("info")

    def passives(self, max_dist: int = 3, refunds: bool = True, max_refund_points: int = 3) -> dict:
        return self.call("passives", maxDist=max_dist, refunds=refunds, maxRefundPoints=max_refund_points)

    def gems(self, groups: list[int] | None = None, max_groups: int = 3, all_slots: bool = False) -> dict:
        args: dict[str, Any] = {"maxGroups": max_groups, "allSlots": all_slots}
        if groups:
            args["groups"] = groups
        return self.call("gems", **args)

    def tree_combos(self, combos: list[dict]) -> dict:
        """Each combo is {"add": [node ids], "remove": [node ids]}."""
        return self.call("treeCombos", combos=combos)

    def uniques(self, names: list[str]) -> dict:
        return self.call("uniques", uniques=[{"name": n} for n in names])

    def close(self) -> None:
        if self._proc.poll() is None:
            self._proc.stdin.close()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    def __enter__(self) -> "PobCalc":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()
