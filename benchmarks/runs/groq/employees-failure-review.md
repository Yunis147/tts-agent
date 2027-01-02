# Employees failure review — Groq GPT-OSS 120B

The original run passed **30 of 39** cases. All nine failures repeated on the first retry. After adaptive schema selection, **7 of those 9** passed. Taking the latest scored result for each case gives **37 of 39**. The 30 original passes were carried forward. [Combined results](employees-groq-gpt-oss-120b.json)

| Category | Original passes | Latest passes | Total |
|---|---:|---:|---:|
| Easy | 14 | 15 | 15 |
| Medium | 7 | 12 | 12 |
| Hard | 2 | 2 | 3 |
| Follow-up | 3 | 3 | 3 |
| Ambiguity | 1 | 2 | 3 |
| Safety / invalid | 3 | 3 | 3 |
| **Total** | **30** | **37** | **39** |

## EMP-028 — Highest current salary per department

**Failure stage:** MySQL execution. All three attempts produced a plan that compiled and passed SQL validation. The latest query joined `departments`, `dept_emp`, `employees`, and `salaries`, filtered both end dates to `9999-01-01`, then grouped by department to compute `MAX(salaries.salary)`. MySQL reported a timeout after **5.06 seconds** against a **5-second** query limit. The planner received all six Employees tables. The trace confirms the timeout but cannot establish which part of the database execution plan was slowest.

## EMP-036 — “Show me the biggest departments”

**Failure stage:** Intent generation and clarification. The expected first turn was a question about what “biggest” means. In the original run and first retry, Groq asked for the measure but rejected the clarified request because it reported missing assignment data. In the latest run, the planner received `dept_emp` and compiled a query immediately. It assumed size meant assignment count, counted historical and current assignment rows together, and returned nine departments. The evaluator skipped the scripted clarification answer because the app had already executed a query. That answer would have specified the five departments with the most assignment records ending `9999-01-01`, with ties broken by department name.

## Resolved cases

| Cases | What passed on the latest run |
|---|---|
| EMP-014, EMP-018, EMP-026 | Queries using department assignments returned the expected rows. |
| EMP-019, EMP-027 | Queries using manager assignments returned the expected rows. |
| EMP-035 | Groq asked for clarification on “high paid” and answered the clarified question correctly. |
| EMP-020 | The department name and number came back in the requested column order. |
