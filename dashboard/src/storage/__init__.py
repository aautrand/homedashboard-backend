from dashboard.src.storage.clients.base import get_storage_client

# Holds voice commands and files sent to the /audio endpoints.
AUDIO_BUCKET = "audio"

# Holds ambient recordings, which must never reach the home agent.
TIMELINE_BUCKET = "timeline"

__all__ = ["TIMELINE_BUCKET", "AUDIO_BUCKET", "get_storage_client"]

