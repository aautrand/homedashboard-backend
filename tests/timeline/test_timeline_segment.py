from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from dashboard.src.timeline.models.timeline_segment import TimelineSegment

TABLE = TimelineSegment.__table__


def ddl():
    return str(CreateTable(TABLE).compile(dialect=postgresql.dialect()))


class TestTimelineSegmentTable:
    def test_deleting_a_clip_deletes_its_text(self):
        (fk,) = TABLE.c.audio_clip_id.foreign_keys
        assert fk.target_fullname == "audio_clips.id"
        assert fk.ondelete == "CASCADE"

    def test_segments_are_looked_up_by_clip(self):
        assert TABLE.c.audio_clip_id.index is True

    def test_database_rejects_a_backwards_range(self):
        assert "start_ms >= 0 AND end_ms >= start_ms" in ddl()

    def test_repr_never_includes_the_transcript(self):
        segment = TimelineSegment(
            id=1, audio_clip_id=2, start_ms=0, end_ms=10, text="private words"
        )
        assert "private words" not in repr(segment)
