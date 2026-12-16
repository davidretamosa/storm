"""Data and common helpers of the bench tests. They are run from src/2-processing: `pytest bench/tests`."""
import hashlib
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]   # src/2-processing

LOG = "samples/access_sample.log"
JAR = "samples/demo-bankapp.jar"
BANKAPP = "../1-input/java-app-mock/logs/bankapp.jsonl"   # the bankapp log

# The 5 inputs of the negative test: main.py arguments, with paths relative to src/2-processing.
# They carry --sin-ia: since Addenda 5 of D-8 the improvements are on by default, and the negative test
# compares the plan with all of them off (--sin-ia) with the team's.
INPUTS = {
    "logs": ["--logs", LOG, "--sin-ia"],
    "jar": ["--jar", JAR, "--sin-ia"],
    "logs+jar": ["--logs", LOG, "--jar", JAR, "--sin-ia"],
    "logs+jar+session": ["--logs", LOG, "--jar", JAR, "--session", "--session-users", "1,2,3", "--sin-ia"],
    "bankapp+session": ["--logs", BANKAPP, "--session", "--sin-ia"],
}


def generate(args, output):
    """`python main.py <args> --output <output>` in a subprocess with PYTHONHASHSEED=0 (markov.py goes through a
    set: without the seed fixed before starting the interpreter, the plan changes from one run to another)."""
    env = {**os.environ, "PYTHONHASHSEED": "0"}
    command = [sys.executable, "main.py", *args, "--output", str(output)]
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return Path(output)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
