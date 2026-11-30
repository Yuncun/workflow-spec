# Workflow format for shared jobs

The workflow format is a text format for jobs built from published nodes. A node can be:
- a program, which may run an agent
- another workflow

The workflow spec also gives the rules for:
- checking a job before it runs
- what running it must produce, on any runner

A workflow connects nodes. Each input of a node is either a value written into the workflow, or wired from one of the workflow's inputs or from another node's output:

```yaml
name: acme/pr-summary
version: 1.0.0
description: Summarize a pull request's diff in plain words and post the summary as a comment on it.
inputSchema:
  type: object
  properties:
    repo: { type: string, pattern: "^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$" }
    pr: { type: integer, minimum: 1 }
  required: [repo, pr]
outputs:
  comment: { from: nodes.post.outputs.url }
nodes:
  diff:
    uses: acme/fetch-pr-diff@1.2.0
    with: { repo: { from: inputs.repo }, pr: { from: inputs.pr } }
  summary:
    uses: acme/summarize-diff@1.0.0
    with: { diff: { from: nodes.diff.outputs.diff }, audience: everyone, max_words: 150 }
  post:
    uses: acme/post-pr-comment@1.1.0
    with:
      repo: { from: inputs.repo }
      pr: { from: inputs.pr }
      body: { from: nodes.summary.outputs.summary }
```

To write a workflow, start with [guides/write-a-workflow.md](guides/write-a-workflow.md). To build a checker or a runner, read [SPEC.md](SPEC.md).

## In this repository

| Document | Status |
|---|---|
| [SPEC.md](SPEC.md): the format layer | normative; draft |
| [drafts/runtime.md](drafts/runtime.md): how a runner starts a node | draft, not normative |
| [proposals.md](proposals.md): features left out, open questions | not normative |
| [CHANGELOG.md](CHANGELOG.md): changes and the versioning policy | |
| [CONTRIBUTING.md](CONTRIBUTING.md): how to change the spec | |

```text
schemas/     JSON Schemas for each kind of document
examples/    node definitions, workflows and run records
guides/      for node authors and workflow authors
tests/       test cases for checkers and runners
reference/   a small Python checker and runner that pass them
```
