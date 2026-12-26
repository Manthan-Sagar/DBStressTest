from unittest.mock import MagicMock
import pytest
from dbcheck.config.schema import InvariantSpec
from dbcheck.suites import flow_executor


@pytest.mark.parametrize("workers,accepted,actual", [(20, 20, 20), (2, 2, 2), (8, 2, 2), (5, 5, 4)])
def test_expected_writes_follow_each_shrink_trial(monkeypatch, workers, accepted, actual):
    connect = MagicMock()
    monkeypatch.setattr(flow_executor.psycopg, "connect", connect)
    cursor = connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (actual,)
    context = {"accepted": accepted, "concurrency": workers}
    rule = InvariantSpec(id="count", sql="SELECT COUNT(*) FROM pings", expect="${accepted}")
    assert flow_executor.check_invariants("", [rule], context) == (
        [] if actual == accepted else [("count", actual, accepted)])


def test_worker_templates_preserve_types_and_shrink_by_prefix():
    from dbcheck.config.schema import FlowStep
    from dbcheck.suites.s1_concurrency import _burst_requests

    step = FlowStep(id="move", method="POST", path="/buckets/${id}", body={"bucket": "${id}"},
                    attack={"mode":"same_key_burst", "concurrency":3,
                            "workerVars":[{"id": 3}, {"id": 2}, {"id": 1}]})
    assert _burst_requests(step, {}, 2) == [
        ("/buckets/3", {}, {"bucket":3}), ("/buckets/2", {}, {"bucket":2})]
    step.attack.worker_vars.pop()
    with pytest.raises(ValueError):
        _burst_requests(step, {}, 2)
