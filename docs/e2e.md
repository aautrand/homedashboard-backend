# End-to-end encryption (`/e2e`)

The iPhone app reaches the backend through Cloudflare, which decrypts HTTPS on
its way through. So the app encrypts every request itself, with a key that only
the app and the backend have. Cloudflare sees only that a request went to
`/e2e`, how large it was and when.

Status: the envelope format and its code (`dashboard/src/e2e/envelope.py`) are
done. The `/e2e` endpoint that uses them is being built.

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

## Keys

The backend reads its keys from a setting in the form `1:<base64>,2:<base64>`.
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
