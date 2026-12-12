import csv, json, sys
sys.path.insert(0, "code")
import baseline
gold = {r["case_id"]: r for r in csv.DictReader(open("dataset/sample_output.csv", encoding="utf-8"))}
tot = dict(n=0, lines_exact=0, plan_exact=0, unalloc_exact=0, ad_scope_set=0)
for cid, g in gold.items():
    p = baseline.plan(cid, one_per_scope='--one' in sys.argv)
    ga = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in json.loads(g["allocations_json"])}
    pa = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in p["allocations"]}
    tot["n"] += 1
    tot["ad_scope_set"] += set(ga) == set(pa)
    tot["plan_exact"] += ga == pa
    tot["unalloc_exact"] += abs(float(g["unallocated_budget_usd"]) - p["unallocated_budget_usd"]) < 0.01
    if "-v" in sys.argv: print(cid, "OK " if ga == pa else "BAD", "gold", ga, "base", pa)
print(tot)
