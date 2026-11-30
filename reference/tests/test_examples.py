"""The files in ../../examples agree with the spec and with each other."""

import json
from pathlib import Path

import pytest

from wfspec import as_node, check, digest, load_catalog, load_document
from wfspec.cli import main
from wfspec.documents import schema_issues

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples"
WORKFLOWS = ["ci-triage", "pr-summary"]
RUNS = ["ci-triage"]


@pytest.fixture(scope="module")
def catalog():
    return load_catalog([EXAMPLES / "nodes"])


def workflow(name: str) -> dict:
    return load_document(EXAMPLES / "workflows" / f"{name}.yaml")


def test_example_nodes_are_clean(catalog):
    assert catalog.problems == []


def test_documentation_includes_every_node_example():
    import runpy
    builder = runpy.run_path(str(ROOT / "docs" / "scripts" / "build_pages.py"))
    page = builder["examples_page"]()
    nodes = page.split("## Nodes\n", 1)[1].split("## Workflows\n", 1)[0]
    examples = sorted((EXAMPLES / "nodes").glob("*.yaml"))
    assert examples
    for example in examples:
        assert f"### {example.name}\n" in nodes
        assert example.read_text().rstrip() in nodes


@pytest.mark.parametrize("name", WORKFLOWS)
def test_example_workflows_check_clean(catalog, name):
    result = check(workflow(name), catalog)
    assert result.ok and not result.warnings, result.to_dict()


@pytest.mark.parametrize("name", RUNS)
def test_run_records_are_valid_and_pinned(catalog, name):
    run = load_document(EXAMPLES / "runs" / f"{name}.run.json")
    assert schema_issues(run, "urn:wfspec:schema:run", "invalid") == []
    assert run["workflow"]["digest"] == digest(workflow(name))
    for node in run["nodes"].values():
        assert node["digest"] == digest(catalog.nodes[node["uses"]])


def test_workflow_published_as_node(catalog):
    manifest = as_node(workflow("ci-triage"), catalog, "workflows/ci-triage.yaml")
    assert schema_issues(manifest, "urn:wfspec:schema:node", "invalid") == []
    assert manifest["effects"] == "writes"
    assert manifest["deterministic"] is False
    assert "idempotent" not in manifest and "destructive" not in manifest
    assert manifest["secrets"] == ["GITHUB_TOKEN", "MODEL_API_KEY"]
    assert manifest["outputSchema"]["required"] == ["report", "issue"]


def test_workflow_published_without_description(catalog):
    flow = {k: v for k, v in workflow("ci-triage").items() if k != "description"}
    manifest = as_node(flow, catalog, "workflows/ci-triage.yaml")
    assert schema_issues(manifest, "urn:wfspec:schema:node", "invalid") == []
    assert "description" not in manifest


def test_a_platform_can_add_its_own_fields_and_error_codes():
    """Run records and policies take fields that start with x-, and an error takes a code that starts
    with x- (SPEC.md, [run.extensions], [run.error-codes], [check.policy])."""
    record = json.loads((EXAMPLES / "runs" / "ci-triage.run.json").read_text())
    node = record["nodes"]["triage"]
    record["x-queue"], node["x-machine"] = "fast", "m1"
    assert schema_issues(record, "urn:wfspec:schema:run", "invalid") == []
    record.update(status="failed", error={"code": "x-quota", "message": "the caller is over its quota"})
    node.update(status="failed", error={"code": "x-quota", "message": "the caller is over its quota"})
    assert schema_issues(record, "urn:wfspec:schema:run", "invalid") == []
    record["error"]["code"] = "quota"  # not one of the specification's codes, and not marked as a platform's own
    assert schema_issues(record, "urn:wfspec:schema:run", "invalid") != []
    record["error"]["code"], record["queue"] = "x-quota", "fast"  # a field of the platform's own without the prefix
    assert schema_issues(record, "urn:wfspec:schema:run", "invalid") != []
    assert schema_issues({"maxEffects": "reads", "x-approval": "writes"}, "urn:wfspec:schema:policy", "invalid") == []


def test_outputs_after_a_node_that_may_skip_are_optional(catalog, tmp_path):
    skipper = dict(catalog.nodes["acme/fetch-ci-logs@2.1.0"], name="acme/fetch-if-failed", maySkip=True)
    (tmp_path / "skipper.json").write_text(json.dumps(skipper))
    both = load_catalog([EXAMPLES / "nodes", tmp_path])
    assert both.problems == []
    flow = workflow("ci-triage")
    flow["nodes"]["logs"]["uses"] = "acme/fetch-if-failed@2.1.0"
    manifest = as_node(flow, both, "ci-triage.yaml")
    assert manifest["outputSchema"]["required"] == []


def test_cli_exit_codes(capsys):
    nodes = str(EXAMPLES / "nodes")
    assert main(["check", str(EXAMPLES / "workflows" / "ci-triage.yaml"), "--catalog", nodes]) == 0
    assert "a run would do: logs -> triage -> file" in capsys.readouterr().out
    broken = ROOT / "tests" / "check" / "type-mismatch-scalars" / "workflow.yaml"
    assert main(["check", str(broken), "--catalog", nodes, "--catalog", str(ROOT / "tests" / "catalog"), "--json"]) == 1
    out = json.loads(capsys.readouterr().out)
    assert [e["code"] for e in out["errors"]] == ["type_mismatch", "type_mismatch"]


def test_a_wrong_name_gets_the_close_one_or_all_of_them(catalog):
    """A message suggests a close name. When none is close it lists the names there are, so an
    agent can fix the name from the message alone (SPEC.md, section 1)."""
    nodes = {"logs": {"uses": "acme/fetch-ci-logs@2.1.0", "with": {"repo": "acme/app", "run_id": 7, "branch": "main", "repos": "x"}}}
    result = check({"outputs": {"out": {"from": "nodes.logs.outputs.text"}}, "nodes": nodes}, catalog)
    messages = {error.path: error.message for error in result.errors}
    assert messages["/nodes/logs/with/repos"].endswith("did you mean 'repo'?")
    assert messages["/nodes/logs/with/branch"].endswith("its inputs: 'repo', 'run_id'")
    assert messages["/outputs/out"].endswith("its outputs: 'logs'")


def _first_yaml_block(guide: str) -> str:
    text = (ROOT / "guides" / guide).read_text()
    return text.split("```yaml\n", 1)[1].split("```", 1)[0]


def test_guide_workflow_is_the_example_file():
    assert _first_yaml_block("write-a-workflow.md") == (EXAMPLES / "workflows" / "pr-summary.yaml").read_text()


def test_guide_manifest_passes(tmp_path):
    (tmp_path / "node.yaml").write_text(_first_yaml_block("publish-a-node.md"))
    from wfspec.documents import manifest_issues
    assert manifest_issues(load_document(tmp_path / "node.yaml")) == []


def test_cli_reads_an_input_declared_as_text_as_text():
    from wfspec.cli import _input_value
    assert _input_value("584e862", {"type": "string"}) == "584e862"  # a commit hash, not 584 x 10^862
    assert _input_value("everyone", {"enum": ["engineers", "everyone"]}) == "everyone"
    assert _input_value("5", {"type": "integer"}) == 5
    assert _input_value("[1, 2]", None) == [1, 2]


def test_digest_matches_a_known_answer():
    """RFC 8785 sorts keys and drops spaces; the digest is the SHA-256 of those bytes. Worked out by hand,
    so a wrong canonical form can't pass by agreeing with examples the same code produced."""
    import hashlib
    doc = {"b": [1, 2.5, "x"], "a": {"z": True, "y": None}}
    canonical = b'{"a":{"y":null,"z":true},"b":[1,2.5,"x"]}'
    assert digest(doc) == "sha256:" + hashlib.sha256(canonical).hexdigest()
