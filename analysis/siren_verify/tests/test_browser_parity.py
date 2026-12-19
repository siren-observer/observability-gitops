"""Exercise the actual triage script against the same signals as Python."""
import json
from pathlib import Path
import subprocess

import numpy as np
import pytest

from siren_verify import verify_batch


SCRIPT = Path(__file__).resolve().parents[3] / "clusters/re8ch/ops-lens/siren-verify.js"


@pytest.mark.parametrize("level, reason", [
    (0, "not_significant"),
    (1, "common_mode"),
    (2, "no_direction"),
])
def test_browser_grades(level, reason):
    rng = np.random.default_rng(3)
    driver, noise, other = rng.normal(size=(3, 600)).cumsum(axis=1)
    signals = {"x": noise, "y": other}
    if level == 1:
        # Shared drift hides a negative coupling until panel PC1 is removed.
        signals = {"x": driver + noise, "y": driver - 0.6 * noise + 0.3 * other}
        for i in range(3):
            signals[f"proxy{i}"] = driver + 0.1 * rng.normal(size=600).cumsum()
    elif level == 2:
        signals["y"] = noise + 0.3 * other

    panel = np.column_stack(list(signals.values()))
    results = verify_batch(panel, list(signals), max_lag=2, seed=7)
    py = next(r for r in results if (r["x"], r["y"]) == ("x", "y"))
    js = json.loads(subprocess.check_output(
        ["node", "-e", """
        global.window = {};
        require(process.argv[1]);
        const signals = JSON.parse(require("fs").readFileSync(0, "utf8"));
        const rows = window.sirenVerify.verifyBatch(
            Object.values(signals), Object.keys(signals), {maxLag: 2, seed: 7});
        console.log(JSON.stringify(rows.find(r => r.a === "x" && r.b === "y")));
        """, str(SCRIPT)],
        input=json.dumps({k: v.tolist() for k, v in signals.items()}), text=True,
    ))
    for result in (py, js):
        assert (result["level"], result["blocked_by"]) == (level, reason)
    if level == 1:
        assert py["checks"]["controlled__panel_pc1"]["effect"] < 0 < py["effect"]
        assert js["r_controlled"] < 0 < js["r"]
