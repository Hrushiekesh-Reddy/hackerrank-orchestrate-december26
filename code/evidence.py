"""Builds the as-of-safe evidence packet for one request. All numbers here come from code (metrics.py)."""
from collections import defaultdict

import metrics
import tools


def _caps(scope, ad):
    """Spend ceiling for an ad in a scope: the scope cap and any in-effect ad limit. Returns (cap, notes)."""
    cap, notes = scope["max_spend_usd"], []
    for l in scope["ad_limits"]:
        if l["ad_id"] != ad:
            continue
        notes.append({"limit_id": l["limit_id"], "max_spend_usd": l["max_spend_usd"],
                      "remaining_capacity": l["remaining_capacity"], "effective_on": l["effective_on"],
                      "in_effect": l["in_effect"], "reason": l["reason"]})
        if l["in_effect"] and l["max_spend_usd"] is not None:
            cap = min(cap, l["max_spend_usd"]) if cap is not None else l["max_spend_usd"]
    return cap, notes


def build(case_id):
    req = tools.get_request(case_id)
    as_of = req["as_of"]
    scopes = {s["scope_id"]: s for s in tools.get_scopes(case_id, as_of)}
    perf = tools.get_performance(case_id, as_of)
    by_key = defaultdict(list)
    for d in perf:
        by_key[(d["ad_id"], d["scope_id"], d["ad_source"])].append(d)
    lines = []
    for (ad, sid, src), ds in sorted(by_key.items()):
        sc = scopes[sid]
        spend, outs, ost = metrics.pool_outcomes(ds, req["success_event"])
        pct, num, den, sst = metrics.pool_secondary(ds, req["secondary_metric"])
        cap, notes = _caps(sc, ad)
        lines.append({
            "ad_id": ad, "ad_source": src, "scope_id": sid,
            "scope": {k: sc[k] for k in ("country", "region", "audience", "platform", "channel", "os", "language", "age_band")},
            "eligible": bool(sc["eligible"]), "scope_cap_usd": sc["max_spend_usd"], "spend_cap_usd": cap,
            "limits": notes, "delivery_ids": [d["delivery_id"] for d in ds],
            "spend_usd": spend, "qualifying_outcomes": outs, "outcome_status": ost,
            "cost_per_outcome_usd": metrics.cost_per_outcome(spend, outs),
            "secondary_pct": pct, "secondary_num": num, "secondary_den": den, "secondary_status": sst,
            "meets_limit": metrics.meets_limit(pct, req["secondary_operator"], req["secondary_limit_pct"]),
            "pending": [{"report_id": o["report_id"], "event": o["event"], "settles_on": o["settles_on"]}
                        for d in ds for o in d["outcomes"] if o["count"] is None]
                       + [{"report_id": s["report_id"], "metric": s["metric"], "settles_on": s["settles_on"]}
                          for d in ds for s in d["secondary"] if s["numerator"] is None],
            "report_ids": [o["report_id"] for d in ds for o in d["outcomes"] + d["secondary"]],
        })
    ads = {}
    for ln in lines:
        if ln["ad_id"] not in ads:
            a = tools.get_creative(ln["ad_id"])
            ads[ln["ad_id"]] = {k: a[k] for k in ("ad_id", "ad_source", "brand", "ad_copy", "cta", "media_path")}
    delivery_ids = [d["delivery_id"] for d in perf]
    ab = tools.get_ab_tests(delivery_ids, as_of)
    return {
        "request": req,
        "brief": tools.get_brief(req["campaign_id"])["text"],
        "candidates": lines,
        "ads": list(ads.values()),
        "ab_tests": ab,
        "deliveries_with_video_segments": [d["delivery_id"] for d in perf if tools.get_video_segments(d["delivery_id"], as_of)],
    }
