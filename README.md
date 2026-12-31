# tts-agent

tts-agent is an English-to-MySQL project with a read-only first release. See [the implementation phases](docs/phases.md) for the roadmap.

## Development setup on Windows

With Python 3.12 installed, run these commands in PowerShell from the project root. The install command adds the project and its pytest development dependency to the virtual environment.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
.\.venv\Scripts\python.exe -m pytest
```

## Local MySQL setup

Use a local MySQL 8.4 server and a dedicated synthetic `tts_agent` database. Copy `.env.example` to `.env` if you do not already have one. Keep separate passwords for the two accounts and enter them in the corresponding `.env` fields. Process environment variables take precedence over the file.

If you set up MySQL before the project rename, provision the `tts_agent` database and accounts below, enter their passwords in `.env`, and run the seed command. This creates a fresh copy of the synthetic dataset.

Run the following once as a MySQL administrator on the development server. Keep the generated passwords private and assign each to its matching `.env` field.

```sql
CREATE DATABASE IF NOT EXISTS tts_agent CHARACTER SET utf8mb4;
CREATE USER 'tts_agent_dev'@'localhost' IDENTIFIED BY RANDOM PASSWORD;
CREATE USER 'tts_agent_reader'@'localhost' IDENTIFIED BY RANDOM PASSWORD;
GRANT SELECT, INSERT, UPDATE, CREATE, REFERENCES ON `tts\_agent`.* TO 'tts_agent_dev'@'localhost';
GRANT SELECT ON `tts\_agent`.* TO 'tts_agent_reader'@'localhost';
```

Create and seed the tables using the setup account. Rerunning the command preserves existing rows and fills any missing fixture rows. Use it on a database dedicated to the synthetic fixtures.

```powershell
.\.venv\Scripts\python.exe -m server.database.setup
```

The reader grant covers existing and future tables in this database. The backslash escapes the underscore only in the schema-wide grants. Use `tts_agent` in `.env` and in regular queries.

## Phase A checks

Run the seed command twice. Then connect with the reader password and run this fixed smoke query. It should print `5`.

```powershell
mysql --host=localhost --port=3306 --user=tts_agent_reader --password tts_agent `
    --execute="SELECT COUNT(*) FROM customers"
```

For the whole automated suite, point the tests at a **disposable local MySQL instance**. Its test administrator must be able to create and drop schemas and users and grant table privileges. The fixture creates a randomly named schema and accounts, then removes those objects after testing. These credentials are read from the test process environment.

```powershell
$env:TTS_AGENT_TEST_MYSQL_PORT = '3307'  # Set to your disposable server's port.
$env:TTS_AGENT_TEST_MYSQL_ADMIN = 'root'
$env:TTS_AGENT_TEST_MYSQL_PASSWORD = Read-Host 'Test MySQL password' -MaskInput
.\.venv\Scripts\python.exe -m pytest --mysql
Remove-Item Env:TTS_AGENT_TEST_MYSQL_PASSWORD
```

The suite verifies repeatable seeds, InnoDB constraints, read access, and server rejection of writes, DDL, and a read from a different database. It makes no live model calls unless explicitly selected.

## Phase B checks

After reinstalling the development dependencies, run `python -m pytest` using the project environment. The provider tests use mocked responses by default.

For a live Ollama check, start Ollama with your model installed and set the following values in `.env`. Use the exact model tag from `ollama list`. Add `OLLAMA_THINK=true` or `false` only for a model that supports it. Increase `LLM_TIMEOUT_SECONDS` if the model needs more time to load.

```dotenv
LLM_PROVIDER=ollama
LLM_MODEL=qwen2.5-coder:7b
OLLAMA_BASE_URL=http://localhost:11434
OLLAMA_THINK=
```

```powershell
.\.venv\Scripts\python.exe -m pytest -s tests/test_live_provider.py --live-provider=ollama
```

The smoke test sends one synthetic question and checks for a customer count plan. It does not connect to MySQL. To check Gemini, set `LLM_PROVIDER=gemini`, a structured-output-capable `LLM_MODEL` and `GEMINI_API_KEY`, then use `--live-provider=gemini`. That option makes a live API request and can consume quota.

## Phase C check

With the seeded MySQL database and local Ollama running, use the same `.env` settings and run this from the project root:

```powershell
.\.venv\Scripts\python.exe -m pytest -s tests/test_live_intent.py --live-provider=ollama
```

The check asks for a date range for “Show recent orders,” then uses the real reader's schema metadata to obtain a customer count plan from Ollama. It reads metadata and sends one model request. The resulting plan is returned without generating or executing a data query.

## Phase D SQL preview

Run the preview from the project root with MySQL running and the seeded reader configured in `.env`:

```powershell
.\.venv\Scripts\python.exe -m server.preview_sql
```

For each example, it prints the question, fixed input plan, generated SQL, and the bound values and types in placeholder order. The customer count example generates `SELECT count(*) AS customer_count FROM customers LIMIT ?` with quoted identifiers and the configured row cap as the bound value. The spending example shows a join, date filters, grouping, and `HAVING` on total spending.

The preview reads schema metadata and compiles both plans. The SQL is exercised only in the automated tests against a disposable MySQL instance. Ollama is optional for the preview because it uses fixed plans.

## Phase E validation preview

Install the updated dependencies and run the preview with MySQL running and the seeded reader configured in `.env`:

```powershell
.\.venv\Scripts\python.exe -m pip install -e '.[dev]'
.\.venv\Scripts\python.exe -m server.preview_validation
```

It prints three cases for the same question: the correct query, a query with a changed city parameter, and a locking read. Expect one approval and two rejections, each with its decision or rejection reason. The preview reads only schema metadata and uses deterministic validators. Model review is optional and requires an explicit reviewer and available API-call budget.

## Phase F execution preview

With the seeded MySQL database running and the reader configured in `.env`, run:

```powershell
.\.venv\Scripts\python.exe -m server.preview_execution
```

The preview prints three questions with their executed SQL, bound values, result rows, query timing, and correction count. On the seeded data, expect five customers, an empty result for customers with no ID, and each customer's order count after a scripted grouping correction. The model responses are scripted and the result rows come from MySQL. The correction example requires at least one correction and two model calls in the configured per-turn budgets. The interactive prompt comes in Phase G.

## Phase G interactive terminal

Start MySQL and Ollama. Set `LLM_PROVIDER=ollama` and `LLM_MODEL` to your installed model in `.env`, then run:

```powershell
.\.venv\Scripts\python.exe -m server
```

Type a question at `Ask>` and answer any clarification at `Clarification>`. For example, ask “List the names of customers in Pune in alphabetical order,” then enter `/followup Change the city filter to Hyderabad.`

| Command | Action |
|---|---|
| `/followup <question>` | Build on the last successful query. |
| `/history` | Show the last 20 executed statements of this session with user-supplied bindings redacted. |
| `/cancel` | Clear a pending clarification. |
| `/exit` | Close the terminal session. |

Successful turns show SQL, redacted bindings, result rows, database time, model calls, and reported tokens. Audit records go to `logs/query-audit.jsonl` by default and contain status, usage, and timing metadata. Use `--audit-log PATH` to choose a different destination.

To run the live correction and terminal checks against the seeded database:

```powershell
.\.venv\Scripts\python.exe -m pytest -q -s tests/test_live_execution.py tests/test_live_cli.py --live-provider=ollama
```
