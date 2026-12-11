import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from dashboard.src.e2e.models.seen_request import SeenRequest


class RequestLog:
    """Remembers request_ids so a captured envelope cannot be replayed.

    An envelope is refused once its sent_at is more than the clock window away
    from now, so a request_id only has to be kept for two windows: one for a
    phone clock ahead of the server, one for the envelope's own lifetime.
    """

    def __init__(self, db: Session, keep_for: timedelta):
        self.db = db
        self.keep_for = keep_for

    def record(self, request_id: uuid.UUID, now: datetime = None) -> bool:
        """Store request_id and commit. False if it was already used.

        The commit happens before the inner request runs, so two copies of one
        envelope arriving together cannot both get through.
        """
        now = now or datetime.now(timezone.utc)
        self.db.execute(
            delete(SeenRequest).where(SeenRequest.received_at < now - self.keep_for)
        )
        stmt = (
            insert(SeenRequest)
            .values(request_id=request_id, received_at=now)
            .on_conflict_do_nothing(index_elements=[SeenRequest.request_id])
            .returning(SeenRequest.request_id)
        )
        stored = self.db.execute(stmt).scalar_one_or_none() is not None
        self.db.commit()
        return stored
