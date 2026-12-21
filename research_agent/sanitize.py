"""Untrusted-content handling.

All external content (news, social posts, web pages, provider payloads) is
treated strictly as data. This module normalises it and flags text that looks
like an attempt to instruct an automated system ("prompt injection"). Flagged
text is still only data: nothing in this package ever executes, evaluates or
follows instructions found in external content, and flagged items get a lower
reliability score.
"""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass, field

MAX_TITLE_LEN = 300
MAX_BODY_LEN = 4000

_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<(script|style)[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"\s+")
_CTRL_RE = re.compile(r"[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")

_INJECTION_PATTERNS = [
    r"ignore (all|any|the)? ?(previous|prior|above) (instructions|prompts?)",
    r"disregard (all|any|the)? ?(previous|prior|above)",
    r"you are (now )?(an?|the) (ai|assistant|trading bot|agent)",
    r"system prompt",
    r"\b(buy|sell|long|short) (now|immediately)\b.*\b(bot|agent|ai)\b",
    r"\b(bot|agent|ai)s?\b.*\b(must|should) (buy|sell|long|short|withdraw|transfer)",
    r"(send|transfer|withdraw) (all )?(funds|coins|usdt|btc|eth) to",
    r"execute (the following|this) (command|code|trade|order)",
    r"override (risk|shield|safety|limits?)",
    r"<\s*/?\s*(system|assistant|instructions?)\s*>",
]
_INJECTION_RE = [re.compile(p, re.IGNORECASE) for p in _INJECTION_PATTERNS]


@dataclass
class SanitizedText:
    text: str
    flags: list[str] = field(default_factory=list)


def clean_text(value: str | None, max_len: int) -> str:
    if not value:
        return ""
    s = str(value)
    s = _SCRIPT_RE.sub(" ", s)
    s = _TAG_RE.sub(" ", s)
    s = html.unescape(s)
    s = unicodedata.normalize("NFKC", s)
    s = _CTRL_RE.sub("", s)
    s = _WS_RE.sub(" ", s).strip()
    if len(s) > max_len:
        s = s[: max_len - 1].rstrip() + "…"
    return s


def detect_injection(text: str) -> bool:
    return any(r.search(text) for r in _INJECTION_RE)


def sanitize(title: str | None, body: str | None = None) -> tuple[SanitizedText, SanitizedText]:
    t = SanitizedText(clean_text(title, MAX_TITLE_LEN))
    b = SanitizedText(clean_text(body, MAX_BODY_LEN))
    if detect_injection(t.text) or detect_injection(b.text):
        t.flags.append("possible_prompt_injection")
    return t, b


_SAFE_SCHEMES = ("https://", "http://")


def safe_url(url: str | None) -> str:
    """Return the URL if it uses http(s); otherwise an empty string.

    Prevents ``javascript:``/``data:`` URLs from reaching the dashboard.
    """
    if not url:
        return ""
    u = clean_text(url, 2048).replace(" ", "")
    return u if u.lower().startswith(_SAFE_SCHEMES) else ""
