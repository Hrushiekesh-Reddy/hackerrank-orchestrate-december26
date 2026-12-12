# Token usage and cost

Source: `usage_final_all.jsonl`, one record per model call, from the final full-dataset run (500 requests): claude-sonnet-5-5 planner plus the claude-haiku-5-5 evaluator judge that produced the submitted `output.csv`. Provider: Anthropic. Requests in the run: 500.

Anthropic list prices from the Claude API pricing table (cached 2026-11-03): Sonnet 5.5 $2.00 in / $10.00 out, Haiku 5.5 $0.10 in / $0.50 out per million tokens (prompts up to 100K tokens). No prompt caching or batch discount is applied, so these are upper-bound estimates.

| Provider | Model | Stage | Calls | Input tokens | Output tokens | Total tokens | Est. cost (USD) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Anthropic | claude-haiku-5-5 | judge | 500 | 2,207,755 | 573,982 | 2,781,737 | 0.51 |
| Anthropic | claude-sonnet-5-5 | plan | 967 | 6,503,738 | 1,164,340 | 7,668,078 | 24.65 |

## Per-model totals

| Model | Calls | Input | Output | Total tokens | Est. cost (USD) |
| --- | --- | --- | --- | --- | --- |
| claude-haiku-5-5 | 500 | 2,207,755 | 573,982 | 2,781,737 | 0.51 |
| claude-sonnet-5-5 | 967 | 6,503,738 | 1,164,340 | 7,668,078 | 24.65 |
| **All models** | 1467 | 8,711,493 | 1,738,322 | 10,449,815 | 25.16 |

## Averages per request

- Model calls per request: 2.93
- Total tokens per request: 20,900 (input 17,423, output 3,477)
- Estimated total cost: $25.16
- Estimated cost per request: $0.0503

## Notes

- The run was interrupted twice by the cloud sandbox restarting. The agent saves each finished case, so the final run resumed instead of repeating cases; every call it made, including calls of cases lost mid-flight at the restart, is in this log.
- Not in the table above: an earlier attempt at the same full run was killed at 169 of 500 cases before it wrote any output (341 calls, 2.33M input and 0.41M output tokens, about $8.77), and about $38 of earlier development runs, a 500-case trial and sample runs. Total spend on the key across the whole build is about $72.
