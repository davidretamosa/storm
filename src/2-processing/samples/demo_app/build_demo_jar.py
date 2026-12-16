"""TESTS ONLY: compiles the test app (demo_app/src) and generates samples/demo-bankapp.jar.

The .jar is already in the repo; this script is only needed if the Java code of demo_app changes.
It needs the JDK (javac) and internet the first time (it downloads the Spring annotations from Maven Central).

Usage (from src/2-processing):
    python samples/demo_app/build_demo_jar.py
"""
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).parent
SOURCES = HERE / "src"
LIBS = HERE / ".libs"  # ignored by git
OUTPUT = HERE.parent / "demo-bankapp.jar"

# They are only needed to compile the annotations (@RestController, @GetMapping...)
SPRING_VERSION = "6.2.0"
SPRING_JARS = ["spring-web", "spring-context", "spring-core"]
MAVEN_URL = "https://repo1.maven.org/maven2/org/springframework/{name}/{version}/{name}-{version}.jar"


def download_spring():
    LIBS.mkdir(exist_ok=True)
    jars = []
    for name in SPRING_JARS:
        jar = LIBS / f"{name}-{SPRING_VERSION}.jar"
        if not jar.exists():
            print(f"Downloading {jar.name}...")
            urllib.request.urlretrieve(MAVEN_URL.format(name=name, version=SPRING_VERSION), jar)
        jars.append(jar)
    return jars


def main():
    jars = download_spring()
    java_files = sorted(str(p) for p in SOURCES.rglob("*.java"))

    with tempfile.TemporaryDirectory() as build:
        classpath = ";".join(str(j) for j in jars)  # ';' on Windows
        subprocess.run(["javac", "--release", "17", "-cp", classpath, "-d", build, *java_files], check=True)

        # Same structure as the Spring Boot .jar: the classes go in BOOT-INF/classes/
        with zipfile.ZipFile(OUTPUT, "w", zipfile.ZIP_DEFLATED) as jar:
            jar.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\nCreated-By: STORM demo_app\n")
            for class_file in sorted(Path(build).rglob("*.class")):
                jar.write(class_file, "BOOT-INF/classes/" + class_file.relative_to(build).as_posix())

    print(f"Generated {OUTPUT}")


if __name__ == "__main__":
    main()
