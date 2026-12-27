---
status: accepted
amends: ADR-0013
---

# Select one GitHub content source per export

A site written in Discussions needs the original Discussion identity for
comments. A Discussion and an Issue can have different numbers even when
they represent successive versions of the same article. Combining both
sources would require a mapping and a rule for choosing between revisions.

The site chooses one source in `github.source`. The default `issues` keeps
the REST reader and [v1 files](../contracts/content-export-v1.md).
`discussions` selects a read-only GraphQL reader and
[v2 files](../contracts/content-export-v2.md). The export version follows
the source even when no posts qualify. Discussion categories narrow the
input while the existing author, publication and type rules apply to both.

The GraphQL reader verifies repository identity and complete connections
before publication. Discussion edits supply the revision timestamp so
reader comments alone do not change files. Sites own rendering, migration
mappings, comment widgets and deployment as in
[ADR-0013](0013-escaping-exports-markdown-the-site-renders.md).

A v1 consumer must implement v2 before switching sources. Retain the old
source configuration and content for rollback. The optional Issue Draft
Uploader remains specific to Issues.
