"""Content Export: published Issues or Discussions as Markdown files.

The only output of escaping. Selection, defaults and content rules are those
of ``issue_content``. Nothing here knows a site: no address, page or look. The
files and their fields are defined in the Content Export v1 and v2 contracts.

The directory is replaced as a whole, through staging and an ownership check.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path

import yaml

from .build_result import BuildResult, Diagnostic
from .config import ContentSettings, Source
from .content_validation import tag_key
from .issue_content import (
    ContentRules,
    Entry,
    IssueContent,
    IssueSource,
    compile_issues,
)
from .output_safety import OutputContainmentError
from .output_staging import OutputStagingError, OutputStagingService
from .services.discussions import DiscussionReadError

#: Version of the exported files; a consumer checks it in ``manifest.json``.
EXPORT_VERSION = 1
#: Default ``--output``, relative to the Config directory.
DEFAULT_OUTPUT = "build/content"

_LINE_ENDING = re.compile(r"\r\n?")


class ContentExporter:
    """Check the directory -> fetch posts -> compile -> write -> publish."""

    def __init__(
        self,
        settings: ContentSettings,
        *,
        config_root: Path,
        output: str,
        issues: IssueSource,
    ) -> None:
        if not config_root.is_absolute():
            raise ValueError("ContentExporter config_root must be absolute")
        self.settings = settings
        self.config_root = config_root
        self.output = output
        self.issues = issues

    def export(self) -> BuildResult:
        try:
            staging = OutputStagingService(self.output, self.config_root, "--output")
            staging.check_replaceable()
        except (OutputContainmentError, OutputStagingError) as exc:
            return _failed("OUTPUT_UNSAFE", str(exc))

        try:
            snapshots = self.issues()
        except DiscussionReadError as exc:
            return _failed("FETCH_FAILED", str(exc))
        except Exception as exc:
            # Never show the exception text: client errors may echo request data.
            return _failed(
                "FETCH_FAILED",
                f"could not read the {self.settings.github.source.title()} of the content repository "
                f"({type(exc).__name__}); check the token and repository",
            )

        content = compile_issues(
            ContentRules(
                allowed_authors=tuple(self.settings.github.allowed_authors),
                about_issue_number=self.settings.about.issue_number,
                about_discussion_number=self.settings.about.discussion_number,
                source=self.settings.github.source,
            ),
            snapshots,
        )
        diagnostics = list(content.diagnostics)
        if content.has_errors:
            return BuildResult(False, tuple(diagnostics))

        staging_dir: Path | None = None
        try:
            staging_dir = staging.create_staging_directory()
            write_export(
                staging_dir,
                content,
                self.settings.github.repo,
                self.settings.github.source,
            )
            diagnostics.extend(staging.publish(staging_dir))
            return BuildResult(True, tuple(diagnostics), content.skipped)
        except OutputStagingError as exc:
            diagnostics.append(Diagnostic("error", "PUBLISH_FAILED", str(exc)))
            if not exc.recovery_paths and staging_dir is not None:
                diagnostics.extend(staging.cleanup(staging_dir))
            return BuildResult(False, tuple(diagnostics))
        except OSError as exc:
            diagnostics.append(Diagnostic("error", "EXPORT_FAILED", str(exc)))
            if staging_dir is not None:
                diagnostics.extend(staging.cleanup(staging_dir))
            return BuildResult(False, tuple(diagnostics))


def write_export(
    directory: Path, content: IssueContent, repository: str, source: Source = "issues"
) -> None:
    """Write one Markdown file per page and the manifest into ``directory``."""
    discussions = source == "discussions"

    def record(page: Entry, path: str) -> dict[str, object]:
        metadata = _metadata(page)
        _write(directory, path, page, metadata)
        if discussions:
            return {**metadata, "path": path}
        item: dict[str, object] = {"issue_number": page.number}
        if page.type == "blog":
            item["slug"] = page.slug
        return {**item, "path": path}

    manifest: dict[str, object] = {
        "export_version": 2 if discussions else EXPORT_VERSION,
        **({"source": source} if discussions else {}),
        "repository": repository,
        "blog": [record(post, f"blog/{post.slug}.md") for post in content.blogs],
        "ideas": [record(idea, f"ideas/{idea.number}.md") for idea in content.ideas],
        "about": record(content.about, "about.md") if content.about else None,
        f"skipped_{source}": list(content.skipped),
    }
    (directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _write(
    directory: Path, path: str, page: Entry, metadata: dict[str, object]
) -> None:
    head = yaml.safe_dump(
        metadata, allow_unicode=True, sort_keys=False, width=float("inf")
    )
    body = _LINE_ENDING.sub("\n", page.body_markdown).strip("\n")
    target = directory / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"---\n{head}---\n\n{body}\n", encoding="utf-8", newline="\n")


def _metadata(page: Entry) -> dict[str, object]:
    """Front matter of one exported file, every value resolved."""
    data: dict[str, object]
    if page.discussion is None:
        data = {"issue_number": page.number}
    else:
        data = {
            "discussion_id": page.discussion.node_id,
            "discussion_number": page.number,
            "discussion_url": page.discussion.url,
            "category": page.discussion.category,
        }
    data |= {"type": page.type, "title": page.title}
    if page.type == "blog":
        data["slug"] = page.slug
    data["description"] = page.description
    if page.type == "about":  # About shows no date and has no tags
        return data
    data |= {
        "created_date": page.created_date,
        "update_date": page.update_date,
        "published_at": _utc(page.published_at),
        "updated_at": _utc(page.updated_at),
        "tags": [{"name": name, "key": tag_key(name)} for name in page.tags],
    }
    return data


def _utc(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _failed(code: str, message: str) -> BuildResult:
    return BuildResult(False, (Diagnostic("error", code, message),))
