"""Code-only baseline: no model, no reading of the question text. Used as the control in the evals."""
from collections import defaultdict

import metrics
import tools


def plan(case_id, one_per_scope=False):
    req = tools.get_request(case_id)
    as_of, budget = req["as_of"], float(req["budget_usd"])
    scopes = {s["scope_id"]: s for s in tools.get_scopes(case_id, as_of)}
    perf = [d for d in tools.get_performance(case_id, as_of) if d["ad_source"] == "campaign"]
    groups = defaultdict(list)
    for d in perf:
        if scopes[d["scope_id"]]["eligible"]:
            groups[(d["ad_id"], d["scope_id"])].append(d)
    rows = []
    for (ad, sc), ds in groups.items():
        spend, outs, st = metrics.pool_outcomes(ds, req["success_event"])
        pct, _, _, sst = metrics.pool_secondary(ds, req["secondary_metric"])
        ok = metrics.meets_limit(pct, req["secondary_operator"], req["secondary_limit_pct"])
        cap = scopes[sc]["max_spend_usd"]
        for l in scopes[sc]["ad_limits"]:
            if l["ad_id"] == ad and l["in_effect"] and l["max_spend_usd"] is not None:
                cap = l["max_spend_usd"] if cap is None else min(cap, l["max_spend_usd"])
        rows.append(dict(ad=ad, scope=sc, spend=spend, outcomes=outs, ostatus=st, pct=pct, sstatus=sst, ok=ok,
                         cpo=metrics.cost_per_outcome(spend, outs), cap=cap))
    value = float(req["outcome_value_usd"] or 0)
    def key(r):
        if req["objective"] == "cost_per_outcome":
            return r["cpo"]
        if req["objective"] == "max_confirmed_outcomes":
            return -(r["outcomes"] or 0)
        return -((r["outcomes"] or 0) * value / r["spend"]) if r["spend"] else 0
    ranked = sorted((r for r in rows if r["ok"] and r["outcomes"]), key=key)
    left, allocs, used = budget, [], set()
    for r in ranked:
        if one_per_scope and r["scope"] in used:
            continue
        amt = float(int(min(left, r["cap"] or 0)))
        if amt > 0:
            allocs.append({"ad_variant_id": r["ad"], "scope": {"scope_id": r["scope"]}, "allocation_usd": amt})
            left -= amt
            used.add(r["scope"])
    return {"case_id": case_id, "allocations": allocs, "unallocated_budget_usd": left}
