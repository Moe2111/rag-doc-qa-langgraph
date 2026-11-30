# Eval results

The golden set (`evals/golden.jsonl`, 40 questions over the three PDFs in `evals/corpus/`)
run in-process against the sample workspace with live adapters. See ARCHITECTURE.md, "Evals",
for what each metric means and how it is scored.

## v2, run 2026-11-30 (`results/v2-20261130T123143Z.json`)

Setup: writer `claude-sonnet-5-5`, grader and rewriter `claude-haiku-5-5`, judge
`claude-sonnet-5-5`, embeddings `voyage-4-lite` (512), top-k and max-rewrites at their
defaults. Code: 7285e4c plus the post-review fixes to the eval harness (no change to the
answering path).

| Metric | Value |
|---|---|
| Questions / errors | 40 / 0 |
| Refusal precision | 87% (13 of 15 refusals were right) |
| Refusal recall | 100% (13 of 13 unanswerable questions refused) |
| Answered rate | 93% (25 of 27 answerable questions answered) |
| Citation accuracy, page level | 90% |
| Citation accuracy, document level | 100% |
| Correctness (judge; a refusal counts as wrong) | 78% (21 of 27) |
| Faithfulness (judge, full cited passages) | 100% (25 of 25 answers) |
| Latency p50 / p95 | 5.2 s / 7.2 s |
| Tokens, system | Haiku 129k, Sonnet 30k |
| Tokens, judge | Sonnet 53k |

By category (share handled right: a correct answer, or a refusal where one was expected):

| Category | n | Right |
|---|---|---|
| single | 12 | 83% |
| multi | 7 | 57% |
| follow_up | 5 | 80% |
| filtered | 5 | 100% |
| unanswerable_known | 6 | 100% |
| unanswerable_obscure | 5 | 100% |

### What the misses were

No answer made an unsupported claim, and every unanswerable question was refused. All six
misses are on answerable questions:

| Item | Outcome | Cause |
|---|---|---|
| `owasp-system-prompt-leakage` (multi) | Refused | Answerable from p5 and p30; refused. |
| `csf-rmf-ai-risks` (multi) | Refused | Needs both NIST documents; refused. |
| `owasp-poisoning-entries` (multi) | Incomplete | Retrieved LLM04 and LLM03, not the LLM08 page (p33). |
| `follow-agency-permissions` (follow_up) | Incomplete | Missed the "minimise permissions" mitigation on p29; cited p27–28. |
| `rmf-risk-definition` (single) | Judged incomplete | Omitted "impacts can be positive, negative or both". Borderline. |
| `owasp-denial-of-wallet` (single) | Judged incomplete | Did not name LLM10 Unbounded Consumption. Borderline. |

Takeaways:

- The refusal guard is conservative, not leaky: it costs answers on cross-document and
  multi-part questions (the two false refusals and the 57% multi score) and never let an
  unanswerable one through.
- The incomplete answers are retrieval recall on multi-part questions: the missing fact sat
  on a page that was not retrieved, and the answer stayed faithful to what was.
- Next levers to try, one at a time with before/after runs: a higher top-k or per-sub-question
  retrieval for multi-part questions, and the grader's sufficiency threshold for the false
  refusals.

### Notes

- LangGraph warned that it deserialized unregistered types (`Grade`, `Answer`, `Passage`) from
  the checkpoint on follow-ups, and that a future version will block this. They need to go
  into `allowed_msgpack_modules` before a LangGraph upgrade, or follow-ups will break.
- The v1 baseline is not run yet; its comparison will use document-level citation accuracy.
