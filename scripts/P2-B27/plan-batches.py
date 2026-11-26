"""Rozdělení úplného sběru pytestu do dávek; žádné spuštění aplikace ani testů."""

import json
import re
from collections import Counter
from pathlib import Path

out = Path("ops/test-output/P2-B27")
log = (out / "bb-collect.log").read_text()
counts = Counter(
    line.split("::")[0] for line in log.splitlines() if line.startswith(("apps/", "tests/")) and ".py::" in line
)
total = re.search(r"(\d+) tests collected", log)
if total is None or sum(counts.values()) != int(total.group(1)):
    raise SystemExit("Sběr testů není úplný; dávky nevytvářím.")
groups = [[] for _ in range(12)]
weights = [0] * len(groups)
for file, count in counts.most_common():
    index = weights.index(min(weights))
    groups[index].append(file)
    weights[index] += count
(out / "bb-batches.json").write_text(json.dumps({"files": groups, "counts": weights}, indent=2))
print(f"Úplná sada: {sum(weights)} testů; dávky: {weights}")
