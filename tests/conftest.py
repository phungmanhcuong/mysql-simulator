import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import sqllab  # noqa: E402

import mysql_simulator  # noqa: E402

FIX = HERE / "fixtures"


VERSIONS = ("8.0", "8.4", "9.7")


def scenario_files() -> list:
    """(version, file) for every recording: each file was run on a real MySQL 8.0, 8.4 and 9.7."""
    return [(v, p.name) for v in VERSIONS for p in sorted((FIX / f"real@{v}").glob("*.json"))]


def replay(scenario: dict, version: str = "8.4") -> dict:
    """Run one scenario on a fresh simulated connection and return its recording."""
    conn = mysql_simulator.connect(database="public", version=version)      # the recordings show their test database under this name
    try:
        return json.loads(json.dumps(sqllab.run(scenario, conn)))
    finally:
        conn.close()


def load(kind: str, name: str) -> list:
    return json.loads((FIX / kind / name).read_text())

# the fixtures come from the pytest11 entry point once the package is installed; from a plain checkout, load them
import importlib.metadata as _md  # noqa: E402

PLUGIN_INSTALLED = any(ep.value == "mysql_simulator.pytest_plugin" for ep in _md.entry_points(group="pytest11"))
if not PLUGIN_INSTALLED:
    pytest_plugins = ["mysql_simulator.pytest_plugin"]
