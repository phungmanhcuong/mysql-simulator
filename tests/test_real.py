"""Every scenario is replayed on the simulator and compared with what a real MySQL 8.0 server answered."""
import copy

import pytest
import sqllab
from conftest import load, replay, scenario_files

# share of scenarios that must agree, per recording file (measured; raise when a fix raises it)
FLOORS = {"base.json": 0.92, "gemini_r1.json": 0.9, "features_0_2.json": 0.9, "more_0_2.json": 0.8, "gemini_r2a.json": 0.75,
          "gemini_r2b.json": 0.75,
          # the held-out file of 0.1.0 was corrected for 0.2.0; the one of 0.2.0 was scored once with the engine frozen:
          # its misses are listed in docs/limits.md, not fixed
          "holdout_a.json": 0.8, "holdout_b.json": 0.42,
          "fixes_0_2_1.json": 0.25}


@pytest.mark.parametrize("name", scenario_files())
def test_scenarios_agree_with_the_real_server(name):
    real = load("real", name)
    scenarios = {s["name"]: s for s in load("scenarios", name)}
    rows = [sqllab.compare(scenarios[r["name"]], r, replay(scenarios[r["name"]])) for r in real]
    failing = [r["name"] for r in rows if not r["agrees"]]
    share = 1 - len(failing) / len(rows)
    assert share >= FLOORS.get(name, 0.0), f"{len(failing)} of {len(rows)} scenarios differ from the real server: {failing[:8]}"
    steps = [s for r in rows for s in r["steps"]]
    floor = {"fixes_0_2_1.json": 0.78}.get(name, 0.85 if name.startswith("holdout") else 0.9)   # measured
    assert sum(s["outcome"] for s in steps) / len(steps) >= floor


def test_the_comparison_can_fail():
    """A recording with one changed value, row count or error code is reported as a difference."""
    real = load("real", "base.json")
    scenarios = {s["name"]: s for s in load("scenarios", "base.json")}
    total = caught = 0
    for r in real:
        for i, step in enumerate(r["steps"]):
            changed = copy.deepcopy(r)
            target = changed["steps"][i]
            if not target["ok"]:
                target["code"] = "00000"
            elif target.get("rows"):
                target["rows"][0][0] = "changed"
            elif "tx" not in target and "rows" not in target and sqllab.re.match(r"\\s*(insert|update|delete)", scenarios[r["name"]]["steps"][i].get("sql", ""), sqllab.re.I):
                target["rowcount"] = 999
            else:
                continue
            total += 1
            caught += not sqllab.compare(scenarios[r["name"]], r, changed)["agrees"]
    assert total > 80 and caught == total
