# Eval results

The golden set (`evals/golden.jsonl`, 40 questions over the three PDFs in `evals/corpus/`)
run against v2 and against v1 (`rag-doc-qa@8db1204`), both scored with the same metrics and
the same `claude-sonnet-5-5` judge (v1 through an adapter, `backend/evals/v1.py`, described
below). See ARCHITECTURE.md, "Evals", for what each metric means.

## Pass targets

A change to prompts, models, chunking or `k` needs before/after numbers on its PR
(CODING_STANDARDS.md), and the after-run must meet these. The two promises are hard floors; the
rest sit a little under the v2 baseline, because one judge flip on 27 answerable questions moves
a metric by about 4 points.

| Metric | Target | Baseline |
|---|---|---|
| Errors | 0 | 0 |
| Refusal recall (no answer to an unanswerable question) | 100% | 100% |
| Faithfulness (no claim beyond the cited passages) | 100% | 100% |
| Refusal precision | ≥ 85% | 87% |
| Correctness | ≥ 75% | 78% |
| Citation accuracy, page / document | ≥ 85% / 100% | 90% / 100% |
| Latency p95 | ≤ 10 s | 7.2 s |
| Each category | no more than one question below its baseline | see below |

## v2 vs v1 (2026-11-30)

| Metric | v2 | v1 |
|---|---|---|
| Refusal precision | **87%** | 81% |
| Refusal recall | 100% | 100% (69% by its own refusal sentence alone) |
| Answered rate (answerable) | **93%** | 89% |
| Correctness | **78%** | 70% |
| Faithfulness (full cited passages) | 100% | n/a (no markers) |
| Citation accuracy, page | 90% | n/a (no pages) |
| Citation accuracy, document | 100% | 96% |
| Latency p50 / p95 | 5.2 s / **7.2 s** | **3.4 s** / 9.9 s |

| Category (handled right) | n | v2 | v1 |
|---|---|---|---|
| single | 12 | 83% | 83% |
| multi | 7 | 57% | 57% |
| follow_up | 5 | **80%** | 40% |
| filtered | 5 | 100% | 100% |
| unanswerable_known | 6 | 100% | 100% |
| unanswerable_obscure | 5 | 100% | 100% |

- **Follow-ups are the clearest win** (80% vs 40%): v1 has no conversation memory, so "How can
  the second one be mitigated?" reaches it with no referent. That was the limit v2 was built to fix.
- **Fewer false refusals** (2 vs 3 answerable questions refused) and higher correctness. Both
  systems declined every unanswerable question, but v1 often does it in free text around a
  partial answer: by its own refusal sentence alone it declined 9 of 13. v2 always returns the
  fixed sentence with `refused: true`, so a client can tell a refusal from an answer.
- **v2 can be checked**: every answer was judged faithful to its full cited passages and 90% of
  citations land on a golden page. v1 names files in prose, so neither can be measured for it.
  Document-level accuracy is not like for like: v2 counts every marker, v1 each document once
  per answer.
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

## v1 baseline, run 2026-11-30 (`results/v1-20261130T134331Z.json`)

Setup: `rag-doc-qa@8db1204` unchanged (clean checkout; `claude-sonnet-5` writer,
`voyage-3-lite` 512, top-k 4, 1,500-character chunks), driven through its own `lib/`
functions by `evals/v1/run_v1.mts` against a dedicated Pinecone index (`docqa-v1-eval`, 208
vectors), not the live demo's. The commit, index and vector count are in the run's header.
S3 is skipped; v1 never reads it to answer. Run and scored with `backend/evals/v1.py`.

How v1 is scored where it differs from v2:

- **Refusals:** v1 is told to say "you don't know based on the documents provided", and often
  wraps that in explanation of what the documents do cover. The judge decides whether each
  answer declines the question. It turned 6 answers the sentence rule would have counted as
  answers into declines (4 unanswerable, 2 answerable) and none the other way; by the sentence
  rule alone, refusal recall would be 69%.
- **Citations:** the documents an answer names (corpus file names, or any other
  `(source: X)`, scored as a miss), each once per answer, document level only.
- **Follow-ups:** asked on their own, as a v1 user would have had to.
- **Tokens:** not recorded; v1's `answerQuestion` does not return usage. The judge used 54k.

v1's misses on answerable questions: refused `csf-gv-sc-04`, `rmf-risk-definition` and
`rmf-go-no-go`; incomplete on `owasp-system-prompt-leakage` and `owasp-poisoning-entries`; and
three follow-ups answered without the earlier turn (`follow-agency-permissions`,
`follow-tiers-realtime`, `follow-gv-sc-category`).
