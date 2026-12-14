# Engine API

The engine exposes a Python API (`dkpas.engine`) and a CLI (`dkp-as`). A
native C ABI / IPC port is specified but not built (BLOCKED).

## Python API

```python
from dkpas.domain.model import Session, RenderSpec, TempoMap, TempoEvent
from dkpas.engine import CompiledGraph, RenderEngine
from dkpas.formats import load_session, read_audio

session, manifest = load_session("my.dkpas")
def loader(asset):
    if asset.kind == "audio": return read_audio(f"my.dkpas/{asset.rel_path}")
    if asset.kind == "midi":
        from dkpas.midi import parse_smf_bytes
        with open(f"my.dkpas/{asset.rel_path}", "rb") as f: return parse_smf_bytes(f.read())

graph = CompiledGraph(session, loader, block_size=1024)
engine = RenderEngine(graph, session.render_spec, block_size=1024)
out = engine.render(progress_cb=lambda p: print(f"{int(p*100)}%"))
# out: AudioData(channels, frames) float32
from dkpas.formats import write_audio
write_audio("master.wav", out, bit_depth=24, format="WAV")
```

## Lifecycle

`create -> open -> start -> [process blocks] -> stop -> close -> destroy`.
The offline `RenderEngine.render()` covers start..stop in one call. A native
RT engine would expose per-block `process(block)` with the lifecycle in
`docs/ENGINE_API.md` (this file) — see ADR-001 for the blocked native port.

## Telemetry

`engine.telemetry.to_dict()` returns: blocks_processed, callback_us
percentiles (p50/p95/p99/max), deadline_misses, xruns, queue_overflows,
allocated_buffers, plugin_latency_samples, sample_rate, buffer_size, driver.

Note: in the offline engine, `deadline_misses` is measured against the RT
deadline (block_size/sample_rate) for instrumentation only — it does NOT
indicate dropped audio (xruns stays 0). The native port would treat
deadline misses as xruns.

## Native C ABI (specified, not built)

```
dkpas_engine_t* dkpas_engine_create(uint32_t sr, uint16_t channels, uint16_t block);
int   dkpas_engine_open(dkpas_engine_t*, const dkpas_session_t*);
int   dkpas_engine_start(dkpas_engine_t*);
int   dkpas_engine_process(dkpas_engine_t*, const float* in, float* out, uint32_t n);
int   dkpas_engine_stop(dkpas_engine_t*);
void  dkpas_engine_destroy(dkpas_engine_t*);
// opaque handles, fixed-width types, no exceptions across ABI
```
