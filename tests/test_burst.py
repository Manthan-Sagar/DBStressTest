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
