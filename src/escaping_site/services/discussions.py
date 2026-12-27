"""Read complete Discussion connections. Never publish a partial GraphQL result."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from datetime import datetime
from pathlib import Path

from escaping_site.config import GithubConfig
from escaping_site.models.issue_snapshot import ContentSnapshot, DiscussionIdentity

_CATEGORIES = """
query Categories($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner hasDiscussionsEnabled
    discussionCategories(first: 100, after: $cursor) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes { id name slug }
    }
  }
}
"""

_DISCUSSIONS = """
query Discussions($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    nameWithOwner hasDiscussionsEnabled
    discussions(first: 20, after: $cursor, states: [OPEN, CLOSED],
                orderBy: {field: CREATED_AT, direction: ASC}) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes {
        id number url title body createdAt lastEditedAt
        author { login }
        category { id }
        labels(first: 100) {
          totalCount pageInfo { hasNextPage endCursor }
          nodes { name }
        }
      }
    }
  }
}
"""

_LABELS = """
query Labels($id: ID!, $cursor: String!) {
  node(id: $id) {
    ... on Discussion {
      id
      labels(first: 100, after: $cursor) {
        totalCount pageInfo { hasNextPage endCursor }
        nodes { name }
      }
    }
  }
}
"""

type Query = Callable[[str, dict], tuple[dict, dict]]


class DiscussionReadError(ValueError):
    """A safe explanation, without response data, credentials or exception text."""


def _required(value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DiscussionReadError("missing or invalid Discussion field")
    return value


def _data(response: object) -> dict:
    if not isinstance(response, dict) or not isinstance(response.get("data"), dict):
        raise DiscussionReadError("invalid GraphQL response")
    if "errors" in response:
        raise DiscussionReadError("GitHub returned GraphQL errors")
    return response["data"]


def _nodes(page: dict, more: Callable[[str], dict] | None) -> Iterator[dict]:
    """Each connection owns its cursors and must account for every node."""
    total = page["totalCount"]
    if type(total) is not int or total < 0:
        raise DiscussionReadError("invalid GraphQL totalCount")
    seen: set[str] = set()
    count = 0
    while True:
        nodes = page["nodes"]
        info = page["pageInfo"]
        if not isinstance(nodes, list) or page["totalCount"] != total:
            raise DiscussionReadError("GraphQL connection changed during export")
        count += len(nodes)
        if info["hasNextPage"] is False:
            if count != total:
                raise DiscussionReadError("incomplete GraphQL connection")
            yield from nodes
            return
        cursor = _required(info["endCursor"])
        if (
            info["hasNextPage"] is not True
            or cursor in seen
            or not nodes
            or count >= total
            or more is None
        ):
            raise DiscussionReadError("invalid or incomplete GraphQL pagination")
        seen.add(cursor)
        yield from nodes
        page = more(cursor)


def _categories(
    nodes: Iterator[dict], selectors: list[str] | None
) -> tuple[dict[str, str], set[str]]:
    categories: dict[str, str] = {}
    aliases: dict[str, set[str]] = {}
    for node in nodes:
        key = _required(node["id"])
        if key in categories:
            raise DiscussionReadError("duplicate Discussion category")
        categories[key] = _required(node["name"])
        for value in (key, categories[key], _required(node["slug"])):
            aliases.setdefault(value.casefold(), set()).add(key)
    if selectors is None:
        return categories, set(categories)
    selected = set()
    for selector in selectors:
        matches = aliases.get(selector.casefold(), set())
        if len(matches) != 1:
            raise DiscussionReadError(
                "github.categories contains a missing or ambiguous category"
            )
        selected.update(matches)
    return categories, selected


def _snapshot(
    post: dict, config: GithubConfig, category: str, query: Query | None
) -> ContentSnapshot:
    node_id = post["id"]

    def more_labels(cursor: str) -> dict:
        if query is None:
            raise DiscussionReadError("incomplete Discussion labels in snapshot")
        _, response = query(_LABELS, {"id": node_id, "cursor": cursor})
        node = _data(response)["node"]
        if node["id"] != node_id:
            raise DiscussionReadError("Discussion changed during label pagination")
        return node["labels"]

    labels = tuple(
        _required(label["name"]) for label in _nodes(post["labels"], more_labels)
    )
    if len(set(labels)) != len(labels):
        raise DiscussionReadError("duplicate Discussion label")
    author = post["author"]
    if (
        not isinstance(author, dict)
        or not isinstance(author.get("login"), str)
        or not author["login"].strip()
    ):
        raise DiscussionReadError("Discussion has no author")
    url = _required(post["url"])
    # An organization may host its Discussions in this repository.
    if url.casefold() not in {
        f"https://github.com/{base}/discussions/{post['number']}".casefold()
        for base in (config.repo, f"orgs/{config.owner}")
    }:
        raise DiscussionReadError(
            "Discussion URL does not match github.repo and number"
        )
    created = datetime.fromisoformat(post["createdAt"])
    edited = post["lastEditedAt"]
    if not isinstance(post["title"], str) or not isinstance(post["body"], str):
        raise DiscussionReadError("invalid Discussion title or body")
    return ContentSnapshot(
        number=post["number"],
        title=post["title"],
        body=post["body"],
        author=author["login"],
        labels=labels,
        created_at=created,
        updated_at=created if edited is None else datetime.fromisoformat(edited),
        discussion=DiscussionIdentity(node_id, url, category),
    )


def read_discussions(
    config: GithubConfig, *, query: Query | None = None, path: Path | None = None
) -> list[ContentSnapshot]:
    """Replay a complete GraphQL response offline or page through GitHub."""
    offline = None
    if path is not None:
        try:
            offline = json.loads(path.expanduser().read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError):
            raise DiscussionReadError(
                "could not read --discussions-json as UTF-8 JSON"
            ) from None
    owner, name = config.repo.split("/")

    def connection(document: str, field: str) -> Iterator[dict]:
        def fetch(cursor: str | None) -> dict:
            if query is None:
                response = offline
            else:
                _, response = query(
                    document, {"owner": owner, "name": name, "cursor": cursor}
                )
            repo = _data(response)["repository"]
            if repo["hasDiscussionsEnabled"] is not True:
                raise DiscussionReadError("Discussions are disabled for github.repo")
            if _required(repo["nameWithOwner"]).casefold() != config.repo.casefold():
                raise DiscussionReadError(
                    "Discussion repository does not match github.repo"
                )
            return repo[field]

        return _nodes(fetch(None), fetch if query else None)

    categories, selected = _categories(
        connection(_CATEGORIES, "discussionCategories"), config.categories
    )
    ids: set[str] = set()
    numbers: set[int] = set()
    snapshots = []
    for post in connection(_DISCUSSIONS, "discussions"):
        node_id = _required(post["id"])
        number = post["number"]
        if type(number) is not int or number < 1:
            raise DiscussionReadError("invalid Discussion number")
        if node_id in ids or number in numbers:
            raise DiscussionReadError("duplicate Discussion ID or number")
        ids.add(node_id)
        numbers.add(number)
        category = _required(post["category"]["id"])
        if category not in categories:
            raise DiscussionReadError("unknown Discussion category")
        if category in selected:
            snapshots.append(_snapshot(post, config, categories[category], query))
    return snapshots
