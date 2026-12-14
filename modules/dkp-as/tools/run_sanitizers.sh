#!/usr/bin/env bash
# tools/run_sanitizers.sh — build & run the RT/lifecycle/ABI tests under ASan,
# UBSan and TSan SEPARATELY (DEV-005 §2.1, AS5-03). The instrumented --wrap
# build is incompatible with ASan/TSan (both replace malloc), so these builds
# use the NON-instrumented engine; the graph_swap_rt oracle's alloc/free/lock
# counters are therefore expected to read 0 here (instrumentation off) — the
# meaningful signal under sanitizers is absence of memory/race errors.
set -uo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
NATIVE="$ROOT/native"
CXX="${CXX:-g++}"
SRCS="$NATIVE/core/engine.cpp $NATIVE/core/graph.cpp $NATIVE/core/rt_guard.cpp \
$NATIVE/dsp/oscillator.cpp $NATIVE/dsp/gain.cpp $NATIVE/dsp/delay.cpp \
$NATIVE/dsp/filter.cpp $NATIVE/dsp/mixer.cpp $NATIVE/midi/scheduler.cpp \
$NATIVE/devices/null_backend.cpp $NATIVE/ipc/wav_writer.cpp"
INC="-I$NATIVE/include -pthread"
RESULTS="$ROOT/evidence/sanitizers"
mkdir -p "$RESULTS"
SUMMARY="$RESULTS/summary.txt"
: > "$SUMMARY"

run_one() {  # $1=sanitizer_label  $2=flags  $3=test_src  $4=test_name
  local label="$1" flags="$2" tsrc="$3" tname="$4"
  local out="$RESULTS/${label}_${tname}.log"
  echo "[$label] building $tname ..." | tee -a "$SUMMARY"
  if ! $CXX -std=c++20 -O1 -g $flags $INC $tsrc $SRCS -o "$RESULTS/${tname}_${label}" >"$out" 2>&1; then
    echo "[$label] $tname BUILD FAIL" | tee -a "$SUMMARY"; return 1
  fi
  echo "[$label] running $tname ..." | tee -a "$SUMMARY"
  if "$RESULTS/${tname}_${label}" >>"$out" 2>&1; then
    echo "[$label] $tname: PASS" | tee -a "$SUMMARY"
  else
    echo "[$label] $tname: FAIL (rc=$?) — see $out" | tee -a "$SUMMARY"
    tail -20 "$out" | tee -a "$SUMMARY"
  fi
}

# ASan + UBSan
ASAN="-fsanitize=address,undefined -fno-sanitize-recover=all"
run_one asan_ubsan "$ASAN" "$NATIVE/tests/test_lifecycle_stress.cpp" lifecycle_stress
run_one asan_ubsan "$ASAN" "$NATIVE/tests/test_abi_invalid.cpp" abi_invalid
run_one asan_ubsan "$ASAN" "$NATIVE/tests/test_engine.cpp" engine
run_one asan_ubsan "$ASAN" "$NATIVE/tests/test_pdc.cpp" pdc
run_one asan_ubsan "$ASAN" "$NATIVE/tests/test_midi.cpp" midi

# TSan (thread sanitizer) — lifecycle concurrency is the target.
TSAN="-fsanitize=thread"
run_one tsan "$TSAN" "$NATIVE/tests/test_lifecycle_stress.cpp" lifecycle_stress

echo "=== summary ==="
cat "$SUMMARY"
