"""Printer capability tags and the jobs that need them (#1306).

A capability is a free-text tag on a printer ("Enclosure", "Hardened nozzle").
A queued job may name tags it needs; only a printer that has all of them takes
it. Compared without case, stored as the user wrote them.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

MAX_TAGS = 20
MAX_TAG_LENGTH = 40


def clean_tags(tags: Iterable[object] | None) -> list[str]:
    """Trimmed, de-duplicated tags in the order given. Raises ValueError on bad input."""
    out: list[str] = []
    seen: set[str] = set()
    for tag in tags or []:
        if not isinstance(tag, str):
            raise ValueError("A capability must be text")
        text = " ".join(tag.split())
        if not text or text.casefold() in seen:
            continue
        if len(text) > MAX_TAG_LENGTH:
            raise ValueError(f"A capability can be at most {MAX_TAG_LENGTH} characters")
        seen.add(text.casefold())
        out.append(text)
    if len(out) > MAX_TAGS:
        raise ValueError(f"At most {MAX_TAGS} capabilities")
    return out


def missing_tags(have: Iterable[str] | None, need: Iterable[str] | None) -> list[str]:
    """The needed tags a printer does not have."""
    owned = {tag.casefold() for tag in have or []}
    return [tag for tag in need or [] if tag.casefold() not in owned]


def fitting_printers(capabilities: Mapping[int, Iterable[str] | None], need: Iterable[str]) -> frozenset[int]:
    need = list(need)
    return frozenset(pid for pid, have in capabilities.items() if not missing_tags(have, need))
