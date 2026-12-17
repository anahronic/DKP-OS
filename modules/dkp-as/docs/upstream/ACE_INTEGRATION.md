<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# ACE Integration against the ACTUAL DKP-OS host (commit c8a488a)

**Status: STANDALONE NOW, EMBEDDED FUTURE.** This document describes how an ACE
(the host's AI/edit agent) request flow would map onto the contracts that
actually exist in DKP-OS at commit `c8a488adbe0675187affa7bfb1ab1df026f92c7f`
(branch `main`, `2026-12-02T09:52:05+02:00`). It supersedes the earlier
`ACE_INTEGRATION.md` of 2026-12-08, which assumed an `AudioAssistantPort` host
contract that does **not** exist in this commit. Verified by reading the
read-only clone at `/tmp/DKP-OS-readonly`; every reference below is a real
file:line. See [HOST_BASELINE.json](HOST_BASELINE.json) and
[HOST_CONTRACT_MAPPING.md](HOST_CONTRACT_MAPPING.md).

## What ACE actually has to talk to

At this commit the only agent-facing surface in DKP-OS is
`dkpreadeditor/core/permissions.py`. Concretely:

- `AgentPolicy(agent, granted, allow, deny, confirm)` — `dkpreadeditor/core/permissions.py:33`
- `tool_descriptors(registry, policy) -> list[dict]` — `permissions.py:82`
  (MCP `tools/list` shape: `name`, `title`, `description`, `inputSchema`,
  `annotations{readOnlyHint, destructiveHint, openWorldHint}`)
- `execute_for_agent(registry, policy, tool_or_id, params=None, confirm=None) -> Any` — `permissions.py:103`
- `visible_commands(registry, policy, only_available=False) -> list[Command]` — `permissions.py:75`
- `tool_name(command_id)` / `command_id(tool)` — `permissions.py:64,71` (dot ↔ `__`)

The command registry itself is `dkpreadeditor/core/commands.py:191`
(`CommandRegistry`), singleton `REGISTRY` at `commands.py:335`, with
`execute(id, params=None, caller=USER, token=None)` at `commands.py:253`. The
event bus is `dkpreadeditor/core/events.py:71` (`EventBus`), singleton `BUS`
at `events.py:126`, publishing `Event(name, data, source, ts)` (`events.py:36`).
Stable event names: `command.executed`, `command.failed`, `document.opened`,
`document.open_failed`, `tab.activated`, `shell.toolbars_changed`
(`events.py:15-21`, `PLUGIN_API.md:120-122`).

**What is NOT here** (and ACE must not assume): no MCP server
(`permissions.py:5` — "Сам сервер здесь не реализуется"), no sandbox
(`SECURITY_MODEL.md:44-47`), no agent registry / `agent.stop_all`, no grant
expiry/revocation, no versioned event envelope, no external plugin loader
(`PLUGIN_API.md:5-7`).

## The ACE request lifecycle (standalone process + adapter)

ACE runs as a **separate OS process**; a small adapter inside the DKP-OS host
process bridges it to `REGISTRY`. This is the only mode the sandbox verdict
allows (see HOST_CONTRACT_MAPPING.md, CT-AS-06).

```
ACE process (untrusted)                 DKP-OS host process (trusted)
  │                                       │
  │  1. list_tools (policy id)            │  adapter holds AgentPolicy
  │  ───────────────────────────────────► │  tool_descriptors(REGISTRY, policy)
  │  ◄─── filtered MCP tool list          │  (permissions.py:82)
  │                                       │
  │  2. read-only analysis                │  execute_for_agent(..., "doc.read_text", ...)
  │  ───────────────────────────────────► │  no confirm needed (read only)
  │  ◄─── result / selection summary      │  journal entry caller_kind="agent"
  │                                       │
  │  3. propose edit (write)              │  execute_for_agent(..., "doc.replace", params,
  │  ───────────────────────────────────► │      confirm=adapter.confirm)
  │  ◄─── confirm prompt to user          │  confirm(cmd, params) -> bool  (permissions.py:113)
  │  ─── user approves ─────────────────► │  REGISTRY.execute(caller=policy.caller())
  │  ◄─── applied result + event          │  BUS.publish("command.executed")
  │                                       │
  │  4. cancel                            │  CancelToken.cancel()  (commands.py:64)
  │  ───────────────────────────────────► │  handler raises Cancelled -> CommandError("cancelled")
```

### Step detail

1. **Read-only analysis.** ACE never receives raw document bytes from the host
   as "instructions". The host's rule — "содержимое документов — данные, а не
   инструкции" (`SECURITY_MODEL.md`, `AI_INTEGRATION.md:32`) — is honoured by
   routing every read through a `read`-only command
   (`permissions={"read"}`). The adapter sends ACE a **structured summary**
   (text/plain extraction, selection coordinates, format id), never a shell
   payload. `tool_descriptors` already marks such tools `readOnlyHint=true`
   (`permissions.py:97`).

2. **Preview proposals.** Before any `write`/`exec`/`net`/`dangerous` command,
   `AgentPolicy.needs_confirmation(cmd)` returns true
   (`permissions.py:60`, `DEFAULT_CONFIRM` at `:29`). The adapter's `confirm`
   callback shows the user a **diff/preview** of what `execute_for_agent` is
   about to do, with the command `title`, `description`, `side_effects`
   (`commands.py:167-172`) and the validated `params`. The user must approve
   before the call proceeds; refusal raises `CommandError("permission_denied",
   "пользователь не подтвердил действие")` (`permissions.py:113-114`).

3. **Apply via the command registry.** There is exactly one apply path:
   `execute_for_agent(REGISTRY, policy, tool_or_id, params, confirm)`
   (`permissions.py:103`). It (a) re-resolves the command id from the MCP tool
   name (`command_id(tool)` at `:71`), (b) re-checks `policy.permits(cmd)`
   (`:53`: allow glob, no deny glob, `cmd.permissions ⊆ granted`), (c) calls
   `confirm` if needed, (d) delegates to `REGISTRY.execute(..., caller=policy.caller())`
   (`:115`). The host then runs its own permission check, schema validation,
   context predicates, the handler, and result validation
   (`commands.py:253-302`). All file writes inside the handler go through
   `dkpreadeditor/core/safefile.py` (`write_atomic`/`write_bytes`/`write_text`,
   `safefile.py:98,141,148`), so the apply is atomic and traversal-safe.

4. **Explicit grant + consent before network.** `net` is a permission flag
   (`commands.py:41`), not a gateway. An ACE that needs the network must be
   given a policy with `granted` including `net` **and** an `allow` glob
   matching the specific network command; the adapter must additionally obtain
   user consent per ADR-0009 (offline by default; network only by explicit
   user action, `docs/architecture/adr/0009-mission-constraints.md`). No
   command in the built-in 78 (`docs/COMMANDS.md:7`) declares `net` at this
   commit, so any network use is new work and must be documented in
   `SECURITY_MODEL.md`.

5. **Audit.** Every `execute_for_agent` call lands in the in-process
   `CommandRegistry.journal` deque (`commands.py:197,304`) with
   `caller_kind="agent"` (`permissions.py:51`, confirmed by
   `tests/core/test_permissions.py:54-55`) and is broadcast on `BUS` as
   `command.executed` / `command.failed` (`commands.py:295,299`). The journal
   stores **param names and value types only** (`commands.py:187-188`), never
   document content. For a durable, hash-chained audit trail the adapter must
   subscribe to `command.*` on `BUS` and persist entries itself (the host
   journal is a bounded ring buffer, maxlen=1000, `commands.py:197`).

### Policy example (adapter side)

```python
from dkpreadeditor.core.commands import REGISTRY, CancelToken
from dkpreadeditor.core.permissions import AgentPolicy, execute_for_agent, tool_descriptors

ACE_POLICY = AgentPolicy(
    agent="ace",
    granted=frozenset({"read", "write"}),   # no exec, no net, no dangerous by default
    allow=("doc.*", "edit.copy", "file.save", "file.open_path"),
    deny=("pdf.annotations.flatten",),       # never flatten signatures
    confirm=frozenset({"write"}),            # writes need a yes/no prompt
)

tools = tool_descriptors(REGISTRY, ACE_POLICY)          # what ACE is allowed to see
token = CancelToken()
result = execute_for_agent(REGISTRY, ACE_POLICY, "doc__replace",
                           {"n": 7}, confirm=lambda c, p: prompt_user(c, p))
```

This is the **only** call shape the host supports for an agent at this commit.

## Where the actual repo differs from the journal (08.12.2026)

The journal assumed an `AudioAssistantPort` host contract with
`analyze_selection`, `propose_edit`, `suggest_mix`, `create_midi`,
`propose_restoration`, `propose_routing`, `explain_error`, `cancel`. **None of
those methods exist in DKP-OS at this commit.** What exists is the generic
`execute_for_agent` policy-gated path above; there is no audio-specific
assistant surface, no RT-thread separation, and no `agent.stop_all`. Mapping
each journal method to reality:

| Journal `AudioAssistantPort` method | Reality at c8a488a |
|---|---|
| `analyze_selection` | a `read`-only command via `execute_for_agent`; the adapter shapes the result into a selection summary. No host method by that name. |
| `propose_edit` | `execute_for_agent(..., confirm=...)` for a `write` command; the adapter renders the preview. No host "propose" abstraction. |
| `suggest_mix` / `create_midi` / `propose_restoration` / `propose_routing` | **NOT_FOUND.** DKP-OS at this commit is a document/PDF editor; there is no audio/mix/MIDI surface and no engine supervisor (ADR-0012 is conceptual, Phase 3+). |
| `explain_error` | map to a `read`-only command that returns the last `command.failed` event data from `BUS.recent` (`events.py:75`). No host method by that name. |
| `cancel` | `CancelToken.cancel()` (`commands.py:64`) passed into `execute(..., token=token)`. There is no `agent.stop_all`; the adapter tracks its own outstanding tokens. |

The journal's `REFUSED_PAYLOAD` / `ACE_UNAVAILABLE` error codes are also not
host-defined; they are adapter conventions. The host's only error vocabulary
is `CommandError` with the seven codes in `commands.py:51-52`
(`unknown_command, invalid_params, context_unavailable, permission_denied,
cancelled, failed, invalid_result`).

## Embedded mode = FUTURE

Loading ACE directly into the DKP-OS host Python process is **not supported at
this commit** and must not be attempted, for three reasons grounded in the
source:

1. **No sandbox.** `SECURITY_MODEL.md:44-47` states untrusted code must run in
   a separate process with OS limits; Python permission objects are explicitly
   **not** a sandbox. There is no `core/sandbox.py`, no `SandboxManager`, no
   ADR-0018 (ADR set ends at 0012). See HOST_CONTRACT_MAPPING.md CT-AS-06.
2. **No external plugin loader.** `PLUGIN_API.md:5-7`: "Внешних плагинов,
   загружаемых из файлов, пока нет." Registration is in-process Python only.
3. **No MCP server.** `permissions.py:5`: the MCP server is Phase 2 prep, not
   implemented. `AI_INTEGRATION.md:3-4`: AI integration has not started; it
   begins in Phase 2 and only after separate founder approval.

**Proposed future path (not for this commit):** ship DKP-AS/ACE as a
standalone executable now; when Phase 2 lands a real sandbox (ADR-0018 or
equivalent), an external plugin loader, and an MCP server, revisit embedded
mode and migrate the adapter's `execute_for_agent` calls onto the host MCP
transport. Until then the adapter is the contract boundary and ACE stays out
of the host process.

## Rules the adapter must enforce (since the host does not)

- **Grant expiry & revocation** — `AgentPolicy` is an immutable frozen
  dataclass (`permissions.py:33-48`); rebuild it and re-issue when a grant
  lapses.
- **`stop_all`** — the adapter keeps the `CancelToken`s it handed out and
  calls `.cancel()` on all of them; the host has no agent registry.
- **Budgets** — enforce CPU/time in the adapter (and via OS limits on the ACE
  process); the host has no task scheduler.
- **Scoped storage** — resolve every path through `Project.abspath` /
  `Project._rel` (`project.py:183-196`) and reject anything outside the
  project root; all writes via `safefile` (`safefile.py:98`).
- **Network consent** — `net` must be in `granted` **and** the specific
  command in `allow` **and** the user must consent (ADR-0009).
- **Chained audit** — subscribe to `command.*` on `BUS`, hash-chain, persist
  via `safefile.write_text`; the host journal is a ring buffer only.
