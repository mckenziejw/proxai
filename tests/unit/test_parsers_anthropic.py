from pathlib import Path
from ai_gateway.metering.parsers import AnthropicUsageParser

FIX = Path(__file__).parent.parent / "fixtures" / "sse"

def _feed_in_chunks(parser, data: bytes, chunk_size: int = 9):
    for i in range(0, len(data), chunk_size):
        parser.feed(data[i : i + chunk_size])

def test_basic():
    p = AnthropicUsageParser()
    _feed_in_chunks(p, FIX.joinpath("anthropic_basic.bin").read_bytes())
    s = p.snapshot()
    assert s.input_tokens == 12
    assert s.output_tokens == 6
    assert s.cache_read_tokens == 0
    assert s.cache_write_tokens == 0

def test_cached():
    p = AnthropicUsageParser()
    _feed_in_chunks(p, FIX.joinpath("anthropic_cached.bin").read_bytes())
    s = p.snapshot()
    assert s.input_tokens == 200
    assert s.output_tokens == 20
    assert s.cache_read_tokens == 150
    assert s.cache_write_tokens == 50

def test_truncated_keeps_message_start_values():
    p = AnthropicUsageParser()
    data = FIX.joinpath("anthropic_basic.bin").read_bytes()
    # Feed only the message_start event and some of the next
    cutoff = data.index(b"event: message_delta")
    p.feed(data[:cutoff])
    s = p.snapshot()
    assert s.input_tokens == 12
    assert s.output_tokens == 1   # from message_start, pre-delta


# ---------------------------------------------------------------------------
# Issue 3: CRLF SSE — Anthropic events span two lines (`event:` and
# `data:`) so they're especially exposed to faulty CRLF normalization.
# ---------------------------------------------------------------------------

def test_crlf_anthropic_message_start_parsed():
    p = AnthropicUsageParser()
    body = (
        b'event: message_start\r\n'
        b'data: {"message": {"usage": {"input_tokens": 12, "output_tokens": 1, '
        b'"cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}\r\n'
        b'\r\n'
        b'event: message_delta\r\n'
        b'data: {"usage": {"output_tokens": 6}}\r\n'
        b'\r\n'
    )
    p.feed(body)
    s = p.snapshot()
    assert s.input_tokens == 12
    assert s.output_tokens == 6


# ---------------------------------------------------------------------------
# Issue 5 (round 6): multi-line `data:` events.
# ---------------------------------------------------------------------------

def test_multi_line_data_message_start_parsed():
    """An Anthropic message_start event with folded `data:` must parse
    correctly — the previous parser kept only the last `data:` line."""
    p = AnthropicUsageParser()
    body = (
        b'event: message_start\n'
        b'data: {\n'
        b'data:   "message": {\n'
        b'data:     "usage": {\n'
        b'data:       "input_tokens": 33,\n'
        b'data:       "output_tokens": 1,\n'
        b'data:       "cache_read_input_tokens": 7,\n'
        b'data:       "cache_creation_input_tokens": 3\n'
        b'data:     }\n'
        b'data:   }\n'
        b'data: }\n'
        b'\n'
    )
    p.feed(body)
    s = p.snapshot()
    assert s.input_tokens == 33
    assert s.output_tokens == 1
    assert s.cache_read_tokens == 7
    assert s.cache_write_tokens == 3


def test_crlf_anthropic_split_at_cr_lf_boundary():
    """Chunk1 ends with \\r right at an event boundary; chunk2 starts
    with \\n.  Without cross-chunk state, the parser would synthesize a
    false \\n\\n boundary inside the message_start event and parse two
    half-events instead of one — losing usage."""
    p = AnthropicUsageParser()
    # Build the same body but split at one of the boundary CRLFs.
    body = (
        b'event: message_start\r\n'
        b'data: {"message": {"usage": {"input_tokens": 12, "output_tokens": 1, '
        b'"cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}\r\n'
        b'\r\n'
        b'event: message_delta\r\n'
        b'data: {"usage": {"output_tokens": 6}}\r\n'
        b'\r\n'
    )
    # Find the position right after the FIRST \r in the inter-event \r\n\r\n.
    sep = b'\r\n\r\n'
    sep_idx = body.index(sep)
    split = sep_idx + 1  # right after the first \r
    p.feed(body[:split])
    p.feed(body[split:])
    s = p.snapshot()
    assert s.input_tokens == 12
    assert s.output_tokens == 6
