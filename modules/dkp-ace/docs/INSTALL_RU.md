# Установка DKP-ACE (RU)

## 1. Базовая (ядро + GUI + CLI)
```bash
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e .                                  # psutil + PySide6
dkp-ace doctor                                    # диагностика
```
GUI: `python -m dkp_ace`. Профиль: `~/.dkp-ace` (или `DKP_ACE_PROFILE_DIR`).
Тесты: `pip install -e .[dev]` затем
`QT_QPA_PLATFORM=offscreen python -m pytest tests -q` (217 passed).

## 2. HTTP-адаптер CE (контракт ACE v1)
```bash
pip install -e .[server]
dkp-ace serve --port 8600      # только 127.0.0.1; токен печатается в stderr
```

## 3. Реальный LLM (llama.cpp; веса пользователь ставит сам)
```bash
pip install cmake
git clone --depth 1 https://github.com/ggml-org/llama.cpp
cmake -S llama.cpp -B build -DGGML_NATIVE=OFF -DLLAMA_CURL=OFF \
      -DBUILD_SHARED_LIBS=OFF -DCMAKE_BUILD_TYPE=Release
cmake --build build --target llama-server -j2
# GGUF-модель скачайте сами (лицензию проверяете вы), например
# Qwen2.5-0.5B-Instruct GGUF q4_k_m (~491 МБ, Apache-2.0)
dkp-ace models --register ./qwen2.5-0.5b-instruct-q4_k_m.gguf --license "Apache-2.0"
dkp-ace chat "объясни консолидацию памяти"   # реальная генерация офлайн
```

## 4. Реальные embeddings (гибридный поиск; отдельный llama-server)
```bash
# embedding-модель GGUF, например Qwen3-Embedding-0.6B Q8_0 (~639 МБ)
llama-server -m ./Qwen3-Embedding-0.6B-Q8_0.gguf --embedding --port 8601
# в GUI: Память → режим «гибридный»; или через код:
#   svc.memory.set_embedder(LlamaEmbeddingProvider(8601))
#   svc.memory.reindex_memory()
```

## 5. Эксперименты E1–E5 v2 (только фактические измерения)
```bash
python tools/run_experiments_v2.py   # чат+embedding бэкенды, нейротренер
# v0.1.0-протоколы: dkp-ace benchmark e1 … e5
```

## 6. Colibri (иерархический MoE-движок; DEV-002 §2)
Адаптер реализован по фактическому коду JustVugg/colibri (Apache-2.0,
совместима с AGPL): «горячие» эксперты в VRAM (CUDA/Vulkan), тёплые в
RAM, холодные стримятся с NVMe. Установка (модели GLM — сотни ГБ —
ставите сами, лицензии моделей проверяете вы):
```bash
git clone https://github.com/JustVugg/colibri && cd colibri
./start-here.sh            # сборка движка + выбор модели
# модели: каталог ~/colibri-models (или --dir)
# в DKP-ACE:
dkp-ace learning --neural-status          # статус
# GUI: Задания → «Colibri» (запуск coli serve с тирингом)
#     или код: svc.models.start_colibri(ram_gb=…, vram_mb=…, auto_tier=True)
# телеметрия: svc.models.colibri_telemetry()  # /health + /metrics
```
Управление: `coli serve --host 127.0.0.1 --port … --model … --ram …
--vram … --auto-tier --ctx …` (COLI_API_KEY), `coli stop`.
Контрактные тесты ACE против Colibri: стаб документированного API
(tests/contract/test_colibri_adapter.py); на целевой машине прогоните
реальный `coli serve` и адаптер подключится без изменений кода.

## 7. Нейротренер (LoRA на компактной сети; CPU)
```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
dkp-ace learning --dataset corpus.txt --name my-corpus
dkp-ace learning --train-neural-base <dataset_id>
dkp-ace learning --train-neural-lora <dataset_id2> --forget <dataset_id>
```
QLoRA требует CUDA (гейт честен); PEFT-путь для HF-моделей —
`pip install -e .[lora]` на целевой машине.
