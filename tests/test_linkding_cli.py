"""Opt-in real CLI regression. Requires the prepared sibling checkout and Docker."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT.parent / "dbcheck-linkding"
pytestmark = pytest.mark.skipif(
    os.environ.get("DBCHECK_LINKDING") != "1", reason="Set DBCHECK_LINKDING=1 after prepare.py"
)


def cli(repo, *args, expected):
    result = subprocess.run(
        [sys.executable, "-m", "dbcheck.cli", *args, "--repo", repo],
        cwd=ROOT, timeout=360, text=True, capture_output=True,
    )
    assert result.returncode == expected and result.stdout.strip(), result.stderr[-1200:]
    return json.loads(result.stdout)


def test_linkding_cli_and_fixed_control(tmp_path):
    packet = cli(APP, "run", "--json", expected=1)
    assert packet["status"] == "FAIL"
    archive = Path(packet["full_log"])
    report = json.loads(archive.read_text(encoding="utf8"))
    findings = report["findings"]
    assert report["coverage"]["routesHit"] == 4
    assert report["coverage"]["routesTotal"] == 28
    assert report["scaleRows"] >= 104000
    assert not report["warnings"]
    overlap, = [f for f in findings if f["finding_class"] == "pagination_overlap"]
    assert overlap["status"] == "CONFIRMED" and overlap["metrics"]["stableRepeat"]
    assert overlap["metrics"]["distinctIds"] < overlap["metrics"]["totalPositions"]
    assert overlap["repro_confirm"] == "2/2"
    assert not any(f["finding_class"] == "n_plus_one" for f in findings)
    for finding in findings:
        if finding["finding_class"] == "seq_scan_missing_index":
            assert finding["plan_node"]["node_type"] == "Seq Scan"
    print(archive, overlap["id"], overlap["evidence"], flush=True)
    verify = ("verify", "--id", overlap["id"])
    assert cli(APP, *verify, expected=1)["status"] == "FAIL"
    print("Original FAIL", flush=True)

    # Only the Django source is copied. Both runs use the same interpreter, fixture and flows.
    shutil.copytree(APP / "bookmarks", tmp_path / "bookmarks",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "data").mkdir()
    for name in ("version.txt", "dbcheck.config.json", "dbcheck.flows.json"):
        shutil.copyfile(APP / name, tmp_path / name)
    runs = tmp_path / ".dbcheck/runs"
    runs.mkdir(parents=True)
    shutil.copyfile(archive, runs / archive.name)
    query = tmp_path / "bookmarks/queries.py"
    source = query.read_text(encoding="utf8")
    original = 'query_set.order_by("-date_added")'
    assert source.count(original) == 1
    query.write_text(source.replace(original, 'query_set.order_by("-date_added", "-pk")'),
                     encoding="utf8")
    assert cli(tmp_path, *verify, expected=0) == {"id": overlap["id"], "status": "PASS"}
    print("Tie-breaker PASS", flush=True)
