# Processing group guide

Guide so that **the whole group understands the `2-processing` code** and knows **which decisions are pending**.
The `README.md` explains how to use it; this guide explains **how it works inside and what is left to decide**.

**Contents**

1. [The idea in 1 minute](#1-the-idea-in-1-minute)
2. [Map: what each piece of code receives and who it passes it to](#2-map-what-each-piece-of-code-receives-and-who-it-passes-it-to)
3. [Walk through the code, in order](#3-walk-through-the-code-in-order)
4. [Options and numbers that can be confusing](#4-options-and-numbers-that-can-be-confusing)
5. [Test data vs real data](#5-test-data-vs-real-data)
6. [⚠️ DECISIONS WE HAVE TO MAKE](#6-decisions-we-have-to-make)
7. [What has already been decided](#7-what-has-already-been-decided)
8. [Glossary](#8-glossary)

---

## 1. The idea in 1 minute

The company wants to test whether its application can handle a lot of traffic. Firing thousands of identical requests is not enough: you need to **simulate users who behave like real ones**.

Our code does that in 3 steps:

| Step | What it does | Example |
|---|---|---|
| **1. Read** | Reads the app's logs (and optionally its `.jar`) | "The user of session `sess-40a9` looked at their profile, 6 s later at their account and 17 s later made a transfer of 55.60 €" |
| **2. Learn** (the "AI") | Extracts patterns from thousands of log lines | "After viewing an account, 32 % look at the movements and 18 % transfer; between one thing and the next 6 to 18 s pass" |
| **3. Generate** | Writes a JMeter plan (`.jmx`) that simulates users with those patterns | Virtual users who browse "rolling a die" with those probabilities |

We hand the `.jmx` to `3-execution`, which runs it against the app on Kubernetes.

---

## 2. Map: what each piece of code receives and who it passes it to

```
                       ┌──────────────────────── main.py (coordinates everything) ───────────────────┐
                       │                                                                             │
 access.log ─────────► parse_logs ──► TABLE (DataFrame) ──┬──► build_markov_model ──► model ────────┐ │
 (app logs)            log_parser/                         ├──► build_think_times ───► think_times ──┤ │
                                                           ├──► build_path_params ───► path_params ──┤ │
                                                           ├──► build_body_models ───► bodies ───────┼─┼─► generate_jmx ──► plan.jmx ──► JMeter
                                                           ├──► predict_traffic_scale ► profile ─────┘ │   jmx_generator/              (3-execution)
                                                           │                                           │
 app.jar ────────────► parse_jar ──► endpoints ───────────┴──► compare_with_logs ──► only printed     │
 (optional, --jar)     jar_parser/                                                  (not in the .jmx)  │
                       └─────────────────────────────────────────────────────────────────────────────┘
```

### Who receives the **logs**

| Code | Receives | Returns | Used by |
|---|---|---|---|
| `log_parser/parser.py` → `parse_logs` | The **path of the `access.log`** | The **table** of requests | All of `traffic_model` and `compare_with_logs` |

From here on **nobody reads the log file again**: everyone works with the table.

### Who receives the **`.jar`**

| Code | Receives | Returns | Used by |
|---|---|---|---|
| `jar_parser/parser.py` → `parse_jar` | The **path of the `.jar`** (`--jar` option) | The **list of endpoints** | `compare_with_logs` |
| `jar_parser/parser.py` → `compare_with_logs` | The endpoints + the table | Endpoints never used / unknown | `main.py`, to print them |
| `traffic_model/markov.py` → `build_markov_model(..., endpoints=...)` | The endpoints | The `.jar`'s "made-up observations" (the prior) | The model |
| `traffic_model/payloads.py` → `build_body_models(..., endpoints)` | The endpoints | Bodies from the DTO for requests without bodies in the logs | The model |

> `--logs` and `--jar` are optional (at least one is needed). How they are combined: `README.md`, section 5.

### Who receives the **table** and what they extract

| Code | Table columns it uses | Returns |
|---|---|---|
| `markov.py` → `build_markov_model` | `session_id`, `timestamp`, `method`, `endpoint` | `model`: `states`, `start`, `transitions`, `max_steps` |
| `think_time.py` → `build_think_times` | `session_id`, `timestamp`, `method`, `endpoint` | `think_times`: pauses between each pair of requests |
| `payloads.py` → `build_path_params` | `method`, `endpoint`, `path` | `path_params`: observed values of each `{id}` |
| `payloads.py` → `build_body_models` | `method`, `endpoint`, `body` | `bodies`: what each field of each body looks like |
| `scaling.py` → `predict_traffic_scale` | `session_id` | `profile`: virtual users, ramp-up, duration |
| `compare_with_logs` (jar_parser) | `method`, `endpoint` | `.jar` vs logs coverage |

Columns **nobody uses yet**: `request_id`, `user_id`, `status`, `duration_ms`, `request_size_bytes`, `response_size_bytes`. They are kept for the future (evaluating results, errors…).

> **Now (AI layer branch):** `status` is always used by `markov.py` (transitions per HTTP code); with usual traffic, visit groups and realistic bodies (on by default; turned off with `--no-…` or `--sin-ia`) it is also used to keep the 2xx, count the 4xx/5xx and describe the sessions. `duration_ms` is used by `think_time.py` (net pauses, if the log sets `timestampKind`) and `--habitual-traffic` (p50/p95 of each request). `user_id` is used by `--session` (which users log in). `request_id`, `request_size_bytes` and `response_size_bytes` are still unused. See `README.md`, section 7.

### Who receives **what has been learned**

| Code | Receives | Returns |
|---|---|---|
| `jmx_generator/generator.py` → `generate_jmx` | `model`, `think_times`, `profile`, `path_params`, `bodies`, host, port, output path | Writes the `.jmx` file |
| `templates/*.groovy` (inside JMeter) | The whole model, embedded in the `.jmx` as JSON | Decides in real time what each virtual user does |

---

## 3. Walk through the code, in order

For each file: **what you really need to understand** and **questions to check that you have understood it**.

### 3.1 `samples/access_sample.log` — what we start from

- One line = one request, in JSON.
- What matters: `sessionId` (who), `timestamp` (when), `method` + `endpoint` (what), `path` (with which ids), `body` (with which data).

❓ *What did the session in the first 3 lines do? How long did it take between one request and the next?*

### 3.2 `main.py` — the director

- Reads command-line options with `argparse` (see [section 4](#4-options-and-numbers-that-can-be-confusing)).
- Runs: `parse_logs` (if there is `--logs`) and `parse_jar` (if there is `--jar`) → the 5 `traffic_model` functions → `generate_jmx`.
- It computes nothing itself.

❓ *If I want JMeter to hit `bankapp:9090`, which options do I use?*

### 3.3 `log_parser/parser.py` — read the log

- `parse_line`: `json.loads` → checks the required fields → translates names with `COLUMNS` (`sessionId` → `session_id`).
- `parse_logs`: list of rows → `pd.DataFrame(rows, columns=...)` → converts types (`to_datetime`, `to_numeric`) → sorts by time.
- Bad lines **are ignored silently**.

❓ *What happens with a line that has no `endpoint`? And with an empty line?*

### 3.4 `traffic_model/markov.py` — the heart of the AI

- `get_steps`: adds `key` (`"GET /api/accounts/{id}"`) and `next_key` = what **that same user** did next (`groupby("session_id")` + `shift(-1)`). Without the `groupby` users would get mixed.
- `build_markov_model`:
  - `start`: which request sessions start with (`groupby().first()` + `value_counts(normalize=True)`).
  - `transitions`: the gaps in `next_key` are filled with `END` (`fillna`) → `pd.crosstab` counts the pairs → `mix` turns them into probabilities (adding the `.jar` if there is one).
  - `states`: sorted list of all the distinct requests.
- `count_from_logs`: counts from the logs (starts and current → next pairs).
- `mix`: adds the `.jar`'s "made-up observations" to the log counts and turns them into probabilities (see `README.md`, section 5).
- `prune`: **optional**, only acts with `--min-probability`.

❓ *Why is `END` needed? What does `build_markov_model` return and what is each key?*

### 3.5 `traffic_model/think_time.py` — the pauses

- Uses `get_steps` and computes, for each pair (current → next), how many ms passed between them.
- It does not store the mean: it stores **20 quantiles** (from minimum to maximum). JMeter picks one at random → short and long pauses as in reality.
- Pauses longer than **2 minutes** are trimmed to 2 minutes.

❓ *Why don't we simply use the mean of the pauses?*

### 3.6 `traffic_model/payloads.py` — the `{id}`s and the bodies

- `build_path_params`: for `/api/accounts/{id}` it looks at the real values in the `path` column (`/api/accounts/3` → `3`) and stores their frequency.
- `build_body_models`: for each request with a body, it looks at **each field** in all its bodies:
  - plain number (`amount`) → `number`: random value between the observed minimum and maximum.
  - id (`fromAccountId`, `userId`…), text or object → `choice`: one of the observed values, according to its frequency.
  - `presence`: in what proportion of bodies the field appears.
- With `--jar`: requests **without any body in the logs** generate it from their DTO (`add_bodies_from_dto`), with one value per type (`default_field_model`). If there are bodies in the logs, the logs rule.

❓ *Why are ids not generated "between the minimum and the maximum" like amounts?*

### 3.7 `traffic_model/scaling.py` — how many users

- Virtual users = **peak of sessions open at the same time** in the log (`peak_concurrent_sessions`): the plan reproduces the worst real moment. Ramp-up 60 s, duration 300 s.
- Why the peak and not the total number of sessions: the total grows with the length of the log (with the old rule, sessions × 1.5, a one-week log gave 315 users instead of 45); the peak only depends on the busiest moment (3 in both cases).
- There is no extra margin (previously ×1.5): reproducing and stressing are different things. For stress, `-Jvusers` when launching JMeter.
- Without logs: 10 users (assumption).
- It is a **provisional rule** (see [decision D5](#d5-how-many-virtual-users-and-for-how-long)).

### 3.8 `jmx_generator/` — the JMeter plan

- `generator.py` → `generate_jmx`:
  1. `build_samplers`: one HTTP request per state of the chain, in the same order as `states`.
  2. Puts everything learned together in a JSON.
  3. Embeds that JSON in the Groovy scripts (`_groovy`).
  4. Fills in the `plan.jmx.j2` template with Jinja2 and writes the file.
- `plan.jmx.j2`: JMeter XML with `{{ ... }}` gaps. You do not need to understand every line, only the structure:
  ```
  Thread Group (virtual users)
  ├── "New session"  → session_start.groovy picks the 1st request (model.start)
  └── While (the session has not ended)
      ├── Pause       → the one chosen in the previous step
      ├── Switch      → makes the current request (one per state)
      └── After       → next_request.groovy picks the next one according to the probabilities, or END
  ```
- `markov_common.groovy`: shared functions: `pick` (roll the die with probabilities), `pickValue`, `buildBody` (generates the body), `goTo` (prepares the next request: Switch index, `{id}` and body).

❓ *Where is the next request decided while JMeter is running? Why does the model go inside the `.jmx` and not in a separate file?* (answer: so that `3-execution` only needs one file)

### 3.9 `jar_parser/` — the API from the `.jar`

- `class_file.py` (low level, **no need to understand it in depth**): reads the binary format of a `.class` and extracts annotations, fields and methods.
- `parser.py`:
  - `read_jar_classes`: opens the `.jar` (it is a `.zip`) and reads all the app's classes (it skips the libraries in `BOOT-INF/lib/`).
  - `parse_jar`: for each class with `@RestController`, joins `@RequestMapping("/api/accounts")` + `@PostMapping("/{id}/deposit")` → `POST /api/accounts/{id}/deposit`. If a parameter has `@RequestBody`, it reads the fields of that DTO.
  - `compare_with_logs`: endpoints that exist but nobody uses (`never_used`) and log requests that do not exist in the `.jar` (`unknown`).

❓ *With the demo, which endpoint shows up as "never used" and why?*

### 3.10 `tools/demo_server.py` — demo only

- Test server that acts as the "bank app": it answers everything and shows each JMeter request live.
- When stopped, it compares the % of each request received with the % in the log: **it is the proof that the model reproduces the real traffic**.
- How to give the demo: [`DEMO.md`](DEMO.md).

### 3.11 `tests/`

- `pytest` runs all the `test_*.py`. They must **always** pass before pushing code.
- Each test is a small example of how a function is used: if you do not understand a function, read its test.

---

## 4. Options and numbers that can be confusing

### `main.py` options (changed when running it)

| Option | Default | What it does | When to change it? |
|---|---|---|---|
| `--logs` | — | The app's log | If the app has logs |
| `--jar` | — | The app's `.jar`: adds the existing endpoints to the model and generates bodies from the DTOs | Whenever you have the `.jar` |
| `--jar-weight` | `1` | How many "made-up observations" the `.jar` contributes per request (1 = like one more session). Higher = more uniform | If you want to test more of what nobody uses |
| `--default-pause` | `1-3` | Random pause (s) in that range when there are no pauses in the logs. `0-0` = no pause | Without logs, or for a stress test |
| `--output` | `output/generated_scenario.jmx` | Where the plan is saved | If you want several plans |
| `--host`, `--port` | `localhost`, `8080` | Which server JMeter will hit. It can also be changed when launching JMeter: `-Jhost=... -Jport=...` | When it is known where the app is on Kubernetes |
| `--min-probability` | `0` | Removes transitions with a probability below this value and spreads their % among the others. **With 0 it removes nothing** | Only if the plan has very rare paths you do not want to test (e.g. `0.05` = remove what happens less than 5 % of the time) |
| `--max-steps` | `50` | Maximum requests per simulated session. **Not used in Python**: it travels inside the `.jmx` and JMeter applies it | Almost never. It is a protection in case the chain has loops (e.g. withdrawal → withdrawal → withdrawal…) |

### Options when launching JMeter (without regenerating the `.jmx`)

| Option | Default | What it does |
|---|---|---|
| `-Jhost=...`, `-Jport=...` | Those from `main.py` | Server the requests are sent to |
| `-Jvusers=...` | The one from `scaling.py` (3 with the demo) | Virtual users |
| `-Jrampup=...` | 60 | Seconds to start all the users |
| `-Jduration=...` | 300 | Test duration in seconds |

Example (short demo): `jmeter -n -t output/generated_scenario.jmx -Jvusers=10 -Jduration=60`

### Numbers written inside the code (changed by editing the code)

| Value | Where | What it means |
|---|---|---|
| `samples=20` | `think_time.py` | How many quantiles of the pauses of each transition are stored |
| `max_ms=120_000` | `think_time.py` | Maximum pause: 2 minutes. If someone took longer, it counts as 2 min |
| `DEFAULT_VUSERS=10` | `scaling.py` | Virtual users when there are no logs |
| `DEFAULT_PAUSE_MS` (1–3 s) | `think_time.py` | Pause when there is no data (changed with `--default-pause`) |
| `ramp_up_seconds=60` | `scaling.py` | JMeter takes 60 s to start all the virtual users (not all at once) |
| `duration_seconds=300` | `scaling.py` | The test lasts 5 minutes |
| `MAX_VALUES=50` | `payloads.py` | For each `{id}` or text field at most the 50 most frequent values are kept |
| `ID_FIELD` | `payloads.py` | Which fields are considered ids: `id`, `...Id`, `..._id` |
| `decimals` (max. 2) | `payloads.py` | Decimals of the generated numbers (the same as in the log, max. 2) |
| `{id}` without values → `1` | `markov_common.groovy` | If an `{id}` never appeared in the logs, JMeter uses `1` |

---

## 5. Test data vs real data

| | Test data (now) | Real data (when available) |
|---|---|---|
| Log | `samples/access_sample.log` (**made up**) | `access.log` of Martina's app (`1-input`) |
| `.jar` | `samples/demo-bankapp.jar` (**test app**, its controllers do nothing) | Compiled `.jar` of `java-app-mock` |
| Where the test Java code is | `samples/demo_app/src/` | `src/1-input/java-app-mock/` |

**The processing code does not change** when moving from test to real: only the files passed to `main.py` change.

---

## 6. DECISIONS WE HAVE TO MAKE

> **Update (branch `feature/processing-sencillo`):** ITNow asked to make it **as simple as possible**. D1, D2 and D3 are resolved like this (see section 7):
> - **D1:** the `.jar` feeds the model (prior + bodies from the DTO).
> - **D2:** endpoints nobody uses show up with a small probability thanks to the `.jar` prior.
> - **D3:** if a request has no bodies in the logs, they are generated from the DTO with one value per type.
>
> Left out **on purpose, for simplicity**: REST rules (list → detail…), reading DTO validations (`@NotNull`, `@Email`…), `.war` and JAX-RS, Tomcat/Apache logs without `sessionId`, batch processing of thousands of apps and authentication. They are the natural improvements if ITNow asks for more.

> ⚠️ **The most important part of this guide.**

For each one: the problem, the options and a recommendation. **They have to be decided among the three of us** (and some with other groups).
When you decide one, write the decision down here and move it to [section 7](#7-what-has-already-been-decided).

### D1. Role of the `jar_parser`

**Problem.** Right now the `jar_parser` only **reports** (it prints which endpoints exist and which are not used). The slides say the orchestrator "correlates logs and code", so maybe it should influence the `.jmx`.

| Option | What it implies |
|---|---|
| **a) Only report** (as now) | Simple. It works as a coverage report: "these endpoints are not tested" |
| **b) Feed the model** | The `.jar` completes what is not in the logs (see D2 and D3). More work, but it better fulfils "correlates logs and code" |

**Recommendation:** b), starting with D3, which is the most useful and simplest.
**Affects:** `main.py`, `payloads.py` and maybe `markov.py`.

### D2. Endpoints that exist but nobody uses

**Problem.** The Markov chain only knows what people have done in the logs. If nobody has ever closed an account (`DELETE /api/accounts/{id}` in the demo), the `.jmx` **will never test it**, even though it exists.

| Option | Advantage | Drawback |
|---|---|---|
| **a) Do not test them** | The simulated traffic is faithful to the real one | Parts of the app are never tested |
| **b) Put them in the chain with a small probability** (e.g. 1 %) | They are tested within the normal traffic | The traffic is no longer 100 % "real"; you have to decide **after which** request they go |
| **c) Separate user group** in the `.jmx` that calls all the `.jar` endpoints | Real traffic intact + everything is tested | More work in `jmx_generator`; data must be generated for endpoints without examples (D3) |

**Recommendation:** c) for a second version; a) in the meantime.
**Affects:** `markov.py` (option b) or `jmx_generator` (option c).

### D3. Bodies that do not appear in the logs

**Problem.** `payloads.py` learns what a body looks like **by looking at the bodies in the log**. If a POST request has no body at all in the log (nobody used it, or the app did not store it), JMeter would send it **empty** and the app would answer with an error.

| Option | What it implies |
|---|---|
| **a) Nothing** | Those requests will fail in the test |
| **b) Generate the body from the `.jar`'s DTO** | We know its fields and types (`DepositRequest` → `amount: BigDecimal`) → we generate values per type (numbers between 1 and 100, texts `"test"`, ids = values seen in other endpoints…) |

**Recommendation:** b). It is the clearest way for the `.jar` to contribute something to the `.jmx`.

> **Now:** with realistic bodies (on by default with `--logs`; turned off with `--no-realistic-bodies` or `--sin-ia`) and `--jar`, requests without fields in the logs come from the `.jar`'s DTO, with synthetic values that respect its standard validations (`traffic_model/dto_bodies.py`; `README.md`, section 7).

**Also to decide:** which default values to use for each type (number, text, date, boolean).

### D4. Correlation between requests

> ✅ **Done (option b, branch `feature/processing-correlacion`):** JMeter stores the `id` returned by each request that creates something and reuses it in the session (paths and the body's id fields). See `traffic_model/correlation.py` and `rememberCreatedId` / `goTo` in `markov_common.groovy`.

**Problem.** Each request is generated separately. If a virtual user creates an account (`POST /api/accounts`) and then deposits money, the deposit goes to **another account from the log**, not the one just created. The same with `fromAccountId` = `toAccountId`, or repeated emails when creating users (the app will give a duplicate error).

| Option | What it implies |
|---|---|
| **a) Accept it** | Some requests will give errors (400, 404, duplicates) |
| **b) Read the id from the response** | JMeter stores the `id` returned by the `POST` and uses it in the following requests of that session. **We need to know what Martina's app returns** |
| **c) Generate unique values** | Emails like `user-<number>@mail.com` so they are never repeated |

**Recommendation:** c) is easy and can be done now; b) when Martina's app has its responses defined.
**Depends on:** Martina (response format).

### D5. How many virtual users and for how long

> ✅ **Done (option a + b):** users = real peak of concurrent sessions, and it can be changed with `-Jvusers` (e.g. for stress). It used to be "log sessions × 1.5", which grew with the length of the log; the 1.5 has been removed because it had no justification.

**Problem (original).** It was a fixed rule inherited from Gemini's code: log sessions × 1.5, for 5 minutes. It had no basis at all.

| Option | What it implies |
|---|---|
| **a) Real concurrency of the log** | Compute how many sessions were active **at the same time** at the busiest moment, and simulate that (× a stress factor) |
| **b) Let whoever launches the test choose** | `--vusers`, `--duration` options in `main.py` |
| **c) Several scenarios** | Generate several `.jmx`: normal load, peak (× 2), stress (× 5) |

**Recommendation:** a) + b): compute it from the log by default, but allow changing it.
**Talk to:** `3-execution` (how much load the lab can handle).

### D6. Hourly profile (load peaks)

**Problem.** Slide 3 talks about "load peaks" and "hourly intensities". Right now the load is **constant** during the whole test.

| Option | What it implies |
|---|---|
| **a) Constant** (as now) | Simple |
| **b) Reproduce the log's curve** | Compute requests per minute/hour from the log and make JMeter raise and lower users the same way (in JMeter: *Ultimate Thread Group* or *Throughput Shaping Timer*, which are plugins) |

**Recommendation:** b) in a second version. We need to confirm with `3-execution` whether they can install JMeter plugins.

> **Now:** by default (turned off with `--no-habitual-traffic` or `--sin-ia`) the plan carries the log's hourly curve, without plugins (a Groovy timer), off unless `-Jcurva_horaria=1` (the lab's `habitual` scenario) (`traffic_model/habitual.py`, `templates/hourly_curve.groovy`; `README.md`, section 7).

### D7. Requests with errors in the logs

**Problem.** The logs include requests that failed (400 no balance, 404 non-existent account). Right now **they are included in the model**: the `.jmx` will also reproduce those errors.

| Option | What it implies |
|---|---|
| **a) Include them** (as now) | More realistic: real users also make mistakes |
| **b) Remove them** | The `.jmx` only makes "correct" requests; errors in the test would point to app failures |

**Recommendation:** a), but explain it in the presentation. Affects `parser.py` (filter by `status`).

> **Now:** with `--sin-ia` it stays with a). By default (turned off with `--no-habitual-traffic` and `--no-realistic-bodies`), the path `{id}`s and the bodies come only from 2xx requests (`traffic_model/status_filter.py`); the Markov chain still includes the errors (`README.md`, section 7).

### D8. What "the AI" is and how we present it

**Problem.** The slide talks about an "AI Orchestrator". What we have is a **statistical model** (Markov chain + distributions of pauses and data). It is a model learned from data, but it is not "classic" *machine learning* nor an LLM.

| Option | What it implies |
|---|---|
| **a) Present it as it is** | "Probabilistic model learned from the logs": honest and explainable |
| **b) Add an LLM part** | E.g. an LLM that generates realistic bodies or explains the results. More work and more "AI" |
| **c) Add ML** | E.g. group users by behaviour (clustering) to have several user types |

**Recommendation:** a) for the first version; c) is a natural improvement (user types: "the one who only looks", "the one who transfers"…).

> **Now:** c) is covered by the visit groups, on by default (turned off with `--no-visit-groups` or `--sin-ia`): it groups the sessions with KMeans (scikit-learn) and builds a model per group if they predict better than a single chain (`traffic_model/visit_groups.py`; `README.md`, section 7).

### Done: login (formerly "authentication", P2)

> ✅ **Branch `feature/processing-correlacion`.** The bank app requires `POST /api/sessions {"userId": …}` and the `X-Session-Id` header in every request (otherwise 400). With `--session`, the plan does it at the start of each simulated session (`traffic_model/session.py`, `login_response.groovy`). The session requests are removed from the model so they do not show up at random in the middle of a session.

### D9. What we hand over to `3-execution`

**Problem.** We need to agree with them on the delivery format.

- Is the `.jmx` enough for them (it already carries everything inside)?
- How do they pass it the host and port of the app on Kubernetes? (`-Jhost=... -Jport=...`)
- Do they need anything else (number of JMeter pods, duration…)?

**Talk to:** Víctor Gargallo (`3-execution`).

---

## 7. What has already been decided

| Topic | Decision |
|---|---|
| Log format | JSON Lines, one request per line, with the fields in [section 4 of the README](README.md#4-log-format) (agreed with Martina) |
| Id names in bodies | camelCase ending in `Id` (`fromAccountId`, `userId`) |
| Data library | **pandas** (required by the slides) |
| Working branch | A single one for the group: `feature/processing` |
| Demo | Independent of the other folders, with the data in `samples/` |
| `jar_parser` | Reads the bytecode from Python (without `javap`) |
| Combining logs and `.jar` | Uniform prior from the `.jar` (`--jar-weight 1`) + bodies from the DTO if there are none in the logs (D1, D2, D3) |
| Without logs | Random 1–3 s pause (`--default-pause`) and 10 virtual users (`-Jvusers`): **assumptions**, not data |
| `--min-probability` | Default `0`: nothing is removed from the model |

---

## 8. Glossary

| Word | Meaning |
|---|---|
| **Session** | One visit of a user: all the requests with the same `sessionId` |
| **Endpoint** | A templated API path: `/api/accounts/{id}` |
| **State** | A request like `"GET /api/accounts/{id}"` (method + endpoint). Each state is a "place" where the user can be |
| **Transition** | Going from one request to the next within a session |
| **Markov chain** | The table of probabilities "if you are here, where do you go next?" |
| **`END`** | Special state: the session ends |
| **Think time** | The user's pause between one request and the next |
| **Quantile** | Value below which a % of the data falls (the 0.5 quantile is the median) |
| **DataFrame** | pandas table (rows and columns) |
| **DTO** | Java class that only carries data; its fields are the fields of the body's JSON |
| **Bytecode / `.class`** | Compiled Java code. A `.jar` is a `.zip` full of `.class` files |
| **Annotation** | Java's `@...` tags (`@GetMapping("/{id}")`): that is where we get the endpoints from |
| **`.jmx`** | XML file with a JMeter test plan |
| **Virtual user (vuser)** | A JMeter "simulated user". Each one is a thread that runs sessions one after another |
| **Groovy** | The language of the scripts that run inside JMeter |
| **Jinja2** | Python library to fill in text templates (`{{ variable }}`) |
