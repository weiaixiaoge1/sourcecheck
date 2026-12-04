#!/bin/sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
OUT=$(mktemp -d "${TMPDIR:-/tmp}/sourcecheck-lifecycle-XXXXXX")
trap 'rm -rf "$OUT"' EXIT HUP INT TERM
javac -encoding UTF-8 -source 8 -target 8 -d "$OUT" \
  "$ROOT/android/src/com/yg/sourcecheck/BatchQueue.java" \
  "$ROOT/android/src/com/yg/sourcecheck/WorkerModePolicy.java" \
  "$ROOT/android/src/com/yg/sourcecheck/WorkerLifecycle.java" \
  "$ROOT/android/src/com/yg/sourcecheck/MediaProgressPolicy.java" \
  "$ROOT/android/src/com/yg/sourcecheck/SourceImportPolicy.java" \
  "$ROOT/tests/BatchQueueTest.java" \
  "$ROOT/tests/WorkerModePolicyTest.java" \
  "$ROOT/tests/WorkerLifecycleTest.java" \
  "$ROOT/tests/MediaProgressPolicyTest.java" \
  "$ROOT/tests/SourceImportPolicyTest.java"
java -cp "$OUT" com.yg.sourcecheck.BatchQueueTest
java -cp "$OUT" com.yg.sourcecheck.WorkerModePolicyTest
java -cp "$OUT" com.yg.sourcecheck.WorkerLifecycleTest
java -cp "$OUT" com.yg.sourcecheck.MediaProgressPolicyTest
java -cp "$OUT" com.yg.sourcecheck.SourceImportPolicyTest
