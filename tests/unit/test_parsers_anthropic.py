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
