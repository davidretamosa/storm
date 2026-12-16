#!/bin/sh
# Rebuilds the test .jar (a JDK is needed). From this folder: sh build.sh
# It compiles in a new temporary folder and deletes nothing: jar cf overwrites ../bodies_fixture.jar.
set -e
cd "$(dirname "$0")"
classes="$(mktemp -d "${TMPDIR:-/tmp}/bodies_fixture.XXXXXX")"
javac --release 17 -d "$classes" $(find src -name '*.java' | sort)
jar cf ../bodies_fixture.jar -C "$classes" .
echo "Hecho: ../bodies_fixture.jar (clases compiladas en $classes)"
