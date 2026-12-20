"""Runs tests/js/hud_dom.test.mjs (the real HUD page in jsdom). Skipped without node + jsdom:
    npm install --prefix /tmp/jsd jsdom && JSDOM_DIR=/tmp/jsd/node_modules/.. pytest tests/test_hud_dom.py
"""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def _jsdom_dir():
    for d in filter(None, [os.environ.get("JSDOM_DIR"), "/tmp/jsd", str(ROOT)]):
        if (Path(d) / "node_modules" / "jsdom").exists():
            return d
    return None


@pytest.mark.skipif(not shutil.which("node") or not _jsdom_dir(), reason="needs node and jsdom")
def test_hud_page_in_a_real_dom():
    r = subprocess.run(["node", str(ROOT / "tests/js/hud_dom.test.mjs"), str(ROOT / "theo/hud/static/hud.html")],
                       env={**os.environ, "JSDOM_DIR": _jsdom_dir()}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stdout + r.stderr
