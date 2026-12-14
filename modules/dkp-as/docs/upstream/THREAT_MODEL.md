# Threat Model (AS-SEC)

## Assets
- User audio/MIDI/project data (treated as untrusted input).
- Recording integrity (no dropped frames reported as clean).
- Source recordings (never rewritten during edits).
- Host OS / DKP-OS (no modification).

## Threats + mitigations

| Threat | Mitigation |
|---|---|
| Malicious project/archive | bounded parsers (SMF, audio), size caps, schema validation rejects NaN/Inf/negative/dup IDs/dangling refs/unknown major |
| Symlink/junction traversal | `safe_join` realpath check; `import_asset` basename sanitization; `unpack_bundle` entry validation |
| Audio/MIDI/parser vulns | owned bounded parsers; fuzzable (MidiParser caps VLQ/events/text); audio via libsndfile with size limits |
| Malicious plugin/preset | scanner never executes during scan; untrusted exec refused without OS sandbox (fail-closed); quarantine on crash |
| Malformed shared memory/IPC | bounded messages, versioned schema, request_id, timeouts (specified for native port) |
| DoS via huge allocations | MAX_FILE_BYTES, MAX_TRACK_SIZE, MAX_EVENTS_PER_TRACK, MAX_FRAMES, MAX_ASSET_BYTES, MAX_UNPACKED_BYTES |
| NaN/Inf/unstable DSP | `require_finite` in domain; `denormal_suppress`; NaN->0 in render output; clipping meter + safety mute |
| Dropped recording | bounded ring overflow counter; partial-take status; never report dropped as clean |
| Stale automation | revision checks; automation precedence deterministic |
| Plugin crash/hang | quarantine blacklist; out-of-process worker specified (native port) |
| Race on save | LOCK sentinel; atomic temp+replace+fsync+journal |
| Power loss | journal + backup; recovery restores latest valid; torn-write detection |
| Unauthorized mic/agent/network | permissions required before record/agent/network; network off by default |
| Supply chain | dependency lock with hashes; SBOM (SPDX); no auto-download of plugins/assets/models |
| Secrets in logs | `secrets_in_text` scanner; audit refuses PCM/MIDI; crash reports redacted |
| Unsafe high-gain routes | feedback cycle rejected before graph swap; master safety mute separate |

## Fault injection tested

- kill at save/recording stages, truncated journal, full disk, corrupt
  manifest, worker kill, invalid project IDs, corrupt asset, permission
  revoke, plugin timeout, unsupported schema — `tests/test_security.py`,
  `tests/test_recording.py`, `tests/test_formats.py`.
