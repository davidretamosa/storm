# bankapp_vall_pic_3h.jsonl

Reference log for the AI layer benchmark (task T-BASE). It was written by the real bankapp, with traffic from
the unmodified simulator. (`vall_pic` = valley, peak: the load shape.)

| | |
|---|---|
| File | `bankapp_vall_pic_3h.jsonl`, 12,811 lines, SHA-256 `76b7ecd7949d5ba8423644be27d4d7ed2009084f0b4284be62091198899c3a2c` |
| Bankapp | `src/1-input/java-app-mock` on develop `f0bcad352d540494e387181e3863282ae6dff40b`, built with the Maven wrapper (Java 21.0.2) |
| Simulator | `src/3-execution/simulador/simulador.py` at `51a9324834a8ef17b52704237bed0f9c560e712d`, without any change (SHA-256 `c17042f0…9a47e`, the same as the commit's) |
| Start | 2026-10-28 19:23:47 UTC (bankapp ready and simulator A started) |
| End | 2026-10-28 22:24:03 UTC (both simulators finished) |
| First / last request | 19:23:56.59 UTC / 22:23:48.94 UTC |

## Load: valley, peak, valley

Two copies of the simulator against the same bankapp:

| Copy | From | `CLIENTES` (clients) | `MINUTOS` (minutes) | Requests |
|---|---|---|---|---|
| A | minute 0 (19:23:47) | 3 | 180 | 7,704 |
| B | minute 60 (20:23:47) | 6 | 60 | 5,107 |

First hour 3 clients, second hour 9, third hour 3: about 425 requests every 10 minutes in the valleys and about
1,280 at the peak. The two copies add up exactly to the lines of the log.

## Command

The bankapp is started with `java -jar bankapp-0.0.1-SNAPSHOT.jar --server.port=<free port>` from an empty folder
(it writes `logs/bankapp.jsonl` there). No health request: it waits for the `Started` line in the output, so that
the log only has simulator traffic. Each copy of the simulator:

```
BANKAPP=http://127.0.0.1:<port> CLIENTES=<n> MINUTOS=<m> python -I simulador.py
```

It was all launched by a workshop script with `caffeinate -dims`, with the Mac plugged in. A heartbeat every 5 s
checks that the Mac did not go to sleep: the biggest gap between heartbeats was 5.1 s, and `pmset -g log` shows
no sleep during the run. (A first attempt with the Mac on battery went to sleep and was discarded.)

## Checks

- `parse_logs` reads it whole: 12,811 of 12,811 lines.
- `hourly_js` is numeric (4 hourly slices); against the same traffic spread flat it gives 0.17.
- Codes: 200, 201 and 204; no errors.
- The lines are not fully in time order: 3 lines have a time earlier than the previous line's, and there are
  3 repeated times. `parse_logs` sorts them; whoever reads the file on their own must do the same.
- No personal data: user sign-ups come with `body` `{}`, and the only texts are the simulator's fixed concepts
  (`Nómina`, `Cena`…). No real email, name or identifier.

## Known problems (measured on 2026-11-17)

The log **is not edited or filtered**: it is only documented here. Each figure was measured again on 2026-11-17
on this file and the code at `f4a299f` (commands from `src/2-processing`). The replay figures come from the
baseline below: from the 10 acceptance `.jtl` files (`$OUT/exec_*/*/acceptacio/acceptacio.jtl`) and from the logs
the bankapp writes on each run (`$OUT/exec_*/*/acceptacio/logs/bankapp.jsonl`). `$OUT` is the bench's `--out`
folder. The response codes of all the replayed requests:

```
python -c "import sys,glob,pandas as p;d=p.concat(p.read_csv(f) for f in glob.glob(sys.argv[1]+'/exec_*/*/acceptacio/acceptacio.jtl'));print(d.groupby(['label','responseCode']).size().to_string())" "$OUT"
```

The cause of the 400s and the 404s, in the bankapp logs of the same runs:

```
python -c "import sys,glob,json,re,collections as c;r=[json.loads(l) for f in glob.glob(sys.argv[1]+'/exec_*/*/acceptacio/logs/bankapp.jsonl') for l in open(f)];t=[x for x in r if x['method']=='POST' and x['endpoint']=='/api/transfers'];print('transfers (status, source=destination):',c.Counter((x['status'],x['body']['fromAccountId']==x['body']['toAccountId']) for x in t));print('404 (id>=100):',c.Counter(int(re.findall(r'/(\d+)',x['path'])[0])>=100 for x in r if x['status']==404))" "$OUT"
```

It gives `{(200, False): 558, (400, True): 264}` for the transfers and `{True: 172}` for the 404s.

1. **Sign-ups come with `body {}`.** 241 `POST /api/users` and 241 `POST /api/accounts`, all 201 and all with
   `body {}`.
   - The bankapp did receive the body: `requestSizeBytes` from 56 to 76 for users and 36 for accounts.
   - The bankapp's log filter only lets through `amount`, `concept`, `accountId`, `receptorID`,
     `fromAccountId` and `toAccountId` (`RequestLoggingFilter.java:38-45` on `origin/develop`). That is why
     `name`, `email`, `iban` and `userId` are lost.
   - When they are replayed, they fail: **378 of 378 `POST /api/users` and 351 of 351 `POST /api/accounts` give 400**.
   - It is T-3's job.

   ```
   python -c "import json,collections as c;r=[json.loads(l) for l in open('bench/data/bankapp_vall_pic_3h.jsonl')];[print(k,len(s),c.Counter(x['status'] for x in s),c.Counter(json.dumps(x['body']) for x in s),min(x['requestSizeBytes'] for x in s),max(x['requestSizeBytes'] for x in s)) for k in ('/api/users','/api/accounts') for s in [[x for x in r if x['method']=='POST' and x['endpoint']==k]]]"
   git show origin/develop:src/1-input/java-app-mock/src/main/java/com/pae/bankapp/logging/RequestLoggingFilter.java | sed -n 38,45p
   ```
2. **The transfers' 400s are not in the log.** The 540 `POST /api/transfers` are 200, and none has
   source = destination.
   - When they are replayed, **264 of 822 give 400 (32.1 %)**.
   - **All 264 have source = destination, and none of the 558 that give 200 does** (bankapp logs, command
     above).
   - Why it happens: the body model picks each field separately (`field_model`, `traffic_model/payloads.py:170-189`
     at `f4a299f`; line 173, which used to be quoted, is from the old branch). With the log's frequencies,
     P(source = destination) = Σ p_source · p_destination = 0.333. The bankapp rejects source = destination.
   - Maria's correlation (`markov_common.groovy:198-210`) would replace `fromAccountId` with the account created
     in the same visit, but against the bankapp account sign-ups fail (point 1) and none is created.
   - It is T-3's job.

   ```
   python -c "import json,collections as c;r=[json.loads(l) for l in open('bench/data/bankapp_vall_pic_3h.jsonl')];t=[x for x in r if x['method']=='POST' and x['endpoint']=='/api/transfers'];print(len(t),c.Counter(x['status'] for x in t),sum(x['body']['fromAccountId']==x['body']['toAccountId'] for x in t))"
   python -c "from log_parser.parser import parse_logs;from traffic_model.payloads import build_body_models;b=build_body_models(parse_logs('bench/data/bankapp_vall_pic_3h.jsonl'),None)['POST /api/transfers'];f=dict(b['fromAccountId']['values']);t=dict(b['toAccountId']['values']);print(round(sum(f[k]*t.get(k,0) for k in f),3))"
   ```
3. **3 out-of-order lines:** 456 (0.031 ms), 5460 (0.613 ms) and 6662 (0.003 ms), all by less than 1 ms.
   `parse_logs` already sorts them (`log_parser/parser.py:135`).

   ```
   python -c "import json;from datetime import datetime as d;t=[d.fromisoformat(json.loads(l)['timestamp']) for l in open('bench/data/bankapp_vall_pic_3h.jsonl')];[print(i+1,(t[i-1]-t[i]).total_seconds()*1000,'ms') for i in range(1,len(t)) if t[i]<t[i-1]]"
   ```
4. **`meta.json` gives the wrong end for copy B** (22:24:03; in fact, 21:24:15 UTC; see the annex).
   - It is not in the repo, and the bench does not read it.
   - The `meta.json` is no longer on the machine and could not be opened again. It can be seen in the log: the
     requests per minute drop from 124 (21:23) to 51 (21:24) and stay in the valley until the end. This matches
     21:24:15 and not 22:24:03, but it does not pin down the second.

   ```
   python -c "import json,collections as c;n=c.Counter(json.loads(l)['timestamp'][11:19] for l in open('bench/data/bankapp_vall_pic_3h.jsonl'));print([(m,sum(v for k,v in n.items() if k.startswith(m))) for m in ('21:22','21:23','21:24','21:25')])"
   ```
5. **Ids ≥ 100 are the simulator's sign-ups** and do not exist in a fresh bankapp.
   - `data.sql` (`origin/develop`) creates users and accounts 1–3, and the auto-increments start at 100.
   - In the log's paths (without the session ones) there are 482 ids ≥ 100, out of 5,899.
   - When replayed, 404s appear: 86 on `GET /api/accounts/{id}` (1.9 %) and 86 on
     `POST /api/accounts/{id}/deposit` (9.0 %). **All 172 are on ids ≥ 100** (bankapp logs, command
     above). In the path model (`build_path_params`), the probability of an id ≥ 100 is 1.6 % and 10.1 %.

   ```
   python -c "import json,re,collections as c;n=c.Counter(('>=100' if int(m)>=100 else m) for l in open('bench/data/bankapp_vall_pic_3h.jsonl') for x in [json.loads(l)] if not x['endpoint'].startswith('/api/sessions') for m in re.findall(r'/(\d+)(?=/|$)',x['path']));print(n)"
   git show origin/develop:src/1-input/java-app-mock/src/main/resources/data.sql
   ```

## Baseline on `f4a299f`

> ⚠️ **Measured at night, under load**: while it was running, the same machine was running the bench's negative
> control (another whole bench) and, for a while, the verifier with the bench tests (short JMeter). The lead will
> run it again with the Mac idle. The timing figures (pauses and durations) are the ones most likely to have
> suffered.

- **Date:** 2026-11-17, from 02:35:39 to 04:19:50 UTC.
- **Code:** the chain at `f4a299f` (`feature/processing-ia2`); the bench at `bc3f2c7`. The next commit,
  `89b145c`, only changes the name of the bench's `HeaderManager` and how `--bankapp-jar` is resolved, and does
  not change the requests.
- **Bankapp:** `origin/develop` at `517ea3ab0b0eaafd46fe7cc5d0154722ad6309fd`, built with `--bankapp-build`.
- **Environment:** Python 3.15.1, numpy 2.5.5, pandas 3.1.1, scipy 1.18.1, jinja2 3.1.6; JMeter 5.6.3; Java 21.0.2.
- **Plan (A = B):** sha256 `1b72f6373e5dab930d518dc44e286129f7c13274ec1861016c3edfd58af2ee60`.
- **Command**, from `src/2-processing`:

  ```
  python -m bench --log bench/data/bankapp_vall_pic_3h.jsonl \
    --plan "--logs bench/data/bankapp_vall_pic_3h.jsonl --session --session-users 1,2,3" \
    --vs   "--logs bench/data/bankapp_vall_pic_3h.jsonl --session --session-users 1,2,3" \
    --runs 5 --acceptance --bankapp-build --out <folder outside the repo>
  ```

Mean [95 % confidence interval] of 5 paired runs. Distances: 0 = identical to the log.

| metric | A | B | difference B − A |
|---|---|---|---|
| endpoint_js | 0.03177 [0.01988, 0.04367] | 0.02834 [0.01854, 0.03813] | -0.003434 [-0.01531, 0.008445] |
| hourly_js | 0.149 [0.1288, 0.1692] | 0.1548 [0.1408, 0.1688] | 0.005798 [-0.02723, 0.03882] |
| sequence_js | 0.05441 [0.04316, 0.06566] | 0.05012 [0.04005, 0.06019] | -0.004294 [-0.0185, 0.009908] |
| pauses_wasserstein_s | 0.1691 [0.06652, 0.2718] | 0.1704 [0.07527, 0.2656] | 0.001307 [-0.1828, 0.1854] |
| pauses_ks | 0.05415 [0.04485, 0.06346] | 0.05177 [0.04081, 0.06274] | -0.002379 [-0.0187, 0.01394] |
| session_length_wasserstein | 0.4732 [0.4228, 0.5235] | 0.5002 [0.4411, 0.5593] | 0.02705 [-0.04126, 0.09536] |
| session_length_ks | 0.2338 [0.1988, 0.2687] | 0.2487 [0.2228, 0.2747] | 0.01494 [-0.03365, 0.06354] |
| session_duration_wasserstein_s | 1.007 [0.7191, 1.296] | 1.033 [0.7936, 1.272] | 0.02519 [-0.4735, 0.5238] |
| session_duration_median_generated_s | 2.839 [2.6, 3.078] | 2.731 [2.429, 3.033] | -0.1078 [-0.5815, 0.3659] |
| sessions_generated | 423.2 [392.3, 454.1] | 434.4 [420.6, 448.2] | 11.2 [-28.76, 51.16] |
| requests_generated | 994 [937.3, 1051] | 1009 [975.6, 1042] | 14.6 [-74.01, 103.2] |
| concurrent_sessions_generated_mean | 6.361 [6.359, 6.364] | 6.366 [6.34, 6.391] | 0.004183 [-0.02033, 0.0287] |
| active_threads_mean | 6.698 [6.679, 6.718] | 6.732 [6.686, 6.778] | 0.03338 [-0.02468, 0.09145] |
| active_threads_peak | 7 [7, 7] | 7 [7, 7] | 0 [0, 0] |
| acceptance_pct_2xx | 91.87 [90.72, 93.02] | 91.9 [90.86, 92.94] | 0.02654 [-0.6697, 0.7228] |

**Positive control:** A and B are the same plan, and the interval of the difference includes 0 for every metric.

**Bench negative control** (Addendum 1 of the task): the same A, and B = A + `--max-steps 2` (sha256
`f046e7b2e1f9b3831b579cd4c7ad2142ab0c5bdc1b7bce39094619181bdbdc65`); 5 runs, fidelity only, from 02:36:01
to 03:27:39 UTC, at the same time as the baseline. B − A falls outside the interval for session length and
duration, and not for pauses:

| metric | difference B − A |
|---|---|
| session_length_wasserstein | 0.2253 [0.164, 0.2865] |
| session_length_ks | 0.3928 [0.3712, 0.4144] |
| session_duration_wasserstein_s | 1.283 [0.9737, 1.592] |
| session_duration_median_generated_s | -1.192 [-1.445, -0.9398] |
| pauses_wasserstein_s | -0.0006241 [-0.09518, 0.09394] |

(`--default-pause 0-0`, which the task originally said, does not change the plan with this log: all the
transitions already have learned pauses, `traffic_model/think_time.py:84-95`, and the two `.jmx` come out identical.)

**Two measurements with real JMeter**, which are noted down and not fixed:
- **`X-Storm-Bench` reaches the echo server** with Maria's `request_headers.groovy` in the plan: 14,301 of
  14,301 lines of the baseline's 10 `rebut.jsonl` carry `sessionId` = `<thread>-<iteration>`, different
  from the app's `X-Session-Id` (in the negative control, 19,001 of 19,001):

  ```
  python -c "import sys,glob,json,re;f=glob.glob(sys.argv[1]+'/exec_*/*/fidelitat/rebut.jsonl');r=[json.loads(l) for x in f for l in open(x)];print(sum(bool(x['sessionId'] and re.fullmatch(r'\d+-\d+',x['sessionId']) and x['sessionId']!=x['appSessionId']) for x in r),'of',len(r))" "$OUT"
  ```
- **Real duration of each run** with `duration` 300 (from «Starting standalone test» to «Tidying up» in
  `jmeter.out`): from 302.7 to 309.8 s in the baseline's 20 runs, and from 302.5 to 309.0 s in the negative
  control's 10.

  ```
  python -c "import sys,glob,re;d=[(int(re.search(r'Tidying up \.\.\. +@ .*\((\d+)\)',t).group(1))-int(re.search(r'Starting standalone test @ .*\((\d+)\)',t).group(1)))/1000 for f in glob.glob(sys.argv[1]+'/exec_*/*/*/jmeter.out') for t in [open(f).read()]];print(len(d),min(d),max(d))" "$OUT"
  ```

  The last sample of each `.jtl` ends between 298.4 and 299.8 s (command below); JMeter takes 3 to 10 s more
  to close. The longest pause in the model is 10.041 s. It is consistent with threads waiting inside the pause's
  `Thread.sleep` (`next_request.groovy:40`) when `duration` ends, but **it is an inference**: no run without that
  `sleep` was made to compare.

  ```
  python -c "import sys,glob,pandas as p;[print(f.split('/exec_')[1],round((x.timeStamp.max()+x.elapsed.max()-x.timeStamp.min())/1000,1)) for f in sorted(glob.glob(sys.argv[1]+'/exec_*/*/*/*.jtl')) for x in [p.read_csv(f)]]" "$OUT"
  python -c "from log_parser.parser import parse_logs;from traffic_model.think_time import build_think_times;from traffic_model.session import remove_session_requests;d,_=remove_session_requests(parse_logs('bench/data/bankapp_vall_pic_3h.jsonl'),None,'/api/sessions');print(max(v for a in build_think_times(d).values() for l in a.values() for v in l)/1000,'s')"
  ```

## Annex: the launcher, as it ran

So the log can be made again from the repo (`python -I llancador.py`, with `JAR` and `SIM` pointing to the jar from `f0bcad3` and the simulator from `51a9324`). One of its bugs, which does not affect the log: in `meta.json` it records the end of each simulator when **A** finishes, because it waits for them in order; that is why it says B finished at 22:24:03. In fact B finished at 21:24:15 UTC (time of the last change to its `sim_B.out`). (Comments and messages translated to English; the code is unchanged.)

```python
"""T-BASE reference log: develop bankapp (f0bcad3) + unmodified simulator from 51a9324.

Valley-peak-valley in 3 h (agreed with Bernat on 2026-10-27):
  - copy A: CLIENTES=3, MINUTOS=180, from minute 0;
  - copy B: CLIENTES=6, MINUTOS=60, from minute 60.
No health request is made: it waits for the bankapp's "Started" line, so that the log only has
simulator traffic.

First attempt (12:01 UTC) invalid: the Mac went to sleep and time.sleep does not count the time asleep. Now
the wait goes by the wall clock, and a heartbeat every 5 s (heartbeat.txt) reveals any sleep.
"""
import threading
import json
import os
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

S = Path(__file__).resolve().parent
JAR = S / "ref/bankapp/target/bankapp-0.0.1-SNAPSHOT.jar"
SIM = S / "simulador.py"
RUN = S / "run3h_b"
COPIES = [("A", 0, 3, 180), ("B", 60, 6, 60)]   # (name, start minute, CLIENTES, MINUTOS)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def note(meta, key, value):
    meta[key] = value
    (RUN / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"{now()} {key} = {value}", flush=True)


def heartbeat(stop):
    """One line every 5 s with the wall-clock time; a big gap means the Mac went to sleep."""
    with open(RUN / "heartbeat.txt", "w", encoding="utf-8") as beats:
        while not stop.is_set():
            beats.write(f"{time.time():.1f}\n")
            beats.flush()
            stop.wait(5)


def main():
    RUN.mkdir()
    meta = {}
    stop = threading.Event()
    threading.Thread(target=heartbeat, args=(stop,), daemon=True).start()
    port = free_port()
    out = open(RUN / "app.out", "w", encoding="utf-8")
    app = subprocess.Popen(["java", "-jar", str(JAR), f"--server.port={port}"], cwd=RUN, stdout=out,
                           stderr=subprocess.STDOUT)
    deadline = time.time() + 180
    while "Started " not in (RUN / "app.out").read_text(encoding="utf-8", errors="replace"):
        if app.poll() is not None or time.time() > deadline:
            sys.exit("the bankapp did not start (see app.out)")
        time.sleep(1)
    note(meta, "bankapp_port", port)
    note(meta, "bankapp_started", now())

    t0 = time.time()
    running = []
    for name, start_min, clients, minutes in COPIES:
        while time.time() < t0 + start_min * 60:   # by the wall clock, not by a single long time.sleep
            time.sleep(1)
        env = {**os.environ, "BANKAPP": f"http://127.0.0.1:{port}", "CLIENTES": str(clients),
               "MINUTOS": str(minutes)}
        log = open(RUN / f"sim_{name}.out", "w", encoding="utf-8")
        running.append((name, subprocess.Popen([sys.executable, "-I", str(SIM)], env=env, stdout=log,
                                               stderr=subprocess.STDOUT)))
        note(meta, f"sim_{name}", {"start": now(), "CLIENTES": clients, "MINUTOS": minutes})

    for name, process in running:
        process.wait()
        note(meta, f"sim_{name}_end", {"end": now(), "returncode": process.returncode})

    app.terminate()
    app.wait(timeout=60)
    note(meta, "bankapp_stopped", now())
    stop.set()
    beats = [float(x) for x in (RUN / "heartbeat.txt").read_text().split()]
    note(meta, "heartbeat_max_gap_s", round(max(b - a for a, b in zip(beats, beats[1:])), 1))


if __name__ == "__main__":
    main()
```
