"""Bounded path-free sandbox diagnostic evidence."""

from __future__ import annotations

import re

from .models import MAX_DIAGNOSTIC_BYTES


_ABSOLUTE = re.compile(r"(?<![A-Za-z0-9_.-])/(?:[^\s:'\"<>]+/?)+")


def redact_diagnostic(value: bytes | str) -> str:
    text = value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value
    text = text.replace("/input", "<workspace>").replace("/work", "<sandbox>")
    text = _ABSOLUTE.sub("<redacted-path>", text)
    text = "".join(" " if ord(char) < 32 and char not in "\n\t" or ord(char) == 127 else char for char in text)
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_DIAGNOSTIC_BYTES:
        text = encoded[:MAX_DIAGNOSTIC_BYTES].decode("utf-8", errors="ignore")
    return text
