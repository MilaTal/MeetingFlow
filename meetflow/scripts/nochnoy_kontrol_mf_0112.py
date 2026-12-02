# -*- coding: utf-8 -*-
"""Ночная активация контроля MF (02.12.2026): четыре точки и ключи, без вывода секретов.

Запуск ТОЛЬКО в ночное окно, после сигнала координатора/владелицы:
    python scripts/nochnoy_kontrol_mf_0112.py --apply
Без --apply — проверка плана, ничего не пишет.

Что делает:
  1) backup data/models.json и data/model_keys.local.json (рядом, с меткой времени);
  2) добавляет/правит точки: openrouter (Claude через OpenRouter, anthropic/claude-sonnet-5.5),
     anthropic-relay (127.0.0.1:8320, claude-sonnet-5-5), qwen-api (dashscope-intl compatible-mode, qwen4-max),
     deepseek (api.deepseek.com, deepseek-flash);
  3) переносит ключи из ПЛ-хранилища (planerka/webapp/data/model_keys.local.json) под имена MF-точек;
  4) ставит роль control = [openrouter, anthropic-relay, qwen-api, deepseek].
Слово владелицы 02.12.2026: контроль — на «Клод-оперроутере» (OpenRouter) ПЕРВЫМ; DeepSeek — только аварийный хвост.
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

MF = Path(r"P:\Technical\AI Projects\MeetFlow\meetflow")
PL_KEYS = Path(r"P:\Technical\AI Projects\Planerka\planerka\webapp\data\model_keys.local.json")
MODELS = MF / "data" / "models.json"
KEYS = MF / "data" / "model_keys.local.json"
APPLY = "--apply" in sys.argv
PROXY = "http://172.17.17.97:3128"

ТОЧКИ = {
    "openrouter": {
        "kind": "openrouter", "model": "anthropic/claude-sonnet-5.5",
        "key_source": "value", "proxy": PROXY,
        "note": "Клод через OpenRouter — ПЕРВАЯ точка контроля (слово владелицы 02.12.2026)",
    },
    "anthropic-relay": {
        "kind": "openai", "url": "http://127.0.0.1:8320/v1", "model": "claude-sonnet-5-5",
        "key_source": "value", "proxy": "none", "reasoning": "none", "max_tokens": 32000, "timeout_sec": 600,
        "note": "Anthropic_Claude через релей 127.0.0.1:8320 — вторая точка контроля (слово владелицы 01.12.2026)",
    },
    "qwen-api": {
        "kind": "openai", "url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "model": "qwen4-max",
        "key_source": "value", "proxy": "none", "max_tokens": 32000, "timeout_sec": 600,
        "note": "Qwen API (DashScope intl, compatible-mode) — третья точка контроля (слово владелицы 01.12.2026)",
    },
    "deepseek": {
        "kind": "openai", "url": "https://api.deepseek.com", "model": "deepseek-flash",
        "key_source": "value", "proxy": "none", "reasoning": "none", "max_tokens": 96000, "timeout_sec": 600,
        "note": "внешний DeepSeek — аварийный хвост контроля (это генератор; помечаем «независимость снижена»)",
    },
}
КЛЮЧИ = {"openrouter": "Клод-оперроутер",
         "anthropic-relay": "Anthropic_Claude/claude-sonnet-5-5",
         "qwen-api": "внешний Qwen4 (Qwen API)",
         "deepseek": "внешний deepseek-flash"}
ПОРЯДОК = ["openrouter", "anthropic-relay", "qwen-api", "deepseek"]

модели = json.loads(MODELS.read_text(encoding="utf-8"))
ключи = json.loads(KEYS.read_text(encoding="utf-8")) if KEYS.exists() else {"keys": {}}
пл_ключи = json.loads(PL_KEYS.read_text(encoding="utf-8")).get("keys", {})

print("план:")
print("  точки:", ", ".join(ТОЧКИ))
print("  роль control:", ПОРЯДОК)
print("  ключи из ПЛ:", ", ".join(f"{к} ← {з}" for к, з in КЛЮЧИ.items()))
print("  отсутствуют в ПЛ:", [з for з in КЛЮЧИ.values() if not (пл_ключи.get(з) or "").strip()])
if not APPLY:
    print("DRY-RUN: ничего не записано (запуск с --apply в ночное окно)")
    raise SystemExit(0)

метка = time.strftime("%Y%m%d-%H%M%S")
for путь in (MODELS, KEYS):
    if путь.exists():
        shutil.copy2(путь, путь.with_name(путь.name + f".do-kontrol-{метка}"))

models = модели
models.setdefault("endpoints", {})
for имя, ep in ТОЧКИ.items():
    models["endpoints"][имя] = {**models["endpoints"].get(имя, {}), **ep}
models.setdefault("roles", {})
models["roles"]["control"] = list(ПОРЯДОК)
# у роли не должно быть лишних точек — проверка перед записью
if models["roles"]["control"] != ПОРЯДОК:
    raise SystemExit("роль control не совпала с четырьмя точками — остановлено")
MODELS.write_text(json.dumps(models, ensure_ascii=False, indent=2), encoding="utf-8")

keys = ключи
keys.setdefault("keys", {})
for имя, источник in КЛЮЧИ.items():
    значение = (пл_ключи.get(источник) or "").strip()
    if not значение:
        raise SystemExit(f"в ПЛ нет ключа «{источник}» — контроль без него не активирую")
    keys["keys"][имя] = значение
KEYS.write_text(json.dumps(keys, ensure_ascii=False, indent=2), encoding="utf-8")

print("записано: models.json + ключи; backup с меткой", метка)
print("проверка роли:", models["roles"]["control"])
