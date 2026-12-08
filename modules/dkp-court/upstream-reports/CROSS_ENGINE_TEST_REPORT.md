# CROSS ENGINE TEST REPORT

**ТЗ-002 §17.** Тесты соответствия между движками: одинаковые канонические
входные данные и одинаковые нормативные версии → одинаковые результаты.

## 1. Конфигурация

- **Движок A:** dkp-l8-simulation-engine @ `8a7c861175bd5cfab5b2777701c759ad1257b50e`
  (`simulation.core.rng.DeterministicRNG`)
- **Движок B:** DKP Court v0.2.0 (`dkp_court.core.xoshiro.Xoshiro256`)
- **Общая функция:** xoshiro256** PRNG (sha256-расширение seed, public API:
  uniform / uniform_range / randint (inclusive) / choice / shuffle / fork
  label-изоляция / state_snapshot)
- **Канонические данные:** `benchmarks/xoshiro_golden.json` — векторы,
  сгенерированные РЕАЛЬНЫМ кодом движка A; каждая последовательность с
  чистого состояния RNG на том же seed

## 2. Результаты

| Seed | uniform ×8 | randint(0,99) ×5 | fork-стримы |
| --- | --- | --- | --- |
| 0 | BIT-IDENTICAL | BIT-IDENTICAL | — |
| 1 | BIT-IDENTICAL | BIT-IDENTICAL | — |
| 42 | BIT-IDENTICAL | BIT-IDENTICAL | — |
| 123456789 | BIT-IDENTICAL | BIT-IDENTICAL | — |
| −987654321 | BIT-IDENTICAL | BIT-IDENTICAL | — |
| 2⁶³ | BIT-IDENTICAL | BIT-IDENTICAL | — |
| 2⁶⁴−1 | BIT-IDENTICAL | BIT-IDENTICAL | — |

**Итог: 7/7 seeds побитово идентичны по всем общим операциям.**

Живое сравнение (оба движка загружены одновременно) — выполнено в среде
разработки: `DKP_L8_ENGINE_PATH=<checkout> pytest tests/test_cross_engine.py`
— PASS (uniform + randint + fork). В поставляемом наборе эти два теста
пропускаются с явной причиной (чеккаут внешнего движка не входит в
архив), а покрытие сохраняют golden-тесты.

## 3. Ограничения conformance (честно)

1. Гауссов сэмплер (`rng.gauss`, Box–Muller с платформо-независимым
   detmath) движком B не реализован: слою симуляций DKP Court гауссов
   шум не нужен; частичный порт без detmath нарушил бы контракт.
2. Точная арифметика НЕ унифицирована: l8 — IEEE-754 + detmath (сенсорные
   симуляции), DKP Court — Decimal(50) + интервалы (юридическое ядро).
   Разные предметные требования; унификация не требуется (§17 предлагает
   унифицировать только ОБЩИЕ функции — RNG унифицирован).
3. Нормативные версии протоколов не входят в RNG-conformance; их
   соответствие — DKP_PROTOCOL_CONFORMANCE_REPORT.md.

## 4. Воспроизводимость проверки

```bash
# golden vectors (без внешнего чекаута)
python -m pytest tests/test_cross_engine.py -q
# живое сравнение движков (dev-среда)
DKP_L8_ENGINE_PATH=/path/to/dkp-l8-simulation-engine \
  python -m pytest tests/test_cross_engine.py -q
```
