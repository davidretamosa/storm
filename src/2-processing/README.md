# 2-processing — AI orchestrator

Generates a JMeter plan (`.jmx`) that **simulates users** of an application, from **its logs** (how people use it), from **its `.jar`** (which endpoints and bodies exist) **or from both combined**. That way it works both with apps that have traffic and with apps without logs.

```
                      STEP 1: read              STEP 2: learn (the "AI")             STEP 3: generate
access.log ──► log_parser ──► table ─────┐
(optional)                                ├──► traffic_model ──► model ──► jmx_generator ──► .jmx plan
.jar ───────► jar_parser ──► endpoints ───┘    (Markov, pauses,                                 │
(optional)                                       ids, bodies, users)                     run by JMeter
                                                                                         (3-execution)
```

> 📘 **To understand the code in depth and see the pending decisions, read [`GUIA.md`](GUIA.md) (guide).**
>
> 🎤 **To prepare and give the demo to the company, read [`DEMO.md`](DEMO.md).**

Everything is run with `main.py`. This folder **does not depend on the others** (`1-input`, `3-execution`): `samples/` has test data to run it on its own.

---

## 1. Demo (standalone test)

```bash
cd src/2-processing
.venv/Scripts/python.exe main.py --logs samples/access_sample.log --jar samples/demo-bankapp.jar
```

Output:

```
--- 1. READING ---
Logs: 95 requests, 30 sessions.
.jar: 12 endpoints.
  - Never used in the logs (will be tested a little, from the .jar): DELETE /api/accounts/{id}
--- 2. TRAFFIC MODELLING ---
12 states in the Markov chain; 3 virtual users.
6 requests with path parameters; 5 with a JSON body.
--- 3. SCENARIO GENERATION ---
Plan generated: output/generated_scenario.jmx
```

The three ways to use it:

```bash
.venv/Scripts/python.exe main.py --logs samples/access_sample.log                                  # logs only
.venv/Scripts/python.exe main.py --jar samples/demo-bankapp.jar                                    # .jar only (app without logs)
.venv/Scripts/python.exe main.py --logs samples/access_sample.log --jar samples/demo-bankapp.jar   # combined
```

The generated `.jmx` can be opened with JMeter (*File → Open*) to see the structure of the plan.

> ⚠️ **Everything in `samples/` is TEST DATA**, not the real application:
> - `access_sample.log`: a **made-up** log with the bank app's format.
> - `demo-bankapp.jar` and `demo_app/`: a **test** app that copies the bank's API (its controllers do nothing) to test the `jar_parser` while the real app in `1-input` had no controllers.
>
> When the real app is ready, it is swapped for its `access.log` and its `.jar`; the code does not change.

---

## 2. Installation (first time only)

```bash
cd src/2-processing
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
```

- This way there is no need to "activate" the environment: its Python is called directly (`.venv/Scripts/python.exe`). It works the same in Git Bash and in PowerShell.
- In VS Code: `Ctrl+Shift+P` → *Python: Select Interpreter* → the one in `.venv`.

Tests:

```bash
.venv/Scripts/python.exe -m pytest
```

---

## 3. Structure: what each file is for

```
2-processing/
├── main.py                  ← the "director": calls everything in order
├── requirements.txt         ← libraries (pandas, numpy, jinja2, pytest, scikit-learn, scipy)
├── pytest.ini               ← test configuration
│
├── log_parser/              STEP 1: read the logs
│   └── parser.py
│
├── jar_parser/              STEP 1 (optional): read the .jar
│   ├── class_file.py
│   └── parser.py
│
├── traffic_model/           STEP 2: learn from the logs (the "AI")
│   ├── markov.py
│   ├── think_time.py
│   ├── payloads.py
│   ├── scaling.py
│   ├── status_filter.py      ← AI layer: only 2xx requests
│   ├── habitual.py           ← AI layer (usual traffic, on by default): durations, errors and hourly curve
│   ├── visit_groups.py       ← AI layer (visit groups, on by default)
│   ├── dto_bodies.py         ← AI layer (realistic bodies, on by default): bodies from the .jar's DTO
│   └── body_rules.py         ← AI layer (realistic bodies, on by default): body rules
│
├── jmx_generator/           STEP 3: generate the JMeter plan
│   ├── generator.py
│   └── templates/
│       ├── plan.jmx.j2
│       ├── markov_common.groovy
│       ├── session_start.groovy
│       ├── next_request.groovy
│       ├── hourly_curve.groovy   ← AI layer (usual traffic): hourly curve, off unless curva_horaria=1
│       ├── visit_group.groovy    ← AI layer (visit groups): picks the group of each visit
│       └── body_fix.groovy       ← AI layer (realistic bodies): fixes the body before sending it
│
├── bench/                   AI LAYER: test bench (plan A against plan B with real JMeter)
│   └── tests/                 ← includes the negative test (test_negatiu.py)
│
├── samples/                 TEST DATA
│   ├── access_sample.log
│   ├── demo-bankapp.jar
│   └── demo_app/
│
├── tools/                   DEMO ONLY
│   └── demo_server.py
│
└── tests/                   check that each part works
```

The empty `__init__.py` files are normal: they tell Python the folder is a package (so you can do `from traffic_model.markov import ...`).

### `main.py`

Reads the command-line options and runs the 3 steps. It computes nothing: it only calls the functions in the other folders and prints a summary.

| Option | Default | What for |
|---|---|---|
| `--logs` | — | The app's log (how people use it) |
| `--jar` | — | The app's `.jar` (which endpoints and bodies exist) |
| | | **At least one of the two is needed** |
| `--jar-weight` | `1` | How much the `.jar` weighs when mixed with the logs: `1` = like one more session (see section 5) |
| `--session` | no | The app requires **logging in** (like the bank's): at the start of each session, JMeter does `POST /api/sessions` and puts the `sessionId` in the `X-Session-Id` header of every request |
| `--session-users` | the `userId`s in the logs (or `1`) | Which users log in, e.g. `1,2,3` (they must exist in the app) |
| `--session-endpoint` | `/api/sessions` | Login path, if different |
| `--default-pause` | `1-3` | Pause in seconds (random within that range) when the logs have no data. `0-0` = no pause |
| `--output` | `output/generated_scenario.jmx` | Where the plan is saved |
| `--host`, `--port` | `localhost`, `8080` | Which server JMeter will send the requests to |
| `--habitual-traffic` | yes | AI layer: usual traffic (see [section 7](#7-ai-layer-on-by-default)). Turned off with `--no-habitual-traffic` |
| `--visit-groups` | yes | AI layer: visit groups (see section 7). Turned off with `--no-visit-groups` |
| `--realistic-bodies` | yes with `--logs`; no with the `.jar` alone | AI layer: realistic bodies (see section 7). Turned off with `--no-realistic-bodies` |
| `--sin-ia` | no | ("without AI") Turns off the three AI layer improvements: the team's plan, byte for byte. An explicitly requested improvement wins (`--sin-ia --visit-groups` = only the groups) |
| `--min-probability` | `0` (removes nothing) | Optional: ignore very infrequent paths |
| `--max-steps` | `50` | Maximum requests per simulated session (in case of loops) |

When launching JMeter they can be changed without regenerating the plan: `-Jhost=... -Jport=...` (server) and `-Jvusers=... -Jrampup=... -Jduration=...` (virtual users, ramp-up and duration in seconds).

### `log_parser/parser.py` — read the log

| Function | Takes | Returns |
|---|---|---|
| `parse_logs(path)` | The path of the `access.log` | A **pandas table** (one row per request), sorted by time |
| `parse_line(line)` | One line of the log | A dictionary with the row, or `None` if the line is not valid |

- Translates the log's names (`sessionId`) into the table's (`session_id`) with the `COLUMNS` dictionary.
- Ignores lines that are not JSON or that have no `timestamp`, `method` and `endpoint`.
- Converts the `timestamp` into a date and numbers into numbers.

### `jar_parser/` — discover the API from the `.jar` (optional)

Reads the app's compiled `.jar` **without running it** (static analysis of the bytecode) and extracts **all the endpoints that exist**, with the fields of their bodies. See [section 5](#5-how-logs-and-the-jar-are-combined).

| File | Function | Takes | Returns |
|---|---|---|---|
| `class_file.py` | `read_class(bytes)` | The bytes of a `.class` | Class name, its annotations, fields and methods |
| `parser.py` | `parse_jar(path)` | The path of the `.jar` | List of endpoints: `{"method", "endpoint", "controller", "handler", "body"}` |
| `parser.py` | `compare_with_logs(endpoints, table)` | The endpoints and the log table | `never_used` (in the `.jar` but not in the logs) and `unknown` (in the logs but not in the `.jar`) |

- `class_file.py` is the "low-level" part: it knows how to read the binary format of a Java `.class`.
- `parser.py` looks for classes with `@RestController` and joins their `@RequestMapping("/api/accounts")` with each method's `@PostMapping("/{id}/deposit")` → `POST /api/accounts/{id}/deposit`. If a parameter has `@RequestBody`, it reads the fields of that class (the DTO).

### `traffic_model/` — learn from the logs (the "AI")

Each file learns **a different thing** from the same table:

| File | Main function | What it learns | Example |
|---|---|---|---|
| `markov.py` | `build_markov_model(table)` | **Which request follows which** (Markov chain), how sessions start and when they end | "after viewing an account: 32 % movements, 25 % deposit, 21 % withdrawal, 18 % transfer, 4 % leaves" |
| `think_time.py` | `build_think_times(table)` | **How long the user waits** between one request and the next | "between viewing the account and transferring: 6 to 18 s" |
| `payloads.py` | `build_path_params(table)` | **Which values the `{id}`s** in the paths have | "`/api/accounts/{id}` uses accounts 1, 2, 3, 4, 5" |
| `payloads.py` | `build_body_models(table)` | **What the bodies** of each request look like, field by field | "`amount` between 5 and 300; `concept`: rent, electricity…" |
| `scaling.py` | `predict_traffic_scale(table)` | **How many virtual users** to simulate | "at most there were 3 sessions at once → 3 users" |

`markov.py` inside:

| Function | What it does |
|---|---|
| `get_steps(table)` | Adds `key` (`"GET /api/accounts/{id}"`) and `next_key` (what **that same user** did next, with `groupby("session_id")` + `shift(-1)`) to the table. `think_time.py` uses it too |
| `build_markov_model(table, endpoints=...)` | Combines logs and `.jar`: `count_from_logs` counts the current → next pairs with `pd.crosstab` and `mix` adds the `.jar` prior and turns them into probabilities. Returns `{"states", "start", "transitions", "max_steps"}` |
| `table_to_dict(table)` | Turns the probability table into a dictionary `{current: {next: probability}}` |
| `prune(...)` | **Optional**: removes unlikely options (only with `--min-probability`) |

### `jmx_generator/` — generate the JMeter plan

| File | What it is |
|---|---|
| `generator.py` | `generate_jmx(...)`: puts together everything learned and fills in the template |
| `templates/plan.jmx.j2` | The **skeleton** of the `.jmx` (JMeter XML) with `{{ ... }}` gaps filled in by Jinja2 |
| `templates/*.groovy` | Code that runs **inside JMeter** while the test is running: picks the first request of each session, the next one according to the probabilities, the pause, the `{id}`s and the body. See [section 6](#6-how-the-jmx-simulates-traffic) |

### `samples/` — test data

| File | What it is |
|---|---|
| `access_sample.log` | **Made-up** log: 30 sessions, 95 requests, the API's 11 requests, with some errors (400, 404) |
| `demo-bankapp.jar` | **Test** `.jar` for the `jar_parser`: the API's 11 endpoints + `DELETE /api/accounts/{id}` (which does not appear in the logs, to see that it is detected) |
| `demo_app/src/` | The Java code of that `.jar` (controllers and DTOs that **do nothing**) |
| `demo_app/build_demo_jar.py` | Regenerates `demo-bankapp.jar` if the Java code changes (needs the JDK; the `.jar` is already in the repo) |

### `tools/demo_server.py` — test server for the demo

Acts as the "bank app" to receive JMeter's traffic: it answers everything, shows each request live and, when stopped, compares the % of each request received with the % in the log. **It is not the real app.** How to use it: [`DEMO.md`](DEMO.md).

### `tests/`

One file per part of the code. Each test is a **small example** of how a function is used, so if you do not understand a function, look at its test.

| File | Checks |
|---|---|
| `conftest.py` | Not a test: it creates a small test log used by the others |
| `test_log_parser.py` | `log_parser/parser.py` |
| `test_jar_parser.py` | `jar_parser/` (with `samples/demo-bankapp.jar`) |
| `test_traffic_model.py` | `markov.py`, `think_time.py`, `scaling.py` |
| `test_payloads.py` | `payloads.py` |
| `test_jmx_generator.py` | `generator.py` |

### Recommended order to understand the code

1. `samples/access_sample.log` — what we start from (look at 5 lines).
2. `main.py` — the overall map.
3. `log_parser/parser.py`
4. `traffic_model/markov.py` — the heart of the AI.
5. `traffic_model/think_time.py`, `payloads.py`, `scaling.py`
6. `jmx_generator/generator.py` and, roughly, `templates/`.
7. `jar_parser/parser.py` (and `class_file.py` only if you are interested in how a `.class` is read).

---

## 4. Log format

The bank app's `access.log` (`1-input/java-app-mock`): **JSON Lines, one request per line**.

```json
{"timestamp":"2026-10-01T11:42:35.123Z","requestId":"a1b2c3d4-e5f6-7890-abcd-ef1234567890","sessionId":"sess-9f8e7d6c","userId":12,"method":"POST","endpoint":"/api/accounts/{id}/deposit","path":"/api/accounts/3/deposit","status":200,"durationMs":45,"requestSizeBytes":17,"responseSizeBytes":256,"body":{"amount":200.00}}
```

| Field | What we use it for |
|---|---|
| `timestamp` (UTC) | Sorting the requests and computing the pauses |
| `sessionId` | **Essential**: groups the requests of the same visit (Markov chain) |
| `method` + `endpoint` | Which request it is. `endpoint` is the templated path (`/api/accounts/{id}`) |
| `path` | Concrete path (`/api/accounts/3`): the values of the `{id}`s come from here |
| `status`, `durationMs` | Errors and response times |
| `body` | JSON body received (`null` if none): model of the bodies JMeter will send |
| `requestId`, `userId`, `requestSizeBytes`, `responseSizeBytes` | They are read, but the model does not use them yet |

- Required: `timestamp`, `method` and `endpoint`. Lines that are not JSON or lack them are ignored.
- Ids inside the `body` must end in `Id` (`fromAccountId`, `userId`): that way they are taken from the observed values instead of being made up.

---

## 5. How logs and the `.jar` are combined

**Simple** version (what ITNow asked for): each source contributes what it knows.

| | The logs say… | The `.jar` says… |
|---|---|---|
| Which requests exist | The ones that are used | **All** the ones that exist |
| What follows each request | **Real probabilities** | Nothing → "any, equally" |
| Body | **Real values** | **Fields and types** of the DTO |
| Pauses | **Real pauses** | Nothing → 1–3 s by default |

**Probabilities (the "prior").** The `.jar` contributes a few **made-up observations**, spread equally across all the possible requests, which are added to the log counts:

```
probability = (times in the logs + made-up share) / (total in the logs + jar_weight)
```

- **`.jar` only** (app without logs): there are only made-up ones → everything equally likely → the whole API is walked.
- **Lots of logs:** the made-up ones are not noticeable → the logs (the real traffic) rule.
- **Endpoint nobody uses** (the demo's `DELETE`): it shows up with a small probability (≈0.3 % with `jar_weight=1`) → it is tested a little.
- **Logs only:** exactly the same as before.

**Bodies.** If the request has bodies in the logs, **the logs rule**. If it has none, it is generated from its DTO with one value per type: numbers 1–100, ids `1`, texts `"test"`, booleans `true`/`false`, fixed dates.

**Default values (only when there is no data).** They are **assumptions**, not data from the app, and they can be changed:
- Pause: random between **1 and 3 s** (common in load tests: the time to look at a screen and click). Option `--default-pause`.
- Virtual users: **10**. Changed when launching JMeter with `-Jvusers=...`.

More detail and what has been left out on purpose: `GUIA.md`, section 6.

---

## 6. How the `.jmx` simulates traffic

Each iteration of a virtual user is **one session** that walks the Markov chain learned from the logs:

```
Thread Group
├── Flow Control Action "New session" + JSR223  -> picks the 1st request (model.start)
└── While stormState != END
    ├── JSR223 Timer          -> pause observed in the logs for that transition
    ├── Switch ${stormIndex}  -> one HTTP request per state of the chain
    └── JSR223 PostProcessor  -> after each request picks the next one (or END) according to the probabilities
```

- The model (`states`, `start`, `transitions`, `think_time_ms`, `path_params`, `bodies`) goes **inside** the `.jmx`'s Groovy scripts: the plan is a single file that can be handed to `3-execution` as is.
- Pauses: 20 quantiles of what was observed in each transition are stored and one is picked at random (maximum 2 min).
- When each request is picked its data is filled in:
  - **Path `{id}`**: one of the values seen in `path` for that endpoint, according to its frequency.
  - **JSON body** (`Content-Type: application/json`), field by field: numbers, a value between the observed minimum and maximum; texts and ids, one of the observed values. Each field appears with the same frequency as in the logs.
- `--max-steps` cuts sessions that are too long; `--min-probability` discards rare transitions.

---

## 7. AI layer (on by default)

Three improvements that go **on top of** the chain above, **on by default**: `main.py` without options already builds the plan with all three (each one acts if there is data for it: with the `.jar` alone there is no log or sessions, and the `.jmx` comes out like the team's; only the `.jmx.ai.json` is added). The only exception: without `--logs` (with the `.jar` alone), realistic bodies are not on by default, because they make the plan worse (see «AI layer limitations»); with `--realistic-bodies` they are turned on anyway.

- **`--sin-ia`** turns all three off: the `.jmx` is byte for byte the same as the team's chain. This is what the negative test compares (`bench/tests/test_negatiu.py`).
- **Each one can be turned off on its own** with `--no-habitual-traffic`, `--no-visit-groups` or `--no-realistic-bodies`.
- **The previous options still work** (`--habitual-traffic`, `--visit-groups`, `--realistic-bodies`), and an explicitly requested improvement wins over `--sin-ia`: `--sin-ia --visit-groups` does only the groups.
- At the end of the summary `main.py` writes what the plan includes: `AI layer: groups yes|no, bodies yes|no, habitual yes|no`.
- **The hourly curve** goes inside the plan, but **off**: it is turned on with the lab's `habitual` scenario (`3-execution/k8s/escenarios/habitual.properties`) or with `-Jcurva_horaria=1 -Jrampup=0`.

```bash
.venv/Scripts/python.exe main.py --logs logs/access.log --jar app.jar            # with the three improvements
.venv/Scripts/python.exe main.py --logs logs/access.log --jar app.jar --sin-ia   # the team's plan
```

### `--habitual-traffic` — usual traffic

- **What it does:** the values of the path `{id}`s come only from requests that went well (2xx; a 404 to an account that does not exist is no longer repeated). It also computes, with the log as read, the duration of each request (p50 and p95), its share of 4xx and 5xx errors and the **hourly curve** (how many sessions were open in each slice of the log). The curve goes into the plan, **off**; the rest goes to a file next to the plan.
- **What `main.py` prints:** at the end, `Habitual traffic: <plan>.jmx.ai.json`.
- **What changes in the `.jmx`:** the `path_params` (2xx only) and, if the log has sessions, a `Flow Control Action` «STORM-IA: curva horaria» with a Groovy timer that only acts with `-Jcurva_horaria=1`.
- **Files:** `traffic_model/habitual.py`, `traffic_model/status_filter.py`, `traffic_model/payloads.py` (`only_2xx`), `jmx_generator/templates/hourly_curve.groovy`.

**The hourly curve.** Off unless JMeter is launched with `-Jcurva_horaria=1`, which is what the lab's `habitual` scenario does (any other value, or none: off, and the plan applies the usual constant load). When on:
- the whole log is compressed into `duration` (the test's duration), in equal slices;
- in each slice only as many threads work as sessions were open in the log, in proportion to the busiest slice, which has all the threads: **the peak is still `vusers`**;
- a thread whose turn it is not waits for the first slice in which it has a turn, or ends if it has none left; a session that has started is not cut;
- without `duration` (≤ 0) the curve does nothing.

Slices are counted **from the start of the test**, not from when each thread starts. With a ramp-up (`rampup`) similar to `duration`, the last threads start when the peak has already passed, and the real peak stays below `vusers`. **With the curve, use `-Jrampup=0` (or a short ramp-up).** Example:

```bash
jmeter -n -t plan.jmx -Jcurva_horaria=1 -Jrampup=0 -Jduration=300 -Jvusers=10
jmeter -n -t plan.jmx -q ../3-execution/k8s/escenarios/habitual.properties   # the curve with the lab's scenario (20 users, 15 min)
```

**The `<plan>.jmx.ai.json` file** (JMeter does not read it; it is for people and the lab):

| Key | What it is |
|---|---|
| `flag` | The option that created it: `--habitual-traffic` |
| `curve_property` | How the curve is turned on: `-Jcurva_horaria=1` (`null` if there is no curve) |
| `curve` | `start` (time of the first slice), `slice_seconds` (width of each slice in the log) and `values` (sessions open in each slice, 1 = the busiest). `null` if the log has no sessions |
| `reference_durations` | Per request (`"GET /api/accounts/{id}"`): `requests`, `p50_ms` and `p95_ms` of its duration |
| `error_rates` | Per request: `requests` and the share of `4xx` and `5xx` responses |

### `--visit-groups` — visit groups

- **What it does:** describes each session of the log with numbers (which requests it makes and how many, how many in total, the pause, the 4xx share and whether it creates something) and groups them with KMeans (scikit-learn), trying 2 to 8 groups and keeping the one with the best silhouette (fixed seed). Then it merges groups that navigate the same way and those with fewer than 10 sessions, and **only keeps the groups if they predict new sessions better** than a single chain (5-fold validation). With more than one group, it builds a Markov model for each (start, transitions, pauses and transitions per HTTP code with at least 20 cases).
- **What `main.py` prints:** `Visit groups: <n> (<sizes> sessions)` and, below, the group models; or `1 (<reason>); the plan is the chain's`, or `none (the log has no sessions)`.
- **What changes in the `.jmx`:** with more than one group, a `JSR223 PreProcessor` «Elegir grupo de visita» that, at the start of each session, picks a group according to its weight and puts its model in `stormModel`. With one group, or without sessions, the plan is the chain's.
- **Files:** `traffic_model/visit_groups.py`, `jmx_generator/templates/visit_group.groovy`.

### `--realistic-bodies` — realistic bodies

- **What it does:** the body model comes only from 2xx requests. With `--jar`, the requests that have no fields in the logs are built from the `.jar`'s DTO, with synthetic values that respect the standard Java validations (`@Email`, `@Size`, `@Min`/`@Max`…). From the log it learns three rules per request: **quantiles** of each number, **different fields** (e.g. source ≠ destination) and **unique fields** (texts that are not repeated). JMeter fixes each body with those rules right before sending it; if something fails, the body is left untouched.
- **What `main.py` prints:** `Realistic bodies: <n> requests with the body from the .jar's DTO.` (with `--jar`) and `Realistic bodies: rules in <n> requests (... with quantiles, ... with different fields, ... with unique fields).`
- **What changes in the `.jmx`:** the model's `bodies` and a `JSR223 PreProcessor` «STORM-IA: corregir el body», the first child of the session loop, with the rules inside.
- **Files:** `traffic_model/status_filter.py`, `traffic_model/dto_bodies.py`, `traffic_model/body_rules.py`, `jmx_generator/templates/body_fix.groovy`.

### `factor_pausa` and `factor_rapido`

JMeter properties used by the lab (`3-execution`) to scale the pauses between requests. The plan itself applies them (`next_request.groovy`), **always**, with or without the AI layer:
- `factor_pausa` (pause factor, default `1`): multiplies the pause between requests (the one observed in the logs or the `--default-pause` one). `0` = no pauses, each user pushes as hard as possible (`rotura` scenario).
- `usuarios_rapidos` (fast users, default `0`) and `factor_rapido` (fast factor, default `1`): threads numbered below `usuarios_rapidos` use `factor_rapido` instead of `factor_pausa` (the calibration in `dimensionar.sh`).

Without any of these properties, the pause is exactly as before. Example: `-Jfactor_pausa=0`.

### Tests

```bash
.venv/Scripts/python.exe -m pytest                                          # tests/ only (pytest.ini)
PYTHONHASHSEED=0 .venv/Scripts/python.exe -m pytest tests bench/tests       # + bench and negative test
```

- `pytest` only runs `tests/`. The bench tests and the negative test are in `bench/tests` and must be run with `PYTHONHASHSEED=0`.
- The tests with real JMeter (`tests/test_habitual_traffic.py`, `test_realistic_bodies.py`, `test_visit_groups.py`, `test_factor_pausa.py`) are skipped if there is no JMeter (`~/jmeter/apache-jmeter-5.6.3/bin/jmeter` or `JMETER_BIN`); some (e.g. `test_factor_pausa.py`, or the Groovy ones in `test_realistic_bodies.py`), also if there is no Java.
- The negative test compares 5 hashes of the `.jmx`, which **depend on the library versions**: they are noted in `MEASURED_WITH` (`bench/tests/test_negatiu.py`). With other versions it may fail without anything being wrong.

### The bench (`bench/`)

Measures with real JMeter whether an improvement changes the traffic: plan A (without the improvement) against plan B (with the improvement), in alternating runs, with a confidence interval.
- **Fidelity:** JMeter against the echo server (`bench/echo_server.py`, which is `tools/demo_server.py` and also records what it receives); what is received is compared with the log (requests, sequences, pauses, sessions, active threads).
- **Acceptance** (`--acceptance`): JMeter against the real bankapp; % of 2xx responses.

```bash
PYTHONHASHSEED=0 .venv/Scripts/python.exe -m bench --log samples/access_sample.log --runs 5 --out salida/ \
    --plan "--logs samples/access_sample.log --sin-ia" --vs "--logs samples/access_sample.log --sin-ia --realistic-bodies"
```

The summary is written to `<--out>/resum.md` (and `resum.json`); without `--out`, to a temporary folder. `python -m bench --help` lists all the options.

### AI layer limitations

- **`--realistic-bodies` with a `.jar` that has validations and no logs makes the plan worse:** it loses nested objects and writes dates in the wrong format. With logs (the normal case) it does not happen. That is why, without `--logs`, realistic bodies **are not on by default** (only if `--realistic-bodies` is requested).
- **With `samples/demo-bankapp.jar`**, `POST /api/users` sends an email that is not valid for the `develop` bankapp (the test DTO has no `@Email`).
- **`3-execution` only turns on the hourly curve with the `habitual` scenario** (`curva_horaria=1` and `rampup=0` in the file); the other scenarios do not turn it on. In distributed mode the `-J` properties do not reach the workers: it must be passed with `-G` or in the scenario file.
- **The `body_fix` rules go in a single Groovy literal**, which has a 65,535-byte limit: with very large rules the script would not compile.

---

## 8. Known limitations (TODO)

- **Correlation (done, simple version):** when a request creates something (`POST /api/users`, `POST /api/accounts`…) and the app answers with `{"id": ...}`, JMeter **records that id** and reuses it in the rest of the session: in the path `{id}`s of that resource (`/api/accounts/{id}/deposit`) and in the body's id fields (`userId`, `fromAccountId`; not `toAccountId`, because it is someone else's account). What relates to what is inferred from the paths (`traffic_model/correlation.py`). If the response has no `id`, everything works as before. Limitations: the id must be called `id` and be at the root of the JSON; unique values (emails) are still repeated.
- **The field names of the bodies in the example log are assumed**: they must be adjusted when the `java-app-mock` DTOs are ready.
- **Hourly profile:** by default the intensity is constant during the test. With usual traffic (on by default; turned off with `--no-habitual-traffic` or `--sin-ia`) the plan carries the log's hourly curve, off unless `-Jcurva_horaria=1` or the `habitual` scenario (section 7).
- **`scaling.py`**: virtual users = real peak of concurrent sessions (reproduces the worst moment in the log). For stress tests it is raised when launching JMeter with `-Jvusers`.
- **`jar_parser`**: see section 5 (pending decisions).
- **Kubernetes**: deploying JMeter is `3-execution`'s job; we need to agree with them how we hand over the `.jmx`.

---

## 9. How we work (git)

- Group branch: **`feature/processing`**. Never push to `develop` or `main` (they are reached with a Pull Request).
- Before starting and before each `push`: `git pull --rebase`.
- Before pushing: `.venv/Scripts/python.exe -m pytest` must pass completely.
