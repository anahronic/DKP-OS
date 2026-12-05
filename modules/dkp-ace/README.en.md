# DKP-ACE — Adaptive Compute Engine for DKP OS

Local compute & learning environment of DKP OS: inference, long-term
memory, artificial sleep, skills, and controlled experiments — a
standalone module to be integrated into DKP-OS by the integrator
(Claude). License AGPL-3.0-or-later. DKP-OS and DKP-CE v0.2.0 remain
unmodified. Full docs (RU): README.md, docs/*.

## Quick start
```bash
pip install -e .        # core + GUI (psutil, PySide6)
pip install -e .[dev]   # + tests & HTTP adapter
python -m dkp_ace       # standalone GUI (12 screens, RU/EN/HE + RTL)
dkp-ace doctor          # environment diagnostics
QT_QPA_PLATFORM=offscreen python -m pytest tests -q   # 157 passed
dkp-ace benchmark e1    # real experiments (e1..e5)
```

## Real LLM (llama.cpp; user-supplied weights)
Register a local GGUF (SHA-256/size/license; weights are NOT shipped):
`dkp-ace models --register <model.gguf>` then start the loopback backend
(docs/INSTALL_RU.md §3). Measured on this machine (2 CPU cores,
offline): Qwen2.5-0.5B-Instruct q4_k_m — 21.7 tokens/s, p95 TTFT 0.34 s
(evidence/benchmarks/e1_llm_*.json). The offline statistical n-gram
engine is always available and honestly labeled (not a neural LLM).

## What's inside (v0.1.0)
Two honest inference engines; hardware inventory (unknown when absent);
deterministic resource profiles with guards & hysteresis; 5-layer memory
with scope isolation, provenance, TTL, contradiction marking; sleep
state machine (WAKE→QUIESCE→SLEEP→DREAM→VERIFY→RESUME) with synthetic
DREAM space (never facts); skills compatible with DKP-CE v0.2.0 +
contract 16 (quarantine for unsigned/unverified; cascade revoke);
learning L1–L4 with real measured adaptation (n-gram) and a BLOCKED LoRA
recipe; comparison laboratory with an independent evaluator (no
auto-activation by construction); deny-by-default policy with fail-closed
audit (autonomous optimization disabled — AI-SUBJECT §6); CE v1 HTTP
adapter (loopback, bearer token never written to the DB) proven by a
real interop test against DKP-CE v0.2.0's HTTPACEProvider; CLI (13
commands); GUI in RU/EN/HE with themes and RTL.

## Integration
docs/HOST_CONTRACT_MAPPING.md (17 contracts), CLAUDE_PENDING_TASKS.md
(remaining integration/hardware/normative tasks). Statuses and honest
limits: docs/IMPLEMENTATION_REPORT.md, docs/KNOWN_LIMITATIONS.md;
measurements: docs/BENCHMARK_REPORT.md.
