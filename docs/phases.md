# tts-agent — Implementation Phases

## Development and phase review
Read [prd.md](prd.md) and [architecture.md](architecture.md) first. Checkboxes track implementation and verification.
1. Start the approved phase and work through its features in dependency order.
2. Test a broad set of distinct inputs across the phase, including realistic examples, invalid inputs, and boundary cases. Use real MySQL tests for database behavior.
3. Fix failures without weakening security and run the full regression suite at the end of the phase.
4. Report commands, results, changed files, and blockers for a single phase review. Show two or three representative examples with their inputs and visible outputs. Report input coverage separately from the total regression test count. Get approval before starting the next phase.
Run the automated feature and regression tests first. Then run live Ollama checks through the full application path available in the phase, including MySQL once execution is available. Record the model, results, and any remaining blocker. Gemini live checks still require separate authorization and a configured quota and model.

## Phase A — Foundation and MySQL
| Feature | Implement | Test before moving on |
|---|---|---|
| [x] A01 | Repository, Python 3.12, venv, pytest, Git ignore | Clean install, import and smoke test |
| [x] A02 | Environment settings, limits, feature flags | Defaults, overrides, missing secrets, invalid values, runtime isolation from setup credentials |
| [x] A03 | Synthetic retail MySQL/InnoDB schema and seed | Repeatable setup, keys, types, fixture edge cases |
| [x] A04 | Restricted reader, connection adapter and local MySQL integration setup | Disposable MySQL connectivity; reader SELECT works; writes, DDL and unauthorized reads denied |
**Gate:** Local foundation and verified database permissions; no generated SQL execution yet.

## Phase B — LLM providers and contracts
| Feature | Implement | Test before moving on |
|---|---|---|
| [x] B01 | Pydantic intent, result and error contracts using the typed query plan in [architecture.md](architecture.md#typed-query-plan-b01) | Architecture example validates; invalid plans and unsupported operations rejected |
| [x] B02 | Common provider interface and mock | Scripted responses, errors and usage tracking |
| [x] B03 | Gemini adapter | Mock SDK tests; opt-in live structured response |
| [x] B04 | Ollama adapter | Mock HTTP tests; opt-in local model smoke test |
| [x] B05 | Provider selection and normalized failures | Switch providers by config; quota/timeout handling |

**Gate:** Core independent of provider; routine tests use no API tokens.

**Verification:** 77 automated tests passed, including the Phase A regressions on disposable MySQL 8.4.13. The live smoke test is available by explicit opt-in and was skipped in this run.

## Phase C — Schema, intent and ambiguity
| Feature | Implement | Test before moving on |
|---|---|---|
| [x] C01 | Authorized schema retrieval | Tables, columns, keys; restricted metadata excluded |
| [x] C02 | Schema cache and relevant schema selection | Cache refresh and required join tables retained |
| [x] C03 | Business glossary and date context | Metric definitions and fixed-clock date boundaries |
| [x] C04 | Structured intent extraction | Mock English-to-plan examples and malformed output |
| [x] C05 | Dedicated ambiguity detection | Unclear metrics/dates ask clarification; clear intent proceeds |
| [x] C06 | Clarification and follow-up state | Merge answers; bounded clarification; no unresolved execution |
**Gate:** Valid resolved plans, not yet executed SQL.

**Verification:** 98 automated tests passed, including the disposable MySQL 8.4.13 tests. The two opt-in live provider smoke tests were skipped.

## Phase D — Controlled SQL builder
| Feature | Implement | Test before moving on |
|---|---|---|
| [x] D01 | SELECT projections and identifiers | Approved columns; unknown identifiers rejected |
| [x] D02 | Parameterized filters and AND/OR | Comparisons, NULL, IN, LIKE, injection-like values |
| [x] D03 | Sorting and bounded LIMIT | Ascending/descending, invalid and excessive limits |
| [x] D04 | Approved INNER/LEFT joins | Correct keys; reject arbitrary/cartesian joins |
| [x] D05 | Aggregations and DISTINCT | COUNT/SUM/AVG/MIN/MAX, duplicates and NULLs |
| [x] D06 | GROUP BY and HAVING | Total spending vs individual order regression |
| [x] D07 | Date filters and immutable compiled payload | Boundary dates, bound parameters, unsupported constructs |
**Gate:** Each supported SQL pattern compiled and tested independently.

**Verification:** 125 tests passed, including prepared execution of generated payloads against disposable MySQL 8.4.13. Two opt-in live model tests were skipped. Run the [SQL preview](../README.md#phase-d-sql-preview) to see the examples and their parameters.

## Phase E — Security and semantic validation
| Feature | Implement | Test before moving on |
|---|---|---|
| [x] E01 | MySQL AST single-statement SELECT policy | Reject writes, stacked SQL and unsupported syntax |
| [x] E02 | Table/column/function allowlists | Reject unauthorized objects, file access and unsafe functions |
| [x] E03 | Resource and join policies | Reject locking reads, unsafe joins and missing bounds |
| [x] E04 | Deterministic semantic checks | Wrong joins, filters, grouping, dates and ordering |
| [x] E05 | Optional LLM reviewer | Mock correct/incorrect/uncertain feedback and budget |
| [x] E06 | Combined validation and adversarial suite | Policy violations always denied; no execution bypass |
**Gate:** Security and semantic checks pass before runtime execution is enabled.

**Verification:** 201 tests passed, including the prepared-query checks on disposable MySQL 8.4.13. Two opt-in live model tests were skipped. The phase exercised 14 valid plans, 39 policy-rejection payloads, and 12 SQL or binding mismatches. The [validation preview](../README.md#phase-e-validation-preview) prints three representative decisions.

## Phase F — Execution and correction
| Feature | Implement | Test before moving on |
|---|---|---|
| [x] F01 | Risk-aware decision engine | Execute/correct/clarify/reject precedence |
| [x] F02 | Read-only executor | Real MySQL results, deadline, bounded fetch, cleanup |
| [x] F03 | Error classification and sanitization | Recoverable vs policy/connection/timeout errors |
| [x] F04 | LLM plan correction | Correct bad plan; rebuild and revalidate |
| [x] F05 | Shared retry and API budget | Max 3 corrections, repeated candidate, quota exhaustion |
| [x] F06 | End-to-end core pipeline | Success, correction, rejection, empty results and failure |
**Gate:** Only validated SELECT queries execute; retries cannot bypass policy.

**Verification:** 243 tests passed, including disposable MySQL 8.4.13. Added 23 pipeline scenarios, 12 error-classification cases, and execution tests for the approval gate, cleanup, row limits, and preview. Two opt-in live provider checks were skipped. The [execution preview](../README.md#phase-f-execution-preview) shows three examples with actual MySQL rows.

## Phase G — Complete CLI and efficiency
| Feature | Implement | Test before moving on |
|---|---|---|
| [x] G01 | CLI loop and clarification prompts | Scripted input/output and graceful cancellation |
| [x] G02 | SQL, parameters, results and timing display | Actual executed payload, redaction, truncation |
| [x] G03 | Session context and follow-ups | Isolated sessions, bounded history |
| [x] G04 | /history and /exit | Local commands, safe cleanup, no LLM calls |
| [x] G05 | Redacted audit logging | Status/retries recorded; secrets absent |
| [x] G06 | Token optimization and usage metrics | One-call simple path, cache and budget behavior |
**Gate:** Complete CLI demo using the shared core.

## Phase H — Evaluation and V1 release
- [ ] H01: Review 130 benchmark cases and verify the expected outcomes against Sakila, Employees, and Chinook.
- [ ] H02: Build evaluator; test result comparison, ordering and multiple fixture variants.
- [ ] H03: Run live model benchmark; measure accuracy, coverage, ambiguity and token usage.
- [ ] H04: Run security regression and actual MySQL privilege tests; fix all mandatory failures.
- [ ] H05: Set up GitHub Actions for Windows and Ubuntu. Verify fresh installs, disposable MySQL connectivity, and the CLI end-to-end workflow on both platforms.
- [ ] H06: Review documentation, acceptance targets and blockers; approve SELECT-only V1.
**Gate:** Actual test evidence and team approval; do not invent accuracy or compatibility results.

## Phase I — Browser (after CLI acceptance)
- [ ] I01: Streamlit shell using core; test no duplicated pipeline.
- [ ] I02: Clarification, SQL and results UI; test success/failure rendering.
- [ ] I03: Session isolation and history; test cross-user isolation.
- [ ] I04: Auth, authorization, rate limits and secrets; test unauthorized access denial.
- [ ] I05: Deployment and HTTPS; test configured environment and quota failures.

## Phase J — Tentative V2 writes (explicit approval required)
- [ ] J01: Write feature flag and restricted writer; test default denial and privileges.
- [ ] J02: Typed INSERT plans; test required fields, constraints and binding.
- [ ] J03: Typed UPDATE plans; test restrictive predicates and affected-row bounds.
- [ ] J04: Preview and explicit confirmation; test cancellation and changed targets.
- [ ] J05: Short normal-mode transactions; test commit, rollback and postconditions.
- [ ] J06: /begin and pinned connection; test bounded transaction lifecycle.
- [ ] J07: Per-write savepoints and /undo; test partial rollback.
- [ ] J08: /status and /history; test pending vs committed state.
- [ ] J09: /commit and /rollback; test explicit approval and full rollback.
- [ ] J10: /exit, timeout and disconnect cleanup; test no silent commit.
- [ ] J11: Write error recovery; test deadlocks and uncertain commit without blind replay.
- [ ] J12: Concurrency and security tests; test preview drift, locks and implicit-commit denial.
- [ ] J13: V2 acceptance and browser-write design review; require separate approval.
