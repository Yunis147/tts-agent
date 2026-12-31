# tts-agent — Architecture and Technology Stack

## 1. Architecture principles
AI understands language; deterministic Python controls SQL, permissions, execution and transactions.
One shared core serves CLI and future browser. Logical modules do not imply separate LLM calls.

```mermaid
flowchart TD
    U[CLI / future browser] --> S[Session and schema context]
    S --> I[1. Intent extraction]
    I --> A[2. Ambiguity detection]
    A -->|Clarify| U
    A -->|Resolved| B[3. Controlled SQL builder]
    B --> V[Security validator]
    V -->|Safe| M[Semantic validator]
    V -->|Violation| R[Reject]
    M --> D[4. Decision engine]
    D -->|Correct| E[Bounded error recovery]
    D -->|Reject| R
    D -->|Execute| X[5. Operation router]
    X --> Q[Read-only MySQL executor]
    X -. Future V2 .-> W[Approved write / transaction manager]
    Q -->|Success| O[SQL and results]
    Q -->|Recoverable error| E
    W -->|Success| O
    E -->|Correct plan, max 3 retries| B
    E -->|Exhausted| R
```

## 2. Module responsibilities
| Module | What it does | Implementation |
|---|---|---|
| Session manager | Follow-ups, clarification state, history | Python |
| Schema manager | Authorized metadata, keys, business glossary, cache | MySQL + Python |
| Intent extractor | English to typed plan | Gemini/Ollama |
| Ambiguity detector | Missing or uncertain intent; ask user | Same LLM response + Python |
| Query builder | Compile plan to parameterized MySQL SQL | SQLAlchemy Core |
| Security validator | Single statement, AST allowlist, access policies | SQLGlot + Python |
| Semantic validator | Compare query with resolved intent | Python + optional LLM |
| Decision engine | Execute, correct, clarify or reject | Python |
| Executor | Restricted connection, timeout, bounded fetch | MySQL Connector/Python prepared cursor |
| Retry manager | Sanitize errors, correct plan, enforce shared budget | Python + LLM when needed |
| Output manager | Actual SQL, bindings, results, status and timing | Python/Rich |
| Transaction manager (V2) | Preview, approval, savepoints, commit/rollback | Python + MySQL |

### Typed query plan (B01)

A query plan is provider-neutral JSON that Pydantic validates before the builder compiles it to SQL. This example asks which active customers spent more than 5,000 in November 2026, returning up to 10 customers ordered by total spending. The table and column names illustrate the expected plan shape.

```json
{
  "operation": "select",
  "entities": {"base": "customers", "related": ["orders"]},
  "projections": ["customers.id", "customers.name"],
  "filters": [
    {"field": "customers.status", "op": "eq", "value": "active"}
  ],
  "joins": [
    {"type": "inner", "relationship": "customer_orders"}
  ],
  "metrics": [
    {"alias": "total_spending", "function": "sum", "field": "orders.total_amount"}
  ],
  "group_by": ["customers.id", "customers.name"],
  "having": [
    {"metric": "total_spending", "op": "gt", "value": 5000}
  ],
  "date_ranges": [
    {"field": "orders.order_date", "start_inclusive": "2026-11-01", "end_exclusive": "2026-12-01"}
  ],
  "order_by": [{"metric": "total_spending", "direction": "desc"}],
  "limit": 10
}
```

The schema and business glossary define allowed fields, relationships, and metrics. In this example, `customer_orders` resolves to the approved relationship between `customers.id` and `orders.customer_id`. The builder combines the status and date filters in `WHERE` before grouping, applies the spending threshold in `HAVING` after grouping, and binds the values separately. The date bounds include all of November, even if `order_date` stores a timestamp.

Each provider validates the JSON into one outcome: `plan`, `clarification`, or `unsupported`. A `plan` carries a SELECT query plan. The other outcomes carry a message. A correction request carries both the previous plan and sanitized feedback. The provider returns token counts when available and reports errors as provider-neutral codes. Phase C checks the plan against reader-visible schema metadata. Later validation checks the compiled SQL and its semantics.

## 3. Technology stack — what and why
| Technology | What it does | Why we use it |
|---|---|---|
| Python 3.12 | Core language | Portable, readable, strong database/AI ecosystem |
| MySQL 8.4 LTS / InnoDB | Relational database and transactional storage | Required dialect; privileges, transactions and savepoints |
| MySQL Connector/Python | MySQL driver | Connects Python to MySQL; bound parameters |
| SQLAlchemy Core | Query construction and connection layer | Deterministic SQL and safe value binding; use mysql+mysqlconnector |
| Gemini / google-genai | Cloud LLM and SDK | Free-tier option for deployment and structured output |
| Ollama | Local LLM runtime | Local experimentation without external API quota |
| Mock provider | Scripted model responses | Repeatable tests without consuming tokens |
| Pydantic | Typed plan/config/result validation | Reject malformed or unsupported model output |
| SQLGlot | SQL parser and AST inspection | MySQL-aware structural security checks |
| Rich | CLI tables and formatting | Readable SQL/results without browser complexity |
| Streamlit | Future web interface | Reuse Python core with minimal UI code |
| python-dotenv | Environment configuration | Keep credentials and model settings outside code |
| logging / pathlib / datetime | Audit, paths and dates | Standard library, portability and repeatability |
| Pytest | Automated testing | Feature, security, integration and regression gates |
| Git / GitHub Actions | Version control and CI | Small reviewed changes; Windows/Ubuntu verification |
| Docker (optional) | Isolated MySQL and deployment | Reproducible environment without requiring Docker locally |

## 4. Suggested repository layout
```text
tts-agent/
  pyproject.toml  .env.example  .gitignore  README.md
  docs/            # requirements, architecture, phases and decision logs
  server/
    core/          # intent, ambiguity, builder, validators, decision, retry, pipeline
    models/        # typed plans, results and errors
    llm/           # provider interface, gemini, ollama, mock, prompts
    database/      # schema, connection, executor, future transactions
    interfaces/    # CLI, later web
    config/        # settings
  data/            # synthetic schema and seed scripts
  tests/           # unit, security, integration, end-to-end
  evaluation/      # verified questions and evaluator
```
Core must not call input()/print() or depend on CLI/web/provider SDKs directly.

### Local `.env` structure

```dotenv
# Application database account (SELECT-only reader). Used by the app at runtime.
DB_HOST=localhost
DB_PORT=3306
DB_NAME=tts_agent
DB_USER=tts_agent_reader
DB_PASSWORD=

# Admin/dev account. Used ONLY by setup, seed and fixture scripts. Never by the app.
DB_ADMIN_USER=tts_agent_dev
DB_ADMIN_PASSWORD=

# LLM provider: mock | ollama | gemini
LLM_PROVIDER=mock
LLM_MODEL=
LLM_TIMEOUT_SECONDS=60
GEMINI_API_KEY=
OLLAMA_BASE_URL=http://localhost:11434

# Optional. Leave unset/blank for models without a thinking mode (such as qwen2.5-coder).
# Set to false or true only for models that support it.
OLLAMA_THINK=

# Connection timeouts in seconds
DB_CONNECT_TIMEOUT=5
DB_READ_TIMEOUT=10
DB_WRITE_TIMEOUT=10

# Query and usage limits
MAX_RESULT_ROWS=100
SELECT_TIMEOUT_MS=5000
MAX_CORRECTIONS=3
MAX_LLM_CALLS_PER_TURN=5
MAX_CLARIFICATION_TURNS=3
V2_WRITES_ENABLED=false
```

### Two database accounts

- `DB_USER` / `DB_PASSWORD` configure the restricted `SELECT`-only reader. The V1 application uses this account for runtime database access, including schema discovery.
- `DB_ADMIN_USER` / `DB_ADMIN_PASSWORD` configure the admin/dev account for schema creation, seeding, and test fixture setup. Only setup, seed, and fixture code may use it. The application never reads or falls back to these credentials.
- Grant the reader `SELECT` on the whole dedicated application schema so it can read existing and future tables. The setup account has separate schema-scoped privileges. See the [local setup instructions](../README.md#local-mysql-setup).

### Schema and intent sessions

- The reader discovers selectable columns, primary and unique keys, and in-schema foreign keys from MySQL metadata. Phase C models base tables with supported identifiers and omits references to inaccessible columns and other schemas.
- A five-minute in-memory cache keeps metadata tied to its reader. A caller may force refresh. Schema selection keeps named tables and includes intermediate foreign-key tables needed to connect them. When the question supplies no usable table or column clue, the session uses the full reader-visible snapshot.
- The retail glossary describes terms such as total spending and active customer. The calendar uses UTC dates, Monday-start weeks, and half-open intervals. “Last N days” means the N complete days before today. Clarification replies share the original question's date anchor.
- A session asks locally about known ambiguities and accepts provider clarification as part of the intent call. It keeps bounded clarification replies for the current question and one previous resolved plan for explicit follow-ups. Before returning a plan, it checks that its identifiers and ordered relationships are in the selected schema. Phase C returns intent outcomes without compiling or executing the plan.

### SQL compilation

- The builder combines a typed plan and reader-visible schema using SQLAlchemy Core. Approved foreign keys supply every join predicate. It validates filter operand types, grouping, and limits and quotes identifiers from the schema.
- The output is a frozen payload with MySQL SQL text, an ordered tuple of bound values, and the row limit. It uses native `?` placeholders, including for the limit. The compiler expands `IN` into the required number of placeholders while retaining separate values. A missing limit uses `MAX_RESULT_ROWS`. An explicit limit above that cap is rejected.
- Date ranges bind inclusive starts and exclusive ends. `HAVING` applies predicates to aggregate expressions after grouping. Disposable MySQL tests use an unbuffered prepared cursor to verify the exact SQL and values. Application-side checks and execution belong to Phases E and F.

## 5. Provider abstraction and token optimization
- Common provider method: structured intent generation/correction; normalize errors and usage metadata.
- Calendar context includes only the named ranges mentioned in the question or its clarification answers. Join examples are included when the selected schema contains relationships.
- The terminal keeps one pipeline per session, reuses its schema cache, and reports the provider's token counts alongside the model-call count. It keeps the last 20 executed SQL statements with redacted bindings. The audit log stores status, timing, usage, and retry metadata without question text, bindings, or returned rows.
- Configure providers through the environment settings above. Omit the Ollama thinking option from requests when `OLLAMA_THINK` is unset or blank.
- Intent and ambiguity share one call; schema selection, builder, validators and output are local by default.
- Cache schema, use compact JSON, relevant tables, limited conversation context and verified templates.
- Optional AI reviewer only when useful; bounded total calls (proposed 5 per resolved turn), including corrections.
- Use mocks for routine tests; explicitly opt into live Gemini/Ollama tests.

## 6. Validation and retry rules
- Validate plan types, identifiers and join relationships before building SQL; bind user values separately.
- Inspect the exact immutable SQL execution payload with MySQL AST checks; deny unknown constructs/functions.
- The security validator checks the MySQL AST against a closed set of SELECT constructs, approved schema columns, join keys, and aggregate functions. It enforces the bound row cap plus a 32 KiB SQL size limit and a limit of 512 bound parameters. It treats comments, unsupported modifiers, inline user values, and additional statements as policy failures.
- The deterministic semantic validator recompiles the resolved structured plan and checks the candidate's SQL clauses and typed bindings against the expected output. Only the exact approved payload is released to the next stage. Optional Gemini or Ollama review compares the resolved question with the query, consumes one call from the caller's budget, and runs after both deterministic checks. A reviewer rejection, uncertainty, or outage leaves the payload unapproved.
- Ban writes, stacked statements, file operations, locking reads and unauthorized objects in V1.
- Enforce read-only DB grants, server SELECT timeout, finite client timeouts and bounded fetch.
- Security checks precede any SQL execution, including isolated synthetic tests.
- Semantic checks cover joins, filters, grouping, dates and limits; AI review is not a security control.
- Recoverable errors: sanitized feedback + original resolved intent + previous plan → corrected plan → rebuild → both validators.
- One initial candidate plus at most three corrections; stop on repeated candidate, policy violation or budget exhaustion.
- Connection failures and timeouts are operational failures, not automatic LLM corrections; empty results are valid.

### Execution and correction

- The executor accepts a payload only from a successful validation result. It opens an unbuffered reader connection, sets the session SELECT timeout, starts a read-only transaction, and submits the exact approved SQL and bindings through a prepared cursor. It closes the cursor and connection after fetching up to the approved limit. When the result reaches that limit, the preview reports that additional rows may exist.
- The pipeline shares one model-call budget across initial interpretation, optional review, and correction. Recovery sends a controlled error description and the previous plan. A repeated candidate, a policy violation, or exhausted budget ends the turn. The pipeline refreshes metadata for recoverable structural database errors and only accepts corrections that preserve the resolved request.
- The result carries the SQL actually sent to MySQL, bindings, column names, rows, elapsed time, and whether the query reached its limit. A successful execution becomes the basis for the next explicit follow-up.

## 7. Future V2 transaction architecture (not enabled)
Normal mode: preview → user approval → short transaction → recheck targets → write → verify → commit/rollback.
Explicit mode: /begin pins a connection; create savepoint before each approved write; /undo rolls back last pending write.
/status and /history show state; /commit explicitly saves; /rollback cancels; /exit never auto-commits.
Python owns transaction commands; LLM cannot issue them. Use separate restricted writer and bounded duration/affected rows.
Require InnoDB for affected tables and trigger effects; deny implicit commits and nontransactional side effects.
Deadlocks/disconnects may invalidate the entire transaction; never replay uncertain writes. Savepoints disappear on commit.
For browser writes, prefer staged changes and short transactions rather than locks across user interactions.

## 8. Portability, deployment and testing
- Use pathlib, UTF-8, explicit timezone/clock and pinned dependencies; test real MySQL on disposable fixtures.
- Run real MySQL integration tests locally as database features are developed. Set up Windows/Ubuntu CI and verify fresh installs during Phase H. macOS is optional. Separate local Ollama setup from deployed Gemini configuration.
- Browser shares core, isolates sessions, keeps secrets server-side and requires public deployment security controls.
- Log redacted metadata; measure execution accuracy on multiple fixture variants, coverage, latency and API usage.
- No extra agent framework or vector database required initially. Model, dataset and hosting remain configurable.
- Follow [prd.md](prd.md) and [phases.md](phases.md); do not expand scope without approval.
