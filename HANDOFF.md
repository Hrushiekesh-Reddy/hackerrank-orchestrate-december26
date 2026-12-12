# HANDOFF (Orchestrate December 2026, solo)

Branch: `claude/project-thread-mk878x` on the fork. Never push to the upstream repo. `log.txt` (append-only, gitignored) holds the development transcript; keep appending to it per AGENTS.md. Do not print or write the API key.

## Decisions made by the owner (all via cards)
1. **Hybrid**: code computes every number and checks every limit; the model reads the question's rules, picks ads and amounts, and writes creative recs, comparisons and rationale.
2. **Models**: Sonnet 5.5 plans the 500 requests; also run Haiku 5.5 on the 37 samples and report score, tokens and cost for both.
3. **Evidence**: code prefetches the brief, scopes and as-of metrics (code/evidence.py); the model uses tools only for creatives (view_image, view_video_frames, get_video_segments) plus a safe `calculate` tool.

## What exists (all in `code/`)
- `tools.py` as-of-safe data access (per-thread sqlite). `metrics.py` exact maths. `evidence.py` per-case packet (~5k chars median).
- `baseline.py` code-only baseline. `validate.py` deterministic checks (contract, caps, eligibility, evidence cutoff, funded line must not fail the limit).
- `agent.py` model loop (tool use, `submit_plan`, one repair retry from validator issues, fallback to baseline, per-case trace in `traces/`). `llm.py` client: reads `ORCH_ANTHROPIC_KEY` first, then `ANTHROPIC_API_KEY`; logs tokens per call to `usage_log.jsonl`. `check_key.py` makes one tiny call (the owner's key starts `sk-ant-usr-`, so it may be refused by the Messages API; test first).
- `main.py` runs everything (`--baseline` needs no key). `prompts/system.md` system prompt. `tests/test_agent_loop.py` plumbing test with a fake model (2 pass).
- Root `eval_baseline_vs_samples.py` scores baseline allocations against `dataset/sample_output.csv`.

## Numbers so far
- Baseline v1 (greedy fill, many ads per scope): 22/37 sample allocation sets match the gold plans.
- Baseline v2 (one best ad per scope): **35/37** match. The rule was chosen after looking at the gold plans, so this is a dev-set number, not held-out. Misses: case_16 and case_26 (gold funds a second ad in the same scope).
- Baseline run over all 500 requests produces a contract-valid CSV: 0 validator issues. Validator: 0 issues on all 37 gold plans; mutation test caught 35/35, 35/35, 37/37, 1/1, 37/37 injected faults.
- The questions carry extra rules the baseline ignores (e.g. net_value projections with reservation prices and per-order incentives, minimum outcomes before funding unproven ads, test costs). net_value on samples = outcomes x outcome_value - spend.

## Next steps
1. Make a key visible, run `python code/check_key.py`; test `claude-haiku-5-5` then `claude-sonnet-5-5` if needed. If the usr key is refused, tell the owner.
2. Run the agent on the 37 samples (`python code/main.py --requests sample_marketing_requests.csv --out sample_run.csv --model claude-sonnet-5-5`), score allocations against gold, review failures, and improve the prompt/tools from measured failures. Repeat with Haiku 5.5.
3. Build the evaluator (`code/evaluation/main.py`): deterministic checks from validate.py plus a model judge for comparison validity and creative claims; write `evaluation/evaluation.md` (one verdict per case_id) and `evaluation/usage_report.md` (needs current model prices; verify them).
4. Bring the owner decisions that remain: eval design, spend cap for the full run, freeze and submit time.
5. Run all 500, validate, write the solution README (one command to reproduce), package `code.zip` and `chat_transcript.zip` (see SUBMISSION.md and agent_trace_instructions.md). The submitted output.csv must come straight from the run, no hand edits.

## log.txt
`log.txt` is not in git (AGENTS.md keeps it out). The current copy is at `/mnt/project-files/orchestrate/log.txt`; copy it to the repo root beside AGENTS.md, append new entries there, and refresh the project-files copy before the session ends.
