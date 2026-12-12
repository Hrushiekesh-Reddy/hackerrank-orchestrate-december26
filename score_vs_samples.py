"""Score a run's output CSV against dataset/sample_output.csv (dev-set gold)."""
import csv, json, sys
run = {r["case_id"]: r for r in csv.DictReader(open(sys.argv[1], encoding="utf-8"))}
gold = {r["case_id"]: r for r in csv.DictReader(open("dataset/sample_output.csv", encoding="utf-8"))}
verbose = "-v" in sys.argv
n = exact = setm = unal = 0
bad = []
for cid, g in gold.items():
    if cid not in run: continue
    n += 1
    ga = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in json.loads(g["allocations_json"])}
    pa = {(a["ad_variant_id"], a["scope"]["scope_id"]): a["allocation_usd"] for a in json.loads(run[cid]["allocations_json"])}
    setm += set(ga) == set(pa)
    ok = ga == pa
    exact += ok
    unal += abs(float(g["unallocated_budget_usd"]) - float(run[cid]["unallocated_budget_usd"])) < 0.01
    if not ok: bad.append((cid, ga, pa))
print(f"n={n} ad/scope set match={setm} exact allocations={exact} unallocated match={unal}")
if verbose:
    for cid, ga, pa in bad: print(cid, "\n  gold", ga, "\n  run ", pa)
