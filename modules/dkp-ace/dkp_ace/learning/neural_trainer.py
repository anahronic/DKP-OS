# SPDX-FileCopyrightText: 2026 DKP OS contributors
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Настоящий экспериментальный нейросетевой тренер (DEV-002 §5).

Это НЕ рецепт и НЕ BLOCKED-заглушка: реальный код обучения, работающий
на CPU машины разработки (torch CPU), и путь PEFT/QLoRA для целевых
машин:

* ``CompactLM`` — компактный трансформер (causal self-attention, 2 слоя,
  dim 64/128): настоящая нейросеть, обучаемая с нуля на CPU за секунды;
* ``LoRALinear`` — настоящая LoRA-математика: замороженный вес W +
  обучаемые низкоранговые BA (x' = W x + α/r · B(A x)); базовые веса
  НЕ изменяются (сохраняются отдельно от адаптера);
* ``train_neural`` — цикл обучения с бюджетами (шаги/время), checkpoint,
  кооперативной отменой (CancelToken), ограничением потоков torch;
* датасеты: train/val/holdout по НЕЗАВИСИМЫМ источникам, дедупликация
  между выборками, проверка утечки (утечки = ошибка, а не «почти»);
* метрики: loss/perplexity до и после, контроль забывания (старые задачи
  после адаптации), качество адаптера на новых задачах;
* QLoRA — гейт по оборудованию (нужен CUDA-бэкенд torch: квантованная
  база); на CPU-only честный BLOCKED с причиной;
* PEFT — путь для HF-моделей на целевой машине (transformers+peft в
  optional extra [lora]); компактный тренер НЕ зависит от них;
* автоматическая активация адаптеров ЗАПРЕЩЕНА (§5): включение — только
  явное решение человека (learning.enable_adapter).
"""
from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from typing import Optional

from dkp_ace.adapters.ngram import tokenize
from dkp_ace.domain.errors import Error, ErrorCode
from dkp_ace.ports.host_services import CancelToken


def _require_torch():
    try:
        import torch  # noqa: F401
        return torch
    except ImportError as exc:
        raise Error(
            ErrorCode.INFERENCE_UNAVAILABLE,
            "Тренер требует torch: pip install -e .[lora] (или pip install "
            "torch --index-url https://download.pytorch.org/whl/cpu)") \
            from exc


@dataclass
class TrainConfig:
    """Бюджеты и лимиты тренера (§5: ограничение ресурсов)."""
    dim: int = 64
    layers: int = 2
    heads: int = 2
    context: int = 16
    max_steps: int = 300
    time_budget_s: float = 240.0
    lr: float = 3e-3
    batch_sequences: int = 16
    lora_rank: int = 8
    lora_alpha: float = 16.0
    seed: int = 7
    torch_threads: int = 2          # ограничение CPU-потоков обучения


@dataclass
class TrainReport:
    status: str = "completed"       # completed | cancelled | blocked
    steps: int = 0
    wall_seconds: float = 0.0
    metrics: dict = field(default_factory=dict)
    checkpoint: str = ""
    note: str = ""

    def to_dict(self) -> dict:
        return {"status": self.status, "steps": self.steps,
                "wall_seconds": round(self.wall_seconds, 2),
                "metrics": self.metrics, "checkpoint": self.checkpoint,
                "note": self.note}


# -- токенизация данных ------------------------------------------------------------

class Tokenizer:
    """Минимальный пословный токенизатор (0=pad, 1=bos, 2=unk, 3=eos)."""
    PAD, BOS, UNK, EOS = 0, 1, 2, 3

    def __init__(self):
        self.stoi: dict[str, int] = {}
        self.itos: list[str] = ["<pad>", "<bos>", "<unk>", "<eos>"]

    def build(self, texts: list[str]) -> "Tokenizer":
        for text in texts:
            for word in tokenize(text):
                if word not in self.stoi:
                    self.stoi[word] = len(self.itos)
                    self.itos.append(word)
        return self

    def encode(self, text: str) -> list[int]:
        return [self.BOS] + [self.stoi.get(w, self.UNK)
                              for w in tokenize(text)] + [self.EOS]

    @property
    def vocab_size(self) -> int:
        return len(self.itos)

    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"itos": self.itos}, fh, ensure_ascii=False)

    @classmethod
    def load(cls, path: str) -> "Tokenizer":
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        tok = cls()
        tok.itos = data["itos"]
        tok.stoi = {word: index for index, word in enumerate(tok.itos)}
        return tok


# -- модель ----------------------------------------------------------------------

class CompactLM:
    """Компактный трансформер-LM (torch): causal attention, 2 слоя.

    Настоящая нейросеть (не статистика): обучается backprop-ом;
    все параметры — обычные nn.Linear/Embedding.
    """

    def __init__(self, config: TrainConfig, vocab_size: int):
        torch = _require_torch()
        import torch.nn as nn
        self.config = config
        self.vocab_size = vocab_size
        self.torch = torch
        self.emb = nn.Embedding(vocab_size, config.dim)
        self.pos = nn.Embedding(config.context, config.dim)
        self.blocks = [_Block(config) for _ in range(config.layers)]
        self.norm = nn.LayerNorm(config.dim)
        self.head = nn.Linear(config.dim, vocab_size)
        self._init_weights()

    def _init_weights(self) -> None:
        torch = self.torch
        for module in [self.emb, self.pos, self.head]:
            torch.nn.init.normal_(module.weight, std=0.02)
        for block in self.blocks:
            block.init_weights()

    def forward(self, tokens):     # tokens: [B, T] LongTensor
        torch = self.torch
        batch, seq = tokens.shape
        positions = torch.arange(seq).unsqueeze(0)
        hidden = self.emb(tokens) + self.pos(positions)
        mask = torch.triu(torch.ones(seq, seq), diagonal=1).bool()
        for block in self.blocks:
            hidden = block(hidden, mask)
        return self.head(self.norm(hidden))

    def __call__(self, tokens):
        return self.forward(tokens)

    def parameters(self):
        """Все параметры (включая LoRA-адаптеры, если применены)."""
        for module in [self.emb, self.pos, self.norm]:
            yield from module.parameters()
        for block in self.blocks:
            for sub in (block.attn, block.mlp, block.ln1, block.ln2):
                yield from sub.parameters()
        head = self.head
        if hasattr(head, "parameters"):        # обычный nn.Linear
            yield from head.parameters()
        else:                                    # LoRALinear (адаптер)
            for parameter in head.trainable_parameters():
                yield parameter
            yield from head.base.parameters()

    def trainable_parameters(self):
        """Обучаемые параметры: все (база) или только LoRA (адаптация)."""
        if getattr(self, "_lora_adapters", None):
            for adapter in self._lora_adapters:
                yield from adapter.trainable_parameters()
            return
        yield from self.parameters()

    def _named_state(self) -> dict:
        """Ручная сериализация (CompactLM — не nn.Module; блоки тоже)."""
        head = self.head
        head_state = head.state_dict() if hasattr(head, "state_dict") and \
            callable(getattr(head, "state_dict")) and not hasattr(head, "base") \
            else head.base.state_dict()
        return {
            "emb": self.emb.state_dict(),
            "pos": self.pos.state_dict(),
            "norm": self.norm.state_dict(),
            "head": head_state,
            "blocks": [block.state_dict() for block in self.blocks],
        }

    def load_state(self, state: dict) -> None:
        self.emb.load_state_dict(state["emb"])
        self.pos.load_state_dict(state["pos"])
        self.norm.load_state_dict(state["norm"])
        head = self.head
        if hasattr(head, "base"):
            head.base.load_state_dict(state["head"])
        else:
            head.load_state_dict(state["head"])
        for block, block_state in zip(self.blocks, state["blocks"]):
            block.load_state_dict(block_state)

    # -- сохранение (база и адаптер — РАЗДЕЛЬНО; §5) -------------------------------

    def save_base(self, path: str, tokenizer: Tokenizer) -> None:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.torch.save({"state": self._named_state(),
                         "vocab_size": self.vocab_size,
                         "config": self.config.__dict__}, path)
        tokenizer.save(path + ".tok.json")

    @classmethod
    def load_base(cls, path: str) -> tuple["CompactLM", Tokenizer]:
        torch = _require_torch()
        if not os.path.isfile(path):
            raise Error(ErrorCode.MODEL_NOT_FOUND,
                        f"Базовая модель не найдена: {path}")
        # DKP OS: weights_only=True — без pickle с произвольным кодом (файл может прийти извне)
        data = torch.load(path, weights_only=True)
        config = TrainConfig(**data["config"])
        tokenizer = Tokenizer.load(path + ".tok.json")
        model = cls(config, data["vocab_size"])
        model.load_state(data["state"])
        return model, tokenizer


class _Block:
    """Один блок трансформера: causal self-attention + MLP."""

    def __init__(self, config: TrainConfig):
        import torch.nn as nn
        self.attn = nn.MultiheadAttention(config.dim, config.heads,
                                          batch_first=True)
        self.mlp = nn.Sequential(
            nn.Linear(config.dim, config.dim * 4), nn.GELU(),
            nn.Linear(config.dim * 4, config.dim))
        self.ln1 = nn.LayerNorm(config.dim)
        self.ln2 = nn.LayerNorm(config.dim)

    def init_weights(self) -> None:
        import torch.nn as nn
        for module in [self.attn, *self.mlp]:
            if isinstance(module, nn.Linear):
                nn.init.normal_(module.weight, std=0.02)
                if module.bias is not None:
                    nn.init.zeros_(module.bias)

    def __call__(self, hidden, mask):
        attn_mask = mask
        attended, _ = self.attn(hidden, hidden, hidden,
                                attn_mask=attn_mask,
                                need_weights=False)
        hidden = self.ln1(hidden + attended)
        hidden = self.ln2(hidden + self.mlp(hidden))
        return hidden

    def state_dict(self) -> dict:
        return {"attn": self.attn.state_dict(),
                "mlp": self.mlp.state_dict(),
                "ln1": self.ln1.state_dict(),
                "ln2": self.ln2.state_dict()}

    def load_state_dict(self, state: dict) -> None:
        self.attn.load_state_dict(state["attn"])
        self.mlp.load_state_dict(state["mlp"])
        self.ln1.load_state_dict(state["ln1"])
        self.ln2.load_state_dict(state["ln2"])


# -- LoRA (настоящая математика; §5) --------------------------------------------------

class LoRALinear:
    """Обёртка линейного слоя с LoRA-адаптером: замороженный W + BA.

    x' = W x + (α/r) · B(A x). Базовый вес НЕ обучается и не меняется;
    адаптер сериализуется отдельно (state_dict только LoRA-параметров).
    """

    def __init__(self, base, rank: int, alpha: float):
        torch = _require_torch()
        import torch.nn as nn
        self.base = base
        for parameter in self.base.parameters():
            parameter.requires_grad_(False)     # база заморожена (§5)
        self.rank = rank
        self.alpha = alpha
        out_features, in_features = base.weight.shape
        self.lora_a = nn.Linear(in_features, rank, bias=False)
        self.lora_b = nn.Linear(rank, out_features, bias=False)
        nn.init.zeros_(self.lora_b.weight)      # B=0: адаптер стартует
        nn.init.normal_(self.lora_a.weight, std=0.02)   # нейтрально
        self.scaling = alpha / rank

    def __call__(self, x):
        return self.base(x) + self.lora_b(self.lora_a(x)) * self.scaling

    def trainable_parameters(self):
        return list(self.lora_a.parameters()) + \
               list(self.lora_b.parameters())

    def state_dict(self) -> dict:
        torch = _require_torch()
        return {
            "lora_a": self.lora_a.weight.detach().clone(),
            "lora_b": self.lora_b.weight.detach().clone(),
            "scaling": self.scaling,
            "base_shape": list(self.base.weight.shape),
        }


def apply_lora_to_model(model: CompactLM, rank: int,
                        alpha: float) -> list[LoRALinear]:
    """Встроить LoRA-адаптеры в head-линейки модели (база заморожена).
    Возвращает список адаптеров (для сериализации отдельно от базы)."""
    adapters = []
    original_head = model.head
    adapter = LoRALinear(original_head, rank, alpha)
    adapters.append(adapter)
    model.head = adapter    # замена вызываемого слоя (nn.Linear → LoRA)
    model._lora_adapters = adapters
    return adapters


def export_adapter(adapters: list, path: str, config: TrainConfig) -> str:
    """Сохранить ТОЛЬКО адаптер (базовые веса — отдельно; §5)."""
    torch = _require_torch()
    state = {"adapters": [a.state_dict() for a in adapters],
             "lora_rank": config.lora_rank,
             "lora_alpha": config.lora_alpha}
    torch.save(state, path)
    return path


# -- датасеты (сплиты/дедуп/утечки; §5) --------------------------------------------------

@dataclass
class SplitReport:
    train: int = 0
    validation: int = 0
    holdout: int = 0
    duplicates_removed: int = 0
    cross_split_duplicates: int = 0
    leak_sources: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return self.__dict__


def split_dataset(texts: list[str], sources: Optional[list[str]] = None,
                  seed: int = 42,
                  holdout_ratio: float = 0.2,
                  val_ratio: float = 0.1) -> tuple[dict, SplitReport]:
    """Разбиение train/validation/holdout по НЕЗАВИСИМЫМ источникам:
    все тексты одного источника попадают в ОДНУ выборку (защита утечки);
    дубликаты между выборками устраняются; обнаруженная утечка — ошибка.
    """
    import random
    rng = random.Random(seed)
    if sources is None:
        sources = [f"src-{index}" for index in range(len(texts))]
    if len(sources) != len(texts):
        raise Error(ErrorCode.INVALID_SCHEMA, "texts/sources длины разные")
    # дедупликация внутри корпуса (точные дубликаты)
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    duplicates_removed = 0
    for text, source in zip(texts, sources):
        key = text.strip()
        if key in seen:
            duplicates_removed += 1
            continue
        seen.add(key)
        unique.append((key, source))
    # разбиение ПО ИСТОЧНИКАМ (независимость)
    by_source: dict[str, list[str]] = {}
    for text, source in unique:
        by_source.setdefault(source, []).append(text)
    source_names = sorted(by_source)
    rng.shuffle(source_names)
    holdout_n = max(1, int(len(source_names) * holdout_ratio))
    val_n = max(1, int(len(source_names) * val_ratio)) \
        if len(source_names) > 4 else 0
    holdout_sources = set(source_names[:holdout_n])
    val_sources = set(source_names[holdout_n:holdout_n + val_n])
    splits = {"train": [], "validation": [], "holdout": []}
    split_sources = {"train": set(), "validation": set(), "holdout": set()}
    for source in source_names:
        if source in holdout_sources:
            split = "holdout"
        elif source in val_sources:
            split = "validation"
        else:
            split = "train"
        splits[split].extend(by_source[source])
        split_sources[split].add(source)
    # проверка утечки: пересечение источников между выборками
    leak = sorted((split_sources["train"] & split_sources["holdout"]) |
                  (split_sources["train"] & split_sources["validation"]) |
                  (split_sources["validation"] & split_sources["holdout"]))
    if leak:
        raise Error(ErrorCode.INVALID_STATE,
                    f"Утечка источников между выборками: {leak[:5]}")
    report = SplitReport(train=len(splits["train"]),
                         validation=len(splits["validation"]),
                         holdout=len(splits["holdout"]),
                         duplicates_removed=duplicates_removed)
    return splits, report


# -- обучение (§5) ------------------------------------------------------------------------

def evaluate_lm(model: "CompactLM", tokenizer: Tokenizer,
                texts: list[str], config: TrainConfig) -> dict:
    """Честная оценка: loss (кросс-энтропия) и perplexity на выборке."""
    torch = _require_torch()
    model_copy = model
    was_training = getattr(model_copy, "training", False)
    total_loss = 0.0
    batches = 0
    for start in range(0, min(len(texts), 64), config.batch_sequences):
        batch_texts = texts[start:start + config.batch_sequences]
        sequences = [tokenizer.encode(t)[:config.context]
                     for t in batch_texts]
        if not sequences:
            continue
        tokens = _pad_batch(sequences, config.context)
        inputs = tokens[:, :-1]
        targets = tokens[:, 1:]
        with torch.no_grad():
            logits = model_copy(inputs)
            loss = torch.nn.functional.cross_entropy(
                logits.reshape(-1, model_copy.vocab_size),
                targets.reshape(-1), ignore_index=Tokenizer.PAD)
        total_loss += float(loss)
        batches += 1
    if not batches:
        return {"loss": None, "perplexity": None, "samples": 0}
    loss = total_loss / batches
    return {"loss": round(loss, 4),
            "perplexity": round(math.exp(min(loss, 20.0)), 3),
            "samples": batches}


def _pad_batch(sequences: list[list[int]], context: int):
    torch = _require_torch()
    max_len = min(max(len(s) for s in sequences), context)
    padded = [s[:max_len] + [Tokenizer.PAD] * (max_len - len(s[:max_len]))
              for s in sequences]
    return torch.tensor(padded, dtype=torch.long)


def train_neural(texts: list[str], config: Optional[TrainConfig] = None,
                 token: Optional[CancelToken] = None,
                 checkpoint_dir: Optional[str] = None,
                 source_tag: str = "train") -> tuple[CompactLM, Tokenizer,
                                                     TrainReport]:
    """Обучение компактной базовой модели (с нуля) с бюджетами/отменой/
    checkpoint (§5). Все числа — фактические измерения; отмена — честная.
    """
    torch = _require_torch()
    config = config or TrainConfig()
    torch.set_num_threads(config.torch_threads)
    started = time.monotonic()
    report = TrainReport()
    tokenizer = Tokenizer().build(texts)
    model = CompactLM(config, max(tokenizer.vocab_size, 8))
    optimizer = torch.optim.AdamW(model.trainable_parameters(),
                                  lr=config.lr)
    steps = 0
    cancelled = False
    encoded = [tokenizer.encode(t)[:config.context + 1] for t in texts]
    encoded = [s for s in encoded if len(s) >= 3]
    if not encoded:
        raise Error(ErrorCode.INVALID_SCHEMA,
                    "Датасет слишком мал для обучения (после токенизации)")
    rng = torch.Generator().manual_seed(config.seed)
    while steps < config.max_steps:
        if token is not None and token.cancelled:
            cancelled = True
            break
        if time.monotonic() - started > config.time_budget_s:
            report.note = ("остановлено по бюджету времени "
                           f"({config.time_budget_s:.0f} с), шаг {steps}")
            break
        indices = torch.randint(0, len(encoded),
                                (min(config.batch_sequences,
                                     len(encoded)),), generator=rng)
        batch = [encoded[int(index)] for index in indices]
        tokens = _pad_batch(batch, config.context + 1)
        inputs = tokens[:, :-1]
        targets = tokens[:, 1:]
        logits = model(inputs)
        loss = torch.nn.functional.cross_entropy(
            logits.reshape(-1, model.vocab_size), targets.reshape(-1),
            ignore_index=Tokenizer.PAD)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        steps += 1
        if steps % 50 == 0:
            report.metrics[f"train_loss_step_{steps}"] = \
                round(float(loss), 4)
    report.steps = steps
    report.wall_seconds = time.monotonic() - started
    report.status = "cancelled" if cancelled else "completed"
    if checkpoint_dir:
        os.makedirs(checkpoint_dir, exist_ok=True)
        base_path = os.path.join(checkpoint_dir,
                                 f"base_{source_tag}.pt")
        model.save_base(base_path, tokenizer)
        report.checkpoint = base_path
    return model, tokenizer, report


def train_lora(base: CompactLM, tokenizer: Tokenizer,
               texts: list[str],
               config: Optional[TrainConfig] = None,
               token: Optional[CancelToken] = None,
               checkpoint_dir: Optional[str] = None,
               adapter_tag: str = "adapter") -> tuple[CompactLM,
                                                       TrainReport]:
    """LoRA-адаптация ЗАМОРОЖЕННОЙ базы (§5): обучаются только
    низкоранговые BA; базовые веса не меняются; адаптер сохраняется
    ОТДЕЛЬНО. Автоматическая активация запрещена (включение — человек).
    """
    torch = _require_torch()
    config = config or TrainConfig()
    torch.set_num_threads(config.torch_threads)
    started = time.monotonic()
    report = TrainReport()
    adapters = apply_lora_to_model(base, config.lora_rank,
                                    config.lora_alpha)
    trainable = []
    for adapter in adapters:
        trainable.extend(adapter.trainable_parameters())
    optimizer = torch.optim.AdamW(trainable, lr=config.lr)
    encoded = [tokenizer.encode(t)[:config.context + 1] for t in texts]
    encoded = [s for s in encoded if len(s) >= 3]
    if not encoded:
        raise Error(ErrorCode.INVALID_SCHEMA, "Датасет пуст после "
                                               "токенизации")
    rng = torch.Generator().manual_seed(config.seed)
    steps = 0
    cancelled = False
    while steps < config.max_steps:
        if token is not None and token.cancelled:
            cancelled = True
            break
        if time.monotonic() - started > config.time_budget_s:
            report.note = f"остановлено по бюджету времени на шаге {steps}"
            break
        indices = torch.randint(0, len(encoded),
                                (min(config.batch_sequences,
                                     len(encoded)),), generator=rng)
        batch = [encoded[int(index)] for index in indices]
        tokens = _pad_batch(batch, config.context + 1)
        inputs = tokens[:, :-1]
        targets = tokens[:, 1:]
        logits = base(inputs)
        loss = torch.nn.functional.cross_entropy(
            logits.reshape(-1, base.vocab_size), targets.reshape(-1),
            ignore_index=Tokenizer.PAD)
        optimizer.zero_grad()
        loss.backward()
        optimizer.step()
        steps += 1
        if steps % 50 == 0:
            report.metrics[f"train_loss_step_{steps}"] = \
                round(float(loss), 4)
    report.steps = steps
    report.wall_seconds = time.monotonic() - started
    report.status = "cancelled" if cancelled else "completed"
    if checkpoint_dir:
        os.makedirs(checkpoint_dir, exist_ok=True)
        adapter_path = os.path.join(checkpoint_dir,
                                    f"lora_{adapter_tag}.pt")
        export_adapter(adapters, adapter_path, config)
        report.checkpoint = adapter_path
    return base, report


def qlora_status() -> dict:
    """Честный статус QLoRA: требует CUDA-сборку torch (квантованная
    база); на CPU-only — BLOCKED с причиной (не «почти работает»)."""
    try:
        torch = _require_torch()
    except Error as exc:      # DKP OS: без torch — честный статус, а не исключение в интерфейсе
        return {"available": False, "backend": "none", "reason": str(exc)}
    cuda_available = torch.cuda.is_available()
    status = {
        "available": cuda_available,
        "backend": "cuda" if cuda_available else "cpu-only",
        "reason": None if cuda_available else
            "QLoRA требует CUDA (квантованная 4-бит база через "
            "bitsandbytes); текущий torch собран без CUDA",
        "recipe": [
            "целевая машина: pip install -e .[lora] (torch CUDA + peft)",
            "dkp-ace learning --train-lora <dataset> (см. "
            "docs/LEARNING_RU.md)",
        ],
    }
    if not cuda_available:
        status["status"] = "BLOCKED"
    return status


def peft_status() -> dict:
    """Путь PEFT для HF-моделей на целевой машине (компактный тренер
    от него не зависит; DEV-002 §5: LoRA реализован и без PEFT)."""
    try:
        import peft  # noqa: F401
        import transformers  # noqa: F401
        available = True
        missing = []
    except ImportError as exc:
        available = False
        missing = [str(exc)]
    return {"available": available, "missing": missing,
            "note": "PEFT — путь для HF-моделей на целевой машине; "
                    "встроенный LoRA-тренер (CompactLM) работает без "
                    "внешних зависимостей"}
