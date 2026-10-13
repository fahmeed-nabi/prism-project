"""Extract usage and stop reason from Anthropic Messages responses, streamed (SSE) or not."""

from __future__ import annotations

import json

from prism.gateway.pricing import Usage


class SSEUsageParser:
    """Incrementally parses an SSE byte stream; collects usage from ``message_start`` and the
    cumulative ``message_delta`` usage (which carries the final output token count)."""

    def __init__(self) -> None:
        self._buf = b""
        self.usage_fields: dict = {}
        self.stop_reason: str | None = None
        self.model: str | None = None
        self.content_types: list[str] = []

    def feed(self, chunk: bytes) -> None:
        self._buf += chunk
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            line = line.strip()
            if line.startswith(b"data:"):
                self._event(line[5:].strip())

    def _event(self, data: bytes) -> None:
        try:
            ev = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError):
            return
        t = ev.get("type")
        if t == "message_start":
            msg = ev.get("message", {})
            self.model = msg.get("model")
            self._merge(msg.get("usage") or {})
        elif t == "message_delta":
            self._merge(ev.get("usage") or {})
            self.stop_reason = (ev.get("delta") or {}).get("stop_reason") or self.stop_reason
        elif t == "content_block_start":
            self.content_types.append((ev.get("content_block") or {}).get("type", ""))

    def _merge(self, u: dict) -> None:
        for k, v in u.items():
            if v is not None:
                self.usage_fields[k] = v

    def usage(self) -> Usage:
        return Usage.from_api(self.usage_fields)


def parse_json_response(body: bytes) -> tuple[Usage, str | None, list[str]]:
    try:
        msg = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return Usage(), None, []
    types = [b.get("type", "") for b in msg.get("content") or [] if isinstance(b, dict)]
    return Usage.from_api(msg.get("usage") or {}), msg.get("stop_reason"), types
