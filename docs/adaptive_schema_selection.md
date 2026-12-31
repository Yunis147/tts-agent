# Adaptive schema selection

The cached reader snapshot determines routing. At or below both limits, the intent
provider receives the full schema. Above either limit, the selector receives catalog
pages with keys, types and foreign keys. The application validates table and column
names, restores required glossary and previous-plan fields and adds join paths.
The intent provider can request a compact catalog page or complete table details.

| Environment option | Default |
| --- | ---: |
| SCHEMA_SMALL_MAX_TABLES | 20 |
| SCHEMA_SMALL_MAX_COLUMNS | 200 |
| SCHEMA_MAX_EXPANSIONS | 2 |
| SCHEMA_CATALOG_PAGE_BYTES | 64000 |
| MAX_LLM_CALLS_PER_TURN | 5 |

The page size is a configurable approximation for serialized metadata. It is independent
of classification. Each table stays intact, so a single wide table, prompt overhead or
a large reconstructed schema may exceed a provider's context. A multi-page selection
uses one call per page. An invalid single-page selection consumes one expansion and
falls back to the full snapshot. Invalid multi-page selections fail explicitly.
Compact catalog requests advance one page at a time. Repeated requests after the last
page and requests for already complete tables fail with schema_no_progress.

## Verification

Run from the repository root with the project virtual environment active.

    python -m pytest -q --disable-warnings --tb=short

264 passed, 25 skipped. Offline coverage includes schema boundaries, selector transports
for Groq, Gemini and Ollama, mock selection, composite keys, bridges, paging, recovery,
call accounting, follow-ups, validation and SQL restrictions. Three scripted cases
on a 101-table fixture deliberately omitted the required table. Inventory, payment
and department assignment each reached the mock executor after three calls. Required
table and filter-column recall in those three scripted cases rose from 0/3 to 3/3.
These tests measure recovery with supplied model responses. Real model accuracy,
provider latency and token consumption remain unmeasured.

## Remaining acceptance checks

20 MySQL tests require a disposable server configured through TTS_AGENT_TEST_MYSQL_PORT,
TTS_AGENT_TEST_MYSQL_ADMIN and TTS_AGENT_TEST_MYSQL_PASSWORD. Five live tests require
provider permission and quota. Run the following with an approved configuration.

    python -m pytest --mysql
    python -m pytest --live-provider ollama

The saved Groq reports show 43/46 initial Sakila passes and 30/39 Employees passes
in the main run. There is no saved Chinook run. The evaluation manifest contains
46 Sakila, 39 Employees and 45 Chinook cases. Run each database with identical
model settings, once at defaults and once with SCHEMA_SMALL_MAX_TABLES=1.
The existing evaluator requires Ollama and a new output path for each run.

    python -m benchmarks.evaluate --output benchmarks/runs/adaptive-sakila.json

The evaluator records thresholds, model stages, expansions, timings and token usage.
Full benchmark recall requires reference table and column labels for each case.
The 130-case comparison, live compatibility and real MySQL behavior remain open.
