"""Batch substitution, set/env parsing helpers."""

from wamble.batch import iter_commands, substitute


def test_substitute_dollar_and_braces():
    variables = {"CHAR": "2a19"}
    assert substitute("read $CHAR", variables) == "read 2a19"
    assert substitute("read ${CHAR}", variables) == "read 2a19"


def test_iter_commands_substitutes_before_split():
    commands = iter_commands("read $CHAR\n", {"CHAR": "2a19"})
    assert commands == [["read", "2a19"]]


def test_quoted_ascii_survives_iter_commands():
    commands = iter_commands('write-req 2a00 "Hi"')
    assert commands == [["write-req", "2a00", "Hi"]]
