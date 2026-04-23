from dataclasses import dataclass

@dataclass
class UsageSnapshot:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
