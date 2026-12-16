"""Test bench: the scale to weigh each improvement (A without the improvement, B with it, on the same log).

- echo_server.py: the team's test server (tools/demo_server.py, unmodified) that, in addition,
  writes the received traffic in the project's log format (it is read back with parse_logs);
- jmeter.py:      launches JMeter in -n mode and reads its .jtl;
- jmx.py:         the helpers to read and write the .jmx (to instrument a copy of it);
- metrics.py:     fidelity (original log against generated traffic) and acceptance (% of 2xx);
- bankapp.py:     the bankapp from origin/develop, extracted with git archive to the temporary space;
- run.py:         R runs (paired if two plans are compared) with a confidence interval.

The plans are made with main.py. The metrics need scipy, which is in requirements.txt
(pip install -r requirements.txt).

Usage, from src/2-processing: python -m bench --help
"""
