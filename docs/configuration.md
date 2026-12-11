# Configuration

All configuration comes from real environment variables. `.env.example` lists
them. The app does not read a `.env` file itself.

Keep the values in a file outside the repository, readable only by you
(`chmod 600`), and let the launcher pass them in:

- `make serve` and `make migrate` read `ENV_FILE`, by default
  `~/.config/homedashboard/env`.
- `docker-compose.yml` uses `env_file`.
- A systemd or Podman service uses `EnvironmentFile=`.

Write values without quotes. Some launchers, such as Podman quadlets, pass
quotes through as part of the value, which breaks keys.

## Required to start

| Variable | Purpose |
|---|---|
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | PostgreSQL connection |
| `RABBITMQ_HOST`, `RABBITMQ_USER`, `RABBITMQ_PASSWORD` | RabbitMQ connection. The app connects at startup and will not start without it |

## Per feature

Everything below is only needed for the features that use it.

### Calendar

| Variable | Purpose |
|---|---|
| `CALDAV_ICLOUD_URL` | CalDAV server URL |
| `APPLE_USER` | Apple ID |
| `APPLE_DASHBOARD_SECRET` | An app-specific password, not the Apple ID password |
| `MAIN_CALENDAR` | Name of the calendar to read. A calendar named `Chores` is read alongside it |

### Weather

| Variable | Purpose |
|---|---|
| `OPEN_WEATHER_API_KEY` | OpenWeatherMap API key |
| `LAT_LONG` | Home location as `"lat,long"` |

### AI

| Variable | Default | Purpose |
|---|---|---|
| `ANTHROPIC_API_KEY` | — | Claude: the voice agent and math worksheets. `ANTHROPIC_KEY` is accepted as a fallback |
| `ANTHROPIC_WORKSPACE_ID` | — | Only for service-account keys, which are not tied to one workspace. Sent as the `anthropic-workspace-id` header |
| `OPENAI_API_KEY` | — | Speech-to-text |
| `OPENAI_STT_MODEL` | `gpt-transcribe` | Transcription model for voice commands |
| `TIMELINE_STT_MODEL` | `gpt-transcribe` | Transcription model for timeline recordings |
| `OLLAMA_HOST` | `http://localhost:11434` | Local Ollama server for `POST /ai/message` |

### Storage (MinIO)

| Variable | Default | Purpose |
|---|---|---|
| `MINIO_ENDPOINT` | `http://localhost:9000` | Server URL; `https://` enables TLS |
| `MINIO_BUCKET` | `printer-images` | Default bucket, used for printed images. Recordings always go to a bucket named `audio` |
| `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY` | `minioadmin` | Credentials |
| `MINIO_EVENT_TOKEN` | — | Bearer token the bucket-notification webhook must present. Unset means the webhook rejects every call |

### Background workers

Both run as a thread inside each Gunicorn worker process.

| Variable | Default | Purpose |
|---|---|---|
| `COMMAND_WORKER_ENABLED` | `true` | Runs voice commands queued by `POST /ai/commands`. Off means commands stay `pending` |
| `TIMELINE_WORKER_ENABLED` | `true` | Transcribes timeline recordings. Off means they stay `pending` |

### iPhone app (`/e2e`)

| Variable | Default | Purpose |
|---|---|---|
| `E2E_KEYS` | — | Keys for the encrypted envelope, as `1:<base64>,2:<base64>`. See [e2e.md](e2e.md). Unset or malformed means `/e2e` rejects every request; the rest of the app still runs |

### Recipes

| Variable | Default | Purpose |
|---|---|---|
| `TANDOOR_URL` | `http://localhost:8040` | Tandoor server |
| `TANDOOR_API_TOKEN` | — | Tandoor API token |

### Printing and locale

| Variable | Default | Purpose |
|---|---|---|
| `RECEIPT_WIDTH` | `48` | Printer columns: 48 for 80mm paper, 32 for 58mm. Must match the printer or centred text drifts. Read when the app starts |
| `TIMEZONE` | server time | IANA name such as `America/Denver`. Used for the time the voice agent is told, the timestamp on its printed replies, and the estimated start of a timeline recording sent without `captured_at`. Set it before running migrations: one fills in existing recordings' offsets from it. Unset means server time, which is UTC in the container |
| `SELF_HOST` | `localhost` | Host that printed QR codes point back to |
| `DAILY_PRINT_POP_QUIZ` | `false` | Adds the flashcard pop quiz to the bottom of the daily receipt |
