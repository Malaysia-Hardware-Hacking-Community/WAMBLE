"""Tests for GATT shell payload parsing, quoting, and completion."""

import pytest

from wamble.gatt_shell import (
    complete_token,
    looks_like_hex,
    parse_payload,
    split_command_line,
)


class TestPayload:
    def test_unquoted_hex(self):
        assert parse_payload("0102") == b"\x01\x02"

    def test_quoted_ascii_even_if_hex_like(self):
        assert parse_payload("dead", quoted=True) == b"dead"

    def test_unquoted_ascii_word(self):
        assert parse_payload("text") == b"text"

    def test_looks_like_hex(self):
        assert looks_like_hex("00ff")
        assert not looks_like_hex("text")
        assert not looks_like_hex("abc")


class TestSplit:
    def test_quoted_ascii_payload(self):
        parts = split_command_line('write-req 2a00 "text"')
        assert parts == [("write-req", False), ("2a00", False), ("text", True)]

    def test_comment_is_stripped(self):
        parts = split_command_line("read 2a19  # battery")
        assert parts == [("read", False), ("2a19", False)]

    def test_unclosed_quote_raises(self):
        with pytest.raises(ValueError, match="quotation"):
            split_command_line('write-req 2a00 "oops')


class TestComplete:
    def test_prefix(self):
        assert "write-req" in complete_token("write")
        assert complete_token("read 2a") == []
