"""Build evaluation/usage_report.md from the per-call usage log of one full run.

Usage: python code/evaluation/usage_report.py --log usage_full.jsonl --requests 500 --out evaluation/usage_report.md
Prices are USD per million tokens and are set here so the report is reproducible; check them against the provider's price page.
"""
import argparse
import collections
import json

PRICES = {  # model: (input, output) USD per 1M tokens, prompts up to 100K tokens
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
}
PRICE_NOTE = "Anthropic list prices from the Claude API pricing table (cached 2026-11-03): Sonnet 5.5 $2.00 in / $10.00 out, Haiku 5.5 $0.10 in / $0.50 out per million tokens (prompts up to 100K tokens). No prompt caching or batch discount is applied, so these are upper-bound estimates."


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--log", default="usage_log.jsonl")
    ap.add_argument("--requests", type=int, required=True, help="number of scored requests in the run")
    ap.add_argument("--out", default="evaluation/usage_report.md")
    ap.add_argument("--run", default="full run")
    a = ap.parse_args()
    recs = [json.loads(l) for l in open(a.log, encoding="utf-8") if l.strip()]
    per = collections.defaultdict(lambda: collections.defaultdict(lambda: [0, 0, 0]))
    for r in recs:
        stage = r["tag"].split(":")[0] or "other"
        c = per[r["model"]][stage]
        c[0] += 1; c[1] += r["input_tokens"]; c[2] += r["output_tokens"]
    L = ["# Token usage and cost", "", f"Source: `{a.log}`, one record per model call, from the {a.run} that produced the submitted `output.csv`. Provider: Anthropic. Requests in the run: {a.requests}.", "", PRICE_NOTE, "",
         "| Provider | Model | Stage | Calls | Input tokens | Output tokens | Total tokens | Est. cost (USD) |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
    tot = [0, 0, 0, 0.0]
    permodel = {}
    for m, stages in sorted(per.items()):
        pi, po = PRICES[m]
        mt = [0, 0, 0, 0.0]
        for st, (n, i, o) in sorted(stages.items()):
            cost = i / 1e6 * pi + o / 1e6 * po
            L.append(f"| Anthropic | {m} | {st} | {n} | {i:,} | {o:,} | {i + o:,} | {cost:.2f} |")
            for k, v in enumerate((n, i, o, cost)):
                mt[k] += v
        permodel[m] = mt
        for k in range(4):
            tot[k] += mt[k]
    L += ["", "## Per-model totals", "", "| Model | Calls | Input | Output | Total tokens | Est. cost (USD) |", "| --- | --- | --- | --- | --- | --- |"]
    for m, (n, i, o, c) in permodel.items():
        L.append(f"| {m} | {n} | {i:,} | {o:,} | {i + o:,} | {c:.2f} |")
    n, i, o, c = tot
    L += [f"| **All models** | {n} | {i:,} | {o:,} | {i + o:,} | {c:.2f} |", "",
          "## Averages per request", "",
          f"- Model calls per request: {n / a.requests:.2f}",
          f"- Total tokens per request: {(i + o) / a.requests:,.0f} (input {i / a.requests:,.0f}, output {o / a.requests:,.0f})",
          f"- Estimated total cost: ${c:.2f}",
          f"- Estimated cost per request: ${c / a.requests:.4f}", ""]
    open(a.out, "w", encoding="utf-8", newline="\n").write("\n".join(L))
    print(f"wrote {a.out}: {n} calls, {i + o:,} tokens, ${c:.2f}")


if __name__ == "__main__":
    main()
