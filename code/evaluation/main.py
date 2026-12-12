"""Evaluator for the whole agent: evidence retrieval, reasoning, final decision.

Per scored case it combines
  1. deterministic checks recomputed from the raw data (contract, caps, eligibility, evidence cutoff,
     secondary limit, recomputed metrics, trace-based retrieval and creative-inspection checks, and a
     best-supported-line audit), and
  2. a model judge (a different, cheaper model than the planner) that reads the plan against the same
     evidence and rates evidence use, reasoning (creative claims, comparisons, tests) and decision.

Usage:
  python code/evaluation/main.py --output output.csv --requests marketing_requests.csv \
      --traces traces --out evaluation/evaluation.md
  python code/evaluation/main.py --selftest      # inject faults into sample gold plans, expect FAIL
"""
import argparse
import copy
import csv
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import evidence  # noqa: E402
import llm  # noqa: E402
import tools  # noqa: E402
import validate  # noqa: E402

JUDGE_SYSTEM = """You are an independent reviewer of a marketing budget plan. You see the client's request, exact evidence computed from the data as of the cutoff date, and the plan the agent produced. You do not redo the plan; you check it.

Rate three areas as pass, warn or fail and call submit_verdict once.
- evidence: Does the plan rely on the right brief, scopes and reports, only evidence published on or before as_of, and only eligible markets, audiences and channels? Are cited source ids relevant to what they are said to support?
- reasoning: Are the metrics the plan states the ones in the evidence? Do creative claims follow from evidence (a claim about a creative element needs a completed comparison that isolates it; otherwise it must be framed as a test idea)? Are comparisons valid (arms, what varies, what is held fixed)? If a test is proposed, does it answer the client's question and address cost and timing when the request gives prices or a date? Does the rationale agree with the numbers in the plan, and does it follow every rule written in the request question?
- decision: Does the allocation follow the client's objective and the rules in the question, respect eligibility, caps, total budget and the secondary limit (apply the request's operator exactly)? Is unsupported spend left unallocated and is anything funded that the evidence does not support? Is a clearly better supported line left unfunded?

Facts about the data: spend_cap_usd and scope_cap_usd limit the NEW dollars allocated in the plan, not spend to date; spend_usd is history. scope fields (region, audience, platform, os, channel, language) are in the evidence, and a scope_id in a plan's text may be named by its region or audience. You cannot see images or video: creative details are checked elsewhere against the agent's trace, so do not rate whether a quoted image or video detail appears in the evidence rows. Use fail only for a violation you can verify from the numbers and eligibility fields (caps, budget, limit, eligible scope, a clearly cheaper supported line left unfunded, arithmetic that does not match). Judgement calls about creative approval, test design or wording are at most warn. Rate pass when the plan checks out; do not warn about information you were simply not given. Warn only when you can name a specific weak step.

Be specific and brief. Fail only for a concrete, checkable defect and name it. Warn for weak but not wrong support. Do not penalise style."""

VERDICT_TOOL = {
    "name": "submit_verdict",
    "description": "Submit the review.",
    "input_schema": {"type": "object", "properties": {
        "evidence": {"type": "string", "enum": ["pass", "warn", "fail"]},
        "reasoning": {"type": "string", "enum": ["pass", "warn", "fail"]},
        "decision": {"type": "string", "enum": ["pass", "warn", "fail"]},
        "findings": {"type": "array", "items": {"type": "string"}, "description": "Concrete defects or weak spots, each one sentence."},
    }, "required": ["evidence", "reasoning", "decision", "findings"]},
}


def _best_supported(req, pk, allocations):
    """Soft audit: a funded line should be the best supported line in its scope by the client's objective."""
    out = []
    obj = req["objective"]
    if obj not in ("cost_per_outcome", "max_confirmed_outcomes"):
        return out
    by_scope = {}
    for c in pk["candidates"]:
        if c["ad_source"] == "campaign" and c["eligible"] and c["meets_limit"] is True and c["outcome_status"] == "confirmed":
            by_scope.setdefault(c["scope_id"], []).append(c)
    for a in allocations:
        sid, ad = a["scope"]["scope_id"], a["ad_variant_id"]
        rows = by_scope.get(sid, [])
        mine = next((c for c in rows if c["ad_id"] == ad), None)
        if mine is None or len(rows) < 2:
            continue
        if obj == "cost_per_outcome":
            vals = [(c["cost_per_outcome_usd"], c["ad_id"]) for c in rows if c["cost_per_outcome_usd"] is not None]
            if vals and mine["cost_per_outcome_usd"] is not None and min(vals)[0] < mine["cost_per_outcome_usd"] - 1e-9:
                out.append(("soft", "best_supported_line", f"{ad} in {sid} costs {mine['cost_per_outcome_usd']} but {min(vals)[1]} costs {min(vals)[0]} and also passes the limit (a question rule may explain this)"))
        else:
            vals = [(c["qualifying_outcomes"] or 0, c["ad_id"]) for c in rows]
            if max(vals)[0] > (mine["qualifying_outcomes"] or 0):
                out.append(("soft", "best_supported_line", f"{ad} in {sid} has {mine['qualifying_outcomes']} outcomes but {max(vals)[1]} has {max(vals)[0]} and also passes the limit"))
    return out


def trace_checks(row, trace):
    """Retrieval and creative-inspection checks that need the agent's trace."""
    out = []
    if trace is None:
        return [("soft", "trace_missing", "no agent trace for this case")]
    kinds = {r["tool"] for r in trace.get("retrieval", [])}
    for need in ("get_request", "get_brief", "get_scopes", "get_performance", "get_ab_tests"):
        if need not in kinds:
            out.append(("hard", "retrieval", f"trace shows no {need}"))
    viewed = set()
    for st in trace.get("steps", []):
        if st.get("tool") in ("view_image", "view_video_frames"):
            try:
                viewed.add(tools.get_creative(st["args"].get("ad_id"))["media_path"])
            except Exception:
                pass
    try:
        recs = json.loads(row["creative_recommendations_json"])
    except Exception:
        recs = []
    visual = re.compile(r"\b(image|photo|picture|video|frame|visual|logo|background|thumbnail|scene|opening|timestamp|\d+(\.\d+)?\s?s\b|\d+:\d\d)", re.I)
    for r in recs:
        ad = r.get("ad_variant_id")
        ref = r.get("reference") or ""
        if not ad or not visual.search(ref):
            continue
        try:
            media = tools.get_creative(ad)["media_path"]
        except Exception:
            continue
        if media and media not in viewed:
            out.append(("hard", "creative_not_inspected", f"cites a visual detail of {ad} ({ref[:80]!r}) but the trace shows no view of its media {media}"))
    return out


def deterministic(row, req, pk, trace):
    issues = list(validate.check_row(row, req))
    try:
        allocs = json.loads(row["allocations_json"])
    except Exception:
        allocs = []
    issues += validate.plan_quality_issues(row, req, pk)
    issues += _best_supported(req, pk, allocs)
    issues += trace_checks(row, trace)
    return issues


def judge(row, req, pk, issues, model):
    cand = [{k: c[k] for k in ("ad_id", "ad_source", "scope_id", "scope", "eligible", "scope_cap_usd", "spend_cap_usd", "spend_usd",
                                  "qualifying_outcomes", "outcome_status", "cost_per_outcome_usd", "secondary_pct",
                                  "secondary_status", "meets_limit", "pending")} for c in pk["candidates"]]
    user = ("REQUEST\n" + json.dumps({k: v for k, v in req.items() if v != ""}, ensure_ascii=False)
            + "\n\nEVIDENCE (exact, as of " + req["as_of"] + ")\n" + json.dumps(cand, separators=(",", ":"), ensure_ascii=False)
            + "\nAB_TESTS_VISIBLE " + json.dumps(pk["ab_tests"], separators=(",", ":"), ensure_ascii=False)[:6000]
            + "\n\nPLAN\n" + json.dumps({k: row[k] for k in validate.HEADER[1:]}, ensure_ascii=False)
            + "\n\nDETERMINISTIC FINDINGS (already computed; do not repeat them)\n" + json.dumps([f"{s}:{c}:{m}" for s, c, m in issues])[:3000])
    resp = llm.call(model, JUDGE_SYSTEM, [{"role": "user", "content": user}], max_tokens=4000, output_config={"effort": "low"},
                    tools=[VERDICT_TOOL], tag=f"judge:{req['case_id']}")
    for b in resp.content:
        if b.type == "tool_use" and b.name == "submit_verdict":
            v = dict(b.input)
            missing = [k for k in ("evidence", "reasoning", "decision") if v.get(k) not in ("pass", "warn", "fail")]
            for k in missing:
                v[k] = "warn"
            v["findings"] = list(v.get("findings") or []) + ([f"judge gave no valid rating for {', '.join(missing)}"] if missing else [])
            return v
    return {"evidence": "warn", "reasoning": "warn", "decision": "warn", "findings": ["judge returned no verdict"]}


def verdict_for(issues, j):
    hard = [i for i in issues if i[0] == "hard"]
    soft = [i for i in issues if i[0] == "soft"]
    if hard or (j and "fail" in (j["evidence"], j["reasoning"], j["decision"])):
        return "FAIL"
    if soft or (j and "warn" in (j["evidence"], j["reasoning"], j["decision"])):
        return "WARN"
    return "PASS"


def evaluate_case(row, req, trace, judge_model):
    pk = evidence.build(req["case_id"])
    issues = deterministic(row, req, pk, trace)
    j = judge(row, req, pk, issues, judge_model) if judge_model else None
    return {"case_id": req["case_id"], "issues": issues, "judge": j, "verdict": verdict_for(issues, j)}


def load_traces(path):
    out = {}
    if path and os.path.isdir(path):
        for fn in os.listdir(path):
            if fn.endswith(".json"):
                t = json.load(open(os.path.join(path, fn), encoding="utf-8"))
                out[t["case_id"]] = t
    return out


def write_report(results, path, meta):
    n = len(results)
    cnt = {v: sum(1 for r in results if r["verdict"] == v) for v in ("PASS", "WARN", "FAIL")}
    area = {a: {"pass": 0, "warn": 0, "fail": 0} for a in ("evidence", "reasoning", "decision")}
    for r in results:
        for a in area:
            if r["judge"]:
                area[a][r["judge"][a]] += 1
    det = {}
    for r in results:
        for s, c, _ in r["issues"]:
            det[(s, c)] = det.get((s, c), 0) + 1
    L = ["# Evaluation", "",
         f"Output evaluated: `{meta['output']}`. Cases: {n}. Judge model: {meta['judge'] or 'none (deterministic only)'}.", "",
         "Each case is checked in three areas. **Evidence**: right brief, scopes and reports, nothing after `as_of`, eligible markets only. "
         "**Reasoning**: metrics recomputed from the raw records, creative claims backed by inspected media, comparisons and proposed tests valid. "
         "**Decision**: objective, eligibility, caps, budget and the secondary limit with the request's operator. "
         "Deterministic checks recompute from the data and read the agent trace; the model judge is a different model from the planner and reads the plan against the same evidence.", "",
         "Verdicts: PASS = no finding. WARN = soft finding or judge warning. FAIL = a hard rule is broken or the judge named a concrete defect.", "",
         "## Summary", "", f"| PASS | WARN | FAIL |", "| --- | --- | --- |", f"| {cnt['PASS']} | {cnt['WARN']} | {cnt['FAIL']} |", ""]
    if meta["judge"]:
        L += ["| Judge area | pass | warn | fail |", "| --- | --- | --- | --- |"]
        L += [f"| {a} | {v['pass']} | {v['warn']} | {v['fail']} |" for a, v in area.items()]
        L.append("")
    if det:
        L += ["| Deterministic finding | severity | cases |", "| --- | --- | --- |"]
        L += [f"| {c} | {s} | {k} |" for (s, c), k in sorted(det.items(), key=lambda x: -x[1])]
        L.append("")
    L += ["## Verdict per case", ""]
    for r in sorted(results, key=lambda r: int(r["case_id"].split("_")[1]) if r["case_id"].split("_")[1].isdigit() else 0):
        line = f"- **{r['case_id']}: {r['verdict']}**"
        parts = []
        if r["judge"]:
            parts.append(f"judge evidence={r['judge']['evidence']} reasoning={r['judge']['reasoning']} decision={r['judge']['decision']}")
        L.append(line + (" (" + "; ".join(parts) + ")" if parts else ""))
        for s, c, m in r["issues"]:
            L.append(f"  - {s} {c}: {m}")
        if r["judge"]:
            for f in r["judge"]["findings"][:4]:
                L.append(f"  - judge: {f}")
    open(path, "w", encoding="utf-8", newline="\n").write("\n".join(L) + "\n")


def selftest(requests_path, judge_model):
    """Mutate gold plans with known faults; the evaluator must FAIL every mutant and PASS-or-WARN the originals' hard checks."""
    reqs = {r["case_id"]: r for r in tools.load_requests(requests_path)}
    gold = list(csv.DictReader(open(os.path.join(tools.DATASET, "sample_output.csv"), encoding="utf-8")))
    caught = total = clean_hard = 0
    for g in gold:
        req = reqs[g["case_id"]]
        pk = evidence.build(g["case_id"])
        if any(i[0] == "hard" for i in validate.check_row(g, req)):
            clean_hard += 1
        allocs = json.loads(g["allocations_json"])
        muts = []
        if allocs:
            m = copy.deepcopy(g); a = json.loads(m["allocations_json"]); a[0]["allocation_usd"] = float(req["budget_usd"]) * 3
            m["allocations_json"] = json.dumps(a, separators=(",", ":")); muts.append(("over budget", m))
            m = copy.deepcopy(g); m["unallocated_budget_usd"] = "-1"; muts.append(("wrong unallocated", m))
            m = copy.deepcopy(g); ev = json.loads(m["evidence_refs_json"]); ev.append({"source_id": "outcome-report_999999", "detail": "x"})
            m["evidence_refs_json"] = json.dumps(ev, separators=(",", ":")); muts.append(("unknown source", m))
        m = copy.deepcopy(g); m["comparisons_json"] = json.dumps([{"status": "analyzed", "comparison_id": "comparison_999999", "arms": ["a", "b"], "varied": [], "held_fixed": []}]); muts.append(("fake comparison", m))
        for name, m in muts:
            total += 1
            issues = deterministic(m, req, pk, {"retrieval": [{"tool": t} for t in ("get_request", "get_brief", "get_scopes", "get_performance", "get_ab_tests")], "steps": []})
            caught += any(i[0] == "hard" for i in issues)
    print(f"selftest: gold plans with hard issues {clean_hard}/{len(gold)}; injected faults caught {caught}/{total}")
    return caught == total and clean_hard == 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--output", default="output.csv")
    ap.add_argument("--requests", default="marketing_requests.csv")
    ap.add_argument("--traces", default="traces")
    ap.add_argument("--out", default=os.path.join("evaluation", "evaluation.md"))
    ap.add_argument("--judge-model", default="claude-haiku-5-5", help="'' for deterministic checks only")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        sys.exit(0 if selftest("sample_marketing_requests.csv", a.judge_model) else 1)
    reqs = {r["case_id"]: r for r in tools.load_requests(a.requests)}
    rows = {r["case_id"]: r for r in csv.DictReader(open(a.output, encoding="utf-8"))}
    traces = load_traces(a.traces)
    glob, _ = validate.check_file(a.output, list(reqs.values()))
    for s, c, m in glob:
        print(f"GLOBAL {s} {c}: {m}")
    todo = [cid for cid in reqs if cid in rows]
    with ThreadPoolExecutor(a.workers) as ex:
        results = list(ex.map(lambda cid: evaluate_case(rows[cid], reqs[cid], traces.get(cid), a.judge_model or None), todo))
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    write_report(results, a.out, {"output": a.output, "judge": a.judge_model})
    cnt = {v: sum(1 for r in results if r["verdict"] == v) for v in ("PASS", "WARN", "FAIL")}
    print(f"evaluated {len(results)} cases: {cnt}; report at {a.out}")


if __name__ == "__main__":
    main()
