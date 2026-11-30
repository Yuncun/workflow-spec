# Write, check and share a workflow

Draft guide for workflow authors, people or agents.

## 1. Write it

This is `examples/workflows/pr-summary.yaml`. It checks clean against `examples/nodes/`:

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

**Naming nodes:**
- `uses` is the node's `name` and `version`, exactly as its node definition gives them. Find nodes through your platform's catalog.
- When a node has several versions, use the newest, unless your workflow needs an older one's interface. Older versions stay so that published workflows keep working.
- `uses: subgraphs.<name>` uses a subgraph kept in the same file (SPEC.md, section 7.5), to group nodes without publishing them.

**Writing values in `with`:**
- A literal is any YAML value: `audience: everyone`, `max_words: 150`, a list, or an object such as a lookup table.
- Quote text that YAML would misread: `channel: "#builds"`, since an unquoted `#` starts a comment.
- `{ from: inputs.<name> }` passes a workflow input.
- `{ from: nodes.<id>.outputs.<name> }` passes another node's output, whole.
- To pass a literal object whose only key is `from`, wrap it: `{ literal: { from: x } }`.

**Which nodes run:**
- A node that changes outside data always runs, even if nothing uses its outputs.
- A node that only reads runs when an output, or a node that writes, needs it.

**There are no conditions or loops.** Put a decision in a node:
- **A fixed rule** goes in a small code node. Some nodes already decide for themselves; for example, one might open an issue only if there are failures. Read node descriptions for that.
- **A lookup** goes in a node that maps one value to another.
- **A judgment** goes in a node that asks a model, with a typed output.
- **"Only if there's something to do"** is a node with `maySkip`. When it skips, the nodes after it are skipped too.

**Converting between types.** When types don't line up, add a node that converts. For example, put a node that reads a file into text between a node that gives a file and one that takes text.

## 2. Check it

```bash
wfspec check workflow.yaml --catalog <folder of node definitions>
```

The platform runs the same check before every run. Each problem has a code and a JSON Pointer to where it is:

| Code | Usual fix |
|---|---|
| `unknown_node` | use a version the message lists, or another node if the node definition was left out |
| `unknown_input` | fix the spelling the message suggests |
| `missing_input` | add the input under `with` |
| `bad_reference` | write `inputs.<name>` or `nodes.<id>.outputs.<name>` |
| `unknown_reference` | fix the node id, input or output name |
| `type_mismatch` | connect a different output, or add a node that converts it |
| `invalid_value` | change the literal to fit the input's schema |
| `cycle` | remove the loop |
| `no_outputs` | add an output, or the workflow does nothing |

When there are no errors, the checker prints the order a run would follow.

Warnings don't block a run:
- **`type_unchecked`:** the shapes fit, but a limit on the input, such as a maximum length or a pattern, can't be proven. The value is checked when the node runs. To clear the warning, give the source the same limit. For a workflow input, add the limit to `inputSchema`.
- **`node_never_runs`:** nothing uses the node and it doesn't write.
- **`unused_input`:** nothing uses the input.

## 3. Run it

Run it through the platform: its API, its MCP server, or a form built from `inputSchema`.

An output whose source was skipped, or is optional and wasn't produced, is left out of the run's outputs.

## 4. Share it

- Publish it with `name` and `version`.
- The published workflow becomes a node that other workflows can use (SPEC.md, section 10.3).
- People who only want to run it get a form built from its inputs.
