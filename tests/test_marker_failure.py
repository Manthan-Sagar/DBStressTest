from unittest.mock import MagicMock

import psycopg
import pytest

from dbcheck.config.schema import PostgresConfig
from dbcheck.runtime import template_db
from dbcheck.runtime.safety import SafetyError


def test_connection_failure_refreezes_template_without_drop(monkeypatch):
    admin = MagicMock()
    connection = admin.__enter__.return_value
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (True,)
    connect = MagicMock(side_effect=[admin, psycopg.OperationalError("private connection details")])
    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(SafetyError, match="Cannot verify marker") as err:
        template_db.drop_managed_db(PostgresConfig(), "dbcheck_tpl_scale")
    assert "private" not in str(err.value)
    assert "ALLOW_CONNECTIONS false" in str(connection.execute.call_args)
    assert "DROP DATABASE" not in str(admin.mock_calls)
