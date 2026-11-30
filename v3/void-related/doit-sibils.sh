#!/bin/bash
#
# Generates the VoID description of the SIBiLS data with ../void-generator
# (build its jar first with ../void-generator/build.sh)
#
# usage: doit-sibils.sh OUTPUT_FILE
#   OUTPUT_FILE  the VoID file to write, e.g. ../out/void/void-sibils.ttl
# environment:
#   QLEVER_URL   the QLever server to describe, default http://localhost:7019;
#                rdfbuilder.py sets it to the build server
#   JAVA_HOME    optional, a Java 17 or newer to run the jar with

set -e

if [ -z "$1" ]; then
  echo "usage: $0 OUTPUT_FILE" >&2
  exit 1
fi
mkdir -p "$(dirname "$1")"
output="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"

cd "$(dirname "$0")"

jar=$(ls ../void-generator/target/void-generator-*-uber.jar 2>/dev/null | tail -1)
if [ -z "$jar" ]; then
  echo "ERROR: no VoID generator jar, run ../void-generator/build.sh first" >&2
  exit 1
fi

java="${JAVA_HOME:+$JAVA_HOME/bin/}java"
java_major=$("$java" -version 2>&1 | sed -nE '1s/.*version "([0-9]+).*/\1/p')
if (( ${java_major:-0} < 17 )); then
  echo "ERROR: the VoID generator needs Java 17 or newer, $java is version ${java_major:-unknown}" >&2
  exit 1
fi

# the generator's group by queries need --optimize-for=Qlever,
# a lower concurrency keeps them from competing for memory
"$java" -jar "$jar" \
    -r "${QLEVER_URL:-http://localhost:7019}" \
    --optimize-for=Qlever \
    --max-concurrency=2 \
    -s "$output" \
    -i "http://localhost/sparql/.well-known/void"
