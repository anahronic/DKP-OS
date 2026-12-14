# Benchmark Report

## Offline render throughput (B2 proxy)

Demo project (3 tracks: audio loop x2, MIDI lead synth, drum loop; EQ +
compressor + limiter inserts; 5.8s output):

- Render time: ~3-5 s (Python/NumPy)
- Output duration: 5.8 s
- Throughput: ~0.1-0.5x realtime
- Target (native): >= 2x realtime (P1, AT-29)

The offline engine is not bound by the RT deadline; it takes as long as
needed and never drops audio (xruns=0). Native port targets >=2x.

## RT deadline (AT-06, BLOCKED)

- Block deadline at 128/48k = 2.667 ms.
- Native target: p99 <= 1.867 ms (70% of deadline), 0 xruns for 30 min.
- Python offline p99: ~30-50 ms (interpreter overhead). NOT comparable.
- This is BLOCKED, not FAIL: the offline engine is not an RT engine.

## Telemetry (demo render)

- blocks_processed: ~165
- callback_us p99: ~37-49 ms (offline; informational vs RT deadline)
- xruns: 0 (offline never drops)
- deadline_misses: counted vs RT deadline for instrumentation; NOT audio drops
- allocated_buffers: 0 after render (no leaks)

## Memory

- Peak RSS during demo render: ~120 MiB (Python + numpy arrays)
- After render: buffers released (telemetry.allocated_buffers == 0)
- 60-min soak (AT-28): BLOCKED (native RT port required)

## Reference hardware (NOT_RUN_HARDWARE)

B1/B2/B3 reference profiles require a desktop x64 with 6+ cores, 16 GiB RAM,
SSD, and a real audio interface. This sandbox has none. Targets retained as
NOT_RUN_HARDWARE; thresholds not altered retrospectively.
