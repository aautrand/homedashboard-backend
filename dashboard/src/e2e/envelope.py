"""Seal and open /e2e envelopes. Format documented in docs/e2e.md.

Envelope:  version (1 byte) | key id (1 byte) | nonce (12) | ciphertext + tag (16)
Plaintext: metadata length N (4 bytes, big-endian) | N bytes UTF-8 JSON | body

The request's AAD is b"req" + the two header bytes. The response's AAD is
b"res" + its two header bytes + the request's nonce, which binds each reply
to the request it answers.
"""

import base64
import binascii
import json
import os
import struct
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
KEY_SIZE = 32
NONCE_SIZE = 12
TAG_SIZE = 16
HEADER_SIZE = 2
REQUEST_LABEL = b"req"
RESPONSE_LABEL = b"res"
MAX_METADATA_BYTES = 64 * 1024
_LENGTH = struct.Struct(">I")


class EnvelopeError(Exception):
    """Base class. Messages are safe to return to the caller."""


class MalformedEnvelope(EnvelopeError):
    """The bytes are not an envelope in this format."""


class UnknownKey(EnvelopeError):
    """The envelope names a key id the backend does not have."""


class DecryptionFailed(EnvelopeError):
    """Wrong key, or the envelope was changed after it was sealed."""


@dataclass(frozen=True)
class Opened:
    key_id: int
    nonce: bytes
    metadata: dict
    body: bytes


def _header(key_id: int) -> bytes:
    if not 1 <= key_id <= 255:
        raise ValueError("key id must be between 1 and 255")
    return bytes([VERSION, key_id])


def _check_key(key: bytes) -> None:
    if len(key) != KEY_SIZE:
        raise ValueError("key must be 32 bytes")


def pack(metadata: dict, body: bytes) -> bytes:
    """Build the plaintext: metadata length, metadata JSON, then the body."""
    encoded = json.dumps(metadata, separators=(",", ":")).encode()
    if len(encoded) > MAX_METADATA_BYTES:
        raise ValueError("metadata too large")
    return _LENGTH.pack(len(encoded)) + encoded + body


def unpack(plaintext: bytes) -> tuple[dict, bytes]:
    """Split a plaintext back into its metadata and body."""
    if len(plaintext) < _LENGTH.size:
        raise MalformedEnvelope("plaintext too short")
    (length,) = _LENGTH.unpack_from(plaintext)
    if length > MAX_METADATA_BYTES or _LENGTH.size + length > len(plaintext):
        raise MalformedEnvelope("bad metadata length")
    raw = plaintext[_LENGTH.size : _LENGTH.size + length]
    try:
        metadata = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MalformedEnvelope("metadata is not JSON") from None
    if not isinstance(metadata, dict):
        raise MalformedEnvelope("metadata must be a JSON object")
    return metadata, plaintext[_LENGTH.size + length :]


def _seal(
    key: bytes,
    key_id: int,
    label: bytes,
    plaintext: bytes,
    nonce,
    bound_to: bytes = b"",
) -> bytes:
    """AAD is label + header + bound_to (the request nonce, for responses)."""
    _check_key(key)
    header = _header(key_id)
    nonce = os.urandom(NONCE_SIZE) if nonce is None else nonce
    if len(nonce) != NONCE_SIZE:
        raise ValueError("nonce must be 12 bytes")
    sealed = AESGCM(key).encrypt(nonce, plaintext, label + header + bound_to)
    return header + nonce + sealed


def _split(envelope: bytes) -> tuple[int, bytes, bytes, bytes]:
    if len(envelope) < HEADER_SIZE + NONCE_SIZE + TAG_SIZE:
        raise MalformedEnvelope("envelope too short")
    if envelope[0] != VERSION:
        raise MalformedEnvelope("unsupported envelope version")
    header = envelope[:HEADER_SIZE]
    nonce = envelope[HEADER_SIZE : HEADER_SIZE + NONCE_SIZE]
    return envelope[1], header, nonce, envelope[HEADER_SIZE + NONCE_SIZE :]


def _decrypt(key: bytes, nonce: bytes, sealed: bytes, aad: bytes) -> bytes:
    try:
        return AESGCM(key).decrypt(nonce, sealed, aad)
    except InvalidTag:
        raise DecryptionFailed("envelope could not be decrypted") from None


def seal_request(
    key: bytes, key_id: int, metadata: dict, body: bytes = b"", nonce: bytes = None
) -> bytes:
    """What the app does. Here for tests and test vectors.

    Leave nonce unset outside tests: a nonce must never be reused with a key.
    """
    return _seal(key, key_id, REQUEST_LABEL, pack(metadata, body), nonce)


def open_request(keys: dict[int, bytes], envelope: bytes) -> Opened:
    """Decrypt a request envelope with the key its key id names."""
    key_id, header, nonce, sealed = _split(envelope)
    key = keys.get(key_id)
    if key is None:
        raise UnknownKey("unknown key id")
    plaintext = _decrypt(key, nonce, sealed, REQUEST_LABEL + header)
    metadata, body = unpack(plaintext)
    return Opened(key_id=key_id, nonce=nonce, metadata=metadata, body=body)


def seal_response(
    key: bytes,
    key_id: int,
    request_nonce: bytes,
    metadata: dict,
    body: bytes = b"",
    nonce: bytes = None,
) -> bytes:
    """Seal the reply to a request, bound to that request's nonce."""
    if len(request_nonce) != NONCE_SIZE:
        raise ValueError("request nonce must be 12 bytes")
    return _seal(
        key, key_id, RESPONSE_LABEL, pack(metadata, body), nonce, request_nonce
    )


def open_response(key: bytes, request_nonce: bytes, envelope: bytes) -> Opened:
    """What the app does with a reply. Here for tests and test vectors."""
    key_id, header, nonce, sealed = _split(envelope)
    plaintext = _decrypt(key, nonce, sealed, RESPONSE_LABEL + header + request_nonce)
    metadata, body = unpack(plaintext)
    return Opened(key_id=key_id, nonce=nonce, metadata=metadata, body=body)


def parse_keys(raw: str) -> dict[int, bytes]:
    """Read keys from a setting like "1:<base64>,2:<base64>".

    Several keys let a new one be added before the old one is retired.
    An empty or missing setting gives no keys, so every envelope is refused.
    """
    keys = {}
    for entry in filter(None, (part.strip() for part in (raw or "").split(","))):
        key_id, sep, encoded = entry.partition(":")
        if not sep:
            raise ValueError("each key must look like <id>:<base64>")
        try:
            number = int(key_id)
            key = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError(f"key {key_id!r} is not <id>:<base64>") from None
        _header(number)
        _check_key(key)
        if number in keys:
            raise ValueError(f"key id {number} appears twice")
        keys[number] = key
    return keys
