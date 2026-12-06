"""`plot` reads the agent's last message directly, so the content shape matters.

These three tests came from `test_assemble_delegate_output.py`, which was deleted with
the orchestrator. They are the part worth keeping: `_content_to_text` moved to
`mcp_server/server.py` because the MCP `plot` tool needs it, while
`assemble_delegate_output` — the orchestrator's verbatim-output assembler — had no
successor and went with its owner.

The defect being pinned: LangChain message content is sometimes a LIST of blocks
(Anthropic format) rather than a string, and `plot` used a bare `str()` on it until the
orchestrator's helper was moved across. On a block list that yields the list's repr, so
`_split_html`'s `<img src="...">` pattern never matches, no chart file is recovered, and
the tool returns a Python literal as its text.
"""

from mcp_server.server import _content_to_text


def test_a_plain_string_is_returned_unchanged():
    assert _content_to_text("hello") == "hello"


def test_an_anthropic_block_list_is_flattened_to_its_text():
    """The case `str()` gets wrong, and the reason this function exists."""
    content = [{"type": "text", "text": "first"}, {"type": "text", "text": "second"}]
    assert _content_to_text(content) == "first\nsecond"
    # The failure mode, stated so a future simplification cannot reintroduce it.
    assert "{" not in _content_to_text(content)


def test_a_block_without_text_falls_back_to_its_repr():
    """Lossy rather than silent: an unknown block shape still reaches the reader,
    where dropping it would leave an answer quietly short."""
    content = [{"type": "text", "text": "kept"}, {"type": "image", "source": "x"}]
    out = _content_to_text(content)
    assert out.startswith("kept\n")
    assert "image" in out


def test_anything_else_is_stringified():
    assert _content_to_text(42) == "42"
    assert _content_to_text(None) == "None"
