"""Campaign budget agent: code-prefetched evidence, a model that decides, code that checks the result."""
import ast
import base64
import json
import math
import operator
import os
import subprocess
import tempfile

import baseline
import evidence
import llm
import metrics
import tools
import validate

HERE = os.path.dirname(os.path.abspath(__file__))
SYSTEM = open(os.path.join(HERE, "prompts", "system.md"), encoding="utf-8").read()
MAX_ROUNDS = 8

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "rules_applied": {"type": "array", "items": {"type": "string"}},
        "allocations": {"type": "array", "items": {"type": "object", "properties": {
            "ad_id": {"type": "string"}, "scope_id": {"type": "string"}, "usd": {"type": "number"}},
            "required": ["ad_id", "scope_id", "usd"]}},
        "decision_lines": {"type": "array", "description": "Every ad/scope line that affected the decision, funded or not.",
            "items": {"type": "object", "properties": {
                "ad_id": {"type": "string"}, "scope_id": {"type": "string"},
                "primary_override": {"type": "object", "description": "Only when the primary is not the packet's default (projections, net value). Fields name, value, unit, status.",
                    "properties": {"name": {"type": "string"}, "value": {"type": ["number", "null"]}, "unit": {"type": "string"},
                                   "status": {"type": "string", "enum": ["confirmed", "pending", "unavailable", "partial_window", "projected"]}}}},
                "required": ["ad_id", "scope_id"]}},
        "creative_recommendations": {"type": "array", "items": {"type": "object", "properties": {
            "ad_variant_id": {"type": ["string", "null"]}, "element": {"type": "string"}, "proposed_change": {"type": "string"},
            "reference": {"type": "string"}, "reason": {"type": "string"}, "source_id": {"type": "string"}},
            "required": ["ad_variant_id", "element", "proposed_change", "reference"]}},
        "comparisons": {"type": "array", "items": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["analyzed", "proposed"]}, "comparison_id": {"type": ["string", "null"]},
            "arms": {"type": "array", "items": {"type": "string"}}, "varied": {"type": "array", "items": {"type": "string"}},
            "held_fixed": {"type": "array", "items": {"type": "string"}}, "finding": {"type": "string"},
            "decision_rule": {"type": "string"}, "estimated_cost_usd": {"type": "object"},
            "available_for_test_usd": {"type": "number"}, "fits_budget": {"type": "boolean"}, "fits_deadline": {"type": "boolean"}},
            "required": ["status", "arms", "varied", "held_fixed"]}},
        "evidence_refs": {"type": "array", "items": {"type": "object", "properties": {
            "source_id": {"type": "string"}, "detail": {"type": "string"}}, "required": ["source_id", "detail"]}},
        "rationale": {"type": "string"},
    },
    "required": ["allocations", "decision_lines", "evidence_refs", "rationale"],
}

TOOLS = [
    {"name": "calculate", "description": "Evaluate an arithmetic expression exactly. Supports + - * / // % **, parentheses, floor, ceil, round, min, max, abs.",
     "input_schema": {"type": "object", "properties": {"expression": {"type": "string"}}, "required": ["expression"]}},
    {"name": "view_image", "description": "Look at an ad's image (or the first frame of its video) by ad_id.",
     "input_schema": {"type": "object", "properties": {"ad_id": {"type": "string"}}, "required": ["ad_id"]}},
    {"name": "view_video_frames", "description": "Look at frames of an ad's video at the given timestamps in seconds (from the start of the original video).",
     "input_schema": {"type": "object", "properties": {"ad_id": {"type": "string"}, "seconds": {"type": "array", "items": {"type": "number"}, "maxItems": 4}},
                      "required": ["ad_id", "seconds"]}},
    {"name": "get_video_segments", "description": "Per-segment playbacks and CTA clicks for a delivery's video, published by as_of.",
     "input_schema": {"type": "object", "properties": {"delivery_id": {"type": "string"}}, "required": ["delivery_id"]}},
    {"name": "submit_plan", "description": "Submit the final plan. Ends the task.", "input_schema": PLAN_SCHEMA},
]

_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow}
_FUN = {"floor": math.floor, "ceil": math.ceil, "round": round, "min": min, "max": max, "abs": abs}


def safe_calc(expr):
    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.BinOp) and type(n.op) in _BIN:
            return _BIN[type(n.op)](ev(n.left), ev(n.right))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            return -ev(n.operand) if isinstance(n.op, ast.USub) else ev(n.operand)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUN and not n.keywords:
            return _FUN[n.func.id](*[ev(a) for a in n.args])
        raise ValueError("unsupported expression")
    return ev(ast.parse(expr, mode="eval").body)


def _frame_b64(path, seconds=None, width=640):
    out = tempfile.mktemp(suffix=".jpg")
    cmd = ["ffmpeg", "-v", "error", "-y"]
    if seconds is not None:
        cmd += ["-ss", str(seconds)]
    cmd += ["-i", path, "-frames:v", "1", "-vf", f"scale={width}:-2", out]
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    if not os.path.exists(out):
        return {"type": "text", "text": f"no frame at {seconds}s (past the end of the media?)"}
    data = base64.b64encode(open(out, "rb").read()).decode()
    os.remove(out)
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def run_tool(name, args, ctx):
    """Execute one non-terminal tool. Returns (content, trace_summary)."""
    if name == "calculate":
        try:
            v = safe_calc(args["expression"])
            return str(v), f"{args['expression']} = {v}"
        except Exception as e:
            return f"error: {e}", f"calc error {e}"
    if name == "get_video_segments":
        segs = tools.get_video_segments(args["delivery_id"], ctx["as_of"])
        return json.dumps(segs), f"{len(segs)} segments for {args['delivery_id']}"
    if name in ("view_image", "view_video_frames"):
        ad = tools.get_creative(args["ad_id"])
        path = ad["media_file"]
        if not path or not os.path.exists(path):
            return "no media for this ad", f"no media for {args['ad_id']}"
        if name == "view_image" and path.lower().endswith((".jpg", ".jpeg", ".png")):
            return [_frame_b64(path)], f"image {ad['media_path']}"
        secs = args.get("seconds") or [0]
        blocks = []
        for s in secs[:4]:
            blocks += [{"type": "text", "text": f"frame at {s}s"}, _frame_b64(path, s)]
        return blocks, f"video frames {ad['media_path']} at {secs[:4]}"
    return "unknown tool", "unknown tool"


def assemble_row(case_id, plan, pk):
    """Turn the model's submit_plan input into an output.csv row. Code fills every computed number."""
    req = pk["request"]
    cand = {(c["ad_id"], c["scope_id"]): c for c in pk["candidates"]}
    budget = float(req["budget_usd"])
    allocs = [{"ad_variant_id": a["ad_id"], "scope": {"scope_id": a["scope_id"]}, "allocation_usd": _num(a["usd"])}
              for a in plan.get("allocations", [])]
    total = sum(a["allocation_usd"] for a in allocs)
    lines, seen = [], set()
    for dl in plan.get("decision_lines", []) + [{"ad_id": a["ad_variant_id"], "scope_id": a["scope"]["scope_id"]} for a in allocs]:
        key = (dl["ad_id"], dl["scope_id"])
        if key in seen or key not in cand:
            continue
        seen.add(key)
        c = cand[key]
        prim = dl.get("primary_override") or _default_primary(req, c)
        lines.append({
            "ad_variant_id": c["ad_id"], "scope": {"scope_id": c["scope_id"]},
            "spend_usd": c["spend_usd"], "qualifying_outcomes": c["qualifying_outcomes"],
            "primary": prim,
            "secondary": {"name": req["secondary_metric"], "value": c["secondary_pct"], "unit": "percent",
                          "status": c["secondary_status"], "operator": req["secondary_operator"],
                          "limit": _num(float(req["secondary_limit_pct"])), "meets_limit": c["meets_limit"]}})
    row = {
        "case_id": case_id,
        "allocations_json": _j(allocs),
        "unallocated_budget_usd": _fmt(budget - total),
        "decision_metrics_json": _j(lines),
        "creative_recommendations_json": _j(plan.get("creative_recommendations", [])),
        "comparisons_json": _j(plan.get("comparisons", [])),
        "evidence_refs_json": _j(plan.get("evidence_refs", [])),
        "rationale": plan.get("rationale", "").strip(),
    }
    return row


def _default_primary(req, c):
    obj = req["objective"]
    if obj == "cost_per_outcome":
        v = c["cost_per_outcome_usd"]
        return {"name": obj, "value": v, "unit": "USD", "status": "confirmed" if v is not None else (c["outcome_status"] if c["outcome_status"] != "confirmed" else "unavailable")}
    if obj == "max_confirmed_outcomes":
        return {"name": obj, "value": c["qualifying_outcomes"], "unit": "count", "status": c["outcome_status"]}
    val = float(req["outcome_value_usd"] or 0)
    outs = c["qualifying_outcomes"]
    return {"name": obj, "value": None if outs is None else round(outs * val - c["spend_usd"], 2), "unit": "USD", "status": c["outcome_status"]}


def _num(x):
    return int(x) if float(x).is_integer() else round(float(x), 2)


def _fmt(x):
    return _num(x)


def _j(v):
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False)


def plan_case(case_id, model, trace_dir=None):
    pk = evidence.build(case_id)
    req = pk["request"]
    ctx = {"as_of": req["as_of"]}
    user = ("REQUEST\n" + json.dumps({k: v for k, v in req.items() if v != ""}, ensure_ascii=False)
            + "\n\nEVIDENCE PACKET (exact, as of " + req["as_of"] + ")\n"
            + json.dumps({k: pk[k] for k in ("candidates", "ads", "ab_tests", "deliveries_with_video_segments")}, separators=(",", ":"), ensure_ascii=False)
            + "\n\nBRIEF\n" + pk["brief"])
    messages = [{"role": "user", "content": user}]
    trace = {"case_id": case_id, "model": model, "retrieval": [
        {"tool": "get_request", "case_id": case_id}, {"tool": "get_brief", "campaign_id": req["campaign_id"]},
        {"tool": "get_scopes", "as_of": req["as_of"], "n": len({c["scope_id"] for c in pk["candidates"]})},
        {"tool": "get_performance", "as_of": req["as_of"], "n_lines": len(pk["candidates"])},
        {"tool": "get_ab_tests", "as_of": req["as_of"], "rows": len(pk["ab_tests"])}], "steps": [], "issues": []}
    row, retries = None, 0
    for rnd in range(MAX_ROUNDS):
        resp = llm.call(model, SYSTEM, messages, max_tokens=6000, tools=TOOLS, tag=f"plan:{case_id}")
        messages.append({"role": "assistant", "content": resp.content})
        results, submitted = [], None
        for blk in resp.content:
            if blk.type != "tool_use":
                continue
            if blk.name == "submit_plan":
                submitted = blk
                continue
            try:
                content, summ = run_tool(blk.name, blk.input, ctx)
            except Exception as e:
                content, summ = f"tool error: {type(e).__name__}: {str(e)[:120]}", f"tool error {type(e).__name__}"
            trace["steps"].append({"round": rnd, "tool": blk.name, "args": blk.input, "result": summ})
            results.append({"type": "tool_result", "tool_use_id": blk.id, "content": content})
        if submitted is not None:
            cand_row = assemble_row(case_id, submitted.input, pk)
            hard = [i for i in validate.check_row(cand_row, req) + validate.plan_quality_issues(cand_row, req, pk) if i[0] == "hard"]
            trace["steps"].append({"round": rnd, "tool": "submit_plan", "hard_issues": hard})
            if not hard or retries >= 1:
                row = cand_row
                trace["issues"] = hard
                break
            retries += 1
            messages.append({"role": "user", "content": [{"type": "tool_result", "tool_use_id": submitted.id, "is_error": True,
                "content": "Plan rejected by the checker: " + "; ".join(m for _, _, m in hard) + ". Fix and submit again."}] + results})
            continue
        if not results:
            messages.append({"role": "user", "content": "Call submit_plan with your final plan."})
        else:
            messages.append({"role": "user", "content": results})
    if row is None or trace["issues"]:
        fb = baseline.plan(case_id, one_per_scope=True)
        trace["fallback"] = "baseline" if row is None else "kept model plan with hard issues"
        if row is None:
            row = assemble_row(case_id, {"allocations": [{"ad_id": a["ad_variant_id"], "scope_id": a["scope"]["scope_id"], "usd": a["allocation_usd"]} for a in fb["allocations"]],
                                         "decision_lines": [], "evidence_refs": [], "rationale": "Model plan unavailable; code-only fallback plan."}, pk)
    if trace_dir:
        os.makedirs(trace_dir, exist_ok=True)
        json.dump(trace, open(os.path.join(trace_dir, f"{case_id}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return row, trace
