import base64
import json
from pathlib import Path

import pytest

from dashboard.src.e2e.envelope import (
    DecryptionFailed,
    MalformedEnvelope,
    UnknownKey,
    open_request,
    open_response,
    pack,
    parse_keys,
    seal_request,
    seal_response,
    unpack,
)

VECTORS = json.loads(
    (Path(__file__).parents[2] / "docs" / "e2e-test-vectors.json").read_text()
)
KEY = bytes(range(32))
META = {"method": "GET", "path": "/info", "query": "", "headers": {}}


def by_name(name):
    return next(v for v in VECTORS["positive"] if v["name"] == name)


class TestPublishedVectors:
    """The app is checked against the same file, so both sides must agree."""

    @pytest.mark.parametrize("vector", VECTORS["positive"], ids=lambda v: v["name"])
    def test_sealing_reproduces_the_envelope(self, vector):
        key = bytes.fromhex(vector["key_hex"])
        nonce = bytes.fromhex(vector["nonce_hex"])
        body = bytes.fromhex(vector["body_hex"])

        assert pack(vector["metadata"], body).hex() == vector["plaintext_hex"]
        if vector["direction"] == "request":
            envelope = seal_request(
                key, vector["key_id"], vector["metadata"], body, nonce=nonce
            )
        else:
            envelope = seal_response(
                key,
                vector["key_id"],
                bytes.fromhex(vector["request_nonce_hex"]),
                vector["metadata"],
                body,
                nonce=nonce,
            )
        assert envelope.hex() == vector["envelope_hex"]

    @pytest.mark.parametrize("vector", VECTORS["positive"], ids=lambda v: v["name"])
    def test_opening_gives_back_metadata_and_body(self, vector):
        key = bytes.fromhex(vector["key_hex"])
        envelope = bytes.fromhex(vector["envelope_hex"])

        if vector["direction"] == "request":
            opened = open_request({vector["key_id"]: key}, envelope)
        else:
            opened = open_response(
                key, bytes.fromhex(vector["request_nonce_hex"]), envelope
            )

        assert opened.key_id == vector["key_id"]
        assert opened.nonce.hex() == vector["nonce_hex"]
        assert opened.metadata == vector["metadata"]
        assert opened.body.hex() == vector["body_hex"]

    @pytest.mark.parametrize("vector", VECTORS["negative"], ids=lambda v: v["name"])
    def test_negative_vectors_are_rejected(self, vector):
        key = bytes.fromhex(vector["key_hex"])
        envelope = bytes.fromhex(vector["envelope_hex"])

        with pytest.raises(DecryptionFailed):
            if vector["direction"] == "request":
                open_request({1: key}, envelope)
            else:
                open_response(key, bytes.fromhex(vector["request_nonce_hex"]), envelope)


class TestSealAndOpen:
    def test_round_trip_with_binary_body(self):
        body = bytes(range(256)) * 4
        envelope = seal_request(KEY, 7, META, body)

        opened = open_request({7: KEY}, envelope)

        assert opened.key_id == 7
        assert opened.metadata == META
        assert opened.body == body

    def test_every_seal_uses_a_fresh_nonce(self):
        first = seal_request(KEY, 1, META)
        second = seal_request(KEY, 1, META)

        assert first[2:14] != second[2:14]
        assert first != second

    def test_response_opens_only_for_its_own_request(self):
        request_nonce = seal_request(KEY, 1, META)[2:14]
        other_nonce = seal_request(KEY, 1, META)[2:14]
        reply = seal_response(KEY, 1, request_nonce, {"status": 200}, b"ok")

        assert open_response(KEY, request_nonce, reply).body == b"ok"
        with pytest.raises(DecryptionFailed):
            open_response(KEY, other_nonce, reply)

    def test_a_response_cannot_be_passed_off_as_a_request(self):
        request_nonce = seal_request(KEY, 1, META)[2:14]
        reply = seal_response(KEY, 1, request_nonce, META)

        with pytest.raises(DecryptionFailed):
            open_request({1: KEY}, reply)

    def test_changing_the_key_id_byte_breaks_the_envelope(self):
        envelope = bytearray(seal_request(KEY, 1, META))
        envelope[1] = 2

        with pytest.raises(DecryptionFailed):
            open_request({1: KEY, 2: KEY}, bytes(envelope))

    def test_unknown_key_id(self):
        with pytest.raises(UnknownKey):
            open_request({2: KEY}, seal_request(KEY, 1, META))

    @pytest.mark.parametrize(
        "envelope",
        [b"", b"\x01\x01", b"\x01\x01" + bytes(27)],
        ids=["empty", "header_only", "one_byte_short"],
    )
    def test_too_short(self, envelope):
        with pytest.raises(MalformedEnvelope):
            open_request({1: KEY}, envelope)

    def test_unsupported_version(self):
        envelope = bytearray(seal_request(KEY, 1, META))
        envelope[0] = 2

        with pytest.raises(MalformedEnvelope):
            open_request({1: KEY}, bytes(envelope))

    @pytest.mark.parametrize("key_id", [0, 256])
    def test_key_id_must_fit_in_one_byte_and_not_be_zero(self, key_id):
        with pytest.raises(ValueError):
            seal_request(KEY, key_id, META)

    def test_key_must_be_32_bytes(self):
        with pytest.raises(ValueError):
            seal_request(KEY[:16], 1, META)


class TestUnpack:
    @pytest.mark.parametrize(
        "plaintext",
        [
            b"\x00\x00",
            b"\x00\x00\x00\x10{}",
            b"\x00\x00\x00\x02[]",
            b"\x00\x00\x00\x03{x}",
            b"\x00\x00\x00\x02\xff\xfe",
            b"\x7f\xff\xff\xff",
        ],
        ids=[
            "short",
            "length_past_end",
            "not_an_object",
            "not_json",
            "not_utf8",
            "huge_length",
        ],
    )
    def test_malformed_plaintext(self, plaintext):
        with pytest.raises(MalformedEnvelope):
            unpack(plaintext)

    def test_body_may_be_empty(self):
        assert unpack(pack({"a": 1}, b"")) == ({"a": 1}, b"")


class TestParseKeys:
    def test_reads_several_keys(self):
        other = bytes(range(32, 64))
        raw = (
            f"1:{base64.b64encode(KEY).decode()}, "
            f"2:{base64.b64encode(other).decode()}"
        )

        assert parse_keys(raw) == {1: KEY, 2: other}

    @pytest.mark.parametrize("raw", [None, "", " , "])
    def test_missing_setting_means_no_keys(self, raw):
        assert parse_keys(raw) == {}

    @pytest.mark.parametrize(
        "raw",
        [
            "nocolon",
            "x:" + base64.b64encode(KEY).decode(),
            "1:not base64!",
            "1:" + base64.b64encode(KEY[:16]).decode(),
            "0:" + base64.b64encode(KEY).decode(),
            "1:{k},1:{k}".format(k=base64.b64encode(KEY).decode()),
        ],
        ids=["no_colon", "bad_id", "bad_base64", "short_key", "id_zero", "duplicate"],
    )
    def test_bad_settings_are_rejected(self, raw):
        with pytest.raises(ValueError):
            parse_keys(raw)

    def test_error_never_contains_the_key(self):
        secret = base64.b64encode(KEY[:16]).decode()

        with pytest.raises(ValueError) as error:
            parse_keys(f"1:{secret}")

        assert secret not in str(error.value)
