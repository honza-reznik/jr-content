"""Spouštět jen v ověřovacím Dockeru; jednu dávku celé BB sady nejvýš 590 s."""
import json
import os
from pathlib import Path
import subprocess
import sys

assert os.environ["JRC_PROJECT"] == "jrc-p2b26"
with open(sys.argv[1]) as source:
    batch = json.load(source)[int(sys.argv[2])]
print(f"Dávka {int(sys.argv[2]) + 1}: {len(batch)} testů", flush=True)
files = list(dict.fromkeys(node.split("::")[0] for node in batch))
environment = os.environ.copy()
settings_module = os.environ.get("P2_TEST_SETTINGS", "config.settings.jrc_test")
if Path("/batch/template.ready").exists():
    settings_module = "batch_settings"
    environment["PYTHONPATH"] = "/jrc-scripts/P2-B26:" + environment.get("PYTHONPATH", "")
    environment["P2_TEST_TEMPLATE"] = "1"
    environment.setdefault("P2_BATCH_SLOT", "secondary" if os.environ.get("P2_TEST_SETTINGS") else "primary")
result = subprocess.run([
    "pytest", "--reuse-db", "--create-db", "-p", "no:cacheprovider", "-o", "addopts=", "-v", "--tb=short",
    "--ds=" + settings_module, *files,
], timeout=590, env=environment)
sys.exit(result.returncode)
