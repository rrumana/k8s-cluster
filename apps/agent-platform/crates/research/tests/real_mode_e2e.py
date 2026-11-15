"""Opt-in local integration: real-mode contract with a synthetic Kagent fixture.

Run from repository root with:
  nix-shell scripts/ai/agent-platform/dev/shell.nix --run \
    'python3 apps/agent-platform/crates/research/tests/real_mode_e2e.py'
This creates an isolated PostgreSQL and Temporal server; it never uses live Kagent.
"""
import importlib.util
from pathlib import Path
import tempfile

repo = Path(__file__).resolve().parents[5]


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


stack_module = load("stack", repo / "scripts/ai/agent-platform/dev/stack.py")
checks = load("checks", repo / "apps/agent-platform/tests/e2e_local.py")
fixture_cache = Path.home() / '.cache/agent-platform/tmp'
fixture_cache.mkdir(parents=True, exist_ok=True)
original = (repo / "scripts/ai/agent-platform/dev/mock_kagent.py").read_text()
old = "answer = {'finding': 'Fixture finding with a traceable source.'}"
new = ("answer = {'finding': 'Fixture finding with a traceable source.', "
       "'sources': [{'url':'https://example.org/evidence','title':'Fixture reference'}], "
       "'limitations':['Fixture citation was not fetched']}")
if old not in original:
    raise RuntimeError("mock Kagent fixture contract changed")

with tempfile.TemporaryDirectory(prefix="agent-real-mode-fixture-", dir=fixture_cache) as temporary:
    fixture_dir = Path(temporary)
    (fixture_dir / "mock_kagent.py").write_text(original.replace(old, new))
    stack_module.HERE = fixture_dir
    stack = stack_module.Stack()
    stack.env["TEST_MODE"] = "false"
    stack.env["RESEARCH_ALLOW_UNVERIFIED_REPORTS"] = "true"
    success = False
    try:
        stack.start()
        run_id = checks.create(stack, "Compare the evidence and state uncertainty")
        state = checks.wait_for(
            "unverified report", lambda: (
                state if (state := checks.run_state(stack, run_id))["status"] == "completed" else None
            ), seconds=90,
        )
        status, report = checks.request(stack, "/artifacts/" + state["artifact_id"])
        assert status == 200 and report["test_only"] is False
        assert "not independently fetched or checked" in report["content"]["markdown"]
        assert "https://example.org/evidence" in report["content"]["markdown"]
        assert "not independently verified" in report["content"]["qualification"]
        print("PASS: isolated sourced-unverified report with exact review and publication")
        success = True
    finally:
        stack.close(success)
