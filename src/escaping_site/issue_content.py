"""Shared content rules for GitHub Issues and Discussions.

Selection, the About choice, content rules and defaults of Issue Content v1.
``escaping-site export`` writes each entry as a Markdown file. Nothing in this
module determines site URLs, pages or appearance.

A body is rendered and sanitized here only to judge it and to derive the
default description; the site renders the exported Markdown itself.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from html.parser import HTMLParser
from operator import attrgetter
from typing import NoReturn

from .build_result import Diagnostic
from .config import Source
from .content_validation import (
    CONTENT_TYPES,
    parse_authored_date,
    render_body,
    tag_key,
    validate_authored_content,
)
from .models.issue_snapshot import ContentSnapshot, DiscussionIdentity
from .utils.frontmatter import FrontMatterError, ParsedFrontMatter, parse_front_matter

IssueSource = Callable[[], Sequence[ContentSnapshot]]


@dataclass(frozen=True)
class ContentRules:
    """Who may publish and which post is About."""

    allowed_authors: tuple[str, ...]
    about_issue_number: int | None = None
    source: Source = "issues"
    about_discussion_number: int | None = None

    @property
    def about_number(self) -> int | None:
        return (
            self.about_discussion_number
            if self.source == "discussions"
            else self.about_issue_number
        )


@dataclass(frozen=True)
class Entry:
    """One published post, every value resolved.

    ``slug`` is empty unless ``type`` is ``blog``. ``body_html`` is sanitized,
    with links as the author wrote them.
    """

    number: int
    discussion: DiscussionIdentity | None
    type: str
    title: str
    slug: str
    description: str
    created_date: str
    update_date: str
    published_at: datetime
    updated_at: datetime
    tags: tuple[str, ...]
    body_markdown: str
    body_html: str

    @property
    def issue_number(self) -> int:
        """Compatibility for v1 callers."""
        return self.number


@dataclass(frozen=True)
class IssueContent:
    """Published entries, Blog posts and Ideas newest first.

    ``skipped`` Issues are left out but do not stop a build or an export.
    """

    blogs: tuple[Entry, ...] = ()
    ideas: tuple[Entry, ...] = ()
    about: Entry | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    skipped: tuple[int, ...] = ()

    @property
    def has_errors(self) -> bool:
        """Errors that stop publication; a Skipped Issue's errors do not."""
        return any(
            d.severity == "error" and d.number not in self.skipped
            for d in self.diagnostics
        )


def newest_first[T](items: Sequence[T]) -> tuple[T, ...]:
    # At the same time, the higher Issue number is the newer.
    return tuple(sorted(items, key=attrgetter("published_at", "number"), reverse=True))


def compile_issues(
    rules: ContentRules, snapshots: Sequence[ContentSnapshot]
) -> IssueContent:
    """Compile posts into entries.

    A content error in one post skips that post. Duplicate identities
    and errors with the configured About selection stop the whole run.
    """
    return _Compiler(rules).compile(snapshots)


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFC", value).casefold()


def _label_values(labels: tuple[str, ...], prefix: str) -> list[str]:
    """Normalized values of ``prefix``-labels, e.g. ``type:Blog`` -> ``blog``."""
    return [
        normalized[len(prefix) :]
        for label in labels
        if (normalized := _normalize(label)).startswith(prefix)
    ]


def _tag_names(labels: tuple[str, ...]) -> list[str]:
    """Tag display names as written after ``tag:``, first spelling per key."""
    names: dict[str, str] = {}
    for label in labels:
        text = unicodedata.normalize("NFC", label)
        if text.casefold().startswith("tag:"):
            name = text[4:].strip()
            names.setdefault(tag_key(name), name)
    return list(names.values())


class _VisibleBodyText(HTMLParser):
    """Extract text from sanitized HTML, preserving inline adjacency.

    Mermaid source is left out: readers see the diagram, not its source.
    """

    _BREAKS = frozenset(
        [
            "p",
            "div",
            "br",
            "hr",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "ul",
            "ol",
            "li",
            "dl",
            "dt",
            "dd",
            "table",
            "thead",
            "tbody",
            "tfoot",
            "tr",
            "td",
            "th",
            "caption",
            "pre",
            "blockquote",
            "section",
            "article",
            "header",
            "footer",
            "aside",
            "nav",
            "figure",
            "figcaption",
            "details",
            "summary",
            "hgroup",
        ]
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._in_diagram = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if (
            tag == "code"
            and "language-mermaid" in (dict(attrs).get("class") or "").split()
        ):
            self._in_diagram = True
        if tag in self._BREAKS:
            self.parts.append(" ")

    def handle_endtag(self, tag: str) -> None:
        if tag == "code":
            self._in_diagram = False
        if tag in self._BREAKS:
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        if not self._in_diagram:
            self.parts.append(data)


def _body_description(body_html: str) -> str:
    parser = _VisibleBodyText()
    parser.feed(body_html)
    parser.close()
    return " ".join("".join(parser.parts).split())[:50]


class _SkipIssueError(Exception):
    """Stop compiling one Issue; its diagnostics are already recorded."""


class _Compiler:
    def __init__(self, rules: ContentRules) -> None:
        self._rules = rules
        self._kind = "Discussion" if rules.source == "discussions" else "Issue"
        self._about_field = f"about.{self._kind.lower()}_number"
        self._diagnostics: list[Diagnostic] = []
        self._skipped: list[int] = []
        self._slugs: dict[str, int] = {}
        # The renderer and sanitizer have fixed settings. Reuse their result
        # for identical Markdown only within this compilation.
        self._render_body = cache(render_body)

    def compile(self, snapshots: Sequence[ContentSnapshot]) -> IssueContent:
        discussions = self._rules.source == "discussions"
        if any((s.discussion is not None) != discussions for s in snapshots):
            return IssueContent(
                diagnostics=(
                    Diagnostic(
                        "error",
                        "SOURCE_MISMATCH",
                        "snapshot does not match github.source",
                    ),
                )
            )
        counts = Counter(snapshot.number for snapshot in snapshots)
        duplicates = sorted(number for number, count in counts.items() if count > 1)
        if duplicates:
            return IssueContent(
                diagnostics=tuple(
                    self._error(
                        number,
                        f"{self._kind.upper()}_NUMBER_DUPLICATE",
                        f"duplicate {self._kind} number",
                        "number",
                    )
                    for number in duplicates
                )
            )

        entries: dict[str, list[Entry]] = {"blog": [], "idea": [], "about": []}
        configured = self._rules.about_number
        configured_seen = False

        # Oldest first, so an earlier Issue keeps a contested slug or About role.
        for snapshot in sorted(snapshots, key=lambda item: item.number):
            is_about = snapshot.number == configured
            configured_seen = configured_seen or is_about
            try:
                entry = self._compile_one(snapshot, is_about=is_about)
            except _SkipIssueError:
                if not is_about:
                    self._skipped.append(snapshot.number)
                continue
            if entry is not None:
                entries[entry.type].append(entry)

        if configured is not None and not configured_seen:
            self._diagnostics.append(
                Diagnostic(
                    "error",
                    "ABOUT_MISSING",
                    f"{self._about_field} #{configured} was not found",
                    configured,
                    self._about_field,
                )
            )
        abouts = entries["about"]
        for extra in abouts[1:]:
            self._diagnostics.append(
                self._error(
                    extra.number,
                    "ABOUT_DUPLICATE",
                    f"another About {self._kind} (#{abouts[0].number}) is already "
                    f"published; set {self._about_field} to choose one",
                    "labels",
                )
            )
            self._skipped.append(extra.number)

        return IssueContent(
            blogs=newest_first(entries["blog"]),
            ideas=newest_first(entries["idea"]),
            about=abouts[0] if abouts else None,
            diagnostics=tuple(self._diagnostics),
            skipped=tuple(sorted(self._skipped)),
        )

    def _compile_one(
        self, snapshot: ContentSnapshot, *, is_about: bool
    ) -> Entry | None:
        if snapshot.is_pull_request:
            if is_about:
                self._fail(snapshot, "ABOUT_IS_PULL_REQUEST", "is a Pull Request")
            return None
        if not self._allowed(snapshot.author):
            if is_about:
                self._fail(snapshot, "ABOUT_UNAUTHORIZED", "author is not allowed")
            self._diagnostics.append(
                Diagnostic(
                    "warning",
                    "UNAUTHORIZED_AUTHOR",
                    f"{self._kind} #{snapshot.number}: author is not in allowed_authors",
                    snapshot.number,
                    "author",
                )
            )
            return None
        if not self._published(snapshot.labels):
            if is_about:
                self._fail(snapshot, "ABOUT_UNPUBLISHED", "has no published label")
            return None

        content_type = self._content_type(snapshot)
        if is_about and content_type != "about":
            self._fail(snapshot, "ABOUT_TYPE_INVALID", "must use the type:about label")
        if not is_about and content_type == "about":
            configured = self._rules.about_number
            if configured is not None:
                self._fail(
                    snapshot,
                    "ABOUT_NOT_SELECTED",
                    f"is type:about but {self._about_field} selects #{configured}",
                )

        parsed = self._parse(snapshot)
        tags = _tag_names(snapshot.labels)
        default_created_date = snapshot.created_at.astimezone(UTC).date()
        self._check(
            snapshot,
            validate_authored_content(
                snapshot.title,
                content_type,
                tags,
                parsed,
                default_created_date=default_created_date,
            ),
        )
        body_html, body_errors = self._render_body(parsed.body)
        self._check(snapshot, body_errors)
        if body_html is None:
            raise _SkipIssueError
        slug = ""
        if content_type == "blog":
            slug = str(parsed.fields.get("slug", snapshot.number))
            self._claim_slug(snapshot, slug)
        fields = parsed.fields
        created_date = (
            parse_authored_date(str(fields["created_date"]))
            if "created_date" in fields
            else default_created_date
        )
        update_date = (
            parse_authored_date(str(fields["update_date"]))
            if "update_date" in fields
            else created_date
        )
        return Entry(
            number=snapshot.number,
            discussion=snapshot.discussion,
            type=content_type,
            title=snapshot.title,
            slug=slug,
            description=(
                str(fields["description"])
                if "description" in fields
                else _body_description(body_html)
            ),
            created_date=created_date.isoformat(),
            update_date=update_date.isoformat(),
            published_at=snapshot.created_at,
            updated_at=snapshot.updated_at,
            tags=tuple(tags),
            body_markdown=parsed.body,
            body_html=body_html,
        )

    def _content_type(self, snapshot: ContentSnapshot) -> str:
        values = _label_values(snapshot.labels, "type:")
        unknown = [value for value in values if value not in CONTENT_TYPES]
        if unknown:
            self._fail(
                snapshot,
                "TYPE_LABEL_UNKNOWN",
                f"unknown type label type:{unknown[0]} "
                "(use type:blog, type:idea or type:about)",
                "labels",
            )
        if len(values) != 1:
            code = "TYPE_LABEL_MISSING" if not values else "TYPE_LABEL_MULTIPLE"
            self._fail(
                snapshot,
                code,
                "needs exactly one of type:blog, type:idea or type:about",
                "labels",
            )
        return values[0]

    def _parse(self, snapshot: ContentSnapshot) -> ParsedFrontMatter:
        try:
            parsed = parse_front_matter(snapshot.body)
        except FrontMatterError as exc:
            self._fail(snapshot, exc.code, exc.message, exc.field)
        self._check(
            snapshot,
            [
                Diagnostic(
                    "error",
                    "FRONT_MATTER_UNKNOWN_FIELD",
                    f"unknown front matter field: {field}",
                    field=field,
                )
                for field in parsed.unknown_fields
            ],
        )
        return parsed

    def _claim_slug(self, snapshot: ContentSnapshot, slug: str) -> None:
        owner = self._slugs.setdefault(slug, snapshot.number)
        if owner != snapshot.number:
            self._fail(
                snapshot,
                "SLUG_DUPLICATE",
                f"slug {slug!r} is already used by {self._kind} #{owner}",
                "slug",
            )

    def _check(self, snapshot: ContentSnapshot, errors: Sequence[Diagnostic]) -> None:
        if not errors:
            return
        for error in errors:
            self._diagnostics.append(
                self._error(snapshot.number, error.code, error.message, error.field)
            )
        raise _SkipIssueError

    def _fail(
        self,
        snapshot: ContentSnapshot,
        code: str,
        message: str,
        field: str | None = None,
    ) -> NoReturn:
        self._diagnostics.append(self._error(snapshot.number, code, message, field))
        raise _SkipIssueError

    def _allowed(self, author: str) -> bool:
        return any(
            _normalize(author) == _normalize(value)
            for value in self._rules.allowed_authors
        )

    @staticmethod
    def _published(labels: tuple[str, ...]) -> bool:
        return any(_normalize(label) == "published" for label in labels)

    def _error(
        self, number: int, code: str, message: str, field: str | None = None
    ) -> Diagnostic:
        # Keep v1 diagnostics stable. Parser errors and label diagnostics
        # can include authored values, so use safe descriptions for v2.
        if self._rules.source == "discussions":
            message = {
                "FRONT_MATTER_INVALID_YAML": "invalid YAML in front matter",
                "FRONT_MATTER_DUPLICATE_KEY": "duplicate key in front matter",
                "FRONT_MATTER_UNKNOWN_FIELD": "unknown front matter field",
                "TAG_INVALID": "invalid tag, use letters, digits, spaces or hyphens (at most 50 characters)",
                "TYPE_LABEL_UNKNOWN": "unknown type label (use type:blog, type:idea or type:about)",
                "SLUG_DUPLICATE": "another Discussion already uses this slug",
            }.get(code, message)
        return Diagnostic(
            "error", code, f"{self._kind} #{number}: {message}", number, field
        )
