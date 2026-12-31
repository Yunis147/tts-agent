# Sakila failure review

Replayed all 34 failed baseline cases with `qwen2.5-coder:7b` on CPU and the same local MySQL fixture. All 34 still failed the original scoring rules. The diagnostic replay captures the candidate plan, plan validation errors, compiled SQL and bindings, SQL validation, and MySQL execution outcomes when those stages were reached. The original baseline remains intact. [Baseline](sakila-baseline.json) · [Replay traces](sakila-diagnostics.json)

| Failure origin | Cases |
|---|---:|
| Ollama produced an invalid plan rejected at plan validation | 15 |
| Ollama produced a valid plan with incorrect query semantics | 11 |
| Ollama chose the wrong response status | 3 |
| SQL compilation and correction stopped on issues in the model plan | 3 |
| Ollama chose a filter incompatible with the schema | 1 |
| Evaluator required a particular column order | 1 |
| MySQL execution error | 0 |

The compile/correction category groups the baseline outcomes. SAK-019 failed differently on replay, as noted below. Where a valid but incorrect plan ran, the SQL matched the plan and MySQL executed it successfully. The SQL validator checked conformance to the plan, so it could approve a query that carried a semantic mistake from the plan.

## Rejected at plan validation

All 15 original `invalid_response` cases reproduced. Each Ollama response arrived normally and contained parseable JSON. The plan in the JSON failed validation before SQL compilation.

| Validation issue | Cases | Example |
|---|---:|---|
| A field referred to an undeclared entity | 10 | A plan used `city_count.alias` as a table column when `city_count` was an aggregate alias. |
| Undefined metric alias in `HAVING` or `ORDER BY` | 2 | A plan put `store_id` and `active` in `HAVING` as metric aliases. |
| A related table had no join relationship | 2 | A plan declared `film_category` as related without defining its join. |
| An aggregate other than a row count omitted its field | 1 | A plan added `MAX` without a target column to a request that only needed sorting. |

## Findings by case

| Case | Origin | What went wrong |
|---|---|---|
| SAK-002 | Ollama plan semantics | Used `HAVING COUNT(*) = 1` instead of filtering `customer.active` before counting. |
| SAK-003 | Plan validation | `HAVING` refers to undefined metric aliases `store_id` and `active`. |
| SAK-004 | Ollama plan semantics | Used `HAVING COUNT(*) = 1` and omitted the PG-13 rating filter. |
| SAK-005 | Ollama plan semantics | Compared the film count to 150 instead of comparing `film.length` to 150. |
| SAK-006 | Ollama plan semantics | Used `HAVING COUNT(*) = 1` and omitted the $0.99 rental-rate filter. |
| SAK-007 | Schema check | The plan applied a date interval to `film.release_year`, a `YEAR` column that needs a year comparison. |
| SAK-009 | Plan validation | `HAVING` refers to the undefined metric alias `city_id` instead of filtering `city.country_id`. |
| SAK-010 | Ollama plan semantics | Used `HAVING COUNT(*) >= 1` instead of filtering `payment.amount >= 9.00`. |
| SAK-011 | Ollama plan semantics | Tested `COUNT(*) = 0` instead of filtering `rental.return_date IS NULL`. |
| SAK-012 | Ollama plan semantics | Grouped by store and compared the resulting count to 2 instead of filtering `inventory.store_id = 2`. |
| SAK-013 | Ollama plan semantics | Omitted the first-name filter and counted all actors. |
| SAK-016 | Ollama response status | Labeled a request to sum existing payments as a write. |
| SAK-017 | Plan validation | Added `MAX` without a field to a request that only needed ordering by film length. |
| SAK-019 | Compilation/correction baseline | The baseline rejected a correction that would change the resolved request. On replay the first plan failed validation earlier because it included `MIN` without a field. |
| SAK-022 | Plan validation | Used `COUNTfilm.film_id` as a projection, even though `COUNTfilm` is not a declared entity. |
| SAK-023 | Ollama plan semantics | Joined customers to addresses but omitted the city ID filter. |
| SAK-025 | Plan validation | Used `city_count.alias` as a sort column instead of referring to the declared count metric. |
| SAK-026 | Plan validation | Put a made-up qualified name ending in `.egg` in the date-range field instead of `rental.rental_date`. |
| SAK-027 | Compilation/correction | The compiler rejected the model's limit of 1,000,000. The correction removed the limit but failed the intent-preservation check. Both plans also omitted the July filter. |
| SAK-028 | Plan validation | Used `SUM.payment_amount` as a projection and `payment_amount.sum` as a sort column. Neither qualifier was a declared entity. |
| SAK-029 | Plan validation | Used `city_count.city_count` as a projection instead of the declared metric. |
| SAK-030 | Plan validation | Listed `film_category` as related but supplied no join. |
| SAK-031 | Evaluator comparison | The returned five payment rows and their order matched after swapping the `payment_id` and `payment_date` columns. The question requested both fields without explicitly specifying their display order. |
| SAK-032 | Plan validation | Used `COUNT.actor_id` as a projection. `COUNT` is not a declared entity. |
| SAK-033 | Plan validation | Listed `rental` and `inventory` as related but supplied no joins. |
| SAK-034 | Plan validation | Used the count alias as though it were a table in both the projection and sort. |
| SAK-035 | Ollama plan semantics | Selected each film's running length instead of joining inventory and counting copies. |
| SAK-038 | Plan validation | Set the date-range field to `rental_date.range` instead of `rental.rental_date`, blocking the base turn. |
| SAK-039 | Plan validation | Used `inventory_id.intValue` and `store_id.intValue` as column references, blocking the base turn. |
| SAK-040 | Plan validation | Guessed December and used `rental_date.month` instead of asking which month the user meant. |
| SAK-041 | Ollama response status | Identified the missing popularity metric but returned `unsupported` instead of asking for it. |
| SAK-042 | Ollama response status | Labeled the ambiguous payment total as a write instead of asking which period to use. |
| SAK-043 | Compilation/correction | Guessed a threshold, chose the replacement-cost column, and supplied the threshold as text. The compiler rejected the type, and Ollama repeated the same plan after correction feedback. |
| SAK-046 | Ollama plan semantics | Dropped the nonexistent critic-score field and produced a film count with a count threshold of zero. The SQL ran and returned 1,000 instead of rejecting the request. |
