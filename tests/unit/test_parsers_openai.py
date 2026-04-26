from pathlib import Path
from ai_gateway.metering.parsers import OpenAIUsageParser

FIX = Path(__file__).parent.parent / "fixtures" / "sse"

def _feed_in_chunks(parser, data: bytes, chunk_size: int = 7):
    for i in range(0, len(data), chunk_size):
        parser.feed(data[i : i + chunk_size])

def test_basic():
    p = OpenAIUsageParser()
    _feed_in_chunks(p, FIX.joinpath("openai_basic.bin").read_bytes())
    s = p.snapshot()
    assert s.input_tokens == 7
    assert s.output_tokens == 2
    assert s.cache_read_tokens == 0

def test_cached():
    p = OpenAIUsageParser()
    _feed_in_chunks(p, FIX.joinpath("openai_cached.bin").read_bytes())
    s = p.snapshot()
    assert s.input_tokens == 100
    assert s.output_tokens == 5
    assert s.cache_read_tokens == 80

def test_truncated_returns_partial():
    p = OpenAIUsageParser()
    data = FIX.joinpath("openai_basic.bin").read_bytes()
    p.feed(data[: len(data) // 2])
    s = p.snapshot()
    # No usage event seen yet, so fields stay None
    assert s.input_tokens is None

def test_malformed_json_does_not_raise():
    p = OpenAIUsageParser()
    p.feed(b"data: {bad json}\n\ndata: [DONE]\n\n")
    # Should not raise; snapshot fields are None
    assert p.snapshot().input_tokens is None


# ---------------------------------------------------------------------------
# Issue 3: SSE accepts \n, \r\n, OR \r as line terminators.  Servers
# (especially Windows-stack) sometimes emit CRLF; the parser used to split
# only on \n\n and silently produced no events for CRLF SSE.
# ---------------------------------------------------------------------------

def test_crlf_event_terminator_is_recognised():
    """A complete usage event delivered with CRLF terminators must be
    parsed identically to one delivered with LF."""
    p = OpenAIUsageParser()
    # Mirror an OpenAI streaming usage event but with \r\n line endings.
    body = (
        b'data: {"choices": []}\r\n\r\n'
        b'data: {"usage": {"prompt_tokens": 11, "completion_tokens": 3, '
        b'"prompt_tokens_details": {"cached_tokens": 8}}}\r\n\r\n'
        b'data: [DONE]\r\n\r\n'
    )
    p.feed(body)
    s = p.snapshot()
    assert s.input_tokens == 11
    assert s.output_tokens == 3
    assert s.cache_read_tokens == 8


def test_crlf_event_split_across_chunks():
    """Same event, fed in small chunks (typical httpx delivery)."""
    p = OpenAIUsageParser()
    body = (
        b'data: {"choices": []}\r\n\r\n'
        b'data: {"usage": {"prompt_tokens": 5, "completion_tokens": 2}}\r\n\r\n'
    )
    for i in range(0, len(body), 9):
        p.feed(body[i : i + 9])
    s = p.snapshot()
    assert s.input_tokens == 5
    assert s.output_tokens == 2


def test_cr_only_event_terminator_is_recognised():
    """\\r alone is also a valid SSE terminator per the spec, even though
    it's rarely seen in practice."""
    p = OpenAIUsageParser()
    body = (
        b'data: {"usage": {"prompt_tokens": 3, "completion_tokens": 1}}\r\r'
        b'data: [DONE]\r\r'
    )
    p.feed(body)
    s = p.snapshot()
    assert s.input_tokens == 3
    assert s.output_tokens == 1


def test_crlf_split_exactly_at_cr_lf_boundary():
    """Chunk1 ends with \\r and chunk2 starts with \\n.  Without
    cross-chunk state, the parser would normalize the \\r to \\n in
    chunk1 and the \\n in chunk2 stays \\n, producing a false \\n\\n
    event boundary that splits one event in two."""
    p = OpenAIUsageParser()
    # Two events; second carries usage.  The CRLF between them is split:
    # chunk1 ends right after the \r, chunk2 starts with \n.
    chunk1 = b'data: {"choices": []}\r'
    chunk2 = (
        b'\n\r\n'  # the \n that pairs with chunk1's \r, then the second \r\n of the boundary
        b'data: {"usage": {"prompt_tokens": 7, "completion_tokens": 4}}\r\n\r\n'
    )
    p.feed(chunk1)
    p.feed(chunk2)
    s = p.snapshot()
    # If the boundary was misinterpreted, the second event's `data:` line
    # would be parsed as a header of a third event with no data, and
    # input_tokens would still be None.
    assert s.input_tokens == 7
    assert s.output_tokens == 4


def test_pending_cr_flushes_with_cr_only_terminator():
    """Chunk1 ends with \\r, chunk2 starts with NOT \\n.  The pending \\r
    must flush as a CR-only line break, not be consumed.

    The wire stream is one usage-bearing event followed by [DONE], framed
    with CR-only event terminators (`\\r\\r`).  We split the chunk
    boundary right between the two `\\r`s of the first event terminator,
    so chunk1 ends with a bare `\\r` and chunk2 starts with another `\\r`."""
    p = OpenAIUsageParser()
    chunk1 = b'data: {"usage": {"prompt_tokens": 9, "completion_tokens": 1}}\r'
    chunk2 = b'\rdata: [DONE]\r\r'
    p.feed(chunk1)
    p.feed(chunk2)
    s = p.snapshot()
    assert s.input_tokens == 9
    assert s.output_tokens == 1


# ---------------------------------------------------------------------------
# Issue 2 (round 5): end-of-stream flush.  When a stream ends with CR-only
# terminators (or a trailing event without a blank-line terminator), the
# parser must process the deferred state on close, not silently drop it.
# ---------------------------------------------------------------------------

def test_flush_processes_final_event_after_cr_only_terminator():
    """Stream ends with `data: ...\\r\\r` and no following bytes.  The
    second \\r leaves a pending_cr; without flush, the final event is
    in the buffer with only one \\n following — never matched by the
    \\n\\n event search."""
    p = OpenAIUsageParser()
    p.feed(b'data: {"usage": {"prompt_tokens": 4, "completion_tokens": 2}}\r\r')
    # Without flush, snapshot would still be empty.
    pre = p.snapshot()
    assert pre.input_tokens is None
    p.flush()
    s = p.snapshot()
    assert s.input_tokens == 4
    assert s.output_tokens == 2


def test_flush_processes_final_event_with_lf_no_blank_line():
    """Some servers omit the trailing blank line at end of stream.  The
    parser's \\n\\n search misses the last event entirely; flush must
    process whatever's left in the buffer."""
    p = OpenAIUsageParser()
    p.feed(b'data: {"choices": []}\n\n')
    p.feed(b'data: {"usage": {"prompt_tokens": 7, "completion_tokens": 3}}\n')  # no blank line
    pre = p.snapshot()
    assert pre.input_tokens is None
    p.flush()
    s = p.snapshot()
    assert s.input_tokens == 7
    assert s.output_tokens == 3


def test_flush_is_idempotent_and_no_op_on_empty_buffer():
    p = OpenAIUsageParser()
    p.flush()  # empty buffer, no pending_cr
    p.flush()  # double-flush should be safe
    assert p.snapshot().input_tokens is None


# ---------------------------------------------------------------------------
# Issue 5 (round 6): SSE permits multi-line `data:` fields.  The parser must
# concatenate them with `\n` per spec before JSON-decoding.
# ---------------------------------------------------------------------------

def test_multi_line_data_event_parsed():
    """An event with `data:` folded across multiple lines must parse as
    one JSON document."""
    p = OpenAIUsageParser()
    body = (
        b'data: {\n'
        b'data:   "usage": {\n'
        b'data:     "prompt_tokens": 11,\n'
        b'data:     "completion_tokens": 4\n'
        b'data:   }\n'
        b'data: }\n'
        b'\n'
    )
    p.feed(body)
    s = p.snapshot()
    assert s.input_tokens == 11
    assert s.output_tokens == 4


def test_multi_line_done_marker_recognised():
    """`data: [DONE]` may also be folded; check we don't try to JSON-parse it."""
    p = OpenAIUsageParser()
    p.feed(
        b'data: [DONE]\n\n'
    )
    # Still no usage; just verifying we don't crash.
    assert p.snapshot().input_tokens is None


def test_flush_idempotent_after_normal_termination():
    """A well-terminated stream leaves an empty buffer; flush after the
    last event must not re-process anything."""
    p = OpenAIUsageParser()
    p.feed(
        b'data: {"usage": {"prompt_tokens": 1, "completion_tokens": 1}}\n\n'
        b'data: [DONE]\n\n'
    )
    s_before = p.snapshot()
    p.flush()
    s_after = p.snapshot()
    assert s_before.input_tokens == s_after.input_tokens == 1
