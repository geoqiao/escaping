"""Immutable compiler inputs shared by both GitHub adapters."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class DiscussionIdentity:
    node_id: str
    url: str
    category: str


@dataclass(frozen=True)
class ContentSnapshot:
    number: int
    title: str
    author: str
    body: str
    labels: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    is_pull_request: bool = False
    discussion: DiscussionIdentity | None = None

    def __post_init__(self) -> None:
        # A time without a zone would be read as the build machine's local time.
        if self.created_at.utcoffset() is None or self.updated_at.utcoffset() is None:
            raise ValueError("Issue times must include a time zone")


# Keep the existing REST adapter and callers source compatible.
IssueSnapshot = ContentSnapshot
