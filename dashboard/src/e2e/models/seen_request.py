import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from dashboard.src.db import Base


class SeenRequest(Base):
    """A request_id already used in an /e2e envelope.

    Kept only as long as an envelope carrying it could still pass the clock
    check, so a captured envelope cannot be sent again.
    """

    __tablename__ = "e2e_seen_requests"
    __table_args__ = (Index("ix_e2e_seen_requests_received_at", "received_at"),)

    request_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    def __repr__(self) -> str:
        return (
            f"SeenRequest(request_id={self.request_id!r}, "
            f"received_at={self.received_at!r})"
        )
