# Sandbox Report (AS-PLG / AS-SEC)

## Sandbox levels

| Level | Mechanism | Available |
|---|---|---|
| none | no isolation | — |
| process | separate process (crash isolation only) | yes (native port) |
| os | Linux namespaces/bubblewrap OR Windows AppContainer/restricted token | **NOT available in this sandbox** |

## Key distinction (§12)

**Process-boundary isolation is crash isolation, NOT a security sandbox.**
A crashed plugin worker is killed and restarted, but a malicious plugin in
a plain process can still read files, open sockets, and escape. Real
untrusted-plugin execution requires OS confinement.

## Policy (fail-closed)

`IsolationPolicy.can_execute(meta, trusted)`:
- quarantined plugin -> refused
- trusted local / native plugin -> allowed
- untrusted + no OS sandbox -> **REFUSED** (fail-closed)
- untrusted + OS sandbox -> allowed (when available)

In this sandbox `os_sandbox_available=False`, so untrusted plugin execution
is refused. Only explicitly-trusted local test plugins and native effects
run. This is the honest, safe default.

## What is NOT claimed

- No "sandboxed plugin execution" claim — we cannot enforce OS confinement.
- No bridging 32-bit / Windows-on-Linux promises.
- Plugin GUI cannot bypass policy.
- The scanner isolates crashes (worker process) but does not provide
  filesystem/network isolation by itself.
