"""The bankapp from origin/develop (src/1-input/java-app-mock), ONLY to measure acceptance.

It is extracted with `git archive` to the temporary space (never to storm/ or the worktree), built once with the
Maven wrapper (the first time it downloads dependencies) and started again before each run: the
database is in-memory H2, and restarting it leaves it as at the start.
"""
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]   # src/2-processing
SOURCE = "src/1-input/java-app-mock"


def extract(workdir, ref="origin/develop"):
    """git archive <ref> src/1-input/java-app-mock -> workdir/bankapp; returns the directory and the commit."""
    workdir = Path(workdir)
    target = workdir / "bankapp"
    target.mkdir(parents=True, exist_ok=True)
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout.strip()
    commit = subprocess.run(["git", "rev-parse", ref], cwd=top, capture_output=True, text=True,
                            check=True).stdout.strip()
    tar = workdir / "bankapp.tar"
    # From the repo root: from a subdirectory, the git archive path is relative and finds nothing
    subprocess.run(["git", "archive", "--format=tar", "-o", str(tar), ref, SOURCE], cwd=top, check=True)
    subprocess.run(["tar", "-xf", str(tar), "-C", str(target), "--strip-components=3"], check=True)
    return target, commit


def build(directory):
    """./mvnw -DskipTests package; returns the .jar."""
    directory = Path(directory)
    (directory / "mvnw").chmod(0o755)
    subprocess.run(["./mvnw", "-q", "-DskipTests", "package"], cwd=directory, check=True)
    jars = sorted((directory / "target").glob("*.jar"))
    if not jars:
        raise RuntimeError(f"no .jar has been generated in {directory / 'target'}")
    return jars[0]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Bankapp:
    """A new instance of the bankapp: `with Bankapp(jar) as app: ... app.port`."""

    def __init__(self, jar, log, port=None, timeout=120):
        self.jar, self.log, self.port, self.timeout = Path(jar), Path(log), port or free_port(), timeout
        self.process = None

    def __enter__(self):
        self._out = open(self.log, "w", encoding="utf-8")
        self.process = subprocess.Popen(["java", "-jar", str(self.jar), f"--server.port={self.port}"],
                                        cwd=self.log.parent, stdout=self._out, stderr=subprocess.STDOUT)
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            if self.process.poll() is not None:
                raise RuntimeError(f"the bankapp stopped while starting (see {self.log})")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/actuator/health", timeout=2) as r:
                    if r.status == 200:
                        return self
            except OSError:
                time.sleep(1)
        self.__exit__()
        raise RuntimeError(f"the bankapp has not started in {self.timeout} s (see {self.log})")

    def __exit__(self, *exc):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self._out.close()
        return False
