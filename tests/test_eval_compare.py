"""Unit tests for the paired AI-only vs AI+dbcheck comparison script."""
from pathlib import Path
import sys

EVAL_DIR = Path(__file__).resolve().parents[1] / "experiments" / "eval"
sys.path.insert(0, str(EVAL_DIR))
import compare  # noqa: E402


def test_score_deduplicates_root_causes_and_counts_false_positives():
    task = {
        "id": "demo",
        "groundTruth": [{"id": "bug_a"}, {"id": "bug_b"}],
    }
    trial = {
        "task_id": "demo",
        "arm": "ai_plus_dbcheck",
        "mode": "cold",
        "status": "DONE",
        "tokens": {"input": 1000, "output": 200},
        "wall_seconds": 90,
        "claims": [
            {"id": "c1", "matched_truth_id": "bug_a", "repro_verified": True},
            {"id": "c2", "matched_truth_id": "bug_a", "repro_verified": True},
            {"id": "c3", "matched_truth_id": "bug_b", "repro_verified": False},
            {"id": "c4", "matched_truth_id": None, "repro_verified": True},
            {"id": "c5", "matched_truth_id": "unknown", "repro_verified": True},
        ],
    }
    scored = compare.score_trial(trial, task)
    assert scored["hits"] == 1
    assert scored["total_truth"] == 2
    assert scored["unverified"] == 1
    assert scored["false_positives"] == 2
    assert scored["total_tokens"] == 1200


def test_breakeven_runs_handles_missing_and_non_saving_cases():
    # Cold=3000, Warm=500, AI-only=1500 -> overhead=2500, savings/run=1000 -> N*=3
    assert compare.breakeven_runs(1500, 3000, 500) == 3
    # Tie at N=2 (2000+500 vs 2500? Wait: 2500+500=3000 vs 2*1500=3000) requires N*=3 strictly less
    assert compare.breakeven_runs(1500, 2500, 500) == 3
    # Never breaks even when warm >= ai_only
    assert compare.breakeven_runs(1000, 2000, 1000) is None
    assert compare.breakeven_runs(1000, 2000, 1200) is None
    # Unknown metrics return None
    assert compare.breakeven_runs(1000, None, 500) is None
    # Cold cheaper than ai_only breaks even on run 1
    assert compare.breakeven_runs(2000, 1200, 500) == 1
