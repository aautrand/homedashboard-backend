from dashboard.src.storage.clients.base import get_storage_client

# Holds voice commands and files sent to the /audio endpoints.
AUDIO_BUCKET = "audio"

__all__ = ["AUDIO_BUCKET", "get_storage_client"]
