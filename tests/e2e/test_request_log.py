import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

from sqlalchemy.dialects import postgresql

from dashboard.src.e2e.request_log import RequestLog

REQUEST_ID = uuid.UUID("0b6f4a52-2222-4c1e-9d2b-000000000001")
NOW = datetime(2026, 12, 10, 23, 0, tzinfo=timezone.utc)


def sql(statement):
    return str(
        statement.compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )


def record(db, request_id=REQUEST_ID):
    return RequestLog(db, keep_for=timedelta(minutes=10)).record(request_id, NOW)


class TestRecord:
    def test_new_request_id_is_stored_and_committed(self):
        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.return_value = REQUEST_ID

        assert record(db) is True
        db.commit.assert_called_once()

    def test_reused_request_id_is_refused(self):
        db = MagicMock()
        db.execute.return_value.scalar_one_or_none.return_value = None

        assert record(db) is False

    def test_insert_skips_a_duplicate_instead_of_failing(self):
        db = MagicMock()

        record(db)

        insert_stmt = db.execute.call_args_list[1].args[0]
        assert "ON CONFLICT (request_id) DO NOTHING" in sql(insert_stmt)

    def test_old_request_ids_are_pruned_first(self):
        db = MagicMock()

        record(db)

        prune = sql(db.execute.call_args_list[0].args[0])
        assert prune.startswith("DELETE FROM e2e_seen_requests")
        assert "2026-12-10 22:50:00" in prune
