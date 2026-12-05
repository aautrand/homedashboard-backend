# All-day timeline

Ambient audio, meaning whatever is said around you during the day, is stored
here and will be transcribed into a timeline you can read and play back.

These recordings are **not** voice commands. They never reach the home agent,
never call a tool and never print. Button-press commands keep using
[`POST /ai/audio/upload`](voice-assistant.md#send-a-recording).

So far the backend stores recordings. Transcription and reading a day back are
still to come.

## Upload a recording

```bash
curl -X POST http://localhost:8050/timeline/clips \
  -F 'file=@clip.m4a' \
  -F 'clip_id=6f1c2a7e-1111-4c1e-9d2b-000000000001' \
  -F 'duration=182.4' \
  -F 'captured_at=2026-12-04T14:05:00-07:00'
```

```json
{"clip_id": "6f1c2a7e-1111-4c1e-9d2b-000000000001", "status": "pending"}
```

| Field | Required | Meaning |
|---|---|---|
| `file` | yes | `.m4a` or `.wav`, at most 25 MB |
| `clip_id` | yes | A UUID made by the recording device. Send the same one on every retry |
| `duration` | yes | Length in seconds, decimal |
| `captured_at` | no | ISO 8601 time the recording started, with a timezone |
| `time_approximate` | no | `true` or `false`, default `false` |

| Response | Meaning |
|---|---|
| 201 | Stored. The device may delete its copy |
| 200 | This `clip_id` was already stored. Nothing new was saved; the body has its current status |
| 400 | A field is missing or invalid; `error` says which |
| 413 | The file is over 25 MB |
| 500 | Storage or the database failed. Retry with the same `clip_id` |

- The audio is saved in the MinIO bucket named `timeline` as `<clip_id>.<ext>`,
  then the recording is added to the `audio_clips` table. The response comes
  only after both are saved.
- Retries are safe, even if two copies of the same upload arrive at once.
- Without `captured_at`, the start is estimated as the time received minus
  `duration` and marked approximate. That estimate is wrong for recordings
  uploaded late, so send `captured_at` whenever the device knows it.
- New recordings have the status `pending`.
