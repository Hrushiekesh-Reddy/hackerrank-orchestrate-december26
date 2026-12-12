# Marketing budget agent (Orchestrate December 2026)

For each campaign request the agent decides which ads to fund, in which scope, with how many dollars, what to leave unallocated, which creative edits or A/B tests to propose, and what would change the plan. It writes one record per request to `output.csv`.

## Approach: code owns the numbers, the model owns the judgement

- **Code (no model):** `tools.py` reads the dataset and never returns a report published after the request's `as_of`. `metrics.py` computes spend, qualifying outcomes, cost per outcome, secondary rates and the limit check (operator applied exactly). `evidence.py` builds one evidence packet per request: the brief, eligible scopes, caps, ad limits in effect, per-line metrics, completed comparisons visible at `as_of`, and delivery records with video segments.
- **Model (Claude Sonnet 5.5):** reads the question's own rules, picks ads and amounts, writes creative recommendations, comparisons (completed ones cited by id, proposed tests with arms, held-fixed factors and a decision rule), the rationale and what would change the plan. Tools for the model: `calculate` (safe arithmetic), `view_image`, `view_video_frames`, `get_video_segments` (to inspect creatives), and `submit_plan`.
- **Gate:** every submitted plan is checked by `validate.py` (JSON contract, caps, eligibility, evidence cutoff, funded line must meet the secondary limit, unallocated math, comparison ids that exist, and plan-quality checks). One repair retry shows the checker's messages to the model. If the model still fails, the code-only baseline (`baseline.py`) is used (0 times in the final run). The code fills every computed number in the row, so the model cannot misquote a metric.
- **Comparison results:** a completed comparison is credited to a creative element only when it isolates that element (audience, placement and offer held fixed); otherwise the full ads are compared. Proposed tests carry a null comparison id and a decision rule, and their cost is checked against the budget left after rollout.
- No test labels or per-case answers are in the code. The sample plans were used only to measure and to find general rules in the prompt.

## Setup and reproduce

```bash
pip install -r requirements.txt          # anthropic, pytest; ffmpeg must be on PATH for video frames
export ORCH_ANTHROPIC_KEY=...            # or ANTHROPIC_API_KEY (never stored in files)
export ORCHESTRATE_DATASET=/path/to/dataset   # folder with the sqlite files, media and marketing_requests.csv
python main.py                           # writes output.csv and traces/ ; in the repo checkout: python code/main.py
```

`python main.py` defaults: all of `marketing_requests.csv`, model `claude-sonnet-5-5`, 6 workers, `output.csv`, traces in `traces/`. It saves each finished case to `output.csv.partial.jsonl` and resumes from it if the run is interrupted. `python main.py --baseline --out baseline_output.csv` runs the code-only baseline with no key.

Expect about 17 minutes and about 25 USD for 500 requests (see `evaluation/usage_report.md`).

## Evaluator

```bash
python evaluation/main.py --output output.csv --traces traces      # in the repo: python code/evaluation/main.py
python evaluation/main.py --selftest                                # injects faults into the sample gold plans
python evaluation/usage_report.py --log usage_log.jsonl --requests 500
```

It writes `evaluation/evaluation.md` with one verdict per case. Two layers:
1. **Deterministic**: recomputes metrics from the raw data, re-applies caps, ad limits, eligibility, budget, the secondary limit and the evidence cutoff, checks the agent trace for the retrieval it should have done and that a creative detail was only cited after the media was viewed, and audits whether a funded line was the best supported line (soft).
2. **Model judge (Claude Haiku 5.5)**: a different model reads the plan against the same evidence and rates evidence, reasoning and decision. It is advisory and noisy; only hard deterministic findings or a judge-named concrete defect make a FAIL.

Self-test: 142 of 142 injected faults caught, 0 of 37 gold plans with hard findings.

## Measured results

- Sample set (37 requests, gold plans available): code-only baseline 35/37 allocation sets (rule chosen after seeing the gold plans, so a dev-set number); Haiku 5.5 31/37 exact; Sonnet 5.5 34/37 first round, then 37/37 after three prompt rules written from its misses (a dev-set number, not held out), and 36/37 on the latest rerun (case_04 flips on an ambiguous question).
- Full run: 500 rows, validator clean, 1 retry-exhausted plan (a false positive of a check, since tightened). Evaluator: 99 PASS, 395 WARN, 6 FAIL (see `evaluation/evaluation.md`). The WARNs are mostly judge notes about hard-to-verify creative claims and cost-per-outcome ties.
- Known weak spots from the FAIL review: test costs that exceed a scope cap are proposed but not always flagged, and two net-value cases do not deduct returns the way the judge expects.

## Cost and reproducibility

The model sampling is not deterministic, so a rerun can change wording and occasionally a close choice; the code-computed numbers, caps and limits are exact every time. Prices used in the usage report are Anthropic list prices (Sonnet 5.5 $2/$10, Haiku 5.5 $0.10/$0.50 per million input/output tokens) with no caching discount. `traces/` holds the per-case retrieval and tool steps of the run that produced the submitted CSV.
