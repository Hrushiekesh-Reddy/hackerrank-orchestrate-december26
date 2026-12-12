"""Deterministic checks on an output.csv row: contract, evidence timing, client limits.

Used by the evaluator and as the gate in main.py: a plan that fails a hard check is repaired or rejected.
"""
import json
import re
import threading

import metrics
import tools

HEADER = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
          "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]
JSON_COLS = HEADER[1:2] + HEADER[3:7]
_registry = None
_reg_lock = threading.Lock()


def _source_registry():
    """source_id -> (kind, published_on or None). Creatives and scopes have no publication date."""
    global _registry
    with _reg_lock:
        return _build_registry()


def _build_registry():
    global _registry
    if _registry is None:
        reg = {}
        for table, idcol, kind, datecol in [
            ("delivery_report.delivery_report", "delivery_id", "delivery", "delivery_date"),
            ("outcome_reports.outcome_reports", "report_id", "outcome", "reported_on"),
            ("secondary_reports.secondary_reports", "report_id", "secondary", "reported_on"),
            ("ad_limits.ad_limits", "limit_id", "ad_limit", "reported_on"),
            ("video_segment_metrics.video_segment_metrics", "segment_report_id", "video", "reported_on"),
            ("ab_tests.ab_tests", "comparison_id", "comparison", "reported_on"),
            ("case_scopes.case_scopes", "scope_id", "scope", None),
            ("ads.ads", "ad_id", "ad", None),
        ]:
            sel = f"select {idcol} i, {datecol or 'null'} d from {table}"
            for r in tools._q(sel):
                prev = reg.get(r["i"])
                reg[r["i"]] = (kind, r["d"] if prev is None else max(filter(None, [prev[1], r["d"]]), default=None))
        _registry = reg
    return _registry


def check_row(row, req):
    """Return a list of (severity, check, message). severity is 'hard' or 'soft'."""
    issues = []
    def bad(sev, check, msg): issues.append((sev, check, msg))
    cols = {}
    for c in JSON_COLS:
        try:
            v = json.loads(row[c])
            if not isinstance(v, list):
                raise ValueError("not an array")
            cols[c] = v
            if "\n" in row[c] or row[c] != json.dumps(v, separators=(",", ":"), ensure_ascii=False):
                bad("soft", "compact_json", f"{c} is not compact single-line JSON")
        except Exception as e:
            bad("hard", "json_parse", f"{c}: {e}")
            cols[c] = []
    budget, as_of = float(req["budget_usd"]), req["as_of"]
    scopes = {s["scope_id"]: s for s in tools.get_scopes(req["case_id"], as_of)}
    total, per_scope = 0.0, {}
    for a in cols["allocations_json"]:
        sid, ad, amt = a["scope"]["scope_id"], a["ad_variant_id"], a["allocation_usd"]
        total += amt
        per_scope[sid] = per_scope.get(sid, 0) + amt
        s = scopes.get(sid)
        if s is None:
            bad("hard", "scope_in_case", f"{sid} does not belong to {req['case_id']}")
            continue
        if not s["eligible"]:
            bad("hard", "scope_eligible", f"{sid} is not eligible")
        for l in s["ad_limits"]:
            if l["ad_id"] == ad and l["in_effect"] and l["max_spend_usd"] is not None and amt > l["max_spend_usd"] + 1e-9:
                bad("hard", "ad_limit", f"{ad} in {sid} gets {amt} over its limit {l['max_spend_usd']}")
        if amt < 0:
            bad("hard", "non_negative", f"negative allocation for {ad}/{sid}")
    for sid, amt in per_scope.items():
        cap = scopes.get(sid, {}).get("max_spend_usd")
        if cap is not None and amt > cap + 1e-9:
            bad("hard", "scope_cap", f"{sid} gets {amt} over scope cap {cap}")
    if total > budget + 1e-9:
        bad("hard", "budget", f"allocated {total} over budget {budget}")
    try:
        un = float(row["unallocated_budget_usd"])
        if abs(un - (budget - total)) > 0.01:
            bad("hard", "unallocated_math", f"unallocated {un} != budget {budget} - allocated {total}")
    except ValueError:
        bad("hard", "unallocated_math", "unallocated_budget_usd is not a number")
    funded = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in cols["allocations_json"]}
    shown = {(m.get("ad_variant_id"), m.get("scope", {}).get("scope_id")): m for m in cols["decision_metrics_json"]}
    for key in funded:
        m = shown.get(key)
        if m is None:
            bad("soft", "metrics_for_funded", f"no decision metrics for funded line {key}")
        elif m["secondary"].get("meets_limit") is False:
            bad("hard", "funded_fails_limit", f"{key} is funded but misses the secondary limit")
        elif m["secondary"].get("meets_limit") is None:
            bad("soft", "funded_limit_unknown", f"{key} is funded without a settled secondary result")
    perf = {}
    for d in tools.get_performance(req["case_id"], as_of):
        perf.setdefault((d["ad_id"], d["scope_id"]), []).append(d)
    for key, m in shown.items():
        ds = perf.get(key)
        if not ds:
            continue
        spend, outs, _ = metrics.pool_outcomes(ds, req["success_event"])
        want = metrics.cost_per_outcome(spend, outs) if req["objective"] == "cost_per_outcome" else None
        got = m["primary"].get("value")
        if want is not None and got is not None and m["primary"].get("name") == "cost_per_outcome" and abs(got - want) > 0.011:
            bad("soft", "primary_recomputed", f"{key} cost_per_outcome {got} != recomputed {want} (may use a subset of deliveries)")
        pct, _, _, _ = metrics.pool_secondary(ds, req["secondary_metric"])
        sv = m["secondary"].get("value")
        if pct is not None and sv is not None and abs(sv - pct) > 0.011:
            bad("soft", "secondary_recomputed", f"{key} secondary {sv} != recomputed {pct}")
    reg = _source_registry()
    for e in cols["evidence_refs_json"]:
        sid = e.get("source_id")
        if sid == req["case_id"]:
            continue
        hit = reg.get(sid)
        if hit is None:
            bad("hard", "evidence_exists", f"unknown source_id {sid}")
        elif hit[1] and hit[1] > as_of and hit[0] != "delivery":
            bad("hard", "evidence_after_cutoff", f"{sid} was published {hit[1]}, after as_of {as_of}")
    for c in cols["comparisons_json"]:
        if c.get("status") == "analyzed":
            hit = reg.get(c.get("comparison_id"))
            if hit is None or hit[0] != "comparison":
                bad("hard", "comparison_exists", f"unknown comparison {c.get('comparison_id')}")
            elif hit[1] > as_of:
                bad("hard", "comparison_after_cutoff", f"{c['comparison_id']} reported {hit[1]}, after as_of")
        elif c.get("status") == "proposed":
            if c.get("comparison_id") is not None:
                bad("soft", "proposed_id_null", "a proposed test must have a null comparison_id")
            if not c.get("decision_rule"):
                bad("soft", "proposed_rule", "a proposed test needs a decision_rule")
    return issues


_MONEY_WORDS = re.compile(r"(unallocated|remaining|left over|leftover|unspent|held back)", re.I)
_DOLLARS = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")


def plan_quality_issues(row, req, pk=None):
    """Degenerate-plan checks: empty rationale or evidence, idle budget with fundable lines, budget figures not from the request."""
    out = []
    rationale = (row.get("rationale") or "").strip()
    budget = float(req["budget_usd"])
    if len(rationale) < 80:
        out.append(("hard", "rationale_too_short", f"rationale is {len(rationale)} characters; explain the choice with figures from the packet"))
    try:
        refs = json.loads(row["evidence_refs_json"])
    except Exception:
        refs = []
    if not refs:
        out.append(("hard", "no_evidence_refs", "evidence_refs is empty; cite the sources the decision rests on"))
    flagged = None
    for sent in re.split(r"(?<!\d)\.(?!\d)|[;\n]", rationale):
        if not _MONEY_WORDS.search(sent):
            continue
        for mw in _MONEY_WORDS.finditer(sent):
            near = sent[max(0, mw.start() - 32): mw.end() + 20]
            for n in _DOLLARS.finditer(near):
                v = float(n.group(1).replace(",", ""))
                if v > budget + 0.01:
                    flagged = v
                    break
            if flagged is not None:
                break
        if flagged is not None:
            break
    if flagged is not None:
        out.append(("hard", "rationale_budget_figure", f"rationale describes ${flagged:g} near the words unallocated or remaining, but the request budget is ${budget:g}; historical spend is not budget"))
    try:
        allocs = json.loads(row["allocations_json"])
    except Exception:
        allocs = []
    if pk is not None and not allocs and budget > 0:
        room = [c for c in pk["candidates"] if c["ad_source"] == "campaign" and c["eligible"] and c["meets_limit"] is True
                and c["outcome_status"] == "confirmed" and (c["scope_cap_usd"] is None or c["scope_cap_usd"] > 0)
                and (c["spend_cap_usd"] is None or c["spend_cap_usd"] > 0)]
        if room:
            c = room[0]
            out.append(("soft", "idle_budget", f"nothing is funded although {c['ad_id']} in {c['scope_id']} is eligible, passes the limit, has confirmed outcomes and cap room; fund supported lines or state the question rule that forbids it"))
    return out


def check_file(path, requests):
    import csv
    with open(path, newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        header = rd.fieldnames
        rows = list(rd)
    out = {}
    glob = []
    if header != HEADER:
        glob.append(("hard", "header", f"header is {header}"))
    ids = [r["case_id"] for r in rows]
    want = [r["case_id"] for r in requests]
    if sorted(ids) != sorted(want):
        glob.append(("hard", "case_coverage", f"missing {sorted(set(want) - set(ids))[:5]}, extra/duplicate {sorted(set(ids) - set(want))[:5]}"))
    byid = {r["case_id"]: r for r in requests}
    for r in rows:
        if r["case_id"] in byid:
            out[r["case_id"]] = check_row(r, byid[r["case_id"]])
    return glob, out
