"""Plumbing test for the agent loop with a scripted fake model (no network, no key)."""
import os
import sys
from types import SimpleNamespace as NS

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "code"))
import agent  # noqa: E402
import baseline  # noqa: E402
import llm  # noqa: E402
import tools  # noqa: E402
import validate  # noqa: E402


def _fake_factory(case_id, bad_first=False):
    state = {"n": 0}
    def fake_call(model, system, messages, max_tokens=0, tag="", **kw):
        state["n"] += 1
        base = baseline.plan(case_id, one_per_scope=True)
        allocs = [{"ad_id": a["ad_variant_id"], "scope_id": a["scope"]["scope_id"], "usd": a["allocation_usd"]} for a in base["allocations"]]
        if state["n"] == 1:
            blocks = [NS(type="tool_use", id="t1", name="calculate", input={"expression": "floor(125/7.5)"})]
        else:
            if bad_first and state["n"] == 2:
                allocs = [dict(allocs[0], usd=9999)] if allocs else allocs
            blocks = [NS(type="tool_use", id=f"t{state['n']}", name="submit_plan", input={
                "allocations": allocs, "decision_lines": [], "evidence_refs": [{"source_id": case_id, "kind": "request"}], "rationale": "Scripted plan for the loop test: best eligible ad per scope by the primary metric, within the caps and the budget."})]
        return NS(content=blocks, usage=NS(input_tokens=1, output_tokens=1))
    return fake_call


def test_loop_produces_valid_row_for_every_sample(monkeypatch):
    for req in tools.load_requests("sample_marketing_requests.csv"):
        monkeypatch.setattr(llm, "call", _fake_factory(req["case_id"]))
        row, trace = agent.plan_case(req["case_id"], "fake")
        hard = [i for i in validate.check_row(row, req) if i[0] == "hard"]
        assert not hard, (req["case_id"], hard)
        assert any(s["tool"] == "calculate" for s in trace["steps"])


def test_rejected_plan_is_retried_once_then_fixed(monkeypatch):
    req = tools.get_request("case_01")
    monkeypatch.setattr(llm, "call", _fake_factory("case_01", bad_first=True))
    row, trace = agent.plan_case("case_01", "fake")
    assert not trace["issues"], "retry should have produced a plan without hard issues"
    assert sum(1 for s in trace["steps"] if s["tool"] == "submit_plan") == 2
