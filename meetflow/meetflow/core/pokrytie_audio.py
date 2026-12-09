# -*- coding: utf-8 -*-
"""P1-6 (09.12.2026): достоверная метрика покрытия протокола против АУДИО — локальный не-LLM судья.

Слово владелицы 09.12: «делай сразу в работу как рекомендуешь». Research («Пересмотр выноса
карточек — best practices и корректировки (09.12.2026).md», §4): AlignScore как есть НЕ годится
(English-only: RoBERTa + spaCy en_core_web_sm). Взят multilingual NLI
`MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7` (0.3B, MIT, XNLI ru 0.803,
transformers>=4.13, fp16 off) — независимый не-LLM судья «покрытие evidence к аудио»:
premise = чанк расшифровки (первичный источник — аудио, не шумный эталон секретаря),
hypothesis = утверждение/задача протокола; entailment-вероятность = оценка покрытия.

Агрегация в духе AlignScore: max по чанкам на утверждение, mean по утверждениям → покрытие
протокола [0..1]. Непокрытое — кандидаты в ДАЙДЖЕСТ (Tier 1), не лавина карточек; сам модуль
карточек не заводит. Без векторной БД, без API ($0 маржинально). Офлайн-пакет ПОСЛЕ сборки,
не per-request; судья покрытия — отдельный от control-судьи (roles.control не трогается).

Модуль ЧИСТЫЙ: текст на входе → оценки на выходе. Базу, расшифровки и журнал читает/пишет
вызывающий (харнесс `scripts/pokrytie_audio_zamer_0912.py`). Модель грузится ЛЕНИВО и ТОЛЬКО
из локальной папки (local_files_only=True, сеть в рантайме не нужна). Нет модели/библиотек —
graceful «нет_модели», сборка не роняется. Качество ~80 % (не 90 %): порог калибруется на
golden 20–30 встреч против АУДИО, не единственный критерий приёмки без калибровки.

Кэш модели ВНЕ git: `POKRYTIE_MODEL_DIR`, иначе `VOICE_MODELS_DIR/mdeberta-nli`, иначе
`~/.cache/pokrytie_audio/mdeberta-nli`. Скачивание: `scripts/skachat_model_pokrytiya_0912.py`.
Файл-близнец: MeetFlow `meetflow/core/pokrytie_audio.py` — байт-в-байт (кроме перевода строк,
как `klassifikator_tokenov`, `chistka_protokola`).

Бэкенды (POKRYTIE_BACKEND=auto|onnx|torch): на текущей ЛМ (VM, Xeon E5-2640 v4, без GPU)
torch-CPU путь mDeBERTa патологически медленный (~10 с/пара при 384 токенах, замер 09.12) —
полный pairwise по времени нереалистичен. Поэтому auto отдаёт приоритет ONNX Runtime с fp32-графом
`onnx/model.onnx` (тот же репо, MIT): fused-граф без einsum-накладных, CPU feasible.
int8 `onnx/model_quantized.onnx` — ТОЛЬКО запасной (замер 09.12: entailment известной пары
0.57 против 0.99 fp32 — квантование DeBERTa сильно сжимает логиты, для калибровки не годится).
torch остаётся fallback (GPU-машины). fp16 off везде (mDeBERTa не поддерживает).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import time
from pathlib import Path

МОДЕЛЬ_ID = "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7"
БЭКЕНД = os.environ.get("POKRYTIE_BACKEND", "auto")   # auto | onnx | torch
# fp32 первым: int8-квантованный DeBERTa заметно теряет (замер 09.12), только запасной.
_ONNX_Файлы = ("onnx/model.onnx", "onnx/model_quantized.onnx")

# Порог «покрыто» по entailment-вероятности лучшего чанка. Стартовое значение до калибровки
# на golden (research §4.4: порог калибровать, ~80 % качество NLI на русском).
ПОРОГ_ПОКРЫТО = float(os.environ.get("POKRYTIE_THRESHOLD", "0.50"))

# Чанк ~350 токенов (как AlignScore): русское слово ≈ 2–3 токена sentencepiece → ~140 слов.
ЧАНК_СЛОВ = 140
ПЕРЕХЛЁСТ_СЛОВ = 20          # перехлёст чанков, чтобы утверждение на границе не потерялось
ПРЕДЕЛ_УТВЕРЖДЕНИЙ = 200     # бюджет per-build: утверждений на протокол
ПРЕДЕЛ_ПАР = 12000           # бюджет per-build: пар чанк×утверждение (CPU feasible, офлайн)
МАКС_ТОКЕНОВ = 512           # окно mDeBERTa; premise режется, hypothesis сохраняется целиком

# Служебные разделы протокола — не утверждения о встрече, против аудио не проверяются.
СЛУЖЕБНЫЕ_РАЗДЕЛЫ = ("участники", "присутствовали", "контроль качества", "справочно",
                     "замечания", "отсеянные", "служебн")
# Шапки выгрузки/мета-строки — не речь встречи.
_МЕТА = re.compile(r"^(новая запись|дата:|длительность:|план[её]рка состоялась)", re.IGNORECASE)
_РАЗМЕТКА = re.compile(r"\*\*|__|`|\[([^\]]*)\]\([^)]*\)")
_ПРЕДЛОЖЕНИЕ = re.compile(r"(?<=[.!?…])\s+")
_ТАБЛИЦА_РАЗДЕЛИТЕЛЬ = re.compile(r"^[\s|:\-—–]+$")


def папка_модели() -> Path:
    """Где лежит локальная папка судьи. Модель в git не кладём; порядок: явная переменная
    POKRYTIE_MODEL_DIR → подпапка mdeberta-nli в VOICE_MODELS_DIR (общая база моделей голоса)
    → кэш пользователя. Папку переносят целиком между машинами контура."""
    имя = os.environ.get("POKRYTIE_MODEL_DIR")
    if имя:
        return Path(имя)
    голос = os.environ.get("VOICE_MODELS_DIR")
    if голос:
        return Path(голос) / "mdeberta-nli"
    return Path.home() / ".cache" / "pokrytie_audio" / "mdeberta-nli"


def _слова(текст: str) -> list[str]:
    return текст.split()


def чанки(текст: str | None, *, слов: int = ЧАНК_СЛОВ, перехлёст: int = ПЕРЕХЛЁСТ_СЛОВ) -> list[str]:
    """Расшифровка → чанки-premise. Строки реплик («[00:01:02] Имя: текст») не рвутся:
    имя говорящего — часть evidence. Длинная строка режется по словам. Перехлёст — хвост
    предыдущего чанка в начале следующего. Мета-шапки выгрузки пропускаются."""
    строки: list[str] = []
    for сырая in (текст or "").splitlines():
        строка = сырая.strip()
        if not строка or _МЕТА.match(строка):
            continue
        части = _слова(строка)
        if len(части) > слов:
            строки.extend(" ".join(части[i:i + слов]) for i in range(0, len(части), слов))
        else:
            строки.append(строка)
    итог: list[str] = []
    текущий: list[str] = []
    вес = 0
    for строка in строки:
        вес_строки = len(_слова(строка))
        if текущий and вес + вес_строки > слов:
            итог.append("\n".join(текущий))
            хвост: list[str] = []
            н = 0
            for с in reversed(текущий):
                к = len(_слова(с))
                if н + к > перехлёст:
                    break
                хвост.insert(0, с)
                н += к
            текущий, вес = хвост, н
        текущий.append(строка)
        вес += вес_строки
    if текущий:
        итог.append("\n".join(текущий))
    # подряд одинаковые чанки (перехлёст на короткой записи) — не удваиваем работу
    без_повторов: list[str] = []
    for ч in итог:
        if not без_повторов or без_повторов[-1] != ч:
            без_повторов.append(ч)
    return без_повторов


def _чистая_строка(строка: str) -> str:
    текст = _РАЗМЕТКА.sub(lambda m: m.group(1) or "", строка)
    return re.sub(r"\s+", " ", текст).strip()


def _предложения(строка: str) -> list[str]:
    return [п.strip() for п in _ПРЕДЛОЖЕНИЕ.split(строка) if п.strip()]


def _проверяемое(предложение: str) -> bool:
    """Утверждение о содержании встречи: не вопрос, не огрызок, не мета-шапка."""
    if len(предложение) < 20 or len(_слова(предложение)) < 4:
        return False
    if предложение.endswith("?") or _МЕТА.match(предложение):
        return False
    return True


def утверждения(content_md: str | None, *, предел: int = ПРЕДЕЛ_УТВЕРЖДЕНИЙ) -> list[str]:
    """Протокол (markdown) → проверяемые утверждения-hypothesis.

    Берутся содержательные предложения разделов и строки таблицы «Задачи» (задача +
    ответственный + срок). Служебные разделы («Участники», «Контроль качества», «Справочно»),
    заголовки, вопросы и мета-шапки не берутся. Порядок сохраняется, дубли снимаются,
    количество ограничено бюджетом per-build. Полноту извлечения модуль НЕ меряет —
    только верность заявленного (research §4.4: полнота отдельно, reestr_tem/покрытие тем)."""
    итог: list[str] = []
    виденные: set[str] = set()
    раздел = ""
    в_таблице_задач = False
    колонки: dict[str, int] = {}

    def _добавить(текст: str) -> None:
        текст = текст.strip()
        if len(текст) > 300:                     # hypothesis-бюджет окна 512 токенов
            текст = текст[:300].rsplit(" ", 1)[0] + "…"
        ключ = текст.casefold()
        if текст and ключ not in виденные and len(итог) < предел:
            виденные.add(ключ)
            итог.append(текст)

    for сырая in (content_md or "").splitlines():
        строка = сырая.strip()
        if not строка:
            continue
        if строка.startswith("#"):
            раздел = _чистая_строка(строка.lstrip("#")).casefold()
            в_таблице_задач = False
            колонки = {}
            continue
        служебный = any(раздел.startswith(с) for с in СЛУЖЕБНЫЕ_РАЗДЕЛЫ)
        if строка.startswith("|"):
            if служебный or _ТАБЛИЦА_РАЗДЕЛИТЕЛЬ.match(строка):
                continue
            клетки = [_чистая_строка(к) for к in строка.strip("|").split("|")]
            заголовок = any("задача" in к.casefold() for к in клетки) and any(
                "срок" in к.casefold() or "ответствен" in к.casefold() for к in клетки)
            if заголовок and not в_таблице_задач:
                в_таблице_задач = True
                колонки = {}
                for i, к in enumerate(клетки):
                    кн = к.casefold()
                    if "задача" in кн:
                        колонки["задача"] = i
                    elif "ответствен" in кн or "исполнител" in кн:
                        колонки["кто"] = i
                    elif "срок" in кн or "дата" in кн:
                        колонки["срок"] = i
                continue
            if в_таблице_задач and "задача" in колонки:
                задача = клетки[колонки["задача"]] if колонки["задача"] < len(клетки) else ""
                if not _проверяемое(задача):
                    continue
                текст = задача
                кто = клетки[колонки["кто"]] if "кто" in колонки and колонки["кто"] < len(клетки) else ""
                срок = клетки[колонки["срок"]] if "срок" in колонки and колонки["срок"] < len(клетки) else ""
                if кто and кто.casefold() not in ("не назначен", "не указан", "—", "-"):
                    текст += f" Ответственный: {кто}."
                if срок and срок.casefold() not in ("не указан", "не назначен", "—", "-"):
                    текст += f" Срок: {срок}."
                _добавить(текст)
            continue
        в_таблице_задач = False
        if служебный:
            continue
        for предложение in _предложения(_чистая_строка(строка)):
            if _проверяемое(предложение):
                _добавить(предложение)
    return итог


class СудьяПокрытия:
    """Локальный NLI-судья: entailment-вероятность пары (premise=чанк, hypothesis=утверждение).

    Ленивая загрузка: модель не трогается, пока не позвали `скорить`. Только локальная папка
    (local_files_only=True) — в рантайме сеть не нужна, мёртвые API (402/429) не задействованы.
    Бэкенд auto: ONNX Runtime (int8) если есть onnx-веса и onnxruntime — CPU feasible на ЛМ;
    иначе torch fp32 (fp16 off — mDeBERTa не поддерживает), CUDA если доступна.
    Для тестов судья подменяется любым объектом с `скорить(пары) -> list[float]`."""

    def __init__(self, папка: str | Path | None = None, устройство: str | None = None,
                 размер_пакета: int = 8, бэкенд: str | None = None):
        self.папка = Path(папка) if папка else папка_модели()
        self.устройство = устройство
        self.устройство_факт: str | None = None
        self.размер_пакета = max(1, int(размер_пакета))
        self.бэкенд = (бэкенд or БЭКЕНД).lower()
        self._модель = None
        self._сессия = None
        self._входы: set[str] = set()
        self._бэкенд_факт: str | None = None
        self._токенизатор = None
        self._индекс_entailment: int | None = None

    def _onnx_файл(self) -> Path | None:
        for имя in _ONNX_Файлы:
            путь = self.папка / имя
            if путь.is_file():
                return путь
        return None

    def _выбрать_бэкенд(self) -> tuple[str, str]:
        """(бэкенд, причина-если-не-готов). auto: ONNX если есть файл и onnxruntime,
        иначе torch. Явный бэкенд не переключается молча."""
        есть_onnx = self._onnx_файл() is not None
        есть_torch = any((self.папка / и).is_file() for и in ("model.safetensors", "pytorch_model.bin"))
        if self.бэкенд == "onnx":
            if not есть_onnx:
                return "onnx", f"нет ONNX-весов ({'/'.join(_ONNX_Файлы)}): {self.папка}"
            if importlib.util.find_spec("onnxruntime") is None:
                return "onnx", "не установлен onnxruntime (pip install onnxruntime)"
            return "onnx", ""
        if self.бэкенд == "torch":
            if not есть_torch:
                return "torch", f"нет torch-весов (model.safetensors): {self.папка}"
            if importlib.util.find_spec("torch") is None:
                return "torch", "не установлен torch (pip install torch)"
            return "torch", ""
        if есть_onnx and importlib.util.find_spec("onnxruntime") is not None:
            return "onnx", ""
        if есть_torch and importlib.util.find_spec("torch") is not None:
            return "torch", ""
        if not есть_onnx and not есть_torch:
            return "auto", f"в папке модели нет весов (model.safetensors/onnx): {self.папка}"
        return "auto", ("не установлен onnxruntime/torch под имеющиеся веса "
                        "(pip install -r requirements-pokrytie.txt)")

    def готовность(self) -> dict:
        """Можно ли скорить: папка, веса, токенизатор, библиотеки. БЕЗ загрузки модели и
        БЕЗ импорта torch/onnxruntime (дёшево, годится для проверки перед сборкой)."""
        причина = ""
        папка = self.папка
        бэкенд = self.бэкенд
        if not папка.is_dir():
            причина = f"нет папки модели: {папка} (скачайте scripts/skachat_model_pokrytiya_0912.py)"
        elif not (папка / "config.json").is_file():
            причина = f"в папке модели нет config.json: {папка}"
        elif not any((папка / и).is_file() for и in ("tokenizer.json", "spm.model")):
            причина = f"в папке модели нет токенизатора (spm.model/tokenizer.json): {папка}"
        elif importlib.util.find_spec("transformers") is None:
            причина = "не установлен transformers>=4.13 (pip install transformers sentencepiece)"
        else:
            бэкенд, причина = self._выбрать_бэкенд()
        return {"готов": not причина, "причина": причина, "папка": str(папка),
                "модель": МОДЕЛЬ_ID, "бэкенд": бэкенд}

    def _загрузить(self) -> None:
        if self._модель is not None or self._сессия is not None:
            return
        from transformers import AutoTokenizer
        готов = self.готовность()
        if not готов["готов"]:
            raise RuntimeError(готов["причина"])
        self._бэкенд_факт = готов["бэкенд"]
        self._токенизатор = AutoTokenizer.from_pretrained(str(self.папка), local_files_only=True)
        if self._бэкенд_факт == "onnx":
            import onnxruntime as ort
            # 8 потоков быстрее 16 на ЛМ (2 сокета, spin/NUMA; замер 09.12: 3.3 vs 1.4 пар/с).
            so = ort.SessionOptions()
            so.intra_op_num_threads = max(1, min(8, os.cpu_count() or 8))
            self._сессия = ort.InferenceSession(str(self._onnx_файл()), so,
                                                providers=["CPUExecutionProvider"])
            self._входы = {i.name for i in self._сессия.get_inputs()}
            self.устройство_факт = "cpu:onnx"
            cfg = json.loads((self.папка / "config.json").read_text(encoding="utf-8"))
            id2label = {int(k): str(v).casefold() for k, v in cfg.get("id2label", {}).items()}
        else:
            import torch
            from transformers import AutoModelForSequenceClassification
            self._модель = AutoModelForSequenceClassification.from_pretrained(
                str(self.папка), local_files_only=True)      # fp32 по умолчанию, fp16 off
            устройство = self.устройство or ("cuda" if torch.cuda.is_available() else "cpu")
            self._модель.to(устройство)
            self._модель.eval()
            self.устройство_факт = устройство
            id2label = {int(k): str(v).casefold() for k, v in self._модель.config.id2label.items()}
        self._индекс_entailment = next((i for i, l in id2label.items() if "entail" in l), None)
        if self._индекс_entailment is None:
            raise RuntimeError(f"в config модели нет класса entailment: {id2label}")

    def _логиты(self, пакет: list[tuple[str, str]]):
        """Логиты пакета на фактическом бэкенде (numpy для onnx, torch для torch)."""
        if self._бэкенд_факт == "onnx":
            import numpy as np
            вход = self._токенизатор(
                [p for p, _ in пакет], [h for _, h in пакет],
                padding=True, truncation="only_first", max_length=МАКС_ТОКЕНОВ,
                return_tensors="np")
            подача = {}
            for имя in self._входы:
                if имя in вход:
                    подача[имя] = вход[имя]
                elif имя == "token_type_ids":
                    подача[имя] = np.zeros_like(вход["input_ids"])
            return self._сессия.run(None, подача)[0]
        import torch
        вход = self._токенизатор(
            [p for p, _ in пакет], [h for _, h in пакет],
            padding=True, truncation="only_first", max_length=МАКС_ТОКЕНОВ,
            return_tensors="pt")
        вход = {k: v.to(self.устройство_факт) for k, v in вход.items()}
        with torch.no_grad():
            return self._модель(**вход).logits.float().cpu().numpy()

    def скорить(self, пары: list[tuple[str, str]]) -> list[float]:
        """Пары (premise, hypothesis) → entailment-вероятности [0..1], пакетно, no_grad.
        Окно 512 токена: premise режется (only_first), hypothesis сохраняется целиком."""
        if not пары:
            return []
        self._загрузить()
        import numpy as np
        # Пакеты по длине (меньше padding — быстрее на CPU); порядок оценок сохраняется.
        порядок = sorted(range(len(пары)), key=lambda i: len(пары[i][0]) + len(пары[i][1]))
        оценки: list[float] = [0.0] * len(пары)
        for i in range(0, len(порядок), self.размер_пакета):
            индексы = порядок[i:i + self.размер_пакета]
            логиты = np.asarray(self._логиты([пары[j] for j in индексы]), dtype="float64")
            логиты -= логиты.max(axis=1, keepdims=True)
            эксп = np.exp(логиты)
            вероятности = эксп[:, self._индекс_entailment] / эксп.sum(axis=1)
            for j, x in zip(индексы, вероятности):
                оценки[j] = float(x)
        return оценки


def _проредить(чанк_список: list[str], предел: int) -> list[str]:
    """Бюджет per-build: равномерно проредить чанки, чтобы пар ≤ предел (не молча)."""
    if предел >= len(чанк_список) or предел < 1:
        return чанк_список
    шаг = len(чанк_список) / предел
    return [чанк_список[int(i * шаг)] for i in range(предел)]


def оценить_покрытие(текст_записи: str | None, content_md: str | None = None, *,
                     список_утверждений: list[str] | None = None,
                     судья=None, порог: float = ПОРОГ_ПОКРЫТО,
                     предел_пар: int = ПРЕДЕЛ_ПАР,
                     предел_утверждений: int = ПРЕДЕЛ_УТВЕРЖДЕНИЙ,
                     слов_в_чанке: int = ЧАНК_СЛОВ,
                     перехлёст: int = ПЕРЕХЛЁСТ_СЛОВ) -> dict:
    """Покрытие протокола против АУДИО: max по чанкам на утверждение, mean по утверждениям.

    `текст_записи` — расшифровка аудио (первичный источник), `content_md` — протокол.
    Судья подменяется (тесты/другая модель). Нет модели/данных — graceful-состояние,
    не исключение: сборку это не роняет. Возвращает итог-словарь для журнала/отчёта/дайджеста."""
    начало = time.monotonic()
    итог: dict = {
        "состояние": "ок", "модель": МОДЕЛЬ_ID, "порог": порог,
        "покрытие": None, "доля_покрытых": None, "утверждений": 0, "чанков": 0, "пар": 0,
        "бюджет_урезан": False, "утверждения": [], "непокрытые": [],
        "причина": "", "устройство": None, "секунды": 0.0,
    }
    чанк_список = чанки(текст_записи, слов=слов_в_чанке, перехлёст=перехлёст)
    утв = список_утверждений if список_утверждений is not None else утверждения(
        content_md, предел=предел_утверждений)
    итог["чанков"] = len(чанк_список)
    итог["утверждений"] = len(утв)
    if not чанк_список:
        итог.update(состояние="нет_записи", причина="нет расшифровки аудио — мерить не против чего")
    elif not утв:
        итог.update(состояние="нет_утверждений", причина="в протоколе нет проверяемых утверждений")
    else:
        if судья is None:
            судья = СудьяПокрытия()
        готов = судья.готовность() if hasattr(судья, "готовность") else {"готов": True}
        if not готов.get("готов", True):
            итог.update(состояние="нет_модели", причина=готов.get("причина", "судья не готов"))
        else:
            урезано = False
            if len(чанк_список) * len(утв) > предел_пар:
                новый = _проредить(чанк_список, max(1, предел_пар // len(утв)))
                урезано = len(новый) < len(чанк_список)
                чанк_список = новый
                итог["чанков"] = len(чанк_список)
            пары = [(ч, у) for у in утв for ч in чанк_список]
            итог["пар"] = len(пары)
            итог["бюджет_урезан"] = урезано
            try:
                оценки = судья.скорить(пары)
                if len(оценки) != len(пары):
                    raise RuntimeError(f"судья вернул {len(оценки)} оценок на {len(пары)} пар")
            except Exception as exc:  # noqa: BLE001 — сбой судьи не роняет сборку
                итог.update(состояние="сбой_судьи", причина=f"{type(exc).__name__}: {exc}")
            else:
                строки_итог: list[dict] = []
                лучшие: list[float] = []
                н_чанков = len(чанк_список)
                for н, текст in enumerate(утв):
                    кусок = оценки[н * н_чанков:(н + 1) * н_чанков]
                    лучший = max(range(н_чанков), key=lambda j: кусок[j])
                    оценка = float(кусок[лучший])
                    лучшие.append(оценка)
                    строки_итог.append({
                        "текст": текст, "оценка": round(оценка, 4),
                        "покрыто": оценка >= порог, "чанк_индекс": лучший,
                    })
                покрытие = sum(лучшие) / len(лучшие)
                покрыто = sum(1 for s in строки_итог if s["покрыто"])
                итог.update(
                    покрытие=round(покрытие, 4),
                    доля_покрытых=round(покрыто / len(строки_итог), 4),
                    утверждения=строки_итог,
                    непокрытые=[s["текст"] for s in строки_итог if not s["покрыто"]],
                    устройство=getattr(судья, "устройство_факт", None),
                )
    итог["секунды"] = round(time.monotonic() - начало, 2)
    return итог


def строка_покрытия(итог: dict, *, предел: int = 220) -> str:
    """Короткая строка метрики для build_note/журнала (в документ протокола не идёт)."""
    состояние = итог.get("состояние")
    if состояние == "ок":
        покрыто = sum(1 for s in итог.get("утверждения", []) if s.get("покрыто"))
        всего = len(итог.get("утверждения", []))
        строка = f"покрытие аудио: {итог.get('покрытие'):.2f} ({покрыто}/{всего} утверждений)"
        if итог.get("непокрытые"):
            строка += f"; непокрыто {len(итог['непокрытые'])} — кандидаты в дайджест"
        if итог.get("бюджет_урезан"):
            строка += "; бюджет пар урезан"
    elif состояние == "нет_модели":
        строка = "покрытие аудио: не мерялось — нет локальной модели судьи P1-6"
    elif состояние == "нет_записи":
        строка = "покрытие аудио: нет расшифровки — мерить не против чего"
    elif состояние == "нет_утверждений":
        строка = "покрытие аудио: в протоколе нет проверяемых утверждений"
    else:
        строка = f"покрытие аудио: сбой судьи ({итог.get('причина', '')[:80]})"
    return строка[:предел]


def дайджест_кандидаты(итог: dict) -> list[dict]:
    """Непокрытые утверждения — кандидаты в дайджест Tier 1 (пакетом, не карточка на каждый
    пункт). Карточек модуль НЕ заводит: связь с пересмотром карточек — на стороне дайджеста."""
    if итог.get("состояние") != "ок":
        return []
    return [{"текст": s["текст"], "оценка": s["оценка"]}
            for s in итог.get("утверждения", []) if not s.get("покрыто")]


def записать_журнал(путь: str | Path, итог: dict) -> None:
    """JSONL-журнал замеров (как control_claude.jsonl): строка на замер, не роняет вызывающего."""
    try:
        путь = Path(путь)
        путь.parent.mkdir(parents=True, exist_ok=True)
        with open(путь, "a", encoding="utf-8") as ф:
            ф.write(json.dumps(итог, ensure_ascii=False, default=str) + "\n")
    except OSError:
        pass