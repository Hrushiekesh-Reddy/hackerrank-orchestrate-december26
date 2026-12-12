"""Exact metric maths. Code, not the model, computes every number in a plan."""
import operator

_OPS = {"<=": operator.le, ">=": operator.ge, "<": operator.lt, ">": operator.gt}


def pool_outcomes(deliveries, event):
    """Sum spend and qualifying outcomes over deliveries. Returns (spend, outcomes, status).

    status: confirmed (all counts known), pending (a count is still null), unavailable (no report).
    """
    spend, total, seen, pending = 0.0, 0, False, False
    for d in deliveries:
        spend += d["spend_usd"]
        for o in d["outcomes"]:
            if o["event"] == event:
                seen = True
                if o["count"] is None:
                    pending = True
                else:
                    total += o["count"]
    status = "unavailable" if not seen else "pending" if pending else "confirmed"
    return round(spend, 2), (None if status != "confirmed" else total), status


def pool_secondary(deliveries, metric):
    """Pooled rate in percent from numerators and denominators. Returns (pct, num, den, status)."""
    num, den, seen, pending = 0, 0, False, False
    for d in deliveries:
        for s in d["secondary"]:
            if s["metric"] == metric:
                seen = True
                if s["numerator"] is None:
                    pending = True
                else:
                    num += s["numerator"]
                    den += s["denominator"]
    if not seen:
        return None, None, None, "unavailable"
    if pending:
        return None, None, None, "pending"
    if den == 0:
        return None, num, den, "unavailable"
    return round(100.0 * num / den, 2), num, den, "confirmed"


def cost_per_outcome(spend, outcomes):
    """Zero or missing outcomes give None (unavailable), never a zero cost."""
    if not outcomes:
        return None
    return round(spend / outcomes, 2)


def meets_limit(value, op, limit):
    if value is None:
        return None
    return bool(_OPS[op](value, float(limit)))
