from dashboard.src.storage.clients.base import get_storage_client

# Holds ambient recordings, which must never reach the home agent.
TIMELINE_BUCKET = "timeline"

__all__ = ["TIMELINE_BUCKET", "get_storage_client"]
