#!/bin/bash
#
# Builds target/void-generator-<version>-uber.jar, used by ../void-related/doit-sibils.sh
#
# Source: a copy of https://github.com/sib-swiss/void-generator (version 0.9) with the
# QLever group-by fix of ../void-related/void-generator-qlever-group-by-fix.patch.
# The jar isn't stored in git: run this once on each machine, and after changing the source.
#
# usage: build.sh [--with-tests]
# needs Maven and a JDK 17 or newer (pom.xml: <release>17</release>). JAVA_HOME is used
# when it is a JDK >= 17, otherwise the newest JDK >= 17 found in /usr/lib/jvm.
# On RHEL, mvn otherwise takes JAVA_HOME from /etc/java/maven.conf (Java 11 on lin-202).

set -e
cd "$(dirname "$0")"

jdk_major() {   # major version of the JDK in $1, empty if it isn't a JDK
  [ -x "$1/bin/javac" ] || return 0
  "$1/bin/javac" -version 2>&1 | sed -E 's/^javac ([0-9]+).*/\1/'
}

if [ -n "$JAVA_HOME" ] && (( $(jdk_major "$JAVA_HOME" || echo 0) >= 17 )); then
  jdk="$JAVA_HOME"
else
  jdk=""
  for d in /usr/lib/jvm/java-*-openjdk /usr/lib/jvm/jdk-* /usr/lib/jvm/java-*; do
    v=$(jdk_major "$d")
    if [ -n "$v" ] && (( v >= 17 )) && { [ -z "$jdk" ] || (( v > $(jdk_major "$jdk") )); }; then jdk="$d"; fi
  done
fi
if [ -z "$jdk" ]; then
  echo "ERROR: no JDK 17 or newer found, install one (dnf install java-17-openjdk-devel) or set JAVA_HOME" >&2
  exit 1
fi
if ! command -v mvn > /dev/null; then
  echo "ERROR: mvn not found (dnf install maven)" >&2
  exit 1
fi

echo "JDK: $jdk ($(jdk_major "$jdk"))"
tests="-DskipTests"
if [ "$1" == "--with-tests" ]; then tests=""; fi
JAVA_HOME="$jdk" mvn -q -B $tests package

jar=$(ls target/void-generator-*-uber.jar)
echo "built $jar"
