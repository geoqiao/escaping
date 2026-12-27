# Content Export v2 for GitHub Discussions

A repository can use GitHub Discussions as the sole content source for one
export. Each selected Discussion supplies one post and identifies its own
comment thread. The exporter never reads comments or writes to GitHub.
The default source remains `issues` and produces [Content Export v1](content-export-v1.md).

## Config and selection

```yaml
github:
  repo: alice/site
  source: discussions
  allowed_authors: [alice]
  categories: [Blog, Pages]
about:
  discussion_number: 42
security:
  token_env: GITHUB_TOKEN
```

- Omit `categories` to scan all categories. Otherwise provide a non-empty
  list of strings. Each must match exactly one category by full name, slug
  or GraphQL node ID, ignoring case. Any match includes the category.
  Categories only limit the input. Labels still choose the type.
- `about.discussion_number` is an optional positive integer. The selected
  Discussion must be in scope, authored by an allowed author, published,
  valid and labeled `type:about`. Without a selection, the lowest numbered
  eligible About wins. Issues use `about.issue_number` instead. Config
  rejects the wrong selector, both selectors together, and categories in
  Issues mode.
- The repository and author defaults follow [v1](content-export-v1.md#71-config).
  When offline, supply both explicitly. Organization repositories always
  require an explicit author list. The workflow actor never grants authorship.
- Read open and closed Discussions. Removing `published` withdraws a post.
  Closing a Discussion leaves publication unchanged. Skip unpublished posts
  and authors outside the allowlist.
- Apply [Issue Content v1](issue-content-v1.md) to the Discussion title,
  Markdown body, author and labels. This includes exactly one of
  `type:blog`, `type:idea`, `type:about`, tag rules, authored dates,
  description defaults and slug uniqueness. A missing Blog slug defaults
  to the decimal Discussion number. Give an existing article an explicit
  stable slug before switching if its number changes.

## Files

The [v1 directory safeguards and Markdown body rules](content-export-v1.md#3-directory)
apply. Each file has resolved YAML front matter, an empty line and the
author's Markdown with LF line endings. The site must escape text and safely
render or sanitize Markdown and raw HTML. Files belong exclusively to the
exporter. The same input produces the same bytes.

```text
<output>/
├── manifest.json
├── about.md
├── blog/<slug>.md
├── ideas/<discussion_number>.md
└── .escaping-output
```

## Manifest and front matter

Consumers must check `export_version` and `source`. Each manifest entry
contains the **same fields and values as its Markdown front matter**, plus
`path` relative to the output directory. An example with one Blog follows.

```json
{
  "export_version": 2,
  "source": "discussions",
  "repository": "alice/site",
  "blog": [
    {
      "discussion_id": "D_1",
      "discussion_number": 1,
      "discussion_url": "https://github.com/alice/site/discussions/1",
      "category": "Blog",
      "type": "blog",
      "title": "Title",
      "slug": "my-post",
      "description": "Body.",
      "created_date": "2026-01-02",
      "update_date": "2026-01-02",
      "published_at": "2026-01-02T03:04:05Z",
      "updated_at": "2026-02-01T00:00:00Z",
      "tags": [],
      "path": "blog/my-post.md"
    }
  ],
  "ideas": [],
  "about": null,
  "skipped_discussions": []
}
```

- Every type carries `discussion_id` (opaque GitHub node ID),
  `discussion_number` (positive integer in the repository), `discussion_url`
  (GitHub's canonical HTTPS URL, possibly under `/orgs/`), `category` (display
  name), `type`, `title` and `description`. Bind comments by repository and
  Discussion number or node ID. No entry contains `issue_number`.
- Only Blogs have `slug`. Blogs and Ideas carry `tags`, `created_date`,
  `update_date`, `published_at` and `updated_at`. Their formats and defaults
  follow [v1](content-export-v1.md#41-front-matter) with `createdAt` as
  publication time. `updated_at` uses `lastEditedAt`, falling back to
  `createdAt` when null. Comment activity that changes only GitHub's
  `updatedAt` leaves the export unchanged.
- Blog and Idea lists sort by publication time descending, then number
  descending. Without an About, `about` is null and `about.md` is absent.
  `skipped_discussions` lists invalid post numbers in ascending order.

## CLI and failure handling

```bash
escaping-site export --config config.yaml --output build/content
escaping-site export --config config.yaml --discussions-json snapshot.json
```

`--repo`, `--token-env` and `--output` work as in v1. Use the snapshot
option matching the configured source. Only one of `--issues-json` and
`--discussions-json` may be supplied.

| Exit | Result |
| --- | --- |
| 0 | Complete export |
| 2 | Export completed with invalid individual posts omitted and reported |
| 1 | Export failed and previous files remain in place |

Config errors, an invalid configured About, a missing or ambiguous category,
disabled Discussions, a repository mismatch, duplicate node IDs or numbers,
a missing author in scope, GraphQL errors or incomplete pagination fail the
whole export. A successful empty collection is valid, for example after
withdrawing the last post. On success the Actions outputs are `output` and
`skipped-discussions` (comma-separated numbers, empty when none).
Diagnostics link to `https://github.com/OWNER/REPO/discussions/NUMBER`.

## Offline snapshot

Use one complete GraphQL JSON response containing both connections under
`data.repository`. For a small repository the following query produces
the expected shape. For larger repositories use the online command, or
combine all pages of each connection, including labels, before replay.
Preserve the full `totalCount`, concatenated `nodes` and final `pageInfo`.
A partial page, a missing connection or an error response cannot serve as a
complete snapshot.

```graphql
query Snapshot($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    nameWithOwner hasDiscussionsEnabled
    discussionCategories(first: 100) {
      totalCount pageInfo { hasNextPage endCursor }
      nodes { id name slug }
    }
    discussions(first: 20, states: [OPEN, CLOSED],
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
```
