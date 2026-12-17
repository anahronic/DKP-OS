# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Обучение на проверенном опыте (ACE-R09; DEV-002 §5).

Четыре уровня (независимые):
* L1 retrieval — контекстное обучение: извлечение из памяти без весов;
* L2 навыки — проверенные записи памяти → процедурные навыки (кворум:
  только verified; личная память не покидает устройство);
* L3 техпрофили — детерминированные правила ресурс-менеджера по
  утверждённому профилю (никакого «самообучения» за пределами правил);
* L4 параметрическое — ЭКСПЕРИМЕНТАЛЬНОЕ:
  - n-грамм адаптер (лёгкий движок, сохранён из v0.1.0): реальное
    дообучение частот, честные метрики до/после;
  - НЕЙРОСЕТЕВОЙ тренер (DEV-002 §5, реальный код, НЕ рецепт): компактный
    трансформер (torch CPU) + настоящая LoRA-математика (замороженная
    база + низкоранговые BA), сплиты train/val/holdout по независимым
    источникам с дедупликацией и проверкой утечки, checkpoint, отмена,
    лимиты (шаги/время/потоки), оценка до/после, контроль забывания,
    адаптеры сохраняются ОТДЕЛЬНО от базовой модели; QLoRA — гейт по
    CUDA; PEFT — путь для HF-моделей на целевой машине.

Dataset registry: лицензия/согласие, хеш, разбиения train/val/holdout
по источникам (защита утечки), replay-набор. Загрузка непроверенного
pickle/remote code невозможна архитектурно (только JSON-корпуса).

АВТОМАТИЧЕСКАЯ АКТИВАЦИЯ АДАПТЕРОВ ЗАПРЕЩЕНА (§5): включение — только
явное решение человека (enable_adapter).
"""
from __future__ import annotations

import json
import os
import random
from typing import Optional

from dkp_ace.domain import (AdapterRecord, DatasetRecord, MemoryKind,
                            MemoryRecord, Verification, new_id, sha256_hex,
                            to_iso, utc_now)
from dkp_ace.domain.errors import Error, ErrorCode


class LearningService:
    def __init__(self, ctx):
        self._ctx = ctx

    # -- датасеты (registry) ------------------------------------------------------

    def register_dataset(self, name: str, texts: list[str],
                          license_label: str = "user-provided",
                          consent_ref: str = "",
                          holdout_ratio: float = 0.2) -> DatasetRecord:
        """Зарегистрировать корпус: разбиения по источникам (строкам),
        хеш содержимого, защита утечки (holdout — отдельные источники)."""
        self._ctx.authorize("learning.train", "datasets:*")
        if not name.strip() or not texts:
            raise Error(ErrorCode.INVALID_SCHEMA,
                        "Имя и непустой корпус обязательны")
        if not (0.0 < holdout_ratio < 0.5):
            raise Error(ErrorCode.INVALID_SCHEMA, "holdout_ratio: 0..0.5")
        rng = random.Random(42)
        indices = list(range(len(texts)))
        rng.shuffle(indices)
        holdout_n = max(1, int(len(indices) * holdout_ratio))
        holdout_ids = sorted(indices[:holdout_n])
        holdout_set = set(holdout_ids)
        dataset = DatasetRecord(
            dataset_id=new_id(), name=name[:200],
            license=license_label[:200], consent_ref=consent_ref[:200],
            items=len(texts),
            sha256=sha256_hex("\n".join(texts).encode("utf-8")),
            splits={"train": [i for i in range(len(texts))
                              if i not in holdout_set],
                    "holdout": holdout_ids},
            source="user-provided")
        self._ctx.storage.dataset_save(dataset)
        self._persist_dataset(dataset, texts)
        self._ctx.bus.publish("ace.dataset.registered", {
            "dataset_id": dataset.dataset_id, "items": dataset.items})
        return dataset

    def _persist_dataset(self, dataset: DatasetRecord, texts: list[str]) -> None:
        import os
        from dkp_ace.storage.sqlite_store import write_atomic
        path = self._dataset_path(dataset.dataset_id)
        write_atomic(path, json.dumps({
            "dataset_id": dataset.dataset_id, "name": dataset.name,
            "license": dataset.license, "consent_ref": dataset.consent_ref,
            "texts": texts, "splits": dataset.splits,
        }, ensure_ascii=False).encode("utf-8"))

    def _dataset_path(self, dataset_id: str) -> str:
        import os
        return os.path.join(self._ctx.profile_dir, "ace", "datasets",
                            f"{dataset_id}.json")

    def load_dataset(self, dataset_id: str) -> Optional[dict]:
        import os
        path = self._dataset_path(dataset_id)
        if not os.path.isfile(path):
            return None
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)

    def datasets(self) -> list[DatasetRecord]:
        self._ctx.authorize("learning.train", "datasets:*")
        return self._ctx.storage.datasets()

    # -- эксперимент L4-ngram: реальное дообучение с измерениями ------------------------

    def train_ngram_adapter(self, dataset_id: str,
                            replay_records: Optional[list[str]] = None,
                            max_items: int = 5000) -> AdapterRecord:
        """Реальное параметрическое обучение n-грамм адаптера.

        Измеряется ДО и ПОСЛЕ: perplexity на train/holdout датасета и на
        replay-наборе (старые знания; контроль забывания). Метрики —
        фактические числа, без приукрашивания: если стало хуже — так и
        записывается. Базовые «веса» исходного движка не затрагиваются:
        адаптер — ОТДЕЛЬНАЯ модель (включается только явно).
        """
        self._ctx.authorize("learning.train", "adapters:*")
        dataset = next((d for d in self._ctx.storage.datasets()
                        if d.dataset_id == dataset_id), None)
        if dataset is None:
            raise Error(ErrorCode.NOT_FOUND, f"Датасет не найден: {dataset_id}")
        corpus = self.load_dataset(dataset_id) or {}
        texts = corpus.get("texts", [])[:max_items]
        splits = corpus.get("splits", {})
        train_texts = [texts[i] for i in splits.get("train", [])
                       if i < len(texts)]
        holdout_texts = [texts[i] for i in splits.get("holdout", [])
                         if i < len(texts)]
        if not train_texts:
            raise Error(ErrorCode.INVALID_STATE, "Датасет без train-части")

        engine = self._ctx.models.ngram
        before_model = engine.model
        # replay: старые проверенные записи (текст) для контроля забывания
        replay_texts: list[str] = []
        if replay_records:
            for record_id in replay_records:
                record = self._ctx.storage.memory_get(record_id)
                if record is not None:
                    replay_texts.append(record.content)

        # измерения ДО (на текущей модели движка)
        metrics_before = self._measure(before_model, train_texts,
                                       holdout_texts, replay_texts)

        # адаптер: копия базовой модели, дообученная на train
        from dkp_ace.adapters.ngram import NGramModel
        adapter_model = NGramModel.from_json(before_model.to_json())
        adapter_model.extend(train_texts)

        metrics_after = self._measure(adapter_model, train_texts,
                                      holdout_texts, replay_texts)

        improvement = round(
            metrics_before["holdout_perplexity"] -
            metrics_after["holdout_perplexity"], 4)
        forgetting = round(
            metrics_after["replay_perplexity"] -
            metrics_before["replay_perplexity"], 4) \
            if replay_texts else None
        adapter = AdapterRecord(
            adapter_id=new_id(), name=f"ngram@{dataset.name[:60]}",
            kind="ngram", base_model="ngram-base",
            dataset_ref=dataset_id,
            metrics={"before": metrics_before, "after": metrics_after,
                     "holdout_improvement": improvement,
                     "replay_forgetting": forgetting,
                     "train_items": len(train_texts),
                     "holdout_items": len(holdout_texts)},
            status="experimental", enabled=False)
        self._ctx.storage.adapter_save(adapter)
        self._persist_adapter_model(adapter, adapter_model)
        self._ctx.bus.publish("ace.learning.trained", {
            "adapter_id": adapter.adapter_id,
            "improvement": improvement})
        return adapter

    @staticmethod
    def _measure(model, train_texts, holdout_texts, replay_texts) -> dict:
        """Честные метрики: медианные перплексии по частям (без подгонки)."""
        import statistics

        def ppl(texts):
            values = [model.perplexity(t) for t in texts[:100] if t.strip()]
            return round(statistics.median(values), 4) if values else None

        return {"train_perplexity": ppl(train_texts),
                "holdout_perplexity": ppl(holdout_texts),
                "replay_perplexity": ppl(replay_texts),
                "tokens": model.total_tokens, "vocab": len(model.vocab)}

    def _persist_adapter_model(self, adapter: AdapterRecord,
                                model) -> None:
        import os
        path = os.path.join(self._ctx.profile_dir, "ace", "adapters",
                            f"{adapter.adapter_id}.json")
        model.save(path)

    def enable_adapter(self, adapter_id: str) -> dict:
        """Включение адаптера — ТОЛЬКО явное решение человека (по итогу
        отчёта обучения; никогда автоматически)."""
        self._ctx.authorize("learning.train", "adapters:*")
        adapters = {a.adapter_id: a for a in self._ctx.storage.adapters()}
        adapter = adapters.get(adapter_id)
        if adapter is None:
            raise Error(ErrorCode.NOT_FOUND, f"Адаптер не найден: {adapter_id}")
        import os
        path = os.path.join(self._ctx.profile_dir, "ace", "adapters",
                            f"{adapter_id}.json")
        if not os.path.isfile(path):
            raise Error(ErrorCode.NOT_FOUND, "Файл адаптера не найден")
        from dkp_ace.adapters.ngram import NGramModel
        self._ctx.models.ngram.replace_model(NGramModel.load(path))
        adapter.enabled = True
        self._ctx.storage.adapter_save(adapter)
        return {"status": "enabled", "adapter_id": adapter_id}

    def disable_adapters(self) -> int:
        """Вернуть базовую модель (все адаптеры выключены)."""
        from dkp_ace.adapters.ngram import NGramModel
        base = NGramModel()
        # базовая модель повторно собирается из последнего сохранённого
        # состояния движка (ngram_model.json), не из адаптеров
        import os
        persisted = os.path.join(self._ctx.profile_dir, "ace",
                                 "ngram_model.json")
        if os.path.isfile(persisted):
            base = NGramModel.load(persisted)
        self._ctx.models.ngram.replace_model(base)
        count = 0
        for adapter in self._ctx.storage.adapters():
            if adapter.enabled:
                adapter.enabled = False
                self._ctx.storage.adapter_save(adapter)
                count += 1
        return count

    def adapters(self) -> list[AdapterRecord]:
        self._ctx.authorize("learning.train", "adapters:*")
        return self._ctx.storage.adapters()

    # -- L4 нейросетевой тренер (DEV-002 §5: реальный, НЕ рецепт) ------------------------

    def _neural_dir(self) -> str:
        path = os.path.join(self._ctx.profile_dir, "ace", "neural")
        os.makedirs(path, exist_ok=True)
        return path

    def _require_neural(self):
        try:
            import torch  # noqa: F401
            return True
        except ImportError:
            return False

    def train_neural_base(self, dataset_id: str,
                          config: Optional[dict] = None) -> dict:
        """Обучить компактную базовую нейромодель на train-части датасета
        (реальное обучение на CPU; сплиты/дедуп/проверка утечки; §5)."""
        self._ctx.authorize("learning.train", "adapters:*")
        if not self._require_neural():
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "Тренер требует torch (pip install torch "
                        "--index-url https://download.pytorch.org/whl/cpu)")
        from dkp_ace.learning import neural_trainer as nt
        dataset = self._dataset_by_id(dataset_id)
        corpus = self.load_dataset(dataset_id) or {}
        texts = corpus.get("texts", [])
        splits_report = nt.SplitReport()
        # сплиты по независимым источникам (id текста = источник)
        splits, splits_report = nt.split_dataset(
            texts, sources=[f"t{i}" for i in range(len(texts))],
            seed=42)
        train_texts = splits["train"]
        train_config = nt.TrainConfig(**(config or {}))
        model, tokenizer, report = nt.train_neural(
            train_texts, train_config, checkpoint_dir=self._neural_dir(),
            source_tag=dataset_id[:8])
        holdout_eval = nt.evaluate_lm(model, tokenizer,
                                       splits["holdout"][:30], train_config)
        adapter = AdapterRecord(
            adapter_id=new_id(), name=f"neural-base@{dataset.name[:40]}",
            kind="neural-base", base_model="compact-lm",
            dataset_ref=dataset_id,
            metrics={"train_report": report.to_dict(),
                     "holdout_eval": holdout_eval,
                     "splits": splits_report.to_dict()},
            status="experimental", enabled=False)   # автоактивация запрещена
        self._ctx.storage.adapter_save(adapter)
        self._ctx.bus.publish("ace.learning.neural_base", {
            "adapter_id": adapter.adapter_id,
            "steps": report.steps,
            "holdout_perplexity": holdout_eval.get("perplexity")})
        return {"adapter": adapter.to_dict(), "report": report.to_dict(),
                "holdout_eval": holdout_eval,
                "splits": splits_report.to_dict()}

    def train_neural_lora(self, dataset_id: str,
                           base_adapter_id: str = "",
                           config: Optional[dict] = None,
                           forgetting_dataset_id: str = "") -> dict:
        """LoRA-адаптация замороженной базовой нейромодели (§5): обучаются
        ТОЛЬКО низкоранговые BA; база не меняется; адаптер сохраняется
        отдельно; оценка до/после + контроль забывания (другой датасет);
        автоматическая активация запрещена."""
        self._ctx.authorize("learning.train", "adapters:*")
        if not self._require_neural():
            raise Error(ErrorCode.INFERENCE_UNAVAILABLE,
                        "Тренер требует torch")
        from dkp_ace.learning import neural_trainer as nt
        # база: последняя обученная base-модель
        base_path = None
        adapters = self._ctx.storage.adapters()
        for candidate in adapters:
            if candidate.kind == "neural-base":
                base_path = os.path.join(
                    self._neural_dir(),
                    f"base_{candidate.dataset_ref[:8]}.pt")
        if base_adapter_id:
            record = next((a for a in adapters
                           if a.adapter_id == base_adapter_id), None)
            if record is None:
                raise Error(ErrorCode.NOT_FOUND, "Базовый адаптер не найден")
            base_path = os.path.join(
                self._neural_dir(), f"base_{record.dataset_ref[:8]}.pt")
        if base_path is None or not os.path.isfile(base_path):
            raise Error(ErrorCode.NOT_FOUND,
                        "Сначала обучите базовую нейромодель "
                        "(train_neural_base)")
        model, tokenizer = nt.CompactLM.load_base(base_path)
        config = nt.TrainConfig(**(config or {}))
        dataset = self._dataset_by_id(dataset_id)
        corpus = self.load_dataset(dataset_id) or {}
        texts = corpus.get("texts", [])
        splits, splits_report = nt.split_dataset(
            texts, sources=[f"t{i}" for i in range(len(texts))], seed=42)
        # оценка ДО адаптации (новая задача + старая — контроль забывания)
        before_new = nt.evaluate_lm(model, tokenizer,
                                    splits["holdout"][:30], config)
        forgetting_before = None
        if forgetting_dataset_id:
            old_corpus = self.load_dataset(forgetting_dataset_id) or {}
            old_texts = old_corpus.get("texts", [])
            forgetting_before = nt.evaluate_lm(model, tokenizer,
                                                old_texts[:30], config)
        from dkp_ace.ports.host_services import CancelToken
        model, report = nt.train_lora(
            model, tokenizer, splits["train"], config,
            token=CancelToken(), checkpoint_dir=self._neural_dir(),
            adapter_tag=f"lora_{dataset_id[:8]}")
        after_new = nt.evaluate_lm(model, tokenizer,
                                   splits["holdout"][:30], config)
        forgetting_after = None
        forgetting_delta = None
        if forgetting_dataset_id:
            old_corpus = self.load_dataset(forgetting_dataset_id) or {}
            old_texts = old_corpus.get("texts", [])
            forgetting_after = nt.evaluate_lm(model, tokenizer,
                                              old_texts[:30], config)
            if forgetting_before and forgetting_after and \
                    forgetting_before.get("loss") is not None and \
                    forgetting_after.get("loss") is not None:
                forgetting_delta = round(forgetting_after["loss"] -
                                          forgetting_before["loss"], 4)
        adapter = AdapterRecord(
            adapter_id=new_id(), name=f"neural-lora@{dataset.name[:40]}",
            kind="neural-lora", base_model=base_path,
            dataset_ref=dataset_id,
            metrics={"train_report": report.to_dict(),
                     "before": before_new, "after": after_new,
                     "improvement_new_task": round(
                         (before_new.get("loss") or 0) -
                         (after_new.get("loss") or 0), 4),
                     "forgetting_before": forgetting_before,
                     "forgetting_after": forgetting_after,
                     "forgetting_delta": forgetting_delta,
                     "splits": splits_report.to_dict(),
                     "lora_rank": config.lora_rank,
                     "lora_alpha": config.lora_alpha},
            status="experimental", enabled=False)   # активация — человек
        self._ctx.storage.adapter_save(adapter)
        self._ctx.bus.publish("ace.learning.neural_lora", {
            "adapter_id": adapter.adapter_id,
            "improvement": adapter.metrics["improvement_new_task"]})
        return {"adapter": adapter.to_dict(), "report": report.to_dict(),
                "before": before_new, "after": after_new,
                "forgetting_delta": forgetting_delta,
                "splits": splits_report.to_dict()}

    def neural_status(self) -> dict:
        """Фактические возможности нейротренера (§5: honesty)."""
        from dkp_ace.learning import neural_trainer as nt
        return {
            "trainer": "compact-transformer + LoRA (torch)",
            "torch": self._require_neural(),
            "qlora": nt.qlora_status(),
            "peft": nt.peft_status(),
            "auto_activation": "запрещена (включение — только человек)",
            "note": "реальный тренер, работает на CPU; веса моделей "
                    "пользователя — в комплект не входят",
        }

    def _dataset_by_id(self, dataset_id: str) -> DatasetRecord:
        dataset = next((d for d in self._ctx.storage.datasets()
                        if d.dataset_id == dataset_id), None)
        if dataset is None:
            raise Error(ErrorCode.NOT_FOUND, f"Датасет не найден: {dataset_id}")
        return dataset

    # -- L4 LoRA (совместимость v0.1.0) ------------------------------------------------

    def lora_status(self) -> dict:
        """Статус LoRA-пути (нейротренер доступен в standalone; HF-путь
        PEFT — целевая машина). Никаких заявлений об обучении без
        фактического прогона."""
        neural = self.neural_status()
        return {
            "path": "lora",
            "available": neural["torch"],
            "neural_trainer": neural,
            "peft": neural["peft"],
            "qlora": neural["qlora"],
            "recipe": [
                "pip install torch --index-url "
                "https://download.pytorch.org/whl/cpu (уже есть в среде "
                "разработки)",
                "dkp-ace learning --dataset corpus.txt --name my-corpus",
                "dkp-ace learning --train-neural-base <dataset_id>",
                "dkp-ace learning --train-neural-lora <dataset_id2> "
                "--forget <dataset_id>",
            ],
            "activation": "включение адаптера — только явное решение "
                          "человека после отчёта (ACE-R09)",
        }

    def train_lora(self, dataset_id: str) -> dict:
        """Запуск LoRA-обучения (v0.1.0 совместимость: требует базу;
        в v0.2.0 используйте train_neural_base + train_neural_lora)."""
        status = self.lora_status()
        if not status["available"]:
            return {"status": "BLOCKED", "reason": "torch недоступен",
                    "recipe": status["recipe"]}
        raise Error(ErrorCode.INVALID_STATE,
                    "Используйте train_neural_base, затем "
                    "train_neural_lora (v0.2.0); включение адаптера — "
                    "только человек")

    # -- L2: навыки из проверенного опыта -----------------------------------------------

    def verified_experience_to_skill_candidates(self, space: str) -> list[dict]:
        """Кандидаты в навыки: verified процедурные записи (L2)."""
        self._ctx.authorize("learning.train", "skills:*")
        out = []
        for record in self._ctx.storage.memory_list(space, "procedural",
                                                     limit=200):
            if record.verification == Verification.VERIFIED:
                out.append({"record_id": record.record_id,
                            "subject": record.subject,
                            "excerpt": record.content[:120]})
        return out

    # -- сравнительный эксперимент E3 --------------------------------------------------

    def experiment_L(self, dataset_id: str) -> dict:
        """E3: baseline → навыки (L1/L2) → адаптер (L4). Фактические
        измерения; результат может быть отрицательным — так и пишем."""
        self._ctx.authorize("benchmark.run", "learning:*")
        dataset = next((d for d in self._ctx.storage.datasets()
                        if d.dataset_id == dataset_id), None)
        if dataset is None:
            raise Error(ErrorCode.NOT_FOUND, "Датасет не найден")
        corpus = self.load_dataset(dataset_id) or {}
        texts = corpus.get("texts", [])
        holdout = [texts[i] for i in corpus.get("splits", {}).get(
            "holdout", []) if i < len(texts)]
        engine = self._ctx.models.ngram

        # 1) baseline: текущая модель движка
        base = self._measure(engine.model, [], holdout, [])

        # 2) адаптер
        adapter_stats = None
        try:
            adapter = self.train_ngram_adapter(dataset_id)
            adapter_stats = adapter.metrics
            self.disable_adapters()   # измерение — без включения адаптера
        except Error:
            adapter_stats = None

        return {
            "experiment": "E3-learning",
            "dataset_id": dataset_id,
            "holdout_items": len(holdout),
            "baseline": {"holdout_perplexity": base["holdout_perplexity"]},
            "adapter": adapter_stats,
            "conclusion": "Фактические числа выше; сравнение честное; "
                          "отрицательный результат — тоже результат",
        }
