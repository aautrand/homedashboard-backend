# Timeline

Recordings started and stopped with the pendant's single tap are stored here,
transcribed in the background, and read back one day at a time.

These recordings are **not** voice commands (a double tap, sent to
[`POST /ai/commands`](voice-assistant.md)). They never reach the home agent,
never call a tool and never print.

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
| 409 | This `clip_id` was already stored with different details (file type, `duration`, `captured_at` or `time_approximate`); `error` names them. Do not retry: it is a bug in the sender |
| 413 | The file is over 25 MB |
| 500 | Storage or the database failed. Retry with the same `clip_id` |

- The audio is saved in the MinIO bucket named `timeline` as `<clip_id>.<ext>`,
  then the recording is added to the `audio_clips` table. The response comes
  only after both are saved.
- Retries are safe, even if two copies of the same upload arrive at once.
- Without `captured_at`, the start is estimated as the time received minus
  `duration` and marked approximate. That estimate is wrong for recordings
  uploaded late, so send `captured_at` whenever the device knows it.
- New recordings have the status `pending`. A background thread transcribes them
  into one segment each: `pending` → `processing` → `done`. A temporary failure
  goes back to `pending` and retries after 1 minute, then 10 minutes; after 3
  attempts the recording is `failed`. A file the transcription service rejects
  (too long, bad format) fails at once.

## Read a day

```bash
curl 'http://localhost:8050/timeline?day=2026-12-04'
```

```json
{
  "day": "2026-12-04",
  "clips": [
    {
      "clip_id": "6f1c2a7e-1111-4c1e-9d2b-000000000001",
      "status": "done",
      "captured_at": "2026-12-04T14:05:00-07:00",
      "duration": 182.4,
      "time_approximate": false,
      "error": null,
      "segments": [
        {
          "start": 0.0,
          "end": 182.4,
          "started_at": "2026-12-04T14:05:00-07:00",
          "text": "..."
        }
      ]
    }
  ]
}
```

- `day` is a local date, `YYYY-MM-DD`. A recording belongs to the date it was
  made on in the offset its `captured_at` was sent with, so recordings made
  while travelling stay on the date the phone showed.
- Recordings are ordered by when they were recorded, not when they arrived.
- `captured_at` and `started_at` are given in that same offset.
- `duration`, `start` and `end` are seconds, to 3 decimals. `start` and `end`
  are relative to the start of the recording.
- `error` is a short reason when `status` is `failed`, otherwise `null`.
- `segments` is empty until the recording is transcribed. A recording with no
  speech has one segment with empty `text`. Today each recording has exactly
  one segment covering all of it.
- A missing or malformed `day` returns 400. A day with no recordings returns
  `"clips": []`.

## Play a recording

```bash
curl -o clip.m4a \
  http://localhost:8050/timeline/clips/6f1c2a7e-1111-4c1e-9d2b-000000000001/audio
```

Returns the audio as it was uploaded: `audio/mp4` for `.m4a`, `audio/wav` for
`.wav`. Use the `clip_id` from the day view.

| Response | Meaning |
|---|---|
| 200 | The whole file |
| 206 | Part of it, for a `Range: bytes=...` request. Browser audio players (Safari in particular) use these to seek |
| 304 | `If-None-Match` matched. The file never changes for a `clip_id`, which is its `ETag` |
| 404 | No clip with that `clip_id`, or its audio is missing from storage |
| 500 | Storage could not be read. Try again later |

- The audio is available whatever the clip's `status`, including `failed`.
- Responses are marked `Cache-Control: private, no-cache`: a browser may keep a
  copy but checks it first, and shared caches never store it.
