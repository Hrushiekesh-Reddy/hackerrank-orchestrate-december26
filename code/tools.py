"""Data tools for the campaign budget agent.

Every function is read-only and takes the request's as_of date, so a caller
cannot see a report that was published after the cutoff. Money maths lives
in `metrics.py`, not here.
"""
import csv
import os
import re
import sqlite3
import threading

DATASET = os.environ.get(
    "ORCHESTRATE_DATASET",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "dataset"),
)
_TABLES = [
    "ab_tests", "ad_limits", "ads", "case_scopes", "delivery_report",
    "outcome_reports", "secondary_reports", "video_segment_metrics",
]
_local = threading.local()


def _db():
    """One read connection per thread; sqlite3 objects cannot cross threads."""
    conn = getattr(_local, "conn", None)
    if conn is None:
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        for t in _TABLES:
            conn.execute("attach database ? as " + t, (os.path.join(DATASET, t + ".sqlite"),))
        _local.conn = conn
    return conn


def _q(sql, *args):
    return [dict(r) for r in _db().execute(sql, args)]


def load_requests(name="marketing_requests.csv"):
    with open(os.path.join(DATASET, name), newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def get_request(case_id):
    for name in ("marketing_requests.csv", "sample_marketing_requests.csv"):
        for r in load_requests(name):
            if r["case_id"] == case_id:
                return r
    raise KeyError(case_id)


def get_brief(campaign_id):
    """Return the markdown brief whose Campaign ID matches."""
    d = os.path.join(DATASET, "campaign_briefs")
    for fn in sorted(os.listdir(d)):
        text = open(os.path.join(d, fn), encoding="utf-8").read()
        if re.search(r"Campaign ID[^`\n]*`" + re.escape(campaign_id) + "`", text):
            return {"file": fn, "text": text}
    raise KeyError(campaign_id)


def get_scopes(case_id, as_of):
    """Scopes of the case with every ad limit published by as_of (in_effect marks the live ones)."""
    scopes = _q("select * from case_scopes.case_scopes where case_id=?", case_id)
    for s in scopes:
        s["ad_limits"] = [
            dict(l, in_effect=l["effective_on"] <= as_of)
            for l in _q(
                "select * from ad_limits.ad_limits where scope_id=? and reported_on<=? order by reported_on, limit_id",
                s["scope_id"], as_of)
        ]
    return scopes


def get_performance(case_id, as_of):
    """One row per delivery in the case's scopes, with the reports visible at as_of."""
    ds = _q(
        "select d.*, a.ad_source, a.campaign_id, a.brand from delivery_report.delivery_report d "
        "join case_scopes.case_scopes s on s.scope_id=d.scope_id "
        "join ads.ads a on a.ad_id=d.ad_id where s.case_id=? and d.delivery_date<=? order by d.delivery_id",
        case_id, as_of)
    for d in ds:
        out = _q("select * from outcome_reports.outcome_reports where delivery_id=? and reported_on<=?",
                 d["delivery_id"], as_of)
        sec = _q("select * from secondary_reports.secondary_reports where delivery_id=? and reported_on<=?",
                 d["delivery_id"], as_of)
        d["outcomes"] = _latest_by(out, "event", as_of)
        d["secondary"] = _latest_by(sec, "metric", as_of)
    return ds


def _latest_by(rows, key, as_of):
    best = {}
    for r in sorted(rows, key=lambda r: (r["reported_on"], r["report_id"])):
        if r["reported_on"] <= as_of:
            best[r[key]] = r
    return list(best.values())


def get_ab_tests(delivery_ids, as_of):
    """Comparison arms whose results were reported by as_of, for the given deliveries."""
    if not delivery_ids:
        return []
    marks = ",".join("?" * len(delivery_ids))
    ids = {r["comparison_id"] for r in _q(
        f"select comparison_id from ab_tests.ab_tests where delivery_id in ({marks}) and reported_on<=?",
        *delivery_ids, as_of)}
    out = []
    for cid in sorted(ids):
        out += _q("select * from ab_tests.ab_tests where comparison_id=? and reported_on<=? order by arm_id, delivery_id",
                  cid, as_of)
    return out


def get_creative(ad_id):
    rows = _q("select * from ads.ads where ad_id=?", ad_id)
    if not rows:
        raise KeyError(ad_id)
    ad = rows[0]
    ad["media_file"] = os.path.join(DATASET, ad["media_path"]) if ad["media_path"] else None
    return ad


def get_video_segments(delivery_id, as_of):
    return _q(
        "select * from video_segment_metrics.video_segment_metrics where delivery_id=? and reported_on<=? "
        "order by segment_start_ms", delivery_id, as_of)
