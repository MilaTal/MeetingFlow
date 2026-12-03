# -*- coding: utf-8 -*-
"""GLM-проверка полноты протокола ДО контроля Клода (слово владелицы 03.12.2026).

Повод: NVIDIA GLM-5.3 Flash на spark-2 работает, Anthropic/Qwen ограничены, а ночная проверка
(`scripts/nightly_nvidia_check.py`) показала пользу. Теперь она в рабочем пути: после генерации и правок,
до `control_claude`, GLM сравнивает дайджест 15 тем реестра и протокол. Искажения возвращаются парами
«цитата → замена», код применяет их ТЕМ ЖЕ механизмом, что автофикс Клода (`pravka_po_zamechaniyam`),
с защитой отката (`стало_хуже`). Неразрешимые находки — карточкой в «Разбор», не в тело протокола.
Сбой/таймаут GLM сборку не блокирует. Выключатель `GLM_CHECK` (по умолчанию включён), вызов учитывается
в бюджете прогона (`llm_client`).
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

from . import pravka_po_zamechaniyam as пз

ПЕРЕМЕННАЯ = "GLM_CHECK"
ПРЕДЕЛ_ДИДЖЕСТА = 10_000
ПРЕДЕЛ_ПРОТОКОЛА = 16_000
ИМЯ_ТОЧКИ = "GLM-5.3 Flash (spark-2)"

_СИСТЕМ = (
    "Ты — проверяющий полноты протокола встречи. Сравни дайджест тем расшифровки и протокол. "
    "Найди ТОЛЬКО то, что прозвучало в темах, но отсутствует или искажено в протоколе: темы, термины, проекты. "
    "Не выдумывай, цитируй коротко. Для исправимого искажения верни патч: quote — ДОСЛОВНЫЙ фрагмент "
    "протокола, replacement — исправленный фрагмент (всё остальное слово в слово), why — кратко. "
    "Если тема/термин/проект ОТСУТСТВУЕТ, но его можно добавить в подходящий абзац — тоже верни патч: "
    "quote — последнее предложение этого абзаца дословно, replacement — оно же плюс 1–2 коротких предложения "
    "по теме/термину ТОЛЬКО из дайджеста. Если подходящего абзаца нет — верни issue, не патч. "
    "Верни не больше 8 патчей и 12 issues — самые существенные. "
    "Верни строго JSON без пояснений: "
    '{"patches": [{"quote": "…", "replacement": "…", "why": "…"}], '
    '"issues": [{"what": "…", "why": "…", "quote": "…"}], '
    '"coverage_note": "1-2 предложения", "verdict": "полный|частичный|неполный"}'
)


def включено() -> bool:
    return (os.environ.get(ПЕРЕМЕННАЯ) or "1").strip().lower() not in ("0", "false", "no", "off", "нет", "выкл")


def журнал_путь() -> Path:
    база = Path(os.environ.get("GLM_CHECK_LOG_DIR") or Path(__file__).resolve().parents[2] / "data" / "logs")
    return база / "glm_check.jsonl"


def _записать(строка: dict, путь: Path | None = None) -> None:
    try:
        p = путь or журнал_путь()
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as ф:
            ф.write(json.dumps(строка, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 — журнал не должен ронять сборку
        pass


def _дайджест(реестр: list[dict] | None, источник: str, протокол: str = "") -> str:
    """15 тем реестра с цитатами: сначала непокрытые по коду, затем остальные (как в nightly_nvidia_check)."""
    if реестр:
        выбранные = реестр
        try:
            from . import reestr_tem
            непокрытые = reestr_tem.покрытие(реестр, протокол or "").get("непокрытые") or []
            занятые = {id(t) for t in непокрытые}
            выбранные = (непокрытые + [t for t in реестр if id(t) not in занятые])[:15]
        except Exception:  # noqa: BLE001 — без покрытия берём первые темы
            выбранные = реестр[:15]
        строки = [f"{i}. {t.get('title') or ''} — {(t.get('цитата') or '')[:180]}"
                  for i, t in enumerate(выбранные, 1)]
        return "\n".join(строки)[:ПРЕДЕЛ_ДИДЖЕСТА]
    return (источник or "")[:ПРЕДЕЛ_ДИДЖЕСТА]


def первый_json(текст: str) -> str:
    """Первый корректный JSON-объект из ответа модели (бывает текст вокруг или два объекта подряд)."""
    t = str(текст or "")
    for i, ch in enumerate(t):
        if ch != "{":
            continue
        try:
            d, конец = json.JSONDecoder().raw_decode(t[i:])
        except json.JSONDecodeError:
            continue
        if isinstance(d, dict):
            return t[i:i + конец]
    return t


def _разобрать(ответ) -> dict | None:
    if isinstance(ответ, dict):
        return ответ
    текст = первый_json(str(ответ or "").strip())
    if not текст.strip():
        return None
    try:
        d = json.loads(текст)
    except json.JSONDecodeError:
        return None
    return d if isinstance(d, dict) else None


def проверить(*, встреча: int, источник: str, протокол: str, реестр: list[dict] | None = None,
              вызвать, завести_карточку=None, журнал: Path | None = None,
              модель: str = "") -> tuple[str, dict]:
    """Один GLM-проход до контроля. Возвращает (протокол, статистика). Мягкий отказ."""
    стат = {"включено": включено(), "вызовов": 0, "находок": 0, "применено": 0, "пропущено": 0,
            "карточек": 0, "секунд": 0.0, "модель": модель, "ошибка": "", "откат": ""}
    if not стат["включено"] or not (протокол or "").strip():
        return протокол, стат
    system = _СИСТЕМ
    user = (f"Встреча id={встреча}\n\nДАЙДЖЕСТ ТЕМ (реестр расшифровки):\n{_дайджест(реестр, источник, протокол)}\n\n"
            f"ПРОТОКОЛ:\n{(протокол or '')[:ПРЕДЕЛ_ПРОТОКОЛА]}")
    начало = time.monotonic()
    try:
        ответ = вызвать(system, user)
    except Exception as exc:  # noqa: BLE001 — GLM не блокирует сборку
        стат["ошибка"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        стат["секунд"] = round(time.monotonic() - начало, 1)
        _записать({"ts": datetime.now().isoformat(timespec="seconds"), "meeting_id": встреча, "step": "draft",
                   "ok": False, "error": стат["ошибка"], "model": стат["модель"], "sec": стат["секунд"]}, журнал)
        return протокол, стат
    стат["вызовов"] = 1
    стат["секунд"] = round(time.monotonic() - начало, 1)
    разобрано = _разобрать(ответ)
    if разобрано is None:
        стат["ошибка"] = "ответ не в формате JSON"
        _записать({"ts": datetime.now().isoformat(timespec="seconds"), "meeting_id": встреча, "step": "draft",
                   "ok": False, "error": стат["ошибка"], "model": стат["модель"], "sec": стат["секунд"]}, журнал)
        return протокол, стат
    патчи = [п for п in (разобрано.get("patches") or []) if isinstance(п, dict)]
    issues = [и for и in (разобрано.get("issues") or []) if isinstance(и, dict)]
    стат["находок"] = len(патчи) + len(issues)
    нерешённые: list[dict] = list(issues)
    if патчи:
        новый, применённые, пропущенные = пз.применить(протокол, патчи)
        причина = пз.стало_хуже(протокол, новый)
        if причина:
            стат["откат"] = причина
            нерешённые += [{"what": "патч отклонён: " + (п.get("why") or "правка ухудшила текст"),
                            "quote": п.get("quote") or "", "why": причина} for п in применённые]
        else:
            протокол = новый
            стат["применено"] = len(применённые)
        нерешённые += [{"what": п.get("why") or "патч не применён", "quote": п.get("quote") or "",
                        "why": п.get("почему") or "цитата не найдена"} for п in пропущенные]
    стат["пропущено"] = max(0, стат["находок"] - стат["применено"])
    if завести_карточку:
        for находка in нерешённые:
            try:
                завести_карточку(находка)
                стат["карточек"] += 1
            except Exception:  # noqa: BLE001 — карточка не должна ронять сборку
                pass
    _записать({"ts": datetime.now().isoformat(timespec="seconds"), "meeting_id": встреча, "step": "draft",
               "ok": True, "route": стат["модель"], "model": стат["модель"], "findings": стат["находок"],
               "applied": стат["применено"], "skipped": стат["пропущено"], "rollback": стат["откат"],
               "verdict": разобрано.get("verdict"), "coverage_note": (разобрано.get("coverage_note") or "")[:500],
               "sec": стат["секунд"]}, журнал)
    return протокол, стат


def строка(итог: dict | None) -> str:
    """Строка для build_note: что сделала GLM-проверка (пусто — шага не было)."""
    if not итог or not итог.get("включено") or not (итог.get("вызовов") or итог.get("ошибка")):
        return ""
    if итог.get("ошибка"):
        return f"GLM-проверка: не выполнена ({итог['ошибка'][:120]})"
    if итог.get("применено"):
        return f"GLM-проверка: правок {итог['применено']}, находок {итог.get('находок', 0)}"
    if итог.get("находок"):
        return f"GLM-проверка: находок {итог['находок']}, правок 0 (в «Разбор»)"
    return "GLM-проверка: замечаний нет"


def точка_glm():
    """Точка GLM из models.json (по имени или модели). None — точка не настроена."""
    from ..connectors import llm_routes
    data = llm_routes.read() or {}
    for имя, ep in (data.get("endpoints") or {}).items():
        if имя == ИМЯ_ТОЧКИ or "GLM-5.3" in str((ep or {}).get("model") or ""):
            return имя, dict(ep or {})
    return None, None
