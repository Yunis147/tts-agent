# Yunis's decision log

## 2026-12-15

### Environment and database accounts

- Documented the local environment settings in [architecture.md](architecture.md). The V1 app uses the SELECT-only `DB_USER` account. The separate `DB_ADMIN_USER` account is reserved for schema setup, seeding, and test fixtures. This keeps elevated credentials out of runtime access.
- Documented optional `OLLAMA_THINK` and specified that the Ollama adapter should omit the setting from requests when it is blank. Local MySQL is the development baseline, with Docker optional.

### Query plan and phase order

- Added a typed JSON example for B01 to define what the model returns to Python. The retail example shows an approved join, row and date filters, aggregation, grouping, a `HAVING` threshold, sorting, and a limit. It demonstrates that total spending is checked after grouping.
- Moved Windows and Ubuntu CI to H05 so it can verify fresh installs and the CLI as part of V1 acceptance. Local MySQL integration stays in A04 so database permissions are checked early.

### A01 Python foundation

- Added `pyproject.toml`, the `server` package, Windows setup instructions, and an import smoke test. The package targets Python 3.12, pins pytest for development, and has zero runtime dependencies at this stage. Git ignores local secrets, virtual environments, and generated files.
- Used a project-local Python 3.12.16 installation for verification. A clean editable install succeeded, `pip check` found no dependency issues, and pytest passed the import test outside the checkout. Git ignore checks passed, and Python 3.14 was rejected by the package metadata as intended. A01 is awaiting acceptance and A02 has not started.

### Team decision logs

- Put the editable `Name:` field in [prd.md](prd.md). The field selects the only contributor log that can receive new entries for the session. The other two logs provide context about teammates' decisions and implementation.

### Phase A completion and review cadence

- Switched to one review per phase. Each feature still gets tests, and the full suite runs before handoff. The Phase A checklist now reflects implementation and verification of A01 through A04.
- Added a redacted `.env.example` and validated settings with environment overrides. Runtime and setup use separate credential models. V2 writes are disabled, connection timeouts are finite, and model-call and correction limits are configurable for later phases.
- Used four synthetic InnoDB retail tables. Fixed dates, duplicate names, a missing city, a customer with no orders, and spending at the exact threshold let later tests distinguish similar-looking queries. Seed inserts run in one transaction and preserve existing rows when rerun.
- Used SQLAlchemy Core with the MySQL Connector/Python driver. The reader receives table-level SELECT grants and closes the physical connection at the end of each use. The setup account's grants are scoped to the synthetic schema.
- The Windows regression suite passed all 28 tests on Python 3.12.16 with a disposable MySQL 8.4.13 instance. The suite exercised the setup command, seed reruns, constraints, the reader identity and cleanup, and MySQL rejection of writes, DDL, and ungranted reads. Fixture teardown left no test schemas or accounts. The working `.env` and existing MySQL instance were left alone.

### Phase B provider contracts and verification

- Yunis confirmed the local reader smoke query returned five customers, closing the manual Phase A check.
- Implemented the documented SELECT plan as a strict Pydantic contract. Added separate outcomes for a plan, a clarifying question, and an unsupported request. Correction requests carry the prior plan and sanitized feedback. Flat groups of AND predicates support OR without a recursive provider schema.
- Added a single provider interface selected through environment settings. The scripted mock can return an intent or a normalized failure and can carry usage data. Gemini uses the Google Gen AI SDK and Ollama uses HTTP. Both request structured JSON, validate the response locally, and report timeout, quota, and other failures without including response bodies. Ollama sends the thinking option only when configured. Provider-side retries are disabled so the later query pipeline can own retry budgets.
- Verified B01 through B05 and all Phase A database regressions with `pytest --mysql`. The Windows suite reported 77 passed and one opt-in live test skipped, using disposable MySQL 8.4.13. The README documents how to run a one-question live smoke test. The existing `.env` and MySQL instance were left alone.

### Ollama smoke test follow-up

- Yunis's live Ollama run returned a valid `unsupported` outcome for a supported customer-count question. Clarified when to produce a plan and added a generic row-count example to the shared prompt. Set Ollama's temperature to zero for more repeatable structured output.
- Kept the smoke test's validation and added the model's reason to the failure output. The routine suite passed 69 tests after the changes. The eight MySQL tests and the opt-in live test were skipped for this prompt-only follow-up, so the corrected live behavior still needs a rerun.

### Project and package rename

- Yunis confirmed the live Ollama rerun returned a valid customer-count plan with `qwen2.5-coder:7b` in 8.76 seconds.
- Kept `tts-agent` as the repository and distribution name and moved the Python backend to `server/`. Updated imports, installer metadata, documentation, and tests together so scripts use `python -m server.database.setup`.
- Renamed the MySQL settings in the environment template and local configuration to `tts_agent`, `tts_agent_dev`, and `tts_agent_reader`. Existing MySQL objects were left on the server. The renamed setup provisions a fresh copy of the synthetic data.
- Reinstalled the renamed package, checked for leftover project references, and ran the regression suite on disposable MySQL 8.4.13. The result was 77 passed and one opt-in live test skipped. Ran the README provisioning steps on the disposable server and verified the reader returned five customers.

### Phase C schema, intent, and clarification

- Yunis confirmed the renamed database returned five customers. Aligned the setup guide and permission tests with his decision to grant schema-wide SELECT so future tables are readable automatically. Verified against a disposable instance that another database and cross-schema foreign-key targets stay outside the intent context.
- Discover MySQL base tables, selectable columns, primary and unique keys, and in-schema foreign keys using the reader account. Cache snapshots in memory for five minutes, support explicit refresh, and retain foreign-key bridge tables when narrowing the schema for a question.
- Include a retail glossary and an injectable UTC date anchor in provider context. Use Monday-start weeks and half-open date ranges. Clarify known vague dates and revenue definitions locally and preserve the original date anchor through replies.
- Added a session that merges bounded clarification answers with the original question, supports explicit follow-ups using the previous resolved plan, and checks returned plans against the selected schema. Phase C runs no model-generated SQL.
- The full run on disposable MySQL 8.4.13 passed 98 tests. Two opt-in live smoke tests were skipped. The README documents the manual combined Ollama and MySQL metadata check.

### Phase D query builder and visible preview

- Yunis confirmed that the Phase C live check passed with local Ollama and MySQL metadata. Added a phase-review requirement to provide a check that prints the current phase's input and observable output.
- Used SQLAlchemy Core to compile schema-approved plans with typed filters, approved joins, aggregation, half-open dates, and a bounded limit. Values are separate from the query text. An explicit limit above the configured maximum is rejected.
- Chose native MySQL prepared-statement placeholders and an immutable tuple of ordered bound values. Disposable tests ran the exact compiled SQL with an unbuffered prepared cursor scoped to the reader account. The app still stops at SQL compilation.
- Added `python -m server.preview_sql` to print the question, example plan, SQL, and bound values and types. Both previews passed using the configured local reader's metadata. The full suite passed 125 tests on disposable MySQL 8.4.13 and skipped the two opt-in live model tests.

## 2026-12-16

- Yunis confirmed that both Phase D examples compiled on his machine. For future phases, test a broader set of distinct inputs internally and show two or three representative examples with visible outputs in the review. Report input coverage separately from the total regression test count.

### Phase E validation and visible decisions

- Added a closed MySQL AST allowlist for the exact builder payload. It checks the authorized tables, columns, functions, approved join keys, bound row cap, and resource limits before any semantic review.
- The deterministic check recompiles the resolved plan and compares each SQL clause and its typed bindings. It releases the original immutable payload only on approval. Test-only prepared execution now consumes that approved payload.
- Added an optional Gemini or Ollama reviewer behind the deterministic gate. It needs the resolved question and an available call, reports usage, and withholds approval for a mismatch, uncertainty, or provider failure. No live provider calls were made.
- Exercised 14 valid plans, 39 policy-rejection payloads, and 12 SQL or binding mismatches, plus review and integration checks. The full suite passed 201 tests with disposable MySQL 8.4.13 and skipped two opt-in live model tests. The preview printed three decisions using the local reader's schema and executed no data query.

### Phase F approved execution and correction

- Yunis confirmed the Phase E preview passed. For execution, used a fresh reader connection with a session SELECT timeout, a read-only transaction, and an unbuffered prepared cursor. The executor only takes the original approved payload and fetches at most its row limit. A full page is reported as limit reached because the exact approved query cannot prove additional rows exist.
- Classify MySQL failures by controlled error codes. Send only sanitized feedback and the previous plan for recoverable errors. Rebuild and revalidate corrections, require them to preserve the resolved request, and stop on repeated candidates, policy failures, quota exhaustion, connection failures, or timeouts.
- Share one model-call budget across extraction, review, and retries. Keep successful results as the basis for follow-up questions and treat an empty result as success.
- Ran 23 pipeline scenarios and 12 database-error classification inputs, plus executor and real MySQL checks. The full suite passed 243 tests on disposable MySQL 8.4.13, with two opt-in live model checks skipped. The local preview used scripted model responses and real MySQL results: five customers, zero customers without an ID, and customer order counts after one correction.

## 2026-12-18

- Added a filtered-list example to the intent prompt and instructed the model to choose identifying columns when a list request leaves them unspecified. Ollama had returned a Pune city filter without any columns to select, which the plan validator rejected.
- Added a live CLI regression for the count followed by the same short Pune request twice. With local Ollama and MySQL, the count returned 5 and both listings returned Dev and Kabir. The existing live follow-up, date clarification, and join checks also passed.
- Use the previous resolved plan and the current edit as the model input for follow-ups. The previous wording could cause Ollama to ask for the city again or keep the old city as a second filter. Added an example that replaces the filter value and preserves the other plan fields. The live CLI regression switches from Pune to Hyderabad and back to Pune with local Ollama and MySQL.

## 2026-12-19

- Marked Phase G complete. The regular suite passed 232 tests, and both live CLI tests passed with Ollama and local MySQL.
- Added 130 Phase H cases with stable IDs and scripted follow-up and clarification turns. Start with Sakila. Verify expected results against each imported database before scoring the benchmark.
- Saved the 46-case Sakila answer key in `benchmarks/expected/sakila.json` after running 47 reference SELECTs in a read-only transaction through the benchmark reader. The installed data and downloaded SQL both contain 16,044 payment rows, so the answer key uses that fixture.
- All three Sakila smoke-test turns matched the answer key with local Ollama qwen2.5-coder:7b on CPU: film count, the first five PG films, and the follow-up changing PG to G. The GPU smoke attempt timed out. The smoke checks do not count toward the scored benchmark.
- Started the scored Sakila baseline with 46 cases using the same local Ollama model on CPU. Each case starts a fresh pipeline session and preserves context across its own turns. The evaluator compares rows and required ordering, checks clarification topics, and records rejected requests and failure details. It saves the report after each case.
- Completed all 46 scored Sakila cases. The baseline recorded 12 passes and 34 failures. It used 52 Ollama calls with 53,115 reported tokens over 26.9 minutes. Common failures included invalid model responses, row filters expressed as `HAVING` on the count, and missing clarification. Both write requests were rejected. The nonexistent critic-score request incorrectly ran a SELECT and returned 1,000. The report is `benchmarks/runs/sakila-baseline.json`.
- Replayed all 34 Sakila failures with instrumentation at the Ollama response, plan validation, compilation, SQL validation, and MySQL execution stages. All 15 original `invalid_response` failures reproduced as plan validation errors on valid JSON. No replay recorded a MySQL execution error. Identified one scoring issue where the requested values matched after changing column order. Preserved the baseline and recorded per-case evidence in `benchmarks/runs/sakila-failure-review.md` and `benchmarks/runs/sakila-diagnostics.json`.
- Added a Groq intent adapter that uses the existing JSON schema and local plan validator. On the same five Sakila cases, Groq GPT-OSS 120B passed five and reported 13,796 tokens across five scored calls. The first request for SAK-026 hit a rate limit and passed after resuming. Gemini 3.5 Flash-Lite passed three of the same five and reported 4,775 tokens. The Groq results are in `benchmarks/runs/sakila-groq-gpt-oss-120b-five.json`.
- Completed the 12-case Sakila Groq comparison using the saved checkpoint and local terminal. GPT-OSS 120B passed 10 cases, including 9 of 11 previous Ollama failures and the write-rejection control. SAK-025 returned an extra country ID column. For SAK-035, schema selection sent only `film` to the model even though the reader could access `inventory`. The report is `benchmarks/runs/sakila-groq-gpt-oss-120b-balanced-twelve.json`.
- Added `--remaining-failures` to select Ollama baseline failures by case ID and exclude all cases scored in both prior Groq runs. The runs overlap on SAK-046, and SAK-044 was a control that passed on Ollama. The remaining 19 cases have a separate checkpoint that records model plans, validation issues, SQL and bindings, results, API attempts, and token usage.
- Verified that the remaining-failures run finished with 18 passes out of 19, completing Groq coverage of all 34 Ollama failures. Added `--ollama-passes` to cover the 12 cases Ollama passed, with the existing Groq pass for SAK-044 reused in the new checkpoint and 11 cases pending.
- Organized the saved benchmark files under `benchmarks/runs/gemini`, `benchmarks/runs/groq`, and `benchmarks/runs/ollama`. The Ollama baseline and diagnostics are in the `ollama` folder. The Groq resume script reads its checkpoints and writes new reports in the `groq` folder.
- Added `--groq-failures` to rerun only scored failures from the four completed Groq reports. The replay selects SAK-025, SAK-035, and SAK-042 by case ID and saves its results in a separate Groq checkpoint.
- Consolidated the five Groq reports into one record per Sakila case while preserving every saved attempt and trace. The combined record shows 43 initial passes and 44 latest passes. The failure review documents why SAK-035 and SAK-042 still fail. The resume script can read the five completed checkpoints from the combined report.
- Added schema-grounded phrases for physical copies and payments and a local clarification for unspecified comparison periods. Record cumulative per-turn timings for schema retrieval, intent and correction model calls, SQL compilation and validation, and MySQL execution in benchmark results and CLI audit logs. The three targeted cases passed against Sakila using scripted intents, and 243 automated tests passed. The new Groq rechecks compare first-pass scores, median latency, and token usage with the preserved baseline.
- Removed the Sakila-specific physical copy and payment phrase mappings and the tests that expected them. The missing-period clarification and stage timings remain. The two original schema-selection failures still need a database-independent fix.
- Added benchmark answer keys for all 39 Employees cases and all 45 Chinook cases, indexed by case ID. Ran 83 reference SELECTs in read-only transactions against the local MySQL fixtures. Saved expected rows, ordering, fixture counts, clarification topics, and rejection reasons. No model calls were made.
- Added a resumable Groq GPT-OSS 120B run for all 39 Employees cases using the saved reference answers and a per-process database override. The live run saved passes for EMP-001 and EMP-002 before automatic review stopped the process after flagging a Microsoft telemetry connection. The remaining 37 cases are pending in the same checkpoint.
- Reviewed the completed Employees Groq baseline. It passed 30 of 39 cases. Added `--employees-failures`, which reads the completed baseline and writes a separate resumable checkpoint for the nine scored failures. Verified the selected case IDs without making API calls. EMP-020 returned the expected department values in reversed column order, and EMP-028 timed out in MySQL.
- Marked partial schema explicitly in the planner prompt and added a bounded catalog retry when the initial planner reply fails validation against a partial schema. Gemini 3.5 Flash-Lite returned the expected 23,352 assignment records on both the full-schema and forced two-agent Employees routes. The live forced-miss request was interrupted by execution review. The Gemini SDK with mocked replies and real MySQL verified recovery from a malformed schema request through catalog and table lookup. Offline tests passed with 265 passes and 25 skips.
- Added `python -m benchmarks.verify_schema_recovery` to run live Gemini checks for the full-schema route, the forced two-agent route, and planner recovery after omitting the assignment table. The command compares MySQL results against EMP-014 and can rerun any route independently. Verified all three through the Gemini SDK with mocked HTTP responses and real MySQL.
- Reproduced the reported Gemini failures with mocked HTTP replies and real MySQL. The planner now retries a Gemini unavailable error once within the model-call budget and can fall back to the complete readable schema when a second invalid response follows a catalog expansion and the schema fits the configured page size. Provider errors report sanitized failure details. All three verification routes returned the expected Employees count in the replay.
- Added the opt-in targeted-recovery benchmark route. It forces a missing Employees table while setting the fallback byte limit below the full schema size. Verified with mocked Gemini HTTP and real MySQL that a targeted table request passes, and an invalid response after the catalog fails without giving the planner the full schema.
- Simplified planner schema requests so explanatory text is optional while the action and exact table names remain validated. When a catalog reply is invalid and the full schema exceeds the byte limit, the planner gets one format retry within its model-call budget. The targeted benchmark allows for selector pages and both retry paths. Replayed an HTTP 503 and an invalid catalog reply through the Gemini SDK with mocked HTTP and real MySQL. The targeted request returned 23,352 without the full schema. 269 tests passed and 25 were skipped.
- Added `--employees-schema-regression` to rerun the nine original Employees Groq failures after adaptive schema selection. Results use a fresh resumable checkpoint with the effective schema settings and table names sent to Groq. Verified the exact nine case IDs, the local Employees fixture, and the presence of a configured Groq key without API calls.
- Consolidated the three completed Employees Groq runs into `benchmarks/runs/groq/employees-groq-gpt-oss-120b.json`. Verified round-trip recovery of all 57 scored attempts across 39 unique cases before and after removing the two redundant checkpoints. Added `benchmarks/runs/groq/employees-failure-review.md` for EMP-028 and EMP-036. Latest score by case is 37 of 39; 30 baseline passes were carried forward.
