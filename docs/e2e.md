# End-to-end encryption (`/e2e`)

The iPhone app reaches the backend through Cloudflare, which decrypts HTTPS on
its way through. So the app encrypts every request itself, with a key that only
the app and the backend have. Cloudflare sees only that a request went to
`/e2e`, how large it was and when.

Code: the envelope in `dashboard/src/e2e/envelope.py`, the endpoint in
`dashboard/src/e2e/__init__.py` and `gateway.py`.

## How a request travels

```
app:      real request (method, path, headers, body) -> seal -> POST /e2e
backend:  open -> run the real endpoint as usual -> seal the reply -> 200
app:      open -> real status, headers and body
```

The real path is inside the envelope, so every request looks the same from
outside. Devices on the home network keep calling the endpoints directly.

## Cipher

AES-256-GCM: a 32-byte key, a 12-byte nonce and a 16-byte tag. A nonce is
random for every message and is **never** reused with the same key.

## Envelope

| Bytes | Content |
|---|---|
| 1 | Version, `0x01` |
| 1 | Key id, 1–255 |
| 12 | Nonce |
| rest | Ciphertext, then the 16-byte tag |

After the first two bytes this is exactly CryptoKit's `AES.GCM.SealedBox.combined`.

Additional authenticated data (AAD), which is checked but not sent:

| Direction | AAD |
|---|---|
| Request | ASCII `req` + the two header bytes |
| Response | ASCII `res` + the two header bytes + the **request's** nonce |

Including the request's nonce means a reply only opens for the request it
answers.

## Plaintext

| Bytes | Content |
|---|---|
| 4 | Length N of the metadata, unsigned big-endian |
| N | Metadata, a UTF-8 JSON object, at most 64 KiB |
| rest | The real body as raw bytes, which may be empty |

Request metadata:

```json
{
  "method": "POST",
  "path": "/timeline/clips",
  "query": "",
  "headers": {"Content-Type": "multipart/form-data; boundary=..."},
  "request_id": "a new UUID for every request, retries included",
  "sent_at": "2026-12-05T04:10:00Z"
}
```

Response metadata:

```json
{"status": 201, "headers": {"Content-Type": "application/json"}, "request_id": "..."}
```

`request_id` is a UUID and `sent_at` an ISO 8601 time with a timezone.
`path` must start with `/`, carry no query (that goes in `query`) and must not
be `/e2e`.

## The endpoint

`POST /e2e` with `Content-Type: application/octet-stream` and the envelope as
the body. The backend opens it, runs the real request through the app exactly
as if it had arrived directly, and seals the reply. The reply's metadata
carries the real status and headers; the outer status is 200.

Checks, in order, each answered with an **outer** status and a plain JSON
`{"error": "..."}` (these are not encrypted and say nothing secret):

| Outer | When |
|---|---|
| 405 | Not a POST |
| 400 | Wrong Content-Type, malformed envelope or bad metadata (an app bug) |
| 413 | Envelope over 26 MiB (27,262,976 bytes): room for a 25 MiB clip upload plus overhead |
| 401 | Unknown key id, wrong key, or `sent_at` more than 5 minutes from the server's clock |
| 409 | `request_id` already used: send again with a new one |

Used request_ids are kept in `e2e_seen_requests` for 10 minutes (twice the
clock window); anything older is refused by the clock check anyway. Every
retry must therefore use a new request_id and nonce.

Inner errors that a route did not already send as JSON (Flask's HTML 404 or
405 pages, an unhandled 500) are replaced with `{"error": "<reason>"}`.
`Content-Length`, `Connection` and `Transfer-Encoding` are dropped from both
the inner request and the reply headers. The outer reply carries
`Cache-Control: no-store` and the server's `Date` header.

A request that came through Cloudflare (it has a `Cf-Ray` header) to any path
other than `/e2e` is refused with 403. The tunnel only routes `/e2e` anyway;
this is a backstop if that rule is ever changed. Devices on the home network
keep calling the endpoints directly.

## Keys

The backend reads its keys from `E2E_KEYS`, in the form `1:<base64>,2:<base64>`.
A malformed setting is logged (naming the key id, never the key) and refuses
every envelope rather than stopping the app.
Several keys let a new one be added before the old one is retired. Generate a
key with:

```bash
openssl rand -base64 32
```

Keys are never logged, and an unset setting refuses every envelope.

## Test vectors

[`e2e-test-vectors.json`](e2e-test-vectors.json) holds fixed inputs and the
exact envelopes they must produce, plus envelopes that must be rejected. Its
keys are fake, made only for the vectors. The backend's tests check against
this file, and so should any other implementation.
