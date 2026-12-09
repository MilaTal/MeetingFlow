# -*- coding: utf-8 -*-
"""P1-6 (09.12.2026): скачивание локального судьи покрытия mDeBERTa-v3-base-xnli (MIT, ~580 МБ).

Качает ТОЛЬКО нужные для torch-инференса файлы (без onnx и дубля pytorch_model.bin) в папку
ВНЕ git: POKRYTIE_MODEL_DIR → VOICE_MODELS_DIR/mdeberta-nli → ~/.cache/pokrytie_audio/mdeberta-nli.
Сеть нужна только этому скрипту; сам судья (app/services/pokrytie_audio.py) работает офлайн.

Запуск: python -I scripts/skachat_model_pokrytiya_0912.py [--dir путь] [--force]
Файл-близнец: MeetFlow scripts/skachat_model_pokrytiya_0912.py (байт-в-байт, кроме перевода строк).
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

МОДЕЛЬ_ID = "MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7"
# fp32 ONNX — основной CPU-путь (torch-CPU на ЛМ медленный); int8 НЕ качаем по умолчанию:
# квантованный DeBERTa сильно теряет в entailment (замер 09.12), только запасной вручную.
НУЖНЫЕ = ["config.json", "model.safetensors", "spm.model", "tokenizer.json",
          "tokenizer_config.json", "special_tokens_map.json", "added_tokens.json",
          "onnx/model.onnx"]


def папка_по_умолчанию() -> Path:
    имя = os.environ.get("POKRYTIE_MODEL_DIR")
    if имя:
        return Path(имя)
    голос = os.environ.get("VOICE_MODELS_DIR")
    if голос:
        return Path(голос) / "mdeberta-nli"
    return Path.home() / ".cache" / "pokrytie_audio" / "mdeberta-nli"


def главное() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    разбор = argparse.ArgumentParser(description="Скачать судью покрытия P1-6 (mDeBERTa NLI)")
    разбор.add_argument("--dir", default=None, help="папка модели (по умолчанию POKRYTIE_MODEL_DIR/VOICE_MODELS_DIR)")
    разбор.add_argument("--force", action="store_true", help="перекачать, даже если веса уже есть")
    разбор.add_argument("--no-onnx", action="store_true", help="без ONNX-графа (только torch-веса)")
    арг = разбор.parse_args()
    папка = Path(арг.dir) if арг.dir else папка_по_умолчанию()
    нужные = [и for и in НУЖНЫЕ if not (арг.no_onnx and и.startswith("onnx/"))]
    if not арг.force and (папка / "model.safetensors").is_file() and (папка / "config.json").is_file():
        print(f"модель уже на месте: {папка} (--force чтобы перекачать)")
        return 0
    try:
        from huggingface_hub import snapshot_download
    except ImportError:
        print("нет huggingface_hub: python -m pip install huggingface_hub")
        return 1
    папка.mkdir(parents=True, exist_ok=True)
    print(f"качаю {МОДЕЛЬ_ID} → {папка} (torch-веса ~580 МБ + fp32 ONNX ~1,1 ГБ)")
    snapshot_download(repo_id=МОДЕЛЬ_ID, local_dir=str(папка), allow_patterns=нужные,
                      max_workers=4)
    готово = all((папка / и).is_file() for и in ("config.json", "model.safetensors", "spm.model"))
    print("ГОТОВО" if готово else "НЕ ПОЛНОЕ СКАЧИВАНИЕ — проверьте сеть и повторите")
    return 0 if готово else 1


if __name__ == "__main__":
    raise SystemExit(главное())