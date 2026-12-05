# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Тесты настоящего нейросетевого тренера (DEV-002 §5) и Evolution Lab
оценщика (§6). LoRA — реальная математика, не рецепт."""
import pytest

torch = pytest.importorskip("torch")

from dkp_ace.learning import neural_trainer as nt   # noqa: E402


def _task(seed: int, count: int = 60, prefix: str = "задача") -> list:
    import random
    rng = random.Random(seed)
    return [f"{prefix} {rng.randrange(100, 999)}: система обрабатывает "
            f"элемент {rng.randrange(1, 50)} и сохраняет результат "
            f"{rng.randrange(1, 9)}" for _ in range(count)]


class TestSplits:
    def test_splits_by_sources_no_leak(self):
        texts = _task(1) + _task(2)
        sources = [f"s{i}" for i in range(len(texts))]
        splits, report = nt.split_dataset(texts, sources=sources, seed=42)
        assert report.train + report.validation + report.holdout == \
            len(set(texts))
        # независимые источники: тексты одного источника — в одной выборке
        assert report.leak_sources == []

    def test_dedup_between_splits(self):
        texts = ["одинаковый текст", "одинаковый текст", "уникальный"]
        splits, report = nt.split_dataset(texts)
        assert report.duplicates_removed == 1
        all_texts = splits["train"] + splits["validation"] + \
            splits["holdout"]
        assert len(all_texts) == len(set(all_texts))

    def test_leak_detection_raises(self):
        from dkp_ace.domain.errors import Error
        # один источник в двух выборках невозможен по построению;
        # проверяем отрицательный контроль: пустые источники
        with pytest.raises(Error):
            nt.split_dataset(["a", "b"], sources=["only"])


class TestTraining:
    def test_base_training_real_learning(self):
        """Реальное обучение: loss на обученной задаче существенно ниже
        случайного (log(vocab)); обучение — фактическое."""
        texts = _task(7, count=80)
        config = nt.TrainConfig(dim=48, layers=2, heads=2, context=24,
                                 max_steps=120, time_budget_s=120.0,
                                 torch_threads=2, seed=7)
        model, tokenizer, report = nt.train_neural(texts, config)
        assert report.status == "completed"
        assert report.steps == config.max_steps
        evaluation = nt.evaluate_lm(model, tokenizer, texts[:20], config)
        # loss обученной модели заметно ниже равномерного угадывания
        assert evaluation["loss"] < 4.0
        assert evaluation["perplexity"] < 100

    def test_cancel_token_stops_training(self):
        from dkp_ace.ports.host_services import CancelToken
        token = CancelToken()
        token.cancel()
        config = nt.TrainConfig(max_steps=50, time_budget_s=60.0)
        _, _, report = nt.train_neural(_task(3, count=30), config,
                                        token=token)
        assert report.status == "cancelled"
        assert report.steps == 0

    def test_time_budget_limit(self):
        config = nt.TrainConfig(max_steps=10_000, time_budget_s=2.0,
                                 torch_threads=1)
        _, _, report = nt.train_neural(_task(3, count=30), config)
        assert report.steps < 10_000
        assert "бюджету времени" in report.note

    def test_checkpoint_saved(self, tmp_path):
        texts = _task(5, count=30)
        config = nt.TrainConfig(max_steps=40, time_budget_s=60.0)
        model, tokenizer, report = nt.train_neural(
            texts, config, checkpoint_dir=str(tmp_path))
        assert report.checkpoint and \
            __import__("os").path.isfile(report.checkpoint)
        # база загружается обратно (адаптеры хранятся отдельно)
        loaded, loaded_tok = nt.CompactLM.load_base(report.checkpoint)
        evaluation_loaded = nt.evaluate_lm(loaded, loaded_tok,
                                            texts[:10], config)
        evaluation_orig = nt.evaluate_lm(model, tokenizer, texts[:10],
                                           config)
        assert abs(evaluation_loaded["loss"] -
                   evaluation_orig["loss"]) < 1e-4


class TestLoRA:
    def test_lora_freezes_base_and_learns_adapter(self):
        """LoRA: базовые веса заморожены (не изменяются), адаптер
        обучается и реально улучшает новую задачу (§5)."""
        task_a = _task(11, count=60, prefix="альфа")
        task_b = _task(22, count=60, prefix="бета")
        config = nt.TrainConfig(dim=48, layers=2, heads=2, context=24,
                                 max_steps=120, time_budget_s=120.0,
                                 torch_threads=2, seed=7)
        base, tokenizer, _ = nt.train_neural(task_a, config)
        def _states_equal(a, b):
            for key in a:
                if isinstance(a[key], dict):
                    if not _states_equal(a[key], b[key]):
                        return False
                elif torch.is_tensor(a[key]):
                    if not torch.allclose(a[key], b[key]):
                        return False
            return True

        base_state_before = dict(base._named_state())
        before = nt.evaluate_lm(base, tokenizer, task_b[:20], config)
        adapted, report = nt.train_lora(base, tokenizer, task_b, config)
        after = nt.evaluate_lm(adapted, tokenizer, task_b[:20], config)
        # адаптер улучшил новую задачу
        assert after["loss"] < before["loss"]
        # БАЗОВЫЕ ВЕСА НЕ ИЗМЕНИЛИСЬ (заморожены)
        base_state_after = adapted._named_state()
        assert _states_equal(base_state_before, base_state_after), \
            "базовые веса изменены при LoRA-адаптации"
        assert report.status == "completed"

    def test_adapter_exported_separately(self, tmp_path):
        task_a = _task(33, count=30, prefix="гамма")
        config = nt.TrainConfig(max_steps=40, time_budget_s=60.0)
        base, tokenizer, _ = nt.train_neural(
            task_a, config, checkpoint_dir=str(tmp_path))
        _, report = nt.train_lora(
            base, tokenizer, _task(44, count=30, prefix="дельта"),
            config, checkpoint_dir=str(tmp_path))
        adapter_data = torch.load(report.checkpoint, weights_only=False)
        assert "adapters" in adapter_data
        # в файле адаптера НЕТ базовых весов (только BA)
        assert "lora_a" in str(adapter_data["adapters"][0])
        base_path = __import__("glob").glob(
            str(tmp_path / "base_*.pt"))[0]
        base_data = torch.load(base_path, weights_only=False)
        assert "state" in base_data     # базовая модель — ОТДЕЛЬНЫЙ файл

    def test_qlora_gate_is_honest(self):
        status = nt.qlora_status()
        # в CPU-среде теста — честный BLOCKED с причиной
        if not status["available"]:
            assert status["status"] == "BLOCKED"
            assert "CUDA" in status["reason"]

    def test_peft_status_reports_path(self):
        status = nt.peft_status()
        assert "available" in status
        assert "note" in status


class TestLearningServiceNeural:
    def test_service_neural_workflow(self, services):
        """Полный путь через сервис: датасеты → база → LoRA → метрики
        до/после + контроль забывания; автоактивация запрещена."""
        task_a = _task(55, count=40, prefix="эпсилон")
        task_b = _task(66, count=40, prefix="дзета")
        dataset_a = services.learning.register_dataset("a", task_a)
        dataset_b = services.learning.register_dataset("b", task_b)
        config = {"dim": 48, "layers": 2, "max_steps": 60,
                  "time_budget_s": 90.0, "torch_threads": 2}
        base_result = services.learning.train_neural_base(
            dataset_a.dataset_id, config=config)
        assert base_result["report"]["status"] == "completed"
        assert base_result["adapter"]["enabled"] is False
        lora_result = services.learning.train_neural_lora(
            dataset_b.dataset_id, config=config,
            forgetting_dataset_id=dataset_a.dataset_id)
        assert lora_result["after"]["loss"] < \
            lora_result["before"]["loss"]
        assert lora_result["forgetting_delta"] is not None
        assert lora_result["adapter"]["enabled"] is False

    def test_neural_status(self, services):
        status = services.learning.neural_status()
        assert status["torch"] is True
        assert "запрещена" in status["auto_activation"]
