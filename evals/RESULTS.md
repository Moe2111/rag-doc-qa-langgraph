# Eval results

The golden set (`evals/golden.jsonl`, 40 questions over the three PDFs in `evals/corpus/`)
run against v2 and against v1 (`rag-doc-qa@8db1204`), both scored by the same code and the
same `claude-sonnet-5-5` judge. See ARCHITECTURE.md, "Evals", for what each metric means.

## v2 vs v1 (2026-11-30)

| Metric | v2 | v1 |
|---|---|---|
| Refusal precision | **87%** | 76% |
| Refusal recall | 100% | 100% |
| Answered rate (answerable) | **93%** | 85% |
| Correctness | **78%** | 67% |
| Faithfulness (full cited passages) | 100% | n/a (no markers) |
| Citation accuracy, page | 90% | n/a (no pages) |
| Citation accuracy, document | **100%** | 96% |
| Latency p50 / p95 | 5.2 s / **7.2 s** | **3.3 s** / 9.1 s |

| Category (handled right) | n | v2 | v1 |
|---|---|---|---|
| single | 12 | 83% | 83% |
| multi | 7 | 57% | 57% |
| follow_up | 5 | **80%** | 20% |
| filtered | 5 | 100% | 100% |
| unanswerable_known | 6 | 100% | 100% |
| unanswerable_obscure | 5 | 100% | 100% |

- **Follow-ups are the clearest win** (80% vs 20%): v1 has no conversation memory, so "How
  can the second one be mitigated?" reaches it with no referent. That was the limit v2 was
  built to fix.
- **Fewer false refusals** (2 vs 4 answerable questions refused) and higher correctness. Both
  systems refused every unanswerable question.
- **v2 can be checked**: every answer was judged faithful to its full cited passages and 90% of
  citations land on a golden page. v1 names files in prose, so neither can be measured for it.
- **v1 is faster at the median** (one model call against v2's grader, writer and checks); v2
  has the tighter tail.
- **Multi-part questions are the shared weak spot** (57% for both): the fix belongs in
  retrieval, not the framework.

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

## v1 baseline, run 2026-11-30 (`results/v1-20261130T132723Z.json`)

Setup: `rag-doc-qa@8db1204` unchanged (`claude-sonnet-5` writer, `voyage-3-lite` 512, top-k 4,
1,500-character chunks), driven through its own `lib/` functions by `evals/v1/run_v1.mts`
against a dedicated Pinecone index (`docqa-v1-eval`, 208 chunks), not the live demo's. S3 is
skipped; v1 never reads it to answer. Scored by `backend/evals/v1.py`.

How v1 is scored where it differs from v2:

- **Refusals:** v1 often wraps "I don't know based on the documents provided" in explanation.
  An answer counts as a refusal when it opens with that sentence, or is short and contains it,
  or the judge finds it declines the question. Without the judge check, four declines that
  explain what the documents do cover would count as answers. v2 needs no such check: it
  returns the fixed sentence with `refused: true`.
- **Citations:** the corpus file names an answer mentions, document level only.
- **Follow-ups:** asked on their own, as a v1 user would have had to.
- **Tokens:** not recorded; v1's `answerQuestion` does not return usage. The judge used 48k.

v1's misses on answerable questions: refused `csf-gv-sc-04`, `rmf-risk-definition`,
`rmf-go-no-go` and `follow-agency-permissions`; incomplete on `owasp-system-prompt-leakage`
and `owasp-poisoning-entries`; and three follow-ups answered without the earlier turn
(`follow-tiers-realtime`, `follow-gv-sc-category`, `follow-rmf-minor-versions`).
