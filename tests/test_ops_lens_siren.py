"""Siren triage page in ops-lens: fixed panel whitelist and the siren_verify browser port."""
import importlib.util
import json
import pathlib
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
LENS = ROOT / "clusters/re8ch/ops-lens"


def load():
    spec = importlib.util.spec_from_file_location("ops_lens", LENS / "ops_lens.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_panel_whitelist_rejects_unknown_ids():
    ol = load()
    with pytest.raises(ol.ToolError):
        ol.call_tool("get_panel", {"id": "up"})
    with pytest.raises(ol.ToolError):
        ol.call_tool("get_panel", {"id": "targets", "expr": "up"})


def test_page_only_asks_for_declared_panels():
    ol = load()
    page = (LENS / "siren.html").read_text()
    start = page.index("for (const id of [") + len("for (const id of ")
    ids = json.loads(page[start:page.index("]", start) + 1].replace("'", '"'))
    assert set(ids) == set(ol.PANELS)


JS = r"""
global.window = {};
eval(require('fs').readFileSync(process.argv[2], 'utf8'));
const S = window.sirenVerify;
let s = 1; const r = () => { s = (s * 16807) % 2147483647; return s / 2147483647; };
const n = 432, P = 144; let w = 0; const drv = Array.from({length: n}, () => w += r() - 0.5);
const X = [0, 1, 2, 3, 4].map(j => Array.from({length: n}, (_, i) => Math.sin(2 * Math.PI * i / P) + (j === 0 ? drv[i] : j === 1 ? drv[i] * 0.8 + 0.2 * Math.sin(i) : 0) + (r() - 0.5) * 0.5));
const pairs = S.verifyBatch(X, ['a', 'b', 'c', 'd', 'e'], {period: P});
const step = Array.from({length: 144}, (_, i) => (i < 60 ? 5 : 10) + (r() - 0.5));
const flat = Array.from({length: 144}, () => 2 + (r() - 0.5));
const cp = S.changeBatch([{name: 'step', t: step.map((_, i) => i), x: step}, {name: 'flat', t: flat.map((_, i) => i), x: flat}]);
console.log(JSON.stringify({pairs: pairs.map(p => [p.a, p.b, p.level]), cp: cp.map(c => [c.name, c.level])}));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_statistics_port_grades(tmp_path):
    f = tmp_path / "t.js"
    f.write_text(JS)
    out = json.loads(subprocess.check_output(["node", str(f), str(LENS / "siren-verify.js")], text=True))
    levels = {(a, b): lv for a, b, lv in out["pairs"]}
    assert levels[("a", "b")] >= 1          # driven pair survives surrogates + BH
    assert all(lv == 0 for k, lv in levels.items() if k != ("a", "b"))  # shared daily cycle alone is not evidence
    cp = dict(out["cp"])
    assert cp["step"] == 2 and cp["flat"] == 0
