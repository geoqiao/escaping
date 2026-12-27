"""One GraphQL dataset, through the live and offline CLI paths."""

import json
from pathlib import Path

import pytest
import yaml
from github.Requester import Requester

from escaping_site.cli import main

_BLOG = {"id": "DC_B", "name": "Blog", "slug": "blog"}
_PAGES = {"id": "DC_P", "name": "Site Pages", "slug": "pages"}
_REPO = {"nameWithOwner": "Alice/site", "hasDiscussionsEnabled": True}
_CREATED = "2026-01-02T03:04:05Z"
_EDITED = "2026-02-01T00:00:00Z"


def _page(nodes: list, cursor: str | None = None, total: int | None = None) -> dict:
    return {
        "nodes": nodes,
        "totalCount": len(nodes) if total is None else total,
        "pageInfo": {"hasNextPage": cursor is not None, "endCursor": cursor},
    }


def _post(number: int, kind: str = "blog", category: dict = _BLOG) -> dict:
    return {
        "id": f"D_{number}",
        "number": number,
        "url": f"https://github.com/alice/site/discussions/{number}",
        "title": "Title",
        "body": "Body.",
        "author": {"login": "alice"},
        "category": category,
        "createdAt": _CREATED,
        "lastEditedAt": None,
        "updatedAt": _EDITED,
        "closed": True,
        "labels": _page([{"name": "published"}, {"name": f"type:{kind}"}]),
    }


def _response(*posts: dict) -> dict:
    return {
        "data": {
            "repository": {
                **_REPO,
                "discussionCategories": _page([_BLOG, _PAGES]),
                "discussions": _page(list(posts)),
            }
        }
    }


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("READ_TOKEN", raising=False)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", "outputs")
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", "summary")
    _config()
    return tmp_path / "build/content"


def _config(categories: list[str] | None = None, about: int | None = None) -> None:
    github: dict = {
        "source": "discussions",
        "repo": "alice/site",
        "allowed_authors": ["alice"],
    }
    if categories is not None:
        github["categories"] = categories
    Path("config.yaml").write_text(
        json.dumps(
            {
                "github": github,
                "security": {"token_env": "READ_TOKEN"},
                "about": {"discussion_number": about} if about else {},
            }
        )
    )


def _offline(data: dict) -> int:
    Path("data.json").write_text(json.dumps(data))
    return main(["export", "--discussions-json", "data.json"])


def _files(site: Path) -> dict[Path, bytes]:
    return {p.relative_to(site): p.read_bytes() for p in site.rglob("*") if p.is_file()}


def test_export_discussions_v2(site: Path) -> None:
    _config(["bLoG", "PAGES"], 3)
    post = _post(1)
    # Repositories hosting organization discussions return this canonical URL.
    post.update(
        url="https://github.com/orgs/alice/discussions/1",
        lastEditedAt=_EDITED,
        body="---\nslug: my-post\n---\nBody.",
    )
    idea = _post(2, "idea")
    draft = _post(5)
    draft["labels"] = _page([{"name": "type:blog"}])
    data = _response(
        post,
        idea,
        _post(3, "about", _PAGES),
        _post(4, "bad"),
        draft,
        _post(6) | {"author": {"login": "mallory"}},
    )
    assert _offline(data) == 2
    first = _files(site)
    manifest = json.loads(first[Path("manifest.json")])
    assert manifest.keys() == {
        "export_version",
        "source",
        "repository",
        "blog",
        "ideas",
        "about",
        "skipped_discussions",
    }
    assert (manifest["export_version"], manifest["source"], manifest["repository"]) == (
        2,
        "discussions",
        "alice/site",
    )
    assert manifest["skipped_discussions"] == [4]
    assert manifest["blog"] == [
        {
            "path": "blog/my-post.md",
            "discussion_id": "D_1",
            "discussion_number": 1,
            "discussion_url": post["url"],
            "category": "Blog",
            "type": "blog",
            "title": "Title",
            "slug": "my-post",
            "description": "Body.",
            "created_date": "2026-01-02",
            "update_date": "2026-01-02",
            "published_at": _CREATED,
            "updated_at": _EDITED,
            "tags": [],
        }
    ]
    assert [item["path"] for item in manifest["ideas"]] == ["ideas/2.md"]
    assert manifest["ideas"][0]["updated_at"] == _CREATED
    assert manifest["about"]["category"] == "Site Pages"
    for entry in [*manifest["blog"], *manifest["ideas"], manifest["about"]]:
        path = entry.pop("path")
        _, head, body = first[Path(path)].decode().split("---\n")
        assert (
            "issue_number" not in entry
            and yaml.safe_load(head) == entry
            and body == "\nBody.\n"
        )
    assert "skipped-discussions=4\n" in Path("outputs").read_text()
    assert (
        "[#4](https://github.com/alice/site/discussions/4) | Discussion #4:"
        in Path("summary").read_text()
    )
    idea["updatedAt"] = "2026-12-01T00:00:00Z"
    data["data"]["repository"]["discussions"]["nodes"].reverse()
    assert _offline(data) == 2 and _files(site) == first


@pytest.mark.parametrize(
    "categories,expected",
    [
        (None, [2, 1]),
        (["dc_b"], [1]),
        (["SITE PAGES"], [2]),
        (["pages", "blog"], [2, 1]),
    ],
)
def test_selection_and_about(
    site: Path, categories: list[str] | None, expected: list[int]
) -> None:
    _config(categories)
    data = _response(_post(1), _post(2, "blog", _PAGES))
    assert _offline(data) == 0
    first = _files(site)
    assert [
        p["discussion_number"] for p in json.loads(first[Path("manifest.json")])["blog"]
    ] == expected
    for about in [1, 99]:
        _config(categories, about)
        assert _offline(data) == 1 and _files(site) == first
        assert f"/discussions/{about}" in Path("summary").read_text()


def test_snapshot_source_and_safety(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["export", "--issues-json", "missing"]) == 1
    assert "--issues-json" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        main(["export", "--issues-json", "a", "--discussions-json", "b"])
    assert (
        main(["export", "--discussions-json", "missing", "--output", "../unsafe"]) == 1
    )
    assert "parent-directory" in capsys.readouterr().err
    Path("config.yaml").write_text("{}")
    assert main(["export", "--discussions-json", "missing"]) == 1
    assert "--discussions-json" in capsys.readouterr().err
    assert not site.exists()


def test_invalid_snapshot_never_replaces_output(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _offline(_response(_post(1))) == 0
    first = _files(site)
    post = _post(1)
    for data in [
        _response(post, _post(2) | {"id": "D_1"}),
        _response(post, post | {"id": "D_2"}),
        _response(post | {"author": None}),
        _response(post | {"author": {"login": " "}}),
        _response(
            post | {"url": "https://github.com/private-value/site/discussions/1"}
        ),
        _response(post | {"labels": _page([], "more", 1)}),
        _response(post) | {"errors": [{"message": "private-value"}]},
        *[
            {"data": {"repository": _response(post)["data"]["repository"] | changes}}
            for changes in [
                {"nameWithOwner": "private-value/site"},
                {"hasDiscussionsEnabled": False},
                {"discussions": _page([], total=4)},
            ]
        ],
    ]:
        assert _offline(data) == 1 and _files(site) == first
    _config(["Blog", "private-value"])
    assert _offline(_response(post)) == 1 and _files(site) == first
    output = capsys.readouterr()
    assert "private-value" not in output.out + output.err + Path("summary").read_text()


def test_complete_empty_collection_withdraws_last_post(site: Path) -> None:
    _config(["Blog"])
    assert _offline(_response(_post(1))) == 0
    assert (site / "blog/1.md").exists()
    assert _offline(_response()) == 0
    assert not (site / "blog/1.md").exists()
    assert json.loads((site / "manifest.json").read_text()) == {
        "export_version": 2,
        "source": "discussions",
        "repository": "alice/site",
        "blog": [],
        "ideas": [],
        "about": None,
        "skipped_discussions": [],
    }


def test_discussion_errors_hide_values(
    site: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = _response(
        _post(1) | {"body": "---\ndescription: [private-value\n---\nBody."},
        _post(2, "private-value"),
        _post(3)
        | {
            "labels": _page(
                [
                    {"name": label}
                    for label in ["published", "type:blog", "tag:private-value!"]
                ]
            )
        },
    )
    assert _offline(data) == 2
    assert json.loads((site / "manifest.json").read_text())["skipped_discussions"] == [
        1,
        2,
        3,
    ]
    captured = capsys.readouterr()
    assert (
        "private-value" not in captured.err + captured.out + Path("summary").read_text()
    )


def test_online_nested_pagination_and_partial_failures(
    site: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("READ_TOKEN", "private-value")
    post = _post(1)
    post["labels"] = _page([{"name": "type:blog"}], "tags", 2)
    mode = "ok"

    def graphql(self: Requester, query: str, variables: dict) -> tuple[dict, dict]:
        assert "comments" not in query
        cursor = variables.get("cursor")
        if "node(" in query:
            assert variables["id"] == "D_1" and cursor == "tags"
            if mode == "exception":
                raise RuntimeError("private-value")
            return {}, {
                "data": {
                    "node": {
                        "id": "D_2" if mode == "wrong_node" else "D_1",
                        "labels": _page([{"name": "published"}], total=2),
                    }
                }
            }
        if "discussionCategories(" in query:
            page = (
                _page([_BLOG], "categories", 2)
                if not cursor
                else _page([_PAGES], total=2)
            )
            return {}, {"data": {"repository": {**_REPO, "discussionCategories": page}}}
        if cursor is None:
            page = _page([post], "more", 3 if mode == "cycle" else 2)
        else:
            assert cursor == "more"
            if mode == "cycle":
                page = _page([_post(2)], "more", 3)
            else:
                page = _page([_post(2)], total=2)
        response = {"data": {"repository": {**_REPO, "discussions": page}}}
        if cursor and mode == "errors":
            response["errors"] = [{"message": "private-value"}]
        return {}, response

    monkeypatch.setattr(Requester, "graphql_query", graphql)
    assert main(["export"]) == 0
    first = _files(site)
    assert Path("blog/1.md") in first and Path("blog/2.md") in first
    for mode in ("exception", "errors", "cycle", "wrong_node"):
        assert main(["export"]) == 1 and _files(site) == first, mode
    output = capsys.readouterr()
    assert "private-value" not in output.out + output.err + Path("summary").read_text()
