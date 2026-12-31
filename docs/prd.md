# tts-agent — Product Requirements

## 1. Project idea
Build an English-to-SQL agent that understands questions, generates correct MySQL queries, executes them safely and displays the SQL and results.
The main challenge is semantic correctness, not merely executable SQL.
Example: “Show customers whose total spending exceeds ₹5,000” requires SUM and HAVING, not a filter on individual orders.

## 2. Scope
| Release | Scope |
|---|---|
| V1 | SELECT-only CLI, correctness, security, retries and evaluation |
| Browser | Streamlit interface using the same V1 engine |
| V2 (tentative) | INSERT, UPDATE and transaction management after explicit approval |
| Excluded | DELETE, DDL, administrative SQL and unrestricted raw SQL |

## 3. Functional requirements
### FR-01 — Provider independence
- Support Gemini API, local Ollama and a mock provider through one interface.
- Switch provider and model through configuration; no core code changes.
### FR-02 — MySQL and schema understanding
- Use MySQL with InnoDB and a dedicated restricted reader for V1 runtime access. Reserve the separate admin/dev account for schema setup, seeding, and test fixtures.
- Give the reader schema-wide `SELECT` in the dedicated application database so newly created tables are readable with the same account.
- Retrieve authorized tables, columns, types, keys and business definitions; cache schema locally.
### FR-03 — Intent extraction
- Convert English into a typed structured query plan using an LLM.
- Identify entities, filters, joins, metrics, aggregation, dates, ordering and limits.
### FR-04 — Ambiguity detection
- Dedicated logical module sharing the intent extraction LLM call.
- Ask the user when meaning is unclear; merge clarification into the original intent.
- Do not guess important business definitions or execute unresolved requests.
### FR-05 — Controlled SQL generation
- Validate the plan and compile it using a deterministic Python query builder.
- Bind values as parameters; allow only approved identifiers and relationships.
### FR-06 — Security validation
- Parse MySQL SQL using SQLGlot; allow one SELECT statement and approved AST constructs only.
- Enforce table, column and function allowlists; reject writes, locking reads, file access and unsafe syntax.
- Use least-privilege database credentials independently of application validation.
### FR-07 — Semantic validation
- Compare SQL against resolved intent: filters, joins, aggregation, dates and ordering.
- Use deterministic rules first; optional LLM review for difficult cases.
- Reject or clarify unsupported/uncertain requests; no guarantee of perfect semantic accuracy.
### FR-08 — Decision engine
- Execute only when all required checks pass; correct recoverable errors; reject policy violations.
### FR-09 — Safe execution
- Read-only account, query deadline, bounded results and connection cleanup.
- Proposed defaults: 100 rows, 5-second eligible SELECT server timeout, finite client timeouts.
### FR-10 — Error recovery
- Feed sanitized recoverable errors and prior plan back to the LLM.
- Maximum three additional correction attempts (four candidates total), shared across validation and execution errors.
- Rebuild and revalidate every candidate; stop on repeated failure, quota exhaustion or security violation.
### FR-11 — Output and history
- Display actual executed SQL, safe parameter values, result table, timing, status and retry count.
- Clearly indicate truncated results; empty results are not errors.
### FR-12 — CLI and sessions
- CLI first; preserve conversation context and follow-up questions.
- Keep interface code separate from core logic; implement history and safe exit locally.
### FR-13 — Token efficiency
- Target one LLM call for straightforward resolved questions.
- Use compact prompts, relevant schema, cached metadata, local templates and bounded context.
- Python handles SQL building, validation, decisions, formatting and logging; use mocks for routine tests.
### FR-14 — Evaluation and audit
- Log redacted question/query metadata, validation decisions, timings, model and retry counts.
- Evaluate correctness, coverage, ambiguity, security, latency and API usage.
### FR-15 — Browser interface
- Reuse the accepted CLI engine in Streamlit; isolate user sessions and keep credentials server-side.
- Require authentication, authorization, rate limits and HTTPS before public deployment.
### FR-16 — Future writes and transactions
- Separate restricted writer, feature flag off by default; require explicit approval before enabling V2.
- Preview affected rows and values, confirm with user, recheck targets inside transaction, verify postconditions.
- Normal operation is default: short transaction per approved write; commit or rollback.
- User can enter an explicit bounded transaction through CLI commands; no separate application interface.

## 4. Proposed V2 CLI commands
| Command | Behavior |
|---|---|
| `/begin` | Start transaction on a pinned connection |
| `/status` | Show pending changes |
| `/undo` | Roll back last successful pending write using savepoint |
| `/rollback` | Cancel entire transaction |
| `/commit` | Explicitly approve and commit pending changes |
| `/history` | Show executed SQL history |
| `/exit` | Exit safely; never silently commit |
Commands are Python handlers, not LLM calls. Savepoints are not backups; committed changes cannot be undone by rollback.
Timeout/disconnect must cancel or invalidate pending work. Never blindly retry a write with uncertain outcome.

## 5. Initial supported SQL
- SELECT projections, typed filters, AND/OR, sorting and bounded LIMIT.
- COUNT, SUM, AVG, MIN, MAX, DISTINCT, GROUP BY and HAVING.
- Approved INNER/LEFT joins and explicit date ranges (including relative dates).
- Arbitrary subqueries, CTEs, UNION, window functions and raw SQL are initially unsupported.

## 6. Non-functional requirements
- Use Python 3.12. Verify Windows and Ubuntu compatibility during Phase H, with macOS optional.
- Portable paths, pinned dependencies, environment variables and no committed secrets.
- Public/synthetic data only for free Gemini until privacy terms and data policies are reviewed.
- Configurable provider quotas, timeouts, clarification and total API-call budgets.
- Free API does not guarantee free hosting; Ollama deployment requires suitable compute.

## 7. Acceptance criteria
- All mandatory feature, regression and curated security tests pass.
- Evaluate 50–100 manually verified questions plus adversarial cases on multiple fixture variants.
- Proposed target: at least 90% execution accuracy on held-out supported questions; report coverage separately.
- Proposed target: at least 80% of straightforward resolved questions use one LLM call.
- Verify real MySQL privileges, Gemini/Ollama smoke tests and Windows/Ubuntu installation; report blockers honestly.

## 8. References and open decisions
- [Open Data QnA](https://github.com/GoogleCloudPlatform/Open_Data_QnA): schema grounding, validation and debugging inspiration.
- [DSensei](https://github.com/empower-ai/sql-agent): MySQL, conversation and SQL transparency inspiration.
- Implement independently; verify licenses before copying code. DSensei write support was not established.
- Open: dataset, model IDs, quotas, hosting and whether V2 is approved.

## 9. AI development rule
Read this file, [architecture.md](architecture.md) and [phases.md](phases.md) before coding.
Implement and test each feature within the approved phase. At the end of the phase, run the full regression suite and report the evidence for one phase-level review.
Do not change scope, weaken security or claim unrun tests passed.

## 10. Decision logs

Name: Yunis

Before starting work, enter your name on the `Name:` line above in this PRD, for example `Name: Yunis`. Use the value in this file to choose the decision log.

| Name | Decision log |
|---|---|
| Yunis | `docs/yunis_decisions.md` |
| Pranay | `docs/pranay_decisions.md` |
| Anirudh | `docs/anirudh_decisions.md` |

- Append only the decisions made while working with the named contributor, and write them only to that contributor's log. Keep previous entries intact.
- Record the date, feature or change, what was decided, why, and how it was implemented if applicable.
- Read the other two logs to understand what those contributors decided or changed and how they did it. Treat their logs as read-only for the session.
- If the `Name` field in this PRD is blank or does not match a contributor, ask the contributor to update it before writing a log entry.
