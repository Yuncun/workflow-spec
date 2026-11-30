"""Checking a workflow against a catalog of node manifests (SPEC.md, section 8)."""

from __future__ import annotations

import difflib
import re
import sys
from dataclasses import dataclass, field, replace

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from .documents import EFFECT_ORDER, Catalog, Issue, media_type_problems, pointer, reference_issues, schema_issues, value_problem
from .types import Finding, assignable

INPUT_REF = re.compile(r"^inputs\.([A-Za-z_][A-Za-z0-9_-]*)\Z")  # \Z: Python's $ would allow a final newline
OUTPUT_REF = re.compile(r"^nodes\.([a-z][a-z0-9_-]*)\.outputs\.([A-Za-z_][A-Za-z0-9_-]*)\Z")
NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*\Z")  # an input's or output's name ([types.json-schema])
NO_INPUTS = {"type": "object", "properties": {}}
SUBGRAPH = "subgraphs."  # how `uses` names a subgraph in the file (SPEC.md, section 7.5)
_EFFECT_WORDS = {
    "none": "touches nothing outside its inputs",
    "reads": "reads outside data",
    "writes": "changes outside data",
}


@dataclass
class Source:
    """Where a referenced value comes from: a workflow input, or a node's output."""

    node: str | None  # None for a workflow input
    name: str
    schema: dict | None  # None when the node isn't in the catalog
    optional: bool  # the value may be absent

    def describe(self) -> str:
        if self.node is None:
            return f"workflow input {self.name!r}"
        return f"output {self.name!r} of node {self.node!r}"


@dataclass
class Result:
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    needed: list[str] = field(default_factory=list)  # nodes a run would execute, in file order
    order: list[str] = field(default_factory=list)  # the needed nodes, each after what it references
    outputs: dict[str, Source] = field(default_factory=dict)  # the workflow's outputs, resolved
    deps: dict[str, set[str]] = field(default_factory=dict)  # node -> nodes it references
    manifests: dict[str, dict] = field(default_factory=dict)  # node -> the manifest it was checked against, when known
    subgraphs: dict[str, Subgraph] = field(default_factory=dict)  # the file's subgraphs, by name

    @property
    def ok(self) -> bool:
        return not self.errors

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "errors": [i.to_dict() for i in self.errors],
            "warnings": [i.to_dict() for i in self.warnings],
        }


@dataclass
class Subgraph:
    """A subgraph the file keeps (SPEC.md, section 7.5), checked as a workflow."""

    workflow: dict
    result: Result
    manifest: dict | None  # what a node that uses it is checked against; None when it fails checking or is in a loop


def split_value(value) -> tuple[str, object]:
    """("reference", path) for {from: path}; ("literal", x) for {literal: x} or any other value.

    An object whose only key is `from` is a reference whatever its value; a path that isn't
    text is a bad_reference (SPEC.md, [workflow.reference-form])."""
    if isinstance(value, dict) and len(value) == 1:
        if "from" in value:
            return "reference", value["from"]
        if "literal" in value:
            return "literal", value["literal"]
    return "literal", value


def check(workflow, catalog: Catalog, policy: dict | None = None) -> Result:
    """Every rule violation at once, plus warnings (SPEC.md, section 8)."""
    return _Checker(workflow, catalog, policy).run()


class _File:
    """The subgraphs a workflow file keeps, each checked once, as a workflow (SPEC.md, [workflow.subgraphs])."""

    def __init__(self, subgraphs: dict, catalog: Catalog, policy: dict | None):
        self.workflows, self.catalog, self.policy = subgraphs, catalog, policy
        uses = {name: {s["uses"].removeprefix(SUBGRAPH) for s in sub["nodes"].values() if s["uses"].startswith(SUBGRAPH)} & set(subgraphs)
                for name, sub in subgraphs.items()}
        self.loops = _cycles(uses, list(subgraphs))  # [workflow.subgraph-use]
        self.looped = {name for group in self.loops for name in group}
        self.checked: dict[str, Subgraph] = {}

    def get(self, name: str) -> Subgraph:
        """The subgraph, checked. One outside a loop uses only others outside it, so this always ends."""
        if name not in self.checked:
            from .publish import _derived  # publish imports this module

            workflow = self.workflows[name]
            result = _Checker(workflow, self.catalog, self.policy, self).run()
            manifest = None
            if result.ok and name not in self.looped:
                # [workflow.subgraph-use]: a `workflow` node's manifest, as [publish.as-node] derives it, pinned with its file
                kept = {k: workflow[k] for k in ("title", "description") if k in workflow}
                manifest = kept | _derived(workflow, result) | {"runtime": {"workflow": {}}}
            self.checked[name] = Subgraph(workflow, result, manifest)
        return self.checked[name]


class _Checker:
    def __init__(self, workflow, catalog: Catalog, policy: dict | None, file: _File | None = None):
        self.wf = workflow
        self.catalog = catalog
        self.policy = policy
        self.file = file  # set for a subgraph: the file that keeps it
        self.result = Result()
        self.used_inputs: set[str] = set()

    def error(self, code, path, message, node=None, input=None):
        self.result.errors.append(Issue(code, path, message, node, input))

    def warn(self, code, path, message, node=None, input=None):
        self.result.warnings.append(Issue(code, path, message, node, input))

    def run(self) -> Result:
        issues = schema_issues(self.wf, "urn:wfspec:schema:workflow", "invalid_workflow")
        if issues:
            self.result.errors = issues
            return self.result
        top = self.file is None
        if top:
            self.file = _File(self.wf.get("subgraphs", {}), self.catalog, self.policy)
        self.inputs = self.wf.get("inputSchema", NO_INPUTS)
        self.nodes = self.wf["nodes"]
        self.deps: dict[str, set[str]] = {sid: set() for sid in self.nodes}
        self._check_inputs()
        self.manifests = {sid: self._manifest(sid, node) for sid, node in self.nodes.items()}
        for sid in self.nodes:
            self._check_node(sid)
        self._check_outputs()
        self._check_graph()
        if top:
            self._check_subgraphs()
        self.result.manifests = {sid: m for sid, m in self.manifests.items() if m is not None}
        self.result.subgraphs = self.file.checked
        self.result.errors.sort(key=_order)
        self.result.warnings.sort(key=_order)
        return self.result

    def _check_inputs(self):
        self.inputs_usable = False  # whether values can be compared with the input schemas
        try:
            Draft202012Validator.check_schema(self.inputs)
        except SchemaError as exc:  # once, at the schema (SPEC.md, [check.paths])
            where = pointer("inputSchema", *exc.path)
            self.error("invalid_workflow", pointer("inputSchema"), f"not a valid JSON Schema, at {where}: {exc.message}")
            return
        except RecursionError:
            self.error("invalid_workflow", pointer("inputSchema"), "nested more deeply than this checker handles")
            return
        references = reference_issues(self.inputs, ("inputSchema",))
        for path, message in references:
            self.error("invalid_workflow", path, message)
        self.inputs_usable = not references
        props = self.inputs["properties"]
        for name in self.inputs.get("required", []):  # reported whether or not there are references too ([check.all-at-once])
            if name not in props:
                self.error("invalid_workflow", pointer("inputSchema", "required"), f"{name!r} is required but not declared in properties")
        if not self.inputs_usable:
            return  # defaults aren't checked against a schema with a reference it may not use (Annex A.4)
        for name, schema in props.items():
            if _has_default(schema):
                problem = value_problem(schema, schema["default"]) or next(iter(media_type_problems(schema["default"], schema)), None)
                if problem:  # [check.invalid-value], [types.media-type]
                    self.error("invalid_value", pointer("inputSchema", "properties", name, "default"), f"the default doesn't fit the input: {problem}")

    def _manifest(self, sid: str, node: dict) -> dict | None:
        uses = node["uses"]
        if uses.startswith(SUBGRAPH):
            name = uses.removeprefix(SUBGRAPH)
            if name not in self.file.workflows:
                message = f"the file has no subgraph {name!r}" + _suggest(name, self.file.workflows)
                self.error("unknown_node", pointer("nodes", sid, "uses"), message, node=sid)
                return None
            # A subgraph in a loop, or one that fails checking, is reported where it is, not again here.
            return None if name in self.file.looped else self.file.get(name).manifest
        manifest = self.catalog.nodes.get(uses)
        if manifest is None:
            name, version = uses.split("@", 1)
            versions = self.catalog.versions(name)
            if uses in self.catalog.invalid:
                message = f"{uses} is in the catalog, but its node definition is invalid: {self.catalog.invalid[uses]}"
            elif versions:
                message = f"{name} has no version {version}; the catalog has {', '.join(versions)}"
            else:
                message = f"there is no node named {name} in the catalog" + _suggest(name, self.catalog.names())
            self.error("unknown_node", pointer("nodes", sid, "uses"), message, node=sid)
        return manifest

    def _check_node(self, sid: str):
        node = self.nodes[sid]
        manifest = self.manifests[sid]
        given = node.get("with") or {}
        props = manifest["inputSchema"]["properties"] if manifest else {}
        required = set(manifest["inputSchema"].get("required", [])) if manifest else set()
        extra = manifest["inputSchema"].get("additionalProperties", False) if manifest else False
        for name, value in given.items():
            where = pointer("nodes", sid, "with", name)
            # [workflow.extra-inputs]: an input the node doesn't declare takes additionalProperties as its schema.
            schema = props[name] if name in props else extra if extra is not False and NAME.match(name) else None
            known = manifest is not None and schema is not None
            if manifest is not None and not known:
                why = "; a name has only letters, digits, _ and -, and starts with a letter or _" if extra is not False else _suggest(name, props, "its inputs")
                self.error("unknown_input", where, f"{node['uses']} has no input {name!r}" + why, sid, name)
            kind, payload = split_value(value)
            if kind == "reference":
                source = self._resolve(payload, where, sid, name)
                if known and source is not None and source.schema is not None:
                    self._check_types(source, schema, name in required, where, sid, name)
            elif known:
                problem = value_problem(schema, payload) or next(iter(media_type_problems(payload, schema)), None)
                if problem:  # [check.invalid-value], [types.media-type]
                    self.error("invalid_value", where, problem, sid, name)
        if manifest is None:
            return
        for name in sorted(required - set(given)):
            if not _has_default(props.get(name)):
                self.error("missing_input", pointer("nodes", sid, "with"), f"{node['uses']} needs input {name!r}", sid, name)
        self._check_policy(sid, node, manifest)

    def _resolve(self, ref, where: str, sid: str | None = None, name: str | None = None) -> Source | None:
        if not isinstance(ref, str):
            self.error("bad_reference", where, "a reference's 'from' must be text", sid, name)
            return None
        match = INPUT_REF.match(ref)
        if match:
            input_name = match.group(1)
            self.used_inputs.add(input_name)
            props = self.inputs["properties"]
            if input_name not in props:
                self.error("unknown_reference", where, f"the workflow has no input {input_name!r}" + _suggest(input_name, props, "its inputs"), sid, name)
                return None
            schema = props[input_name]  # a schema, or true or false
            optional = schema is False or (input_name not in self.inputs.get("required", []) and not _has_default(schema))
            return Source(None, input_name, schema if self.inputs_usable else None, optional)
        match = OUTPUT_REF.match(ref)
        if match:
            upstream, output = match.groups()
            if upstream not in self.nodes:
                self.error("unknown_reference", where, f"there is no node {upstream!r}" + _suggest(upstream, self.nodes, "the nodes"), sid, name)
                return None
            if sid is not None:
                self.deps[sid].add(upstream)
            manifest = self.manifests[upstream]
            if manifest is None:
                return Source(upstream, output, None, False)
            outputs = manifest["outputSchema"]
            if output not in outputs["properties"]:
                self.error(
                    "unknown_reference",
                    where,
                    f"node {upstream!r} ({self.nodes[upstream]['uses']}) has no output {output!r}" + _suggest(output, outputs["properties"], "its outputs"),
                    sid,
                    name,
                )
                return None
            schema = outputs["properties"][output]  # a schema of false never has a value ([types.maybe-missing])
            return Source(upstream, output, schema, schema is False or output not in outputs.get("required", []))
        self.error("bad_reference", where, f"{ref!r} isn't a reference; write inputs.<name> or nodes.<id>.outputs.<name>", sid, name)
        return None

    def _check_types(self, source: Source, target: dict, required: bool, where: str, sid: str, name: str):
        if source.optional and required and not _has_default(target):
            how = "never has a value, because its schema is false" if source.schema is False else "may be missing"
            self.error("type_mismatch", where, f"{source.describe()} {how}, but input {name!r} is required", sid, name)
            return
        findings = assignable(source.schema, target)
        errors = [f for f in findings if f.error]
        if errors:
            self.error("type_mismatch", where, _explain(source, name, errors), sid, name)
        elif findings:
            self.warn(
                "type_unchecked",
                where,
                _explain(source, name, findings) + ". The value is checked when the node runs",
                sid,
                name,
            )

    def _check_policy(self, sid: str, node: dict, manifest: dict):
        if not self.policy:
            return
        where = pointer("nodes", sid, "uses")
        limit = self.policy.get("maxEffects")
        if limit and EFFECT_ORDER[manifest["effects"]] > EFFECT_ORDER[limit]:
            self.error(
                "effects_not_allowed",
                where,
                f"{node['uses']} {_EFFECT_WORDS[manifest['effects']]}; this caller may only run nodes whose effects are at most {limit!r}",
                sid,
            )
        if "secrets" in self.policy:
            granted = set(self.policy["secrets"])
            for secret in manifest.get("secrets", []):
                if secret not in granted:
                    self.error("secret_not_granted", where, f"{node['uses']} needs the secret {secret}, which this caller doesn't have", sid)

    def _check_outputs(self):
        for name, ref in (self.wf.get("outputs") or {}).items():
            source = self._resolve(ref["from"], pointer("outputs", name))
            if source is not None:
                self.result.outputs[name] = source

    def _check_subgraphs(self):
        """Every subgraph in the file is checked, used or not, with its problems' paths inside it ([workflow.subgraphs])."""
        for group in self.file.loops:
            message = "these subgraphs use each other in a loop: " + ", ".join(group) if len(group) > 1 else "this subgraph uses itself"
            self.error("cycle", pointer("subgraphs", group[0]), message)
        for name in self.file.workflows:
            result, inside = self.file.get(name).result, pointer("subgraphs", name)
            self.result.errors += [replace(i, path=inside + i.path) for i in result.errors]
            self.result.warnings += [replace(i, path=inside + i.path) for i in result.warnings]

    def _check_graph(self):
        order = list(self.nodes)
        for cycle in _cycles(self.deps, order):
            self.error("cycle", pointer("nodes", cycle[0]), "these nodes depend on each other in a loop: " + ", ".join(cycle), node=cycle[0])
        writes = {sid for sid, m in self.manifests.items() if m and m["effects"] == "writes"}
        unknown = {sid for sid, m in self.manifests.items() if m is None}
        if not self.wf.get("outputs") and not writes and not unknown:
            self.error("no_outputs", "", "the workflow has no outputs and no node that writes, so a run would do nothing")
            self.result.warnings.clear()  # no warnings after no_outputs (SPEC.md, Annex A.4)
            return
        roots = {s.node for s in self.result.outputs.values() if s.node} | writes | unknown
        needed = _closure(roots, self.deps)
        self.result.needed = [sid for sid in order if sid in needed]
        self.result.deps = self.deps
        if not any(i.code == "cycle" for i in self.result.errors):
            self.result.order = _run_order(self.result.needed, self.deps)
        for sid in order:
            if sid not in needed:
                self.warn("node_never_runs", pointer("nodes", sid), "no output uses this node and it doesn't write, so a run would skip it", node=sid)
        for name in self.inputs["properties"]:
            if name not in self.used_inputs:
                self.warn("unused_input", pointer("inputSchema", "properties", name), f"no node or output uses input {name!r}")


def _explain(source: Source, name: str, findings: list[Finding]) -> str:
    parts = [(f"{f.where}: " if f.where else "") + f.message for f in findings]
    return f"{source.describe()} → input {name!r}: " + "; ".join(parts)


def _has_default(schema) -> bool:
    return isinstance(schema, dict) and "default" in schema


def _suggest(name: str, options, listed: str | None = None) -> str:
    """The close name, if there is one. Without one, `listed` names what the options are, such as
    "its inputs", and they are all given, so an agent can fix the name from the message alone."""
    options = list(options)
    close = difflib.get_close_matches(name, options, n=1, cutoff=0.6)
    if close:
        return f"; did you mean {close[0]!r}?"
    if listed is None:
        return ""
    if not options:
        return f"; {listed}: none"
    more = f", and {len(options) - 20} more" if len(options) > 20 else ""
    return f"; {listed}: " + ", ".join(repr(o) for o in options[:20]) + more


def _order(issue: Issue):
    return (issue.path, issue.code, issue.input or "")


def _closure(roots: set[str], deps: dict[str, set[str]]) -> set[str]:
    seen: set[str] = set()
    stack = [r for r in roots if r in deps]
    while stack:
        sid = stack.pop()
        if sid not in seen:
            seen.add(sid)
            stack.extend(deps[sid] - seen)
    return seen


def closure(roots: set[str], deps: dict[str, set[str]]) -> set[str]:
    """The given nodes and every node they reference, directly or not."""
    return _closure(roots, deps)


def _run_order(needed: list[str], deps: dict[str, set[str]]) -> list[str]:
    """Each needed node after the nodes it references; ties keep file order."""
    done: list[str] = []
    waiting = list(needed)
    while waiting:
        ready = next(s for s in waiting if deps[s] <= set(done))
        done.append(ready)
        waiting.remove(ready)
    return done


def _cycles(deps: dict[str, set[str]], order: list[str]) -> list[list[str]]:
    """Groups of nodes that depend on each other (Tarjan's algorithm), each in file order."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    sys.setrecursionlimit(max(sys.getrecursionlimit(), 3 * len(order) + 1000))  # visit() goes one level deeper per node in a chain
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[list[str]] = []

    def visit(v: str):
        index[v] = low[v] = len(index)
        stack.append(v)
        on_stack.add(v)
        for w in sorted(deps[v], key=order.index):
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            group = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                group.append(w)
                if w == v:
                    break
            if len(group) > 1 or v in deps[v]:
                found.append(sorted(group, key=order.index))

    for v in order:
        if v not in index:
            visit(v)
    return sorted(found, key=lambda g: order.index(g[0]))
