# -*- coding: utf-8 -*-
"""Контроль качества протокола MF (паритет с Планёркой, слово владелицы 01.12.2026).

Цепочка из четырёх точек и только в этом порядке (роль `control` в `data/models.json`):
`openrouter` (Клод через OpenRouter, `anthropic/claude-sonnet-5.5`) → `anthropic-relay` (релей 8320) →
`qwen-api` (DashScope) → `deepseek`. Слово владелицы 02.12.2026: контроль — на «Клод-оперроутере» ПЕРВЫМ;
DeepSeek — только аварийный хвост (это генератор), при его срабатывании в отчёте помечается «независимость
снижена». Контроль ничего не меняет в тексте: он оценивает итоговый протокол и дописывает служебный
раздел «## Контроль качества»; при отказе всех точек раздел честно говорит «контроль не выполнен», а не
«замечаний 0». Фактическая модель и `fallback_from` пишутся в журнал `data/logs/control_claude.jsonl` и в блок.

Вызов включается, когда у роли `control` есть точки и `MEETFLOW_KONTROL` не выключен (по умолчанию on).
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

ЗАГОЛОВОК = "## Контроль качества"
ШАГИ = ("draft", "verify", "fixes", "tasks", "agreements", "final")
_СХЕМА = '{"step_ok":true|false,"score":0-5,"issues":[{"what":"","why":"","quote":""}],"summary":""}'
_ПОДСКАЗКА = """Ты — независимый контролёр протокола встречи. Ничего не исправляй и не переписывай.
Оцени итоговый протокол: нет ли утверждений без опоры в источнике, противоречий источнику, перепутанных людей,
сроков и проектов. Ответ — строго один JSON без пояснений вокруг:
{schema}
Правила: step_ok=false — если есть хотя бы одно утверждение, меняющее факт; score 0–5 — общая годность;
в issues — что не так, почему и дословная цитата из протокола; summary — одна строка по-русски."""


def включено() -> bool:
    return os.environ.get("MEETFLOW_KONTROL", "on").strip().lower() not in ("off", "0", "false", "нет")


def _журнал_путь() -> Path:
    база = Path(os.environ.get("MEETFLOW_LOG_DIR") or Path(__file__).resolve().parents[2] / "data" / "logs")
    база.mkdir(parents=True, exist_ok=True)
    return база / "control_claude.jsonl"


def _записать(строка: dict) -> None:
    try:
        with open(_журнал_путь(), "a", encoding="utf-8") as ф:
            ф.write(json.dumps(строка, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001 — журнал не должен ронять сборку
        pass


def _разобрать_json(текст: str) -> dict | None:
    t = (текст or "").strip()
    if t.startswith("```"):
        t = t.strip("`")
        if t.lower().startswith("json"):
            t = t[4:]
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        return None
    try:
        данные = json.loads(t[a:b + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(данные, dict) or "step_ok" not in данные:
        return None
    данные.setdefault("score", None)
    данные.setdefault("issues", [])
    данные.setdefault("summary", "")
    return данные


def _перейти(ошибка: str) -> bool:
    """credit/quota/402/429/5xx/timeout — следующая точка; обычный 400/401 — стоп."""
    низ = (ошибка or "").lower()
    if any(к in низ for к in ("credit balance", "insufficient", "quota", "too many", "rate limit", "402", "429",
                              "billing")):
        return True
    if any(к in низ for к in ("http 5", "timeout", "timed out", "connection", "unavailable", "overloaded",
                              "не ответил")):
        return True
    return False


def точки_контроля():
    """Точки роли `control` по порядку. Нет роли/точек — пусто: контроль не выполняется, причина в журнале."""
    from ..connectors import llm_routes
    from ..connectors.llm_routes import PointLLM
    try:
        имена = llm_routes.role_chain("control")
        data = llm_routes.read() or {}
    except Exception:  # noqa: BLE001 — файла нет/не читается: контроля нет
        return []
    return [PointLLM(имя, data["endpoints"][имя]) for имя in имена if имя in (data.get("endpoints") or {})]


def контролировать(*, встреча: int, источник: str, протокол: str) -> dict | None:
    """Один контроль итогового протокола. None — выключено/не настроено/все точки отказали."""
    if not включено():
        return None
    точки = точки_контроля()
    if not точки:
        _записать({"ts": datetime.now().isoformat(timespec="seconds"), "meeting_id": встреча, "step": "final",
                   "skipped": "роль control не настроена"})
        return None
    вопрос = (f"Итоговый протокол перед сохранением:\n{(протокол or '')[:24000]}\n\n"
              f"Источник (фрагменты):\n{(источник or '')[:24000]}")
    подсказка = _ПОДСКАЗКА.format(schema=_СХЕМА)
    начало = time.monotonic()
    разобрано, ошибка, пробы = None, None, []
    точка = None
    for точка in точки:
        пробы.append(getattr(точка, "point", "") or getattr(точка, "name", ""))
        try:
            res = точка.complete(подсказка, вопрос, json_mode=True, temperature=0.0, purpose="control:final")
            разобрано = _разобрать_json(res.text)
            ошибка = None if разобрано is not None else "ответ не в формате JSON"
        except Exception as e:  # noqa: BLE001 — сбой контроля не роняет сборку
            разобрано, ошибка = None, str(e)[:300]
        if разобрано is not None:
            break
        if not _перейти(ошибка or ""):
            break
    fallback_from = пробы[0] if len(пробы) > 1 and пробы[-1] != пробы[0] else ""
    модель = getattr(точка, "model", "") if точка is not None else ""
    _записать({"ts": datetime.now().isoformat(timespec="seconds"), "meeting_id": встреча, "step": "final",
               "route": пробы[-1] if пробы else "", "verifier": модель, "ok": bool(разобрано and разобрано.get("step_ok")),
               "score": (разобрано or {}).get("score"), "issues": len((разобрано or {}).get("issues") or []),
               "sec": round(time.monotonic() - начало, 3), "error": ошибка, "tried": пробы,
               "fallback_from": fallback_from, "summary": (разобрано or {}).get("summary", "")})
    if разобрано is not None:
        разобрано.update({"step": "final", "route": пробы[-1] if пробы else "", "verifier": модель,
                          "tried": пробы, "fallback_from": fallback_from,
                          "ok": bool(разобрано.get("step_ok")),
                          "issues_count": len(разобрано.get("issues") or [])})
        return разобрано
    # Все точки отказали: возвращаем строку с причиной, чтобы блок сказал «не выполнен», а не молчал.
    return {"step": "final", "route": пробы[-1] if пробы else "", "verifier": модель,
            "ok": False, "score": None, "issues": 0, "tried": пробы, "fallback_from": fallback_from,
            "error": ошибка or "ни одна точка контроля не ответила", "summary": ""}


def блок_текст(строка: dict | None) -> str:
    """Служебный раздел в конец протокола: фактическая модель, fallback, честный статус."""
    if not строка:
        return ""
    if строка.get("skipped"):
        return f"{ЗАГОЛОВОК}\n\nКонтроль не выполнен: роль control не настроена. Замечаний нет, потому что проверки не было."
    модель = строка.get("verifier") or строка.get("route") or "модель"
    if строка.get("fallback_from"):
        модель += f" (переход с {строка['fallback_from']})"
    if строка.get("error"):
        return (f"{ЗАГОЛОВОК}\n\n- **Итоговый протокол** — {модель}: контроль НЕ выполнен — "
                f"{str(строка['error'])[:300]}. Замечаний нет, потому что проверка не состоялась.")
    вердикт = "ok" if строка.get("ok") else "есть замечания"
    if строка.get("score") is not None:
        вердикт += f", оценка {строка['score']}/5"
    строки = [ЗАГОЛОВОК, "",
              "- **Итоговый протокол** — " + модель + f": {вердикт}, замечаний "
              f"{int(строка.get('issues_count') if строка.get('issues_count') is not None else (строка.get('issues') or 0))}"]
    if строка.get("summary"):
        строки.append(f"  - {строка['summary']}")
    return "\n".join(строки)


def строка_build_note(строка: dict | None) -> str:
    if not строка:
        return ""
    модель = строка.get("verifier") or строка.get("route") or "модель"
    if строка.get("skipped"):
        return "контроль качества: не настроен"
    if строка.get("error"):
        return f"контроль качества: не выполнен ({str(строка['error'])[:80]})"
    s = f"контроль качества: {'ok' if строка.get('ok') else 'замечания'}"
    if строка.get("fallback_from"):
        s += f"; контроль: {модель} (переход с {строка['fallback_from']})"
    return s
