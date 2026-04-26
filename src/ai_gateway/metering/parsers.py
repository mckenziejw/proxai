import json
import logging
from abc import ABC, abstractmethod
from ai_gateway.metering.snapshot import UsageSnapshot

log = logging.getLogger(__name__)

class UsageParser(ABC):
    def __init__(self) -> None:
        self._buffer = bytearray()
        self._snapshot = UsageSnapshot()
        self._broken = False
        # Carries a trailing `\r` from the previous chunk.  Resolved on
        # the next chunk: if it starts with `\n`, the bytes were a `\r\n`
        # pair split across the boundary; otherwise the `\r` was a
        # CR-only terminator.  Either way it becomes a single `\n` in
        # the buffer (see `feed`).
        self._pending_cr = False

    def feed(self, chunk: bytes) -> None:
        if self._broken:
            return
        try:
            # SSE spec (WHATWG) accepts \n, \r\n, OR \r as line terminators.
            # The buffer scan below only finds \n\n, so normalize incoming
            # bytes first.
            #
            # Step 1: resolve any pending \r from the previous chunk.
            # Either this chunk starts with \n (split \r\n pair, drop the
            # \n since we'll emit one \n for the pair) or it doesn't (the
            # \r was a lone terminator).  Either way emit one \n.
            if self._pending_cr:
                self._pending_cr = False
                self._buffer.extend(b"\n")
                if chunk.startswith(b"\n"):
                    chunk = chunk[1:]
            # Step 2: if this chunk ends with a bare \r, defer it — we
            # can't tell yet if the next chunk will provide the \n half.
            if chunk.endswith(b"\r"):
                self._pending_cr = True
                chunk = chunk[:-1]
            # Step 3: replace internal \r\n -> \n, then any remaining
            # internal \r -> \n.  Order matters: doing \r->\n first
            # would turn \r\n into \n\n and produce false event
            # boundaries inside CRLF events.
            chunk = chunk.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
            self._buffer.extend(chunk)
            while True:
                idx = self._buffer.find(b"\n\n")
                if idx < 0:
                    break
                raw_event = bytes(self._buffer[:idx])
                del self._buffer[: idx + 2]
                self._handle_event(raw_event)
        except Exception:
            log.exception("parser failed; ceasing updates for this stream")
            self._broken = True

    def flush(self) -> None:
        """Resolve any deferred state at end-of-stream.

        Two cases the streaming loop can leave behind:

        - A pending `\\r` whose paired `\\n` (or non-`\\n`) never arrived
          because there's no next chunk.  Promote it to `\\n` in the
          buffer.
        - A trailing event with no terminating blank line.  Real servers
          usually send `\\n\\n` at the end, but the spec doesn't require
          it; without flush, that final usage event would never be
          parsed.

        Idempotent — calling twice is harmless.
        """
        if self._broken:
            return
        if self._pending_cr:
            self._pending_cr = False
            self._buffer.extend(b"\n")
        if self._buffer:
            try:
                # Strip a single trailing \n so a stream ending "data: x\n"
                # is treated the same as one ending "data: x".  Don't do
                # the loop's `\n\n` partition here — there's no event
                # terminator left.
                raw = bytes(self._buffer).rstrip(b"\n")
                self._buffer.clear()
                if raw:
                    self._handle_event(raw)
            except Exception:
                log.exception("parser flush failed; ceasing updates for this stream")
                self._broken = True

    def snapshot(self) -> UsageSnapshot:
        return self._snapshot

    @abstractmethod
    def _handle_event(self, raw: bytes) -> None: ...

    @staticmethod
    def for_provider(provider: str) -> "UsageParser":
        if provider == "openai":
            return OpenAIUsageParser()
        if provider == "anthropic":
            return AnthropicUsageParser()
        raise ValueError(f"unknown provider: {provider}")


class OpenAIUsageParser(UsageParser):
    def _handle_event(self, raw: bytes) -> None:
        # Each event is one or more "data: ..." lines
        for line in raw.split(b"\n"):
            if not line.startswith(b"data: "):
                continue
            payload = line[len(b"data: "):].strip()
            if payload == b"[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                continue
            usage = obj.get("usage")
            if isinstance(usage, dict):
                self._snapshot.input_tokens = usage.get("prompt_tokens")
                self._snapshot.output_tokens = usage.get("completion_tokens")
                details = usage.get("prompt_tokens_details") or {}
                if isinstance(details, dict):
                    self._snapshot.cache_read_tokens = details.get("cached_tokens")


class AnthropicUsageParser(UsageParser):
    def _handle_event(self, raw: bytes) -> None:
        # Anthropic events have `event: <name>` + `data: <json>` lines
        event_name = None
        data_payload = None
        for line in raw.split(b"\n"):
            if line.startswith(b"event: "):
                event_name = line[len(b"event: "):].strip().decode("ascii", "ignore")
            elif line.startswith(b"data: "):
                data_payload = line[len(b"data: "):].strip()
        if data_payload is None:
            return
        try:
            obj = json.loads(data_payload)
        except json.JSONDecodeError:
            return
        if event_name == "message_start":
            msg = obj.get("message") or {}
            usage = msg.get("usage") or {}
            if usage:
                self._snapshot.input_tokens = usage.get("input_tokens")
                self._snapshot.output_tokens = usage.get("output_tokens")
                self._snapshot.cache_read_tokens = usage.get("cache_read_input_tokens")
                self._snapshot.cache_write_tokens = usage.get("cache_creation_input_tokens")
        elif event_name == "message_delta":
            usage = obj.get("usage") or {}
            if "output_tokens" in usage:
                self._snapshot.output_tokens = usage.get("output_tokens")
