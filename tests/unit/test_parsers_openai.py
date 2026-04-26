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
