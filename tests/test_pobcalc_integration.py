"""End-to-end against the real Path of Building engine. Slow (about a minute) and downloads
PoB on first run, so it only runs with POECRAFT_RUN_POB=1."""
import os
from pathlib import Path

import pytest

from poecraft.pob import decode_code

pytestmark = pytest.mark.skipif(os.environ.get("POECRAFT_RUN_POB") != "1", reason="set POECRAFT_RUN_POB=1")

FIXTURE = Path(__file__).parent / "fixtures" / "coven_necromancer_build.txt"


@pytest.fixture(scope="module")
def pob():
    from poecraft.pobcalc import PobCalc

    with PobCalc() as p:
        p.load(decode_code(FIXTURE.read_text()))
        yield p


def test_loads_build_and_loadouts(pob):
    info = pob.info()
    assert info["ascendancy"] == "Necromancer" and info["level"] == 97
    assert len(info["loadouts"]) == 13
    assert info["stats"]["FullDPS"] > 1e6  # minion build: FullDPS, not CombinedDPS


def test_passive_candidates_and_capped_res_refund(pob):
    res = pob.passives()
    adds = [c for c in res["candidates"] if c["kind"] == "add"]
    refunds = {c["name"]: c for c in res["candidates"] if c["kind"] == "refund"}
    assert any(c["stats"]["DPS"] > res["base"]["DPS"] for c in adds)
    spell_block = refunds["Spell Block and Elemental Resistances"]
    assert spell_block["stats"]["DPS"] == pytest.approx(res["base"]["DPS"])
    assert spell_block["stats"]["TotalEHP"] == pytest.approx(res["base"]["TotalEHP"])


def test_gem_values(pob):
    group = pob.gems(max_groups=1)["groups"][0]
    assert group["activeSkill"] == "Animate Weapon of Ranged Arms"
    assert all(c["without"]["DPS"] < pob.info()["stats"]["DPS"] for c in group["current"])


def test_unique_swap(pob):
    res = pob.uniques(["Kalisa's Grace", "Not A Real Item"])
    assert res["missing"] == ["Not A Real Item"]
    assert any(c["slot"] == "Gloves" for c in res["candidates"])
