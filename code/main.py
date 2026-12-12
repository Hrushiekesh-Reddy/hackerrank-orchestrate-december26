"""Run the campaign agent over a requests file and write output.csv.

Reproduce the submission:  python code/main.py --model claude-sonnet-5-5
Code-only baseline (no model, no key):  python code/main.py --baseline --out baseline_output.csv
"""
import argparse
import csv
import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import agent  # noqa: E402
import baseline  # noqa: E402
import tools  # noqa: E402
import validate  # noqa: E402


def baseline_row(case_id):
    req = tools.get_request(case_id)
    import evidence
    pk = evidence.build(case_id)
    fb = baseline.plan(case_id, one_per_scope=True)
    plan = {"allocations": [{"ad_id": a["ad_variant_id"], "scope_id": a["scope"]["scope_id"], "usd": a["allocation_usd"]} for a in fb["allocations"]],
            "decision_lines": [{"ad_id": c["ad_id"], "scope_id": c["scope_id"]} for c in pk["candidates"] if c["ad_source"] == "campaign" and c["eligible"]],
            "evidence_refs": [], "rationale": "Code-only baseline: best eligible ad per scope by the client's primary metric, subject to the secondary limit and spend caps."}
    return agent.assemble_row(case_id, plan, pk), {"case_id": case_id, "model": "none (baseline)", "steps": [], "issues": []}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--requests", default="marketing_requests.csv")
    ap.add_argument("--out", default="output.csv")
    ap.add_argument("--model", default="claude-sonnet-5-5")
    ap.add_argument("--cases", default="", help="comma-separated case_ids; default all")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--trace-dir", default="traces")
    ap.add_argument("--baseline", action="store_true", help="no model: code-only baseline")
    a = ap.parse_args()
    reqs = tools.load_requests(a.requests)
    if a.cases:
        keep = set(a.cases.split(","))
        reqs = [r for r in reqs if r["case_id"] in keep]
    if a.limit:
        reqs = reqs[:a.limit]
    ckpt = a.out + ".partial.jsonl"
    done = {}
    if os.path.exists(ckpt):
        for line in open(ckpt, encoding="utf-8"):
            d = json.loads(line)
            done[d["row"]["case_id"]] = (d["row"], {"fallback": d.get("fallback")})
        print(f"resuming: {len(done)} cases already in {ckpt}")
    lock = threading.Lock()

    def one(r):
        if r["case_id"] in done:
            return done[r["case_id"]]
        try:
            row, trace = baseline_row(r["case_id"]) if a.baseline else agent.plan_case(r["case_id"], a.model, a.trace_dir)
        except Exception as e:
            print(f"{r['case_id']}: {type(e).__name__}: {e}", file=sys.stderr)
            raise
        with lock:
            with open(ckpt, "a", encoding="utf-8") as f:
                f.write(json.dumps({"row": row, "fallback": trace.get("fallback")}, ensure_ascii=False) + "\n")
        return row, trace
    with ThreadPoolExecutor(a.workers) as ex:
        results = list(ex.map(one, reqs))
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=validate.HEADER, lineterminator="\n")
        w.writeheader()
        for row, _ in results:
            w.writerow(row)
    fallbacks = sum(1 for _, t in results if t.get("fallback"))
    print(f"wrote {len(results)} rows to {a.out}; fallbacks to baseline: {fallbacks}")


if __name__ == "__main__":
    main()
