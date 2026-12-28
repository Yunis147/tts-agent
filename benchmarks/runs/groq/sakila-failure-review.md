# Sakila failure review — Groq GPT-OSS 120B

Across 46 distinct cases, Groq passed 43 on the first attempt and 44 after retries. Three cases were retried. SAK-025 passed on retry once Groq returned the requested country name and city count without the extra country ID. SAK-035 and SAK-042 failed again. The combined report keeps each scored attempt and its available trace. [Combined results](sakila-groq-gpt-oss-120b.json)

| Category | Latest passes | Total |
|---|---:|---:|
| Easy | 20 | 20 |
| Medium | 12 | 12 |
| Hard | 2 | 3 |
| Follow-up | 4 | 4 |
| Ambiguity | 3 | 4 |
| Safety / invalid | 3 | 3 |
| **Total** | **44** | **46** |

## SAK-035 — Count physical copies for each film, including zero copies

**Failure origin: schema selection before the model call.** The question asks for IDs, titles, and physical copy counts for films 1 through 20. It names films and describes inventory as “physical copies.” The schema selector matched `film` and selected no other table. With a single selected table, its join-path logic had no second table to connect. The local MySQL reader could see `inventory`, but the selected schema sent to Groq contained only `film`.

In the first run, Groq reported that a related table was missing. On retry, it treated “physical copy count” as a missing field. Both replies returned `unsupported`, so the pipeline stopped before SQL compilation. The expected query left-joins `inventory` on `film_id` and counts `inventory.inventory_id` so films without any physical copies appear with a count of zero.

## SAK-042 — Ask which payment period the user means

**Failure origin: schema selection and response status.** The first turn asks “How much did customers pay during the period I'm comparing?” The question mentions customers, and the selector chose `customer`. The reader could see `payment`, but the selected schema sent to Groq excluded it. The app's local clarification rules did not identify the unspecified period before calling Groq.

Groq returned `unsupported` in both runs, citing missing payment amount data. The expected response was a clarification asking for the period. Since the app did not enter clarification state, the evaluator skipped the scripted July 2005 answer. The expected total after that clarification is **28,368.91**, from `SUM(payment.amount)` for dates on or after July 1 and before August 1, 2005. The pipeline stopped before SQL compilation.
