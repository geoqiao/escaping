"""Content Export: ``escaping-site export`` writes published Issues as Markdown files.

Selection and content rules belong to ``test_issue_compilation.py``; these
tests own the exported files and the export directory.
"""

from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

import pytest
import yaml

from escaping_site import issue_content
from escaping_site.build_result import Diagnostic
from escaping_site.cli import main
from escaping_site.output_staging import OUTPUT_MARKER

_CONFIG = """\
github:
  repo: alice/site
  allowed_authors: [alice]
site:
  title: Site
  author: Alice
  url: https://example.com/
  description: A site.
profile:
  avatar: ""
  bio: A bio.
"""


def _issue(number: int, title: str, body: str, *labels: str) -> dict[str, object]:
    return {
        "number": number,
        "title": title,
        "body": body,
        "user": {"login": "alice"},
        "labels": [{"name": name} for name in ("published", *labels)],
        "created_at": f"2026-01-0{number}T08:00:00+08:00",
        "updated_at": f"2026-02-0{number}T00:00:00Z",
        "pull_request": None,
    }


_POST = _issue(
    1,
    "Title: with a colon",
    "---\r\nslug: first-post\r\ndescription: A summary.\r\n"
    'created_date: "2025-12-31"\r\n---\r\n\r\n## Heading\r\n\r\n'
    "<details>kept as written</details>\r\n\r\n---\r\n\r\nAfter a rule.",
    "type:blog",
    "tag:Daily Life",
)
_PLAIN = _issue(2, "Plain", "No front matter.", "type:blog")
_IDEA = _issue(3, "An idea", "A thought.", "type:idea", "tag:Notes")
_ABOUT = _issue(4, "About me", "Hello.", "type:about")
_BAD = _issue(5, "Bad", "Body.", "type:blog", "tag:C++")


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "site"
    directory.mkdir()
    (directory / "config.yaml").write_text(_CONFIG, encoding="utf-8")
    # A test run on GitHub Actions must not read or write the run's own environment.
    for name in (
        "GITHUB_TOKEN",
        "GITHUB_ACTIONS",
        "GITHUB_REPOSITORY",
        "GITHUB_OUTPUT",
        "GITHUB_STEP_SUMMARY",
    ):
        monkeypatch.delenv(name, raising=False)
    return directory


def _export(site: Path, issues: list[dict[str, object]], *extra: str) -> int:
    path = site.parent / "issues.json"
    path.write_text(json.dumps(issues), encoding="utf-8")
    config = str(site / "config.yaml")
    return main(["export", "--config", config, "--issues-json", str(path), *extra])


def _read(path: Path) -> tuple[dict[str, object], str]:
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    head, body = text[4:].split("\n---\n", 1)
    return yaml.safe_load(head), body


def _tree(directory: Path) -> dict[Path, bytes]:
    return {
        path.relative_to(directory): path.read_bytes()
        for path in sorted(directory.rglob("*"))
        if path.is_file()
    }


def _tree_hash(files: dict[Path, bytes]) -> str:
    digest = sha256()
    for path, contents in files.items():
        digest.update(path.as_posix().encode() + b"\0" + sha256(contents).digest())
    return digest.hexdigest()


def test_duplicate_issue_numbers_abort_in_either_order(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _export(site, [_PLAIN, _IDEA, _ABOUT]) == 0
    directory = site / "build/content"
    original = _tree(directory)
    manifest = json.loads(original[Path("manifest.json")])
    listed = [*manifest["blog"], *manifest["ideas"], manifest["about"]]
    assert len(listed) == 3
    assert set(original) == {
        Path("manifest.json"),
        Path(OUTPUT_MARKER),
        *(Path(entry["path"]) for entry in listed),
    }
    capsys.readouterr()

    for duplicate in (
        _issue(2, "Conflicting revision", "Different text.", "type:blog"),
        _issue(2, "Conflicting type", "Different text.", "type:idea"),
    ):
        errors = []
        for issues in ([_PLAIN, duplicate], [duplicate, _PLAIN]):
            assert _export(site, issues) == 1
            errors.append(capsys.readouterr().err)
            assert _tree(directory) == original
        assert errors[0] == errors[1]
        assert "Issue #2: duplicate Issue number" in errors[0]


@pytest.mark.parametrize(
    "bodies",
    [
        ("First.", "Second.", "Third."),
        ("Repeated.",) * 3,
        ("Repeated.", "Changed.", "Repeated."),
    ],
    ids=["distinct", "repeated", "one-changed"],
)
def test_batch_body_cache_preserves_all_export_bytes(
    site: Path, monkeypatch: pytest.MonkeyPatch, bodies: tuple[str, ...]
) -> None:
    issues = [
        _issue(number, f"Post {number}", body, "type:blog")
        for number, body in enumerate(bodies, 1)
    ]
    directory = site / "build/content"
    render = issue_content.render_body
    calls: list[str] = []

    def count_render(body: str) -> tuple[str | None, tuple[Diagnostic, ...]]:
        calls.append(body)
        return render(body)

    monkeypatch.setattr(issue_content, "render_body", count_render)
    for _ in range(2):
        calls.clear()
        assert _export(site, issues) == 0
        assert calls == list(dict.fromkeys(bodies))
    cached = _tree(directory)

    monkeypatch.setattr(issue_content, "cache", lambda render: render)
    calls.clear()
    assert _export(site, issues) == 0
    assert calls == list(bodies)
    uncached = _tree(directory)
    assert len(cached) == len(uncached) == len(issues) + 2
    assert _tree_hash(cached) == _tree_hash(uncached)
    assert cached == uncached


@pytest.mark.parametrize(
    ("body", "description"),
    [
        ("![Picture](https://example.org/p.png)", ""),
        ("```mermaid-cli\nExample command.\n```", "Example command."),
        ('---\ndescription: ""\n---\nBody.', None),
    ],
    ids=["image-only", "ordinary-code", "explicit-empty"],
)
def test_export_description_contract(
    site: Path, body: str, description: str | None
) -> None:
    status = _export(site, [_issue(1, "Post", body, "type:blog")])
    directory = site / "build/content"
    manifest = json.loads((directory / "manifest.json").read_bytes())
    if description is None:
        assert status == 2 and manifest["skipped_issues"] == [1]
        assert not (directory / "blog/1.md").exists()
    else:
        assert status == 0 and manifest["skipped_issues"] == []
        assert _read(directory / "blog/1.md")[0]["description"] == description


def test_export_writes_each_published_issue_and_a_manifest(site: Path) -> None:
    assert _export(site, [_POST, _PLAIN, _IDEA, _ABOUT]) == 0

    content = site / "build/content"
    assert (content / OUTPUT_MARKER).is_file()
    assert not (site / "output").exists()  # nothing is rendered

    meta, body = _read(content / "blog/first-post.md")
    assert meta == {
        "issue_number": 1,
        "type": "blog",
        "title": "Title: with a colon",
        "slug": "first-post",
        "description": "A summary.",
        "created_date": "2025-12-31",
        "update_date": "2025-12-31",
        "published_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-02-01T00:00:00Z",
        "tags": [{"name": "Daily Life", "key": "daily-life"}],
    }
    # The Markdown is the author's: no envelope, no HTML rendering, LF endings.
    assert body == (
        "\n## Heading\n\n<details>kept as written</details>\n\n---\n\nAfter a rule.\n"
    )

    # Without front matter the contract's defaults are written out.
    meta, body = _read(content / "blog/2.md")
    assert (meta["slug"], meta["description"], meta["created_date"]) == (
        "2",
        "No front matter.",
        "2026-01-02",
    )
    assert body == "\nNo front matter.\n"

    meta, _ = _read(content / "ideas/3.md")
    assert meta["type"] == "idea" and "slug" not in meta
    assert meta["tags"] == [{"name": "Notes", "key": "notes"}]
    meta, _ = _read(content / "about.md")
    assert meta == {
        "issue_number": 4,
        "type": "about",
        "title": "About me",
        "description": "Hello.",
    }

    assert json.loads((content / "manifest.json").read_text(encoding="utf-8")) == {
        "export_version": 1,
        "repository": "alice/site",
        "blog": [
            {"issue_number": 2, "slug": "2", "path": "blog/2.md"},
            {"issue_number": 1, "slug": "first-post", "path": "blog/first-post.md"},
        ],
        "ideas": [{"issue_number": 3, "path": "ideas/3.md"}],
        "about": {"issue_number": 4, "path": "about.md"},
        "skipped_issues": [],
    }


def test_a_skipped_issue_is_left_out_and_reported(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _export(site, [_PLAIN, _BAD]) == 2

    content = site / "build/content"
    assert sorted(p.name for p in (content / "blog").iterdir()) == ["2.md"]
    manifest = json.loads((content / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["skipped_issues"] == [5] and manifest["about"] is None
    err = capsys.readouterr().err
    assert "error: Issue #5: Tag 'C++' must use letters" in err
    assert err.rstrip().endswith(
        "Exported build/content/. Skipped Issues #5; fix the errors above."
    )

    # The next export replaces the directory: a withdrawn Issue leaves no file.
    assert _export(site, [_POST]) == 0
    assert sorted(p.name for p in (content / "blog").iterdir()) == ["first-post.md"]


@pytest.mark.parametrize(
    ("output", "prepare", "message"),
    [
        ("build/mine", "build/mine/notes.md", "contains files escaping did not create"),
        ("src", "src/site.ts", "contains files escaping did not create"),
        (".git/content", None, "--output must not be inside .git"),
        ("../content", None, "parent-directory"),
    ],
)
def test_export_refuses_an_unsafe_directory(
    site: Path,
    capsys: pytest.CaptureFixture[str],
    output: str,
    prepare: str | None,
    message: str,
) -> None:
    if prepare:
        (site / prepare).parent.mkdir(parents=True)
        (site / prepare).write_text("mine", encoding="utf-8")

    assert _export(site, [_PLAIN], "--output", output) == 1

    assert message in capsys.readouterr().err
    if prepare:
        assert (site / prepare).read_text(encoding="utf-8") == "mine"
    assert not (site / output / "manifest.json").exists()


def test_export_needs_only_the_content_sections(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The rest of the file belongs to the tool that builds the site."""
    (site / "config.yaml").write_text(
        "github:\n  repo: alice/site\n  allowed_authors: [alice]\n"
        "pages:\n  ideas: false\n  about: false\n"  # a build's switches, not content
        "my_frontend:\n  accent: teal\n",
        encoding="utf-8",
    )

    assert _export(site, [_PLAIN, _IDEA, _ABOUT]) == 0

    manifest = json.loads(
        (site / "build/content/manifest.json").read_text(encoding="utf-8")
    )
    assert [item["issue_number"] for item in manifest["ideas"]] == [3]
    assert manifest["about"] == {"issue_number": 4, "path": "about.md"}
    assert "warning" not in capsys.readouterr().err

    # The content sections are still checked, field by field.
    (site / "config.yaml").write_text(
        "github:\n  repo: alice/site\n  authors: [alice]\n", encoding="utf-8"
    )
    assert _export(site, [_PLAIN]) == 1
    assert "github.authors: unknown field" in capsys.readouterr().err


def test_on_github_actions_an_empty_config_exports_this_repository(
    site: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (site / "config.yaml").write_text("", encoding="utf-8")
    assert _export(site, [_PLAIN]) == 1
    assert "github.repo" in capsys.readouterr().err

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY", "alice/site")
    # Without a token nobody can say who owns the repository.
    assert _export(site, [_PLAIN]) == 1
    assert "github.allowed_authors" in capsys.readouterr().err

    (site / "config.yaml").write_text(
        "github:\n  allowed_authors: [alice]\n", encoding="utf-8"
    )
    assert _export(site, [_PLAIN]) == 0
    manifest = json.loads(
        (site / "build/content/manifest.json").read_text(encoding="utf-8")
    )
    assert manifest["repository"] == "alice/site"


def test_an_export_can_be_committed_where_the_site_reads_it(site: Path) -> None:
    """Any folder of the repository, and the same bytes for the same Issues."""
    issues = [_POST, _PLAIN, _IDEA, _ABOUT, _BAD]
    assert _export(site, issues, "--output", "src/content") == 2
    content = site / "src/content"
    first = {
        path.relative_to(content): path.read_bytes()
        for path in content.rglob("*")
        if path.is_file()
    }
    assert Path("blog/first-post.md") in first

    # Nothing changes without a change to an Issue, so nothing is committed.
    assert _export(site, list(reversed(issues)), "--output", "src/content") == 2
    assert first == {
        path.relative_to(content): path.read_bytes()
        for path in content.rglob("*")
        if path.is_file()
    }
    # Whole tree, including ownership marker and whitespace, on ebdc189.
    assert (
        _tree_hash(_tree(content))
        == "b656d1ec7f6211ee24ab18840cee679e19bea4eb20bc161ddac1aabc9384fe95"
    )
    (site / "config.yaml").write_text(
        _CONFIG.replace("github:", "github:\n  source: issues"), encoding="utf-8"
    )
    assert _export(site, issues, "--output", "src/content") == 2
    assert _tree(content) == first
    assert [p.name for p in (site / "src").iterdir()] == ["content"]  # no leftovers
