from pathlib import Path
import pytest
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
