"""Every recorded scenario is replayed on the simulator and compared with what a real MySQL server answered.

Written as stories (mockkit): Given / When / Then."""
import copy

import pytest
import sqllab
from conftest import load, replay, scenario_files
from mockkit.story import feature

pytestmark = feature("Agreement with real MySQL")

# share of scenarios that must agree, per recording file (measured; raise when a fix raises it)
FLOORS = {"base.json": 0.92, "gemini_r1.json": 0.9, "features_0_2.json": 0.9, "more_0_2.json": 0.8, "gemini_r2a.json": 0.75,
          "gemini_r2b.json": 0.75,
          # the held-out file of 0.1.0 was corrected for 0.2.0; the one of 0.2.0 was scored once with the engine frozen:
          # its misses are listed in docs/limits.md, not fixed
          "holdout_a.json": 0.9, "holdout_b.json": 0.9,
          "fixes_0_2_1.json": 0.85,
          # 0.5.0: its features, how number types mix, everyday SQL on DECIMAL(18,2) and BIGINT UNSIGNED columns, and the
          # entries of docs/limits.md that a run on the three servers showed to be closed
          "features_0_5.json": 1.0, "mixing_0_5.json": 1.0, "everyday_0_5.json": 0.98, "limits_closed.json": 1.0,
          "second_0_5.json": 0.68}      # written after the features; 4 of 16 on its first run, 12 now (11 before Python 3.12)
# the file of what differs between the versions (0.3.0): the binary log position and a window function over ROLLUP
# are not simulated; on 9.7 REPLACE does not cascade to child rows, which SQLite does
VERSION_FLOORS = {("8.0", "holdout_r5.json"): 0.53, ("8.4", "holdout_r5.json"): 0.6, ("9.7", "holdout_r5.json"): 0.5,
                  # holdout_r5: Gemini's held-out file for 0.4.0, scored once on the frozen 0.4.0 (11, 11, 9 of 30)
                  ("8.0", "features_0_4.json"): 1.0, ("8.4", "features_0_4.json"): 1.0, ("9.7", "features_0_4.json"): 1.0,
                  ("8.0", "versions_0_3.json"): 0.9, ("8.4", "versions_0_3.json"): 0.9, ("9.7", "versions_0_3.json"): 0.9,
                  # Gemini round 1 of 0.3.0 (keys and constraints; functions, syntax and variables): measured
                  ("8.0", "p4_my_r1a.json"): 0.89, ("8.4", "p4_my_r1a.json"): 0.92, ("9.7", "p4_my_r1a.json"): 0.86,
                  ("8.0", "p4_my_r1b.json"): 0.86, ("8.4", "p4_my_r1b.json"): 0.92, ("9.7", "p4_my_r1b.json"): 0.86,
                  # the held-out file of 0.3.0: scored once with the engine frozen (b9f0f77: 18/20/17 of 37, in docs/limits.md);
                  # these floors are what main gives after later fixes
                  ("8.0", "p4_my_h1.json"): 0.91, ("8.4", "p4_my_h1.json"): 0.97, ("9.7", "p4_my_h1.json"): 0.94}


@pytest.mark.parametrize("version,name", scenario_files())
def test_scenarios_agree_with_the_real_server(story, version, name):
    """The simulator answers the recorded scenarios as the real MySQL server did."""
    story.given(f"the scenarios of {name}, as a real MySQL {version} server answered them")
    real = load(f"real@{version}", name)
    scenarios = {s["name"]: s for s in load("scenarios", name)}

    with story.when(f"each scenario is replayed on a fresh MySQL {version} simulator") as replayed:
        replayed.value = [sqllab.compare(scenarios[r["name"]], r, replay(scenarios[r["name"]], version)) for r in real]

    rows = replayed.value
    failing = [r["name"] for r in rows if not r["agrees"]]
    floor = VERSION_FLOORS.get((version, name), FLOORS.get(name, 0.0))
    with story.then(f"at least {floor:.0%} of the scenarios agree with the real server"):
        share = 1 - len(failing) / len(rows)
        assert share >= floor, f"MySQL {version}: {len(failing)} of {len(rows)} scenarios differ: {failing[:8]}"
    if not name.startswith("p4_"):
        steps = [s for r in rows for s in r["steps"]]
        least = {"fixes_0_2_1.json": 0.9}.get(name, 0.85 if name.startswith("holdout") else 0.9)   # measured
        with story.then(f"at least {least:.0%} of the statements end the same way (result or error)"):
            assert sum(s["outcome"] for s in steps) / len(steps) >= least


def test_the_comparison_can_fail(story):
    """The comparison is not blind: one changed value, row count or error code is reported as a difference."""
    story.given("the base recordings of a real MySQL 8.0 server")
    real = load("real@8.0", "base.json")
    scenarios = {s["name"]: s for s in load("scenarios", "base.json")}

    with story.when("each recorded statement is changed in turn and compared with the original") as compared:
        total = caught = 0
        for r in real:
            for i, step in enumerate(r["steps"]):
                changed = copy.deepcopy(r)
                target = changed["steps"][i]
                if not target["ok"]:
                    target["code"] = "00000"
                elif target.get("rows"):
                    target["rows"][0][0] = "changed"
                elif "tx" not in target and "rows" not in target and sqllab.re.match(
                        r"\\s*(insert|update|delete)", scenarios[r["name"]]["steps"][i].get("sql", ""), sqllab.re.I):
                    target["rowcount"] = 999
                else:
                    continue
                total += 1
                caught += not sqllab.compare(scenarios[r["name"]], r, changed)["agrees"]
        compared.value = (total, caught)

    with story.then("every change is caught, over more than 80 changes"):
        total, caught = compared.value
        assert total > 80 and caught == total
