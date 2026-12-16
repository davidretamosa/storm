# Processing demo guide (presentation to the company)

How to prepare and give the AI orchestrator demo. It takes **about 10 minutes** and **does not depend on any other group**: it uses the test data in `samples/` and a test server that acts as the "bank app".

> ⚠️ **Make it clear in the presentation:** the log, the `.jar` and the server are **test** ones. The real app (`1-input`) is not finished yet; when it is, the input files are swapped and the code is the same.

---

## 1. Preparation (do it before the day, only once)

### 1.1 Python and the project

```bash
cd src/2-processing
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
.venv/Scripts/python.exe -m pytest
```

All the tests must pass.

### 1.2 JMeter

1. Check that you have Java 17 or later: `java -version`.
2. Download **Apache JMeter 5.6.3** (*Binaries*, the `.zip`) from https://jmeter.apache.org/download_jmeter.cgi
3. Unzip it into a short path, for example `C:\jmeter\apache-jmeter-5.6.3`.
4. Check that it starts: double-click `C:\jmeter\apache-jmeter-5.6.3\bin\jmeter.bat`.

### 1.3 Full rehearsal

Run the whole demo (section 3) at least once the day before, **on the computer you are going to use**.

---

## 2. Checklist on the day of the demo

- [ ] `git pull --rebase` on `feature/processing`.
- [ ] Two terminals open in `src/2-processing` (Git Bash or PowerShell), with a large font.
- [ ] JMeter open (graphical interface), to show the plan.
- [ ] VS Code open with `samples/access_sample.log` and `traffic_model/markov.py`.
- [ ] Delete the `output/` folder to generate the plan live.
- [ ] Port 8080 free (no other app using it).

---

## 3. Demo script

### Step 1 — The problem (1 min, no computer)

> *"To know whether an application can cope, you have to test it with traffic similar to the real one. Writing those tests by hand is slow and they do not resemble how real users behave. Our orchestrator **learns from the logs** how users browse and **automatically generates** the JMeter plan."*

Show the diagram from the `README.md` (logs + `.jar` → model → `.jmx`).

### Step 2 — The input data (1 min)

Open `samples/access_sample.log` in VS Code and show 3 lines of the same session:

> *"Each line is a request to the bank app. This session looks at its profile, 6 seconds later at its account and at 17 it makes a transfer. We have 95 requests from 30 sessions; with the real app there will be thousands."*

Also mention the test `.jar`: *"We also read the application's compiled `.jar` to discover all its endpoints, without running it."*

### Step 3 — Generate the plan (2 min)

In terminal 1:

```bash
.venv/Scripts/python.exe main.py --logs samples/access_sample.log --jar samples/demo-bankapp.jar
```

Expected output and what to say about each line:

```
--- 1. READING ---
Logs: 95 requests, 30 sessions.                     ← "we have read the log"
.jar: 12 endpoints.                                 ← "the app has 12 endpoints"
  - Never used in the logs (will be tested a little, from the .jar): DELETE /api/accounts/{id}
                                                    ← "one nobody uses: thanks to the .jar it is tested too, a little"
--- 2. TRAFFIC MODELLING ---
12 states in the Markov chain; 3 virtual users.
                                                    ← "the model: what each user does after each step"
6 requests with path parameters; 5 with a JSON body.
                                                    ← "it also learns the ids and the data they send"
--- 3. SCENARIO GENERATION ---
Plan generated: output/generated_scenario.jmx      ← "and it generates the JMeter plan"
```

**The key point: logs and `.jar` combined.** Also generate the plan **with the `.jar` only** (a "dead" app, without logs):

```bash
.venv/Scripts/python.exe main.py --jar samples/demo-bankapp.jar
```

> *"It also works without logs: the `.jar` says which endpoints and which bodies exist, and the plan walks the whole API. When there are logs, the logs rule; the `.jar` only fills in what is missing."*

For the rest of the demo, generate the combined plan again (the command above with `--logs` and `--jar`).

If there is time, show the `pd.crosstab` line and the `mix` function in `markov.py`: *"crosstab counts which request follows which in the logs, and mix adds what the .jar contributes and turns it into probabilities: that is the Markov chain"*. For example: after viewing an account, 32 % look at the movements, 25 % deposit, 21 % withdraw money, 18 % transfer and 4 % leave.

### Step 4 — The plan in JMeter (2 min)

In JMeter: *File → Open* → `output/generated_scenario.jmx`. Expand the tree:

```
STORM - generated plan
├── Target server                ← which server it hits (configurable)
└── Virtual users
    ├── New session              ← picks how each visit starts
    └── While the session goes on
        ├── Observed pause       ← waits as long as real users wait
        ├── Pick next request    ← "rolls the die" with the learned probabilities
        └── Current request      ← the API's 11 requests
```

> *"It is not a fixed list of requests: each virtual user decides at every moment what to do, with the learned probabilities. That way each session is different, as in reality."*

### Step 5 — Run it live (3 min)

**Terminal 2** — the test server (acts as the bank app and stops by itself after 70 s):

```bash
.venv/Scripts/python.exe tools/demo_server.py --logs samples/access_sample.log --jar samples/demo-bankapp.jar --stop-after 70
```

**Terminal 1** — JMeter without GUI, 10 users for 60 seconds (replace `C:\jmeter\...` with your path):

```bash
C:\jmeter\apache-jmeter-5.6.3\bin\jmeter.bat -n -t output/generated_scenario.jmx -Jvusers=10 -Jrampup=5 -Jduration=60
```

In terminal 2 you can see the requests arriving live (the values change on each run):

```
[   5.1s] #1    POST   /api/users                       {"name": "Laura Martí", "email": "laura.7@mail.com"}
[   5.1s] #2    GET    /api/users/2
[   5.5s] #5    GET    /api/accounts/4
[  13.6s] #11   POST   /api/accounts/4/deposit          {"amount": 289.24}
```

> *"Notice: users wait between requests, the ids are of accounts that exist and the amounts are realistic."*

After 70 s the server stops and shows **the key result**:

```
SUMMARY: 66 requests received from JMeter
Request                                           % in the log   % received
GET /api/accounts/{id}                                  29.5%        30.3%
GET /api/accounts/{id}/transactions                     14.7%        13.6%
GET /api/users/{id}                                     21.1%        25.8%
...
```

> *"The traffic JMeter generates has the same proportions as the real traffic in the log (the `DELETE`, which nobody uses, appears very rarely: the `.jar` adds it). With more users and more time, they get even closer."*

### Step 6 — Next steps (1 min)

- Connect it to the real app in `1-input` and to the Kubernetes lab in `3-execution`.
- The pending decisions in `GUIA.md` (section 6): use the `.jar` to also test the endpoints nobody uses, simulate load peaks, several scenarios (normal, peak, stress)…

---

## 4. If something fails (plan B)

| Problem | Solution |
|---|---|
| `main.py: error: unrecognized arguments: --jar` | You do not have the latest version: `git pull --rebase` |
| `ModuleNotFoundError: No module named 'pandas'` | It needs installing: `.venv/Scripts/python.exe -m pip install -r requirements.txt` |
| The server says port 8080 is in use | Use another one: `tools/demo_server.py --port 8090` and in JMeter add `-Jport=8090` |
| `jmeter.bat` is not found | Check the path where you unzipped JMeter |
| JMeter does not start (Java error) | It needs Java 17 or later: `java -version` |
| No time / JMeter fails live | Skip step 5: show the plan in JMeter (step 4) and explain the result with the table in this guide |

---

## 5. Questions you may be asked

| Question | Answer |
|---|---|
| *Where is the AI?* | The model is **learned from the data**: a Markov chain of the navigation, plus distributions of pauses and data. There are no hand-written rules. (See decision D8 in `GUIA.md` for ML improvements.) |
| *What happens with endpoints nobody uses?* | The `jar_parser` discovers them and they are tested a little: the `.jar` contributes a few "made-up observations" to the Markov chain. |
| *What if the app has no logs?* | The plan is generated with the `.jar` only: it walks all the endpoints, with bodies from the DTOs and 1–3 s pauses. |
| *Does it work with real logs?* | Yes, with the JSON format agreed with the input group. Only the input file needs to change. |
| *How much load can it generate?* | Whatever is configured: `-Jvusers=...` and `-Jduration=...`. On Kubernetes it is spread across several JMeter instances (execution group). |
| *Why Markov and not a fixed list of requests?* | A fixed list always repeats the same thing. With Markov each session is different, but together they respect the real proportions (which the step 5 summary shows). |
| *Are the pauses real?* | Yes: 20 values of the pause distribution of each transition are stored and JMeter picks one at random. |
