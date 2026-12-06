# -*- coding: utf-8 -*-
"""Карта тем и частичная перегенерация MeetFlow (P2-3 MF, 07.12.2026 — зеркало Планёрки faa5aa04).

Пять улучшений ПЛ, перенесённые на архитектуру MF (Store/SQLite, H2-разделы протокола, `tablica_zadach`):

1. Детерминированные заголовки тем «Проект — действие — предмет» живут в `temy_smysl.заголовок_темы`
   (роль/«Говорящий N» срезается, мусорные оценки не становятся названием, ≤90 знаков). Здесь — стабильный
   id темы: hash окон источника и основного проекта, БЕЗ заголовка, чтобы переименование не ломало адресацию.
2. Привязка блок→тема взвешенная: основы + шинглы + цитата + заголовок + проект; у каждой привязки есть
   `match_reason` и уверенность. Тема без блоков помечается `нет_блоков` и не предлагается к перегенерации.
   Метрики покрытия пишутся в снимок: blocks_total/mapped/confident, block_coverage/confident_coverage,
   themes_with_blocks/theme_coverage.
3. Частичная проверка нового блока/темы: формат/контракт/сырое/длина/дубль — жёсткие (стоп), факты/опора —
   только по окну темы и мягкие (карточка + build_note). Чужие задачи и договорённости сверяются до/после.
4. Позиционирование: все новые блоки темы встают в ДОМИНИРУЮЩИЙ раздел (по числу блоков), старые блоки темы
   удаляются из всех разделов, факт переноса идёт в `section_moves` → build_note/карточку. Молчаливого
   переноса нет.
5. Пакет до 10 тем за прогон с общим бюджетом; Quick «по темам» — 0 вызовов модели; снимки сжаты
   (zlib+base64), TTL 90 дней, не больше 20 версий + действующая, уборка при старте (выключатель env).

Модель не вызывается картой, привязкой, Quick и проверками: только `перегенерировать` принимает
`модель(system, user) -> dict` (в веб-слое её даёт `MeetingPipeline`). Без модели частичная
перегенерация останавливается честно (`stopped`, «модель не подключена»), протокол не меняется.
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import logging
import re
import threading
import time
import zlib
from datetime import datetime, timedelta

from . import draft_checks, evidence_blokov, fakty_protokola, protocol_structure, temy_smysl
from .budget import BudgetExceeded
from .reestr_tem import _ОБЩИЕ
from .store import now

log = logging.getLogger(__name__)

# Порог «тема затронута» и привязки — как в ПЛ P2-3 (07.12.2026).
ПОРОГ_СХОДСТВА_СМЫСЛА = 0.65
ПОРОГ_СОВПАДЕНИЯ_ТЕМ = 0.45
ПОРОГ_БЛОК_ТЕМА = 0.18
МИН_ОСНОВ_БЛОКА = 2
ПОРОГ_УВЕРЕННОЙ_ПРИВЯЗКИ = 0.25

# Снимок тем рядом с версией протокола: 90 дней — как авто-удаление записей Zoom; хэш и метаданные остаются.
СРОК_ХРАНЕНИЯ_СНИМКОВ_ДНЕЙ = 90
ХРАНИТЬ_ВЕРСИЙ_СНИМКОВ = 20
МАКСИМУМ_ТЕМ_ЗА_ПРОГОН = 10

# Бюджет одной частичной перегенерации MF: один вызов на тему (задачи/единицы пересобирает полная сборка,
# частичная их не трогает — инвариант сохранности проверяется явно).
ПРЕДЕЛ_ВЫЗОВОВ_НА_ТЕМУ = 1
ПРЕДЕЛ_СЕКУНД_НА_ТЕМУ = 300
ПРЕДЕЛ_СТОИМОСТИ_НА_ТЕМУ = 0.03


# ---------------------------------------------------------------------------------------------------------------------
# Сжатие и чтение снимка
# ---------------------------------------------------------------------------------------------------------------------

def _норм(текст: str) -> str:
    return " ".join((текст or "").lower().replace("ё", "е").split())


def _sha(текст: str) -> str:
    return hashlib.sha256((текст or "").encode("utf-8")).hexdigest()


def _сжать_текст(текст: str) -> str:
    """Текст окна → zlib+base64; `text_sha` остаётся для сверки версии."""
    if not текст:
        return ""
    return base64.b64encode(zlib.compress(текст.encode("utf-8"), 9)).decode("ascii")


def _разжать_текст(код: str) -> str:
    if not код:
        return ""
    try:
        return zlib.decompress(base64.b64decode(код.encode("ascii"))).decode("utf-8")
    except Exception:  # noqa: BLE001 — старый/битый снимок не должен ронять показ и diff
        return ""


def _текст_темы(тема: dict) -> str:
    if not isinstance(тема, dict):
        return ""
    if тема.get("text"):
        return тема["text"] or ""
    return _разжать_текст(тема.get("text_z") or "")


def _текст_блока(блок: dict) -> str:
    if not isinstance(блок, dict):
        return ""
    if блок.get("text"):
        return блок["text"] or ""
    return _разжать_текст(блок.get("text_z") or "")


def _основной_проект(тема: dict) -> str:
    проекты = [p for p in (тема.get("projects") or []) if p]
    return _норм(проекты[0]) if проекты else ""


def _сжать_тему(тема: dict) -> dict:
    """Копия темы для хранения: text → text_z, text_sha сохраняется."""
    копия = {k: v for k, v in тема.items() if k not in ("text", "text_z")}
    текст = _текст_темы(тема)
    if текст:
        копия["text_z"] = _сжать_текст(текст)
        копия.setdefault("text_sha", _sha(_норм(текст)))
        копия["storage"] = "zlib+b64"
    return копия


def _сжать_блок(блок: dict) -> dict:
    копия = {k: v for k, v in блок.items() if k not in ("text", "text_z")}
    текст = _текст_блока(блок)
    if текст:
        копия["text_z"] = _сжать_текст(текст)
        копия.setdefault("text_sha", _sha(_норм(текст)))
    return копия


def _основы(текст: str) -> set[str]:
    from .reestr_tem import _основы as основы
    return основы(текст or "")


def _токены_основ(текст: str) -> list[str]:
    """Последовательность основ (не множество) — для шинглов соседних слов."""
    return [w[:5] for w in re.findall(r"[а-яёa-z0-9]{4,}", _норм(текст))
            if w not in _ОБЩИЕ and not w.isdigit()]


def _шинглы(токены: list[str], ширина: int = 2) -> set[str]:
    if len(токены) < ширина:
        return set(токены)
    return {" ".join(токены[i:i + ширина]) for i in range(len(токены) - ширина + 1)}


def _алиасы(store) -> dict[str, str]:
    итог: dict[str, str] = {}
    for p in store.q("SELECT name, aliases FROM projects WHERE deleted=0"):
        if not p.get("name"):
            continue
        try:
            варианты = json.loads(p.get("aliases") or "[]")
        except (TypeError, ValueError):
            варианты = []
        итог[p["name"]] = ", ".join(str(x) for x in варианты if x)
    return итог


def _источник(store, meeting_id: int) -> str:
    """Последняя действующая расшифровка встречи (как берёт сборка)."""
    row = store.q(
        "SELECT text FROM sources WHERE meeting_id=? AND kind='transcript' "
        "AND coalesce(removed_at,'')='' AND length(coalesce(text,''))>0 ORDER BY id DESC LIMIT 1",
        (meeting_id,))
    return (row[0]["text"] if row else "") or ""


def _протокол_версии(store, meeting_id: int, version: int | None = None) -> tuple[str, int]:
    """(protocol_md, version) для версии протокола; без номера — действующий протокол встречи."""
    if version is not None:
        row = store.q("SELECT protocol_md, version FROM protocol_versions WHERE meeting_id=? AND version=? "
                      "ORDER BY id DESC LIMIT 1", (meeting_id, int(version)))
        if row:
            return (row[0].get("protocol_md") or ""), int(row[0].get("version") or version)
    row = store.q("SELECT protocol_md FROM meetings WHERE id=?", (meeting_id,))
    if not row:
        return "", 0
    v = store.q("SELECT MAX(version) AS v FROM protocol_versions WHERE meeting_id=?", (meeting_id,))
    return (row[0].get("protocol_md") or ""), int((v[0].get("v") if v else 0) or 0)


# ---------------------------------------------------------------------------------------------------------------------
# Стабильные id и реестр тем
# ---------------------------------------------------------------------------------------------------------------------

def _текст_окон(тема: dict, строки: list[str]) -> str:
    куски = []
    for s, po in тема.get("windows") or []:
        куски.append("\n".join(строки[max(0, s - 1):po]))
    return "\n".join(k for k in куски if k)


def стабильный_id(тема: dict) -> str:
    """hash окон источника и основного проекта; заголовок НЕ входит (переименование не ломает карту)."""
    окна = "|".join(f"{int(s)}:{int(po)}" for s, po in sorted(тема.get("windows") or []))
    основа = f"{окна}|{_основной_проект(тема)}"
    return "t-" + hashlib.sha256(основа.encode("utf-8")).hexdigest()[:12]


def _подпись(тема: dict) -> str:
    """Человеческая подпись: проект уже стоит в детерминированном заголовке — второй раз не добавляем."""
    проекты = [p for p in (тема.get("projects") or []) if p]
    база = (тема.get("title") or "Обсуждение").strip()
    if len(проекты) == 1 and not _норм(база).startswith(_норм(проекты[0])):
        база = f"{проекты[0]} — {база}"
    return база[:100] + ("…" if len(база) > 100 else "")


def реестр_с_id(source_text: str, aliases: dict[str, str] | None = None) -> list[dict]:
    """Реестр смысловых тем со стабильными id, текстом окон (до 6000 знаков) и отпечатком."""
    строки = temy_smysl.строки_для_тем(source_text or "")
    темы = temy_smysl.темы(source_text or "", aliases or {})
    итог: list[dict] = []
    видели: set[str] = set()
    for тема in темы:
        tid = стабильный_id(тема)
        if tid in видели:                       # теоретическая коллизия — разводим окном
            tid = tid[:-2] + format(len(видели) % 97, "02d")
        видели.add(tid)
        текст = _текст_окон(тема, строки)[:6000]
        итог.append({
            "theme_id": tid,
            "title": тема.get("title") or "Обсуждение",
            "подпись": _подпись(тема),
            "line_from": тема.get("line_from"),
            "line_to": тема.get("line_to"),
            "windows": тема.get("windows") or [],
            "weight": тема.get("weight") or 0,
            "реплик": тема.get("реплик") or 0,
            "projects": тема.get("projects") or [],
            "kind": тема.get("kind") or "",
            "цитата": тема.get("цитата") or "",
            "text_sha": _sha(_норм(текст)),
            "text": текст,
        })
    return итог


def _блок_id(раздел: str, текст: str, занятые: set[str]) -> str:
    основа = hashlib.sha256(f"{_норм(раздел)}|{_норм(текст)}".encode("utf-8")).hexdigest()[:12]
    bid = "b-" + основа
    n = 2
    while bid in занятые:
        bid = f"b-{основа}-{n}"
        n += 1
    занятые.add(bid)
    return bid


def _проект_в_тексте(проект: str, текст: str) -> bool:
    """Проект назван в блоке целиком или первым значимым словом (для длинных юрлиц)."""
    п = _норм(проект)
    т = _норм(текст)
    if not п or not т:
        return False
    if п in т:
        return True
    слова = re.findall(r"[а-яёa-z0-9]{5,}", п)
    return bool(слова and слова[0] in т)


def _привязать_блок(блок: dict, темы: list[dict]) -> tuple[str | None, float, int, str]:
    """Блок → тема: основы + шинглы + цитата + заголовок + проектный сигнал (без модели).

    Возвращает `(theme_id, score, общих_основ, причина)`. Ложная привязка дешевле пропуска, но уверенная
    привязка (score ≥ 0.25) должна быть действительно близкой: по ней считается покрытие.
    """
    текст_блока = блок.get("раскрытие") or блок.get("текст") or ""
    основы_блока = _основы(текст_блока)
    if not основы_блока:
        return None, 0.0, 0, ""
    токены_блока = _токены_основ(текст_блока)
    шинглы_блока = _шинглы(токены_блока)
    проект_блока = (блок.get("проект") or "").strip()
    лучшее: tuple[str | None, float, int, str] = (None, 0.0, 0, "")
    for тема in темы:
        текст_темы = _текст_темы(тема)
        основы_темы = _основы(текст_темы)
        if not основы_темы:
            continue
        общие = len(основы_блока & основы_темы)
        доля = общие / max(1, len(основы_блока))
        шинглы_темы = _шинглы(_токены_основ(текст_темы))
        шингл = len(шинглы_блока & шинглы_темы) / max(1, len(шинглы_блока)) if шинглы_блока else 0.0
        цитата = _основы(тема.get("цитата") or "")
        цитата_доля = len(основы_блока & цитата) / max(1, min(len(основы_блока), len(цитата))) if цитата else 0.0
        название = _основы(тема.get("title") or "")
        название_доля = len(основы_блока & название) / max(1, len(название)) if название else 0.0
        score = 0.45 * доля + 0.20 * шингл + 0.15 * min(1.0, цитата_доля) + 0.10 * min(1.0, название_доля)
        причина = "основы"
        проекты_темы = [p for p in (тема.get("projects") or []) if p]
        совпал_проект = bool(проект_блока and проект_блока in проекты_темы)
        if not совпал_проект and проект_блока:
            совпал_проект = any(_проект_в_тексте(p, проект_блока) for p in проекты_темы)
        if not совпал_проект:
            совпал_проект = any(_проект_в_тексте(p, текст_блока) for p in проекты_темы)
        if совпал_проект:
            score += 0.25
            причина = "проект"
        elif проект_блока and проекты_темы:
            score -= 0.08                 # блок явно о другом проекте — не отдаём этой теме
        score = max(0.0, min(1.0, score))
        if (score, общие) > (лучшее[1], лучшее[2]):
            лучшее = (тема["theme_id"], round(score, 3), общие, причина)
    порог = 0.14 if лучшее[3] == "проект" else ПОРОГ_БЛОК_ТЕМА
    if лучшее[1] >= порог and (лучшее[2] >= МИН_ОСНОВ_БЛОКА or лучшее[3] == "проект"):
        return лучшее
    # Запасной путь MF (07.12.2026): длинные блоки протокола размывают взвешенную близость — доля основ
    # падает, хотя тема названа верно. Прежнее правило ПЛ (≥3 общих основ или доля ≥0.16) сохраняет
    # покрытие, но такая привязка помечается «основы (запасной)» и НЕ считается уверенной: точность
    # измеряется взвешенной близостью, а пропуск блока из карты дороже слабой привязки.
    if основы_блока:
        старое: tuple[str | None, float, int] = (None, 0.0, 0)
        for тема in темы:
            основы_темы = _основы(_текст_темы(тема))
            if not основы_темы:
                continue
            общие = len(основы_блока & основы_темы)
            доля = общие / max(1, len(основы_блока))
            if проект_блока and проект_блока in (тема.get("projects") or []):
                доля += 0.10
            if (общие, доля) > (старое[2], старое[1]):
                старое = (тема["theme_id"], round(доля, 3), общие)
        if старое[0] and (старое[2] >= 3 or старое[1] >= 0.16):
            return старое[0], min(0.24, max(лучшее[1], 0.19)), старое[2], "основы (запасной)"
    return None, лучшее[1], лучшее[2], лучшее[3]


def снимок(source_text: str, protocol_md: str, version: int,
           aliases: dict[str, str] | None = None, registry: list[dict] | None = None) -> dict:
    """Снимок версии: реестр тем + карта блоков H2-протокола + метрики покрытия."""
    темы = registry if registry is not None else реестр_с_id(source_text, aliases)
    блоки = protocol_structure.блоки_протокола(protocol_md or "")
    занятые: set[str] = set()
    карта: list[dict] = []
    for номер, блок in enumerate(блоки, 1):
        tid, score, общих, причина = _привязать_блок(блок, темы)
        текст = блок.get("текст") or ""
        карта.append({
            "block_id": _блок_id(блок.get("раздел") or "", текст, занятые),
            "theme_id": tid,
            "version": version,
            "index": номер,
            "line": блок.get("line"),
            "section": блок.get("раздел") or "",
            "project": блок.get("проект") or "",
            "text": текст,
            "text_sha": _sha(_норм(текст)),
            "match": score,
            "similarity": общих,
            "match_reason": причина,
        })
    by_theme = {b["theme_id"] for b in карта if b.get("theme_id")}
    уверенно = sum(1 for b in карта if b.get("theme_id") and b.get("match", 0) >= ПОРОГ_УВЕРЕННОЙ_ПРИВЯЗКИ)
    return {
        "version": 2,
        "protocol_version": int(version or 0),
        "source_digest": _sha(source_text or ""),
        "protocol_digest": _sha(protocol_md or ""),
        "created_at": now(),
        "themes": темы,
        "blocks": карта,
        "blocks_total": len(карта),
        "blocks_mapped": sum(1 for b in карта if b.get("theme_id")),
        "blocks_confident": уверенно,
        "block_coverage": round(sum(1 for b in карта if b.get("theme_id")) / max(1, len(карта)), 3),
        "confident_coverage": round(уверенно / max(1, len(карта)), 3),
        "themes_total": len(темы),
        "themes_with_blocks": len(by_theme),
        "theme_coverage": round(len(by_theme) / max(1, len(темы)), 3),
    }


def _реестр_хранение(данные: dict) -> dict:
    return {"version": 2,
            "themes": [_сжать_тему(t) for t in данные["themes"]],
            "source_digest": данные["source_digest"],
            "protocol_digest": данные["protocol_digest"],
            "created_at": данные["created_at"],
            "storage": "zlib+b64"}


def записать_снимок(store, meeting_id: int, version: int, source_text: str, protocol_md: str,
                    aliases: dict[str, str] | None = None) -> int | None:
    """Записать снимок версии; ошибка карты не должна ронять сохранение протокола (вызывающий ловит)."""
    данные = снимок(source_text or "", protocol_md or "", int(version or 0),
                    aliases if aliases is not None else _алиасы(store))
    реестр = json.dumps(_реестр_хранение(данные), ensure_ascii=False)
    блоки = json.dumps([_сжать_блок(b) for b in данные["blocks"]], ensure_ascii=False)
    было = store.q("SELECT id FROM theme_snapshots WHERE meeting_id=? AND version=? ORDER BY id DESC LIMIT 1",
                   (meeting_id, int(version or 0)))
    if было:
        store.update("theme_snapshots", int(было[0]["id"]), registry_json=реестр, blocks_json=блоки,
                     source_digest=данные["source_digest"], protocol_digest=данные["protocol_digest"],
                     created_at=данные["created_at"])
        row_id = int(было[0]["id"])
    else:
        row_id = store.insert("theme_snapshots", meeting_id=meeting_id, version=int(version or 0),
                              source_digest=данные["source_digest"],
                              protocol_digest=данные["protocol_digest"],
                              registry_json=реестр, blocks_json=блоки, created_at=данные["created_at"])
    почистить_снимки(store, meeting_id)
    return row_id


def карта_версии(store, meeting_id: int, version: int | None = None) -> dict | None:
    if version is not None:
        row = store.q("SELECT * FROM theme_snapshots WHERE meeting_id=? AND version=? ORDER BY id DESC LIMIT 1",
                      (meeting_id, int(version)))
    else:
        row = store.q("SELECT * FROM theme_snapshots WHERE meeting_id=? ORDER BY version DESC, id DESC LIMIT 1",
                      (meeting_id,))
    return row[0] if row else None


def обеспечить_карту(store, meeting_id: int, version: int | None = None) -> dict | None:
    """Карта версии, при необходимости построенная заново (правка полотна версию подняла, карты нет).

    Чтение не должно показывать устаревшую карту: сравниваем отпечаток протокола. Если он разошёлся,
    пишем снимок текущей версии — иначе тема без блоков врала бы после ручной правки.
    """
    протокол, actual = _протокол_версии(store, meeting_id, version)
    if not протокол:
        return карта_версии(store, meeting_id, version)
    карта = карта_версии(store, meeting_id, actual)
    if карта is not None:
        данные = снимок_из_карты(карта)
        if данные.get("protocol_digest") == _sha(протокол):
            return карта
    try:
        записать_снимок(store, meeting_id, actual, _источник(store, meeting_id), протокол)
    except Exception:  # noqa: BLE001 — карта не должна ронять показ/перегенерацию
        log.warning("Встреча id=%s: карта версии не пересобрана", meeting_id, exc_info=True)
    return карта_версии(store, meeting_id, actual)


def _json_dict(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        return json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}


def _json_list(raw) -> list:
    if isinstance(raw, list):
        return raw
    try:
        return json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []


def снимок_из_карты(карта: dict | None) -> dict:
    if not карта:
        return {"themes": [], "blocks": [], "source_digest": "", "protocol_digest": ""}
    реестр = _json_dict(карта.get("registry_json"))
    return {"themes": _json_list(реестр.get("themes")),
            "blocks": _json_list(карта.get("blocks_json")),
            "source_digest": реестр.get("source_digest") or карта.get("source_digest") or "",
            "protocol_digest": реестр.get("protocol_digest") or карта.get("protocol_digest") or "",
            "version": int(карта.get("version") or 0)}


def сжать_снимок(store, карта: dict) -> bool:
    """Старый снимок (полный text) → сжатый text_z. Возвращает True, если что-то сжали."""
    реестр = _json_dict(карта.get("registry_json"))
    темы = list(реестр.get("themes") or [])
    блоки = _json_list(карта.get("blocks_json"))
    был_текст = any(isinstance(t, dict) and t.get("text") for t in темы) or \
                any(isinstance(b, dict) and b.get("text") for b in блоки)
    if not был_текст:
        return False
    реестр["themes"] = [_сжать_тему(t) for t in темы]
    реестр["storage"] = "zlib+b64"
    store.update("theme_snapshots", int(карта["id"]),
                 registry_json=json.dumps(реестр, ensure_ascii=False),
                 blocks_json=json.dumps([_сжать_блок(b) for b in блоки], ensure_ascii=False))
    return True


def _время_строки(значение) -> datetime | None:
    try:
        return datetime.fromisoformat(str(значение or "").replace("Z", ""))
    except (TypeError, ValueError):
        return None


def почистить_снимки(store, meeting_id: int | None = None,
                     ttl_days: int = СРОК_ХРАНЕНИЯ_СНИМКОВ_ДНЕЙ,
                     keep_versions: int = ХРАНИТЬ_ВЕРСИЙ_СНИМКОВ) -> dict:
    """TTL и сжатие: старые версии удаляются, остальные переводятся в text_z.

    Храним не больше `keep_versions` последних снимков встречи и всё, что моложе `ttl_days`; снимок
    действующей версии не удаляется никогда. Хэш (`text_sha`) и карта блоков остаются — удаляется только
    полный текст окон, который можно восстановить из источника.
    """
    sql = "SELECT * FROM theme_snapshots"
    args: tuple = ()
    if meeting_id is not None:
        sql += " WHERE meeting_id=?"
        args = (meeting_id,)
    sql += " ORDER BY meeting_id, version DESC, id DESC"
    карты = store.q(sql, args)
    if not карты:
        return {"удалено": 0, "сжато": 0, "осталось": 0}
    текущие = {int(r["meeting_id"]): int(r["v"] or 0)
               for r in store.q("SELECT meeting_id, MAX(version) AS v FROM protocol_versions GROUP BY meeting_id")}
    граница = datetime.now() - timedelta(days=max(1, int(ttl_days)))
    по_встречам: dict[int, list[dict]] = {}
    for карта in карты:
        по_встречам.setdefault(int(карта["meeting_id"]), []).append(карта)
    удалено = сжато = 0
    for mid, список in по_встречам.items():
        for номер, карта in enumerate(список):
            создана = _время_строки(карта.get("created_at"))
            свежая = создана is not None and создана >= граница
            версия = int(карта.get("version") or 0)
            нужна = (номер < max(1, int(keep_versions)) or свежая
                     or версия == текущие.get(mid) or номер == 0)
            if not нужна:
                store.delete("theme_snapshots", int(карта["id"]))
                удалено += 1
                continue
            if сжать_снимок(store, карта):
                сжато += 1
    return {"удалено": удалено, "сжато": сжато, "осталось": len(карты) - удалено}


def мигрировать_снимки(store, ttl_days: int = СРОК_ХРАНЕНИЯ_СНИМКОВ_ДНЕЙ,
                       keep_versions: int = ХРАНИТЬ_ВЕРСИЙ_СНИМКОВ) -> dict:
    """Разовая миграция всех снимков: TTL + сжатие (вызывается при старте в фоне)."""
    return почистить_снимки(store, None, ttl_days, keep_versions)


def фоново_обслужить_снимки(store) -> None:
    """Стартовая уборка снимков в отдельном потоке: не задерживает запуск сервера."""
    def _работа() -> None:
        try:
            итог = мигрировать_снимки(store)
            if итог.get("удалено") or итог.get("сжато"):
                log.info("Снимки тем: удалено %s, сжато %s", итог.get("удалено"), итог.get("сжато"))
        except Exception:  # noqa: BLE001 — уборка не должна ронять старт
            log.warning("Уборка снимков тем не выполнена", exc_info=True)

    threading.Thread(target=_работа, name="theme-snapshot-gc", daemon=True).start()


# ---------------------------------------------------------------------------------------------------------------------
# Diff источника → авто-предложение затронутых тем (0 вызовов модели)
# ---------------------------------------------------------------------------------------------------------------------

_ЦИФРА = re.compile(r"\b\d[\d\s.,]*\s*(?:%|млн|тыс|руб|штук|короб|дн|дней|кг|тонн|шт)?\b", re.I)
_ДАТА = re.compile(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b")
_ИМЯ = re.compile(r"\b[А-ЯЁA-Z][а-яёa-z\-]{2,}\b")
_ИМЯ_СТОП = frozenset("""
поставка поставки обсудили обсуждение бюджет бюджета начали директор завтра сегодня также кроме после перед
если когда тогда только нужно надо есть будет можно решили договорились вопрос вопросы проект проекта итог
итоги результат результаты задача задачи срок сроки оплата монтаж объект работа работы информация
""".split())


def _факты(текст: str) -> set[str]:
    t = (текст or "").replace("ё", "е")
    итог = {m.group(0).strip().lower() for m in _ЦИФРА.finditer(t)}
    итог |= {m.group(0) for m in _ДАТА.finditer(t)}
    for m in _ИМЯ.finditer(t):
        слово = m.group(0)
        if len(слово) >= 3 and слово.lower() not in _ИМЯ_СТОП:
            итог.add(слово)
    return {x for x in итог if len(x) >= 2}


def _сходство_текста(а: str, б: str) -> float:
    оа, об = _основы(а), _основы(б)
    if not оа and not об:
        return 1.0
    return len(оа & об) / max(1, len(оа | об))


def _сопоставить_темы(старые: list[dict], новые: list[dict]) -> list[tuple[dict, dict | None, str]]:
    остаток = list(новые)
    пары: list[tuple[dict, dict | None, str]] = []
    по_id = {t["theme_id"]: t for t in остаток}
    for старая in старые:
        новая = по_id.get(старая["theme_id"])
        if новая is not None:
            пары.append((старая, новая, "id"))
            остаток.remove(новая)
            continue
        лучшая, сходство = None, 0.0
        for кандидат in остаток:
            с = _сходство_текста(_текст_темы(старая), _текст_темы(кандидат))
            if с > сходство:
                лучшая, сходство = кандидат, с
        if лучшая is not None and сходство >= ПОРОГ_СОВПАДЕНИЯ_ТЕМ:
            пары.append((старая, лучшая, f"текст {round(сходство, 2)}"))
            остаток.remove(лучшая)
        else:
            пары.append((старая, None, "пропала"))
    for новая in остаток:
        пары.append(({}, новая, "новая"))
    return пары


def дифф_источника(store, meeting_id: int, source_text: str | None = None,
                   карта: dict | None = None) -> dict:
    """Авто-предложение затронутых тем по diff источника (0 вызовов модели)."""
    if source_text is None:
        source_text = _источник(store, meeting_id)
    карта = карта or обеспечить_карту(store, meeting_id)
    if карта is None:
        return {"available": False, "reason": "нет сохранённой карты тем этой версии",
                "items": [], "source_digest": _sha(source_text or "")}
    старый = снимок_из_карты(карта)
    новые = реестр_с_id(source_text or "", _алиасы(store))
    пары = _сопоставить_темы(старый["themes"], новые)
    items: list[dict] = []
    for старая, новая, как in пары:
        if новая is None:
            items.append({"theme_id": старая.get("theme_id"), "title": старая.get("title"),
                          "подпись": старая.get("подпись") or старая.get("title"),
                          "kind": "removed", "similarity": 0.0,
                          "reasons": ["тема исчезла из источника — проверить вручную"],
                          "new_facts": [], "old_facts": sorted(_факты(_текст_темы(старая)))[:12]})
            continue
        если_новая = старая == {}
        if если_новая:
            items.append({"theme_id": новая["theme_id"], "title": новая.get("title"),
                          "подпись": новая.get("подпись"), "kind": "added", "similarity": 0.0,
                          "reasons": ["новая тема в источнике"],
                          "new_facts": sorted(_факты(_текст_темы(новая)))[:12], "old_facts": []})
            continue
        старый_текст, новый_текст = _текст_темы(старая), _текст_темы(новая)
        if _норм(старый_текст) == _норм(новый_текст):
            continue
        сходство = round(_сходство_текста(старый_текст, новый_текст), 3)
        новые_факты = sorted(_факты(новый_текст) - _факты(старый_текст))
        причины: list[str] = []
        if новые_факты:
            причины.append("новые факты: " + ", ".join(новые_факты[:6]))
        if сходство < ПОРОГ_СХОДСТВА_СМЫСЛА:
            причины.append(f"изменился смысл (сходство {int(сходство * 100)}%)")
        if not причины:
            continue
        items.append({"theme_id": новая["theme_id"], "title": новая.get("title"),
                      "подпись": новая.get("подпись"), "kind": "changed",
                      "similarity": сходство, "reasons": причины,
                      "new_facts": новые_факты[:12],
                      "old_facts": sorted(_факты(старый_текст))[:12],
                      "match": как})
    items.sort(key=lambda x: ({"added": 0, "changed": 1, "removed": 2}.get(x["kind"], 3), x.get("theme_id") or ""))
    с_блоками = {b.get("theme_id") for b in старый["blocks"] if b.get("theme_id")}
    for x in items:
        x["можно"] = x.get("theme_id") in с_блоками
        x["причина_нельзя"] = "" if x["можно"] else "нет блоков в протоколе"
    протокол, _v = _протокол_версии(store, meeting_id, старый.get("version"))
    return {"available": True, "items": items, "всего": len(items),
            "тем_в_старом": len(старый["themes"]), "тем_в_новом": len(новые),
            "source_digest": _sha(source_text or ""), "old_source_digest": старый.get("source_digest") or "",
            "старый_хэш": _sha(протокол)[:12]}


# ---------------------------------------------------------------------------------------------------------------------
# Поиск и замена блоков: позиционирование по H2
# ---------------------------------------------------------------------------------------------------------------------

def _найти_блок(строки: list[str], record: dict) -> tuple[int, int] | None:
    """(строка, сколько строк занимает блок). Блок — абзац до пустой строки; бывает и две строки."""
    текст = _норм(_текст_блока(record))
    if not текст:
        return None
    for i in range(len(строки)):
        if not строки[i].strip():
            continue
        for n in (1, 2, 3, 4, 5):
            if i + n > len(строки):
                break
            if _норм(" ".join(строки[i:i + n])) == текст:
                return i, n
            if not строки[i + n - 1].strip():
                break
    return None


def _индексы(content_md: str, records: list[dict]) -> tuple[list[dict], list[dict]]:
    """Разделить блоки темы на «ещё стоят как были» и «правлены/удалены человеком».

    Точное совпадение строки или склейки строк — блок не правился. Нет совпадения — правка человека
    (или блок удалён): такой блок не перезаписываем, а показываем карточкой.
    """
    строки = (content_md or "").split("\n")
    чистые, конфликты = [], []
    for record in records:
        текст = _текст_блока(record).strip()
        if not текст:
            continue
        место = record.get("line")
        if isinstance(место, int) and 0 <= место < len(строки) and _норм(строки[место]) == _норм(текст):
            чистые.append({**record, "_line": место, "_n": 1})
            continue
        найдено = _найти_блок(строки, record)
        if найдено is not None:
            чистые.append({**record, "_line": найдено[0], "_n": найдено[1]})
        else:
            место = record.get("line")
            текущий = ""
            if isinstance(место, int) and 0 <= место < len(строки):
                текущий = строки[место].strip()
            if not текущий:
                текущий = next((ln.strip() for ln in строки if (record.get("project") or "") and
                                ln.strip().startswith(f"**{record['project']}**")), "")
            конфликты.append({**record, "_current": текущий})
    return чистые, конфликты


def _доминирующий_раздел(чистые: list[dict]) -> str:
    """Раздел, где тема занимает больше всего блоков (при равенстве — больше знаков)."""
    счёт: dict[str, list[int]] = {}
    for б in чистые:
        раздел = б.get("section") or ""
        счёт.setdefault(раздел, [0, 0])
        счёт[раздел][0] += 1
        счёт[раздел][1] += len(_текст_блока(б))
    if not счёт:
        return ""
    return max(счёт, key=lambda x: (счёт[x][0], счёт[x][1]))


def _заменить_с_переносом(content_md: str, чистые: list[dict], конфликты: list[dict],
                           новые: list[str]) -> tuple[str, list[dict]]:
    """Заменить блоки темы, не «переезжая» между H2 молча.

    Все новые блоки встают в позицию первого заменяемого в ДОМИНИРУЮЩЕМ разделе темы. Если тема была в
    нескольких разделах, факт переноса возвращается списком `{из, в, блоков}` — он идёт в build_note и
    карточку. Абзац, почти совпавший с правкой человека, не вставляется: правка не должна дублироваться.
    """
    if not чистые or not новые:
        return content_md, []
    if конфликты:
        новые = [б for б in новые if all(_сходство_текста(б, _текст_блока(к)) < 0.60 for к in конфликты)]
    if not новые:
        return content_md, []
    строки = (content_md or "").split("\n")
    главный = _доминирующий_раздел(чистые)
    перенос: list[dict] = []
    по_разделам: dict[str, int] = {}
    for б in чистые:
        by = б.get("section") or ""
        по_разделам[by] = по_разделам.get(by, 0) + 1
    for раздел, количество in по_разделам.items():
        if раздел != главный:
            перенос.append({"из": раздел, "в": главный, "блоков": количество})
    в_главном = [int(б["_line"]) for б in чистые if (б.get("section") or "") == главный]
    вставка = min(в_главном) if в_главном else min(int(б["_line"]) for б in чистые)
    удалить: set[int] = set()
    for б in чистые:
        i = int(б["_line"])
        n = int(б.get("_n") or 1)
        удалить.update(range(i, min(len(строки), i + n)))
    до = sum(1 for i in удалить if i < вставка)
    строки = [ln for i, ln in enumerate(строки) if i not in удалить]
    позиция = max(0, вставка - до)
    if позиция > 0 and строки[позиция - 1].strip():
        строки.insert(позиция, "")
        позиция += 1
    вставка: list[str] = []
    for номер, блок in enumerate(новые):
        if номер:
            вставка.append("")          # блоки протокола MF разделяются пустой строкой
        вставка.append(блок)
    строки[позиция:позиция] = вставка
    if позиция + len(вставка) < len(строки) and строки[позиция + len(вставка)].strip():
        строки.insert(позиция + len(вставка), "")
    return "\n".join(строки), перенос


# ---------------------------------------------------------------------------------------------------------------------
# Частичная проверка нового блока/темы
# ---------------------------------------------------------------------------------------------------------------------

def _карточка(store, meeting_id: int, поле: str, источник: str, текущее: str, предлагаемое: str,
              цитата: str = "") -> None:
    """Карточка в «Разбор» без повторов: одна открытая на источник и текст."""
    try:
        rows = store.q("SELECT payload FROM cards WHERE meeting_id=? AND kind=? AND status='open' "
                       "ORDER BY id DESC LIMIT 20", (meeting_id, поле))
        for row in rows:
            payload = _json_dict(row.get("payload"))
            if (payload.get("source") or "") == источник and (payload.get("current") or "") == (текущее or "")[:500]:
                return
        meeting = store.get("meetings", meeting_id) or {}
        store.insert("cards", project_id=meeting.get("project_id"), meeting_id=meeting_id,
                     kind=поле, title=(предлагаемое or "")[:180] or "Проверка темы",
                     payload=json.dumps({"source": источник, "current": (текущее or "")[:500],
                                         "proposed": (предлагаемое or "")[:1000], "quote": (цитата or "")[:2000],
                                         "confidence": "low"}, ensure_ascii=False),
                     status="open", created_at=now())
    except Exception:  # noqa: BLE001 — карточка не должна ронять частичную сборку
        log.warning("Встреча id=%s: карточка темы не заведена", meeting_id, exc_info=True)


def проверить_новые_блоки(новые: list[str], фрагмент: str, тема: dict | None = None) -> dict:
    """Проверки частичной перегенерации ТОЛЬКО по новому блоку и окну темы (спор 3).

    Формат (пустое/сырое/длина/дубль) — жёсткий: при `issues` блок не применяется. Факты, опора и
    задачи/договорённости — мягкие: карточка и строка build_note, текст не блокируется. Полный контракт
    по всему протоколу в частичном режиме не гоняется: он относился бы к чужим темам.
    """
    текст = "\n\n".join(новые or [])
    тема = тема or {}
    формат = protocol_structure.проверить_блоки(новые or [], раздел=тема.get("section") or "")
    тех: list[dict] = []
    try:
        тех = list(draft_checks.mixed_alphabet(текст))
    except Exception:  # noqa: BLE001 — проверка не должна ронять частичную сборку
        log.warning("Частичная проверка: смешанный алфавит не проверен", exc_info=True)
    потерянные = без_опоры = []
    try:
        потерянные = fakty_protokola.потерянные(фрагмент or "", текст)
        без_опоры = fakty_protokola.без_опоры(текст, фрагмент or "")
    except Exception:  # noqa: BLE001
        log.warning("Частичная проверка: факты темы не сверены", exc_info=True)
    опора = {}
    try:
        опора = evidence_blokov.привязать_блоки(новые or [], фрагмент or "")
    except Exception:  # noqa: BLE001
        log.warning("Частичная проверка: опора блоков не проверена", exc_info=True)
    issues = list(формат.get("issues") or []) + [x.get("note") or str(x) for x in тех if isinstance(x, dict)]
    warnings = list(формат.get("warnings") or [])
    if потерянные:
        warnings.append("факты темы не вошли: " + ", ".join(str(x.get("показ")) for x in потерянные[:6]))
    if без_опоры:
        warnings.append("факты без опоры в окне: " + ", ".join(str(x.get("показ")) for x in без_опоры[:6]))
    if опора.get("без_опоры"):
        warnings.append(f"блоков без опоры: {опора['без_опоры']} из {опора.get('блоков', 0)}")
    строка = (f"частичная проверка: формат {'ок' if формат.get('ok') else 'ошибка'}, "
              f"факты потеряны {len(потерянные)}, без опоры {len(без_опоры)}, "
              f"опора {опора.get('привязано', 0)}/{опора.get('блоков', 0)}")
    return {"ok": not issues, "issues": issues, "warnings": warnings,
            "format": формат, "facts_lost": потерянные, "facts_unsupported": без_опоры,
            "evidence": опора, "note": строка}


def _новые_блоки(текст: str) -> list[str]:
    """Абзацы ответа модели → строки блоков протокола. Сырой транскрипт и заголовки отбрасываются."""
    готовые: list[str] = []
    for абзац in re.split(r"\n\s*\n", текст or ""):
        строка = " ".join(абзац.split())
        if len(строка) < 10:
            continue
        if строка.startswith(("#", "|", "- ", "* ", "> ")):
            continue
        if re.search(r"\[\d{1,2}:\d{2}(?::\d{2})?\]|Говорящий\s*\d+\s*:", строка, re.I):
            continue
        готовые.append(строка)
    return готовые


# ---------------------------------------------------------------------------------------------------------------------
# Бюджет и промпт одной темы
# ---------------------------------------------------------------------------------------------------------------------

class _Бюджет:
    """Счётчик бюджета одной частичной перегенерации: вызовы и секунды (деньги считает RunBudget MF)."""

    def __init__(self, вызовов: int = ПРЕДЕЛ_ВЫЗОВОВ_НА_ТЕМУ, секунд: float = ПРЕДЕЛ_СЕКУНД_НА_ТЕМУ,
                 стоимость: float = ПРЕДЕЛ_СТОИМОСТИ_НА_ТЕМУ):
        self.вызовов = int(вызовов)
        self.секунд = float(секунд)
        self.стоимость = float(стоимость)
        self.начало = time.monotonic()
        self.сделано = 0

    def отметить_вызов(self) -> None:
        self.сделано += 1

    def состояние(self) -> dict:
        return {"calls": self.сделано, "seconds": round(time.monotonic() - self.начало, 1),
                "cost_usd": 0.0}

    def превышен(self) -> str | None:
        состояние = self.состояние()
        if состояние["calls"] > self.вызовов:
            return f"вызовов {состояние['calls']} при пределе {self.вызовов}"
        if состояние["seconds"] > self.секунд:
            return f"время {состояние['seconds']} с при пределе {self.секунд} с"
        return None


def _проекты_для_промпта(store) -> list[str]:
    return [p["name"] for p in store.q("SELECT name FROM projects WHERE deleted=0 AND archived=0 ORDER BY id")
            if p.get("name")]


def _промпт_темы(store, meeting: dict, тема: dict, фрагмент: str) -> tuple[str, str]:
    факты = fakty_protokola.чек_лист(фрагмент)
    проекты = ", ".join(тема.get("projects") or []) or "(проект в теме не назван)"
    system = ("Ты готовишь «Протокол встречи» MeetFlow по одной теме (частичная перегенерация). "
              "Пиши только по записи встречи: без выдумок, оценок и служебных пометок.")
    user = (
        f"Дата встречи: {meeting.get('date') or ''}. Название: {meeting.get('label') or ''}.\n\n"
        f"### Тема {тема.get('theme_id')}: {тема.get('title') or 'Обсуждение'}\n"
        f"Проекты темы: {проекты}. Окна записи: {тема.get('windows')}.\n\n"
        + (f"### Факты, которые прозвучали — ВНЕСИ КАЖДЫЙ\n{факты}\n\n" if факты else "")
        + f"### Запись встречи — только строки этой темы\n{фрагмент}\n\n"
        "Верни СТРОГО JSON {\"protocol_md\": \"…\"}. В protocol_md — только абзацы этой темы: "
        "1–3 блока в формате MeetFlow `**Проект** – текст` или `**Метка:** текст` "
        "(метки: Сделано, Блокирующий фактор, Решение, Открытый вопрос), 300–600 знаков, "
        "без заголовков ##, без таблиц, без таймкодов и без служебных пометок. "
        "Не пиши другие темы и не повторяй прошлый протокол."
    )
    return system, user


def _тема_по_id(темы: list[dict], theme_id: str, эталон: dict | None = None) -> dict | None:
    """Тема по стабильному id; если id сменился (границы/проект) — лучшая по тексту эталона."""
    точная = next((t for t in темы if t.get("theme_id") == theme_id), None)
    if точная is not None:
        return точная
    if not эталон:
        return None
    эталон_текст = _текст_темы(эталон)
    лучшая, сходство = None, 0.0
    for тема in темы:
        с = _сходство_текста(эталон_текст, _текст_темы(тема))
        if с > сходство:
            лучшая, сходство = тема, с
    return лучшая if сходство >= ПОРОГ_СОВПАДЕНИЯ_ТЕМ else None


# ---------------------------------------------------------------------------------------------------------------------
# Частичная перегенерация: пакет до 10 тем, один новый протокол за прогон
# ---------------------------------------------------------------------------------------------------------------------

def _ids_задач(store, meeting_id: int) -> set[int]:
    return {int(x["id"]) for x in store.q("SELECT id FROM tasks WHERE source_meeting_id=?", (meeting_id,))}


def _ids_договорённостей(store, meeting_id: int) -> set[int]:
    return {int(x["id"]) for x in store.q(
        "SELECT id FROM units WHERE meeting_id=? AND kind IN ('agreement','decision')", (meeting_id,))}


def _сохранить_причину(store, meeting_id: int, итог: dict) -> None:
    """Пометка на полях: карточка частичной перегенерации с тем же payload, что вернул вызов."""
    try:
        meeting = store.get("meetings", meeting_id) or {}
        темы = ", ".join(итог.get("theme_titles") or итог.get("theme_ids") or [])[:180]
        title = f"Частичная перегенерация: {темы or '—'} ({итог.get('status') or 'applied'})"[:200]
        store.insert("cards", project_id=meeting.get("project_id"), meeting_id=meeting_id,
                     kind="theme_regeneration", title=title,
                     payload=json.dumps(итог, ensure_ascii=False, default=str),
                     status="open", created_at=now())
    except Exception:  # noqa: BLE001 — аудит не должен менять исход
        log.warning("Встреча id=%s: пометка частичной перегенерации не записана", meeting_id, exc_info=True)


def перегенерировать(store, meeting_id: int, version: int, theme_ids: list[str],
                     reason: str = "", source_text: str | None = None,
                     model=None, бюджет: _Бюджет | None = None) -> dict:
    """Перегенерировать выбранные темы одним прогоном и заменить только их блоки.

    Пакет до `МАКСИМУМ_ТЕМ_ЗА_ПРОГОН` тем с общим бюджетом. Одна новая версия протокола на прогон:
    блоки всех тем собираются в памяти и сохраняются один раз. Тема без блоков не предлагается, а здесь
    получает `conflict`; модель для неё не зовётся. `model(system, user) -> dict` — вызов модели; без
    модели прогон честно останавливается, протокол не меняется.
    """
    theme_ids = list(dict.fromkeys(str(x) for x in (theme_ids or []) if str(x).strip()))
    theme_ids = theme_ids[:МАКСИМУМ_ТЕМ_ЗА_ПРОГОН]
    if not theme_ids:
        return {"status": "skipped", "reason": "не выбрана тема", "themes": []}
    meeting = store.get("meetings", meeting_id)
    if not meeting:
        return {"status": "skipped", "reason": "встреча не найдена", "themes": []}
    if source_text is None:
        source_text = _источник(store, meeting_id)
    протокол_версии, _v = _протокол_версии(store, meeting_id, version)
    if not протокол_версии:
        return {"status": "skipped", "reason": "нет протокола этой версии — сначала полная сборка", "themes": []}
    карта = обеспечить_карту(store, meeting_id, version)
    if карта is None:
        return {"status": "skipped", "reason": "нет карты тем этой версии", "themes": []}
    старый_снимок = снимок_из_карты(карта)
    протокол, actual_version = _протокол_версии(store, meeting_id, int(карта.get("version") or version))
    if not протокол:
        return {"status": "skipped", "reason": "нет текста протокола этой версии", "themes": []}

    исходы: list[dict] = []
    планы: list[dict] = []
    for theme_id in theme_ids:
        тема = next((t for t in старый_снимок["themes"] if t.get("theme_id") == theme_id), None)
        if тема is None:
            исходы.append({"theme_id": theme_id, "status": "skipped", "reason": "тема не найдена в карте версии"})
            continue
        записи = [b for b in старый_снимок["blocks"] if b.get("theme_id") == theme_id]
        if not записи:
            _карточка(store, meeting_id, "theme_conflict", f"theme:{meeting_id}:{theme_id}",
                      тема.get("title") or theme_id,
                      "У темы нет блоков в протоколе — нечего заменять; перегенерация не предлагается.",
                      цитата=тема.get("цитата") or "")
            исходы.append({"theme_id": theme_id, "status": "conflict",
                           "reason": "у темы нет блоков в протоколе",
                           "title": тема.get("title") or theme_id})
            continue
        чистые, конфликты = _индексы(протокол, записи)
        for к in конфликты:
            _карточка(store, meeting_id, "theme_conflict", f"theme:{meeting_id}:{theme_id}",
                      к.get("_current") or _текст_блока(к),
                      "Ручная правка сохранена: блок не перегенерирован.",
                      цитата=(f"Было до правки: «{_текст_блока(к)[:300]}»." if к.get("_current") else
                             (тема.get("цитата") or "")))
        if not чистые:
            исходы.append({"theme_id": theme_id, "status": "conflict",
                           "reason": "все блоки темы правились человеком", "conflicts": len(конфликты),
                           "title": тема.get("title") or theme_id})
            continue
        фрагмент = _текст_темы(тема)
        if not фрагмент.strip():
            новая_тема = _тема_по_id(реестр_с_id(source_text, _алиасы(store)), theme_id, тема)
            фрагмент = _текст_темы(новая_тема or {})
        if not фрагмент.strip():
            исходы.append({"theme_id": theme_id, "status": "skipped",
                           "reason": "в источнике нет строк этой темы"})
            continue
        планы.append({"theme_id": theme_id, "тема": тема, "фрагмент": фрагмент,
                      "чистые": чистые, "конфликты": конфликты})

    if not планы:
        статус = "conflict" if any(x["status"] == "conflict" for x in исходы) else "skipped"
        return {"status": статус, "reason": "нет тем, готовых к перегенерации", "themes": исходы}
    if model is None:
        return {"status": "stopped", "reason": "модель не подключена — протокол не менялся",
                "themes": исходы + [{"theme_id": x["theme_id"], "status": "stopped",
                                     "reason": "модель не подключена"}
                                    for x in планы]}

    бюджет = бюджет or _Бюджет(вызовов=ПРЕДЕЛ_ВЫЗОВОВ_НА_ТЕМУ * len(планы),
                                секунд=ПРЕДЕЛ_СЕКУНД_НА_ТЕМУ * len(планы),
                                стоимость=ПРЕДЕЛ_СТОИМОСТИ_НА_ТЕМУ * len(планы))
    старый_хэш = _sha(протокол or "")
    рабочий = протокол or ""
    применённые: list[dict] = []
    переносы: list[dict] = []
    проверки: list[str] = []
    ручные_правки: list[str] = []
    try:
        for план in планы:
            theme_id = план["theme_id"]
            тема = план["тема"]
            предел = бюджет.превышен()
            if предел:
                исходы.append({"theme_id": theme_id, "status": "stopped", "reason": "бюджет: " + предел,
                               "title": тема.get("title") or theme_id})
                break
            system, user = _промпт_темы(store, meeting, тема, план["фрагмент"])
            бюджет.отметить_вызов()
            try:
                ответ = model(system, user)
            except BudgetExceeded as exc:
                исходы.append({"theme_id": theme_id, "status": "stopped", "reason": f"бюджет: {exc}",
                               "title": тема.get("title") or theme_id})
                break
            except Exception as exc:  # noqa: BLE001 — сбой темы не отменяет остальные
                log.warning("Частичная перегенерация: черновик темы не собран (встреча id=%s, тема %s): %s",
                            meeting_id, theme_id, exc)
                исходы.append({"theme_id": theme_id, "status": "stopped",
                               "reason": f"черновик темы не собран: {type(exc).__name__}",
                               "title": тема.get("title") or theme_id})
                continue
            предел = бюджет.превышен()
            if предел:
                исходы.append({"theme_id": theme_id, "status": "stopped", "reason": "бюджет: " + предел,
                               "title": тема.get("title") or theme_id})
                break
            новый_текст = (ответ or {}).get("protocol_md") if isinstance(ответ, dict) else ""
            новые = _новые_блоки(новый_текст or "")
            if not новые:
                исходы.append({"theme_id": theme_id, "status": "stopped",
                               "reason": "модель не вернула блоки темы",
                               "title": тема.get("title") or theme_id})
                continue
            проверка = проверить_новые_блоки(новые, план["фрагмент"], тема)
            if not проверка.get("ok"):
                причина = "проверка нового блока: " + "; ".join(проверка.get("issues") or [])[:900]
                _карточка(store, meeting_id, "theme_check", f"theme_check:{meeting_id}:{theme_id}",
                          тема.get("title") or theme_id, причина, цитата="\n\n".join(новые))
                исходы.append({"theme_id": theme_id, "status": "stopped", "reason": причина,
                               "title": тема.get("title") or theme_id, "checks": проверка})
                continue
            if проверка.get("warnings"):
                _карточка(store, meeting_id, "theme_check", f"theme_check:{meeting_id}:{theme_id}",
                          тема.get("title") or theme_id,
                          "Проверка темы: " + "; ".join(проверка["warnings"])[:900],
                          цитата="\n\n".join(новые))
            # Пакет: после первой темы строки сдвинулись — индексы блоков этой темы пересчитываем по
            # рабочему тексту, иначе второй блок встал бы не туда (07.12.2026, замер пакета).
            текущие_чистые, текущие_конфликты = _индексы(
                рабочий, [b for b in старый_снимок["blocks"] if b.get("theme_id") == theme_id])
            if not текущие_чистые:
                исходы.append({"theme_id": theme_id, "status": "stopped",
                               "reason": "блоки темы больше не найдены в рабочем тексте",
                               "title": тема.get("title") or theme_id})
                continue
            было = рабочий
            рабочий, перенос = _заменить_с_переносом(рабочий, текущие_чистые, текущие_конфликты, новые)
            if рабочий == было:
                исходы.append({"theme_id": theme_id, "status": "stopped",
                               "reason": "замена блоков не дала текста",
                               "title": тема.get("title") or theme_id})
                continue
            переносы.extend(перенос)
            проверки.append(проверка.get("note") or "")
            ручные_правки.extend(_текст_блока(к) for к in план["конфликты"])
            применённые.append(план)
            исходы.append({"theme_id": theme_id, "status": "applied",
                           "title": тема.get("title") or theme_id,
                           "checks": проверка, "section_moves": перенос})
    finally:
        pass

    if not применённые:
        причина = (исходы[-1].get("reason") if исходы else "") or "ни одна тема не применена"
        return {"status": "stopped", "reason": причина, "themes": исходы,
                "calls": бюджет.состояние().get("calls", 0),
                "seconds": бюджет.состояние().get("seconds", 0)}

    # Инвариант «чужие задачи/договорённости не потеряны»: снимаем множества до сохранения.
    задачи_до = _ids_задач(store, meeting_id)
    договорённости_до = _ids_договорённостей(store, meeting_id)
    темы_для_строки = [x["тема"].get("подпись") or x["тема"].get("title") for x in применённые]
    строка_частичной = ("частичная перегенерация: " + ", ".join(темы_для_строки[:3])
                        + f"; старый хэш {старый_хэш[:12]}"
                        + (f"; причина: {reason}" if reason else ""))
    строка_проверки = "проверки: " + "; ".join(x for x in проверки if x)[:180] if any(проверки) else ""
    строка_переноса = ""
    if переносы:
        строка_переноса = "перенос разделов: " + ", ".join(
            f"{m.get('из') or '—'} → {m.get('в') or '—'} ({m.get('блоков', 0)})" for m in переносы[:3])
    try:
        n = int((store.q("SELECT MAX(version) AS v FROM protocol_versions WHERE meeting_id=?",
                         (meeting_id,)) or [{}])[0].get("v") or 0) + 1
        built = now()
        store.insert("protocol_versions", meeting_id=meeting_id, version=n, protocol_md=рабочий,
                     model="частичная перегенерация", built_at=built,
                     timings=json.dumps({"partial": True, "theme_ids": [x["theme_id"] for x in применённые],
                                         "old_hash": старый_хэш, "reason": reason,
                                         "section_moves": переносы}, ensure_ascii=False))
        прежняя_заметка = (meeting.get("build_note") or "")
        заметка = "; ".join(x for x in (прежняя_заметка, строка_частичной, строка_проверки,
                                        строка_переноса) if x)[:2000]
        store.update("meetings", meeting_id, protocol_md=рабочий, protocol_built_at=built, build_note=заметка)
        try:
            записать_снимок(store, meeting_id, n, source_text, рабочий)
        except Exception:  # noqa: BLE001 — карта не должна отменять сохранённый протокол
            log.warning("Встреча id=%s: снимок после частичной перегенерации не записан", meeting_id, exc_info=True)
    except Exception as exc:  # noqa: BLE001 — сбой сохранения: протокол не меняем, деградация
        log.warning("Частичная перегенерация: сохранение не удалось (встреча id=%s): %s", meeting_id, exc,
                    exc_info=True)
        return {"status": "stopped", "reason": f"сохранение не удалось: {type(exc).__name__}",
                "themes": исходы, "calls": бюджет.состояние().get("calls", 0),
                "seconds": бюджет.состояние().get("seconds", 0)}

    # «Чужие не потеряны»: задачи/договорённости, бывшие до прогона, обязаны остаться.
    задачи_после = _ids_задач(store, meeting_id)
    договорённости_после = _ids_договорённостей(store, meeting_id)
    потерянные_задачи = sorted(задачи_до - задачи_после)
    потерянные_договорённости = sorted(договорённости_до - договорённости_после)
    сохранность: dict = {}
    if потерянные_задачи or потерянные_договорённости:
        сохранность = {"lost_tasks": потерянные_задачи, "lost_agreements": потерянные_договорённости}
        _карточка(store, meeting_id, "theme_check", f"theme_check_save:{meeting_id}:{n}",
                  "Проверить сохранность задач и договорённостей",
                  f"потеряны задачи {потерянные_задачи[:5]} / договорённости {потерянные_договорённости[:5]}")
    итог = {
        "status": "applied", "version": n, "minutes_id": n,
        "old_version": actual_version, "old_hash": старый_хэш[:12],
        "theme_ids": [x["theme_id"] for x in применённые],
        "theme_titles": темы_для_строки,
        "reason": reason or "ручное подтверждение",
        "applied_themes": len(применённые), "themes": исходы,
        "section_moves": переносы, "checks_note": "; ".join(x for x in проверки if x)[:280],
        "manual_conflicts": ручные_правки[:10], "save_check": сохранность,
        "calls": бюджет.состояние().get("calls", 0), "seconds": бюджет.состояние().get("seconds", 0),
    }
    _сохранить_причину(store, meeting_id, итог)
    return итог


# ---------------------------------------------------------------------------------------------------------------------
# Quick «только изменённые» и экран тем (0 вызовов модели)
# ---------------------------------------------------------------------------------------------------------------------

def _тема_абзаца(карта: dict | None, текст: str) -> dict | None:
    """Абзац → тема по карте версии: точное совпадение, иначе близкий блок."""
    if карта is None:
        return None
    данные = снимок_из_карты(карта)
    темы = {t.get("theme_id"): t for t in данные["themes"]}
    норма = _норм(текст)
    for блок in данные["blocks"]:
        if _норм(_текст_блока(блок)) == норма and блок.get("theme_id"):
            тема = темы.get(блок["theme_id"]) or {"theme_id": блок["theme_id"]}
            return {"theme_id": блок["theme_id"], "title": тема.get("title") or блок.get("project") or "Тема"}
    лучшая, сходство = None, 0.0
    for блок in данные["blocks"]:
        if not блок.get("theme_id"):
            continue
        с = _сходство_текста(текст, _текст_блока(блок))
        if с > сходство:
            лучшая, сходство = блок, с
    if лучшая is not None and сходство >= 0.60:
        тема = темы.get(лучшая["theme_id"]) or {"theme_id": лучшая["theme_id"]}
        return {"theme_id": лучшая["theme_id"], "title": тема.get("title") or лучшая.get("project") or "Тема"}
    return None


def _блоки_версии(store, meeting_id: int, version: int | None = None) -> tuple[list[str], int | None]:
    протокол, v = _протокол_версии(store, meeting_id, version)
    return [b["текст"] for b in protocol_structure.блоки_протокола(протокол)], (v if протокол else None)


def изменения_протокола(store, meeting_id: int, theme_ids: list[str] | None = None) -> dict:
    """Quick «только изменённые»: блоки текущей версии против предыдущей, 0 вызовов модели.

    `theme_ids` — «по темам одним вызовом»: сводка изменений только по выбранным темам, сгруппированная
    по карте block→theme. Без фильтра возвращаются все темы.
    """
    версии = store.q("SELECT version FROM protocol_versions WHERE meeting_id=? ORDER BY version DESC, id DESC LIMIT 2",
                     (meeting_id,))
    if not версии:
        return {"available": False, "reason": "протокола ещё нет", "items": [], "по_темам": []}
    новая_v = int(версии[0]["version"])
    старая_v = int(версии[1]["version"]) if len(версии) > 1 else None
    if старая_v is None:
        return {"available": True, "items": [], "добавлено": 0, "удалено": 0, "изменено": 0,
                "причина": "первая версия протокола", "version": новая_v, "old_version": None,
                "по_темам": []}
    карта_новая = обеспечить_карту(store, meeting_id, новая_v)
    карта_старая = обеспечить_карту(store, meeting_id, старая_v)
    старые, _ = _блоки_версии(store, meeting_id, старая_v)
    новые, _ = _блоки_версии(store, meeting_id, новая_v)
    sm = difflib.SequenceMatcher(a=[_норм(x) for x in старые], b=[_норм(x) for x in новые], autojunk=False)
    items: list[dict] = []
    добавлено = удалено = изменено = 0
    for тег, i1, i2, j1, j2 in sm.get_opcodes():
        if тег == "equal":
            continue
        if тег in ("replace", "delete") and i1 < i2:
            for x in старые[i1:i2]:
                тема = _тема_абзаца(карта_старая, x)
                items.append({"kind": "removed", "text": x[:600],
                              "theme_id": (тема or {}).get("theme_id"),
                              "theme_title": (тема or {}).get("title") or "Без темы"})
                удалено += 1
        if тег in ("replace", "insert") and j1 < j2:
            for x in новые[j1:j2]:
                тема = _тема_абзаца(карта_новая, x)
                items.append({"kind": "added", "text": x[:600],
                              "theme_id": (тема or {}).get("theme_id"),
                              "theme_title": (тема or {}).get("title") or "Без темы"})
                добавлено += 1
        if тег == "replace":
            изменено += min(i2 - i1, j2 - j1)
    фильтр = {str(x) for x in (theme_ids or []) if str(x).strip()}
    if фильтр:
        items = [x for x in items if x.get("theme_id") in фильтр]
        добавлено = sum(1 for x in items if x["kind"] == "added")
        удалено = sum(1 for x in items if x["kind"] == "removed")
    группы: dict[str, dict] = {}
    for x in items:
        ключ = x.get("theme_id") or ""
        группа = группы.setdefault(ключ, {"theme_id": x.get("theme_id"),
                                          "title": x.get("theme_title") or "Без темы",
                                          "added": 0, "removed": 0, "items": []})
        группа["added" if x["kind"] == "added" else "removed"] += 1
        if len(группа["items"]) < 20:
            группа["items"].append(x)
    по_темам = sorted(группы.values(), key=lambda g: (-(g["added"] + g["removed"]), g["title"]))
    доля = (добавлено + удалено) / max(1, len(старые) + len(новые))
    return {"available": True, "items": items[:120], "добавлено": добавлено, "удалено": удалено,
            "изменено": изменено, "доля_изменений": round(доля, 3),
            "version": новая_v, "old_version": старая_v,
            "по_темам": по_темам,
            "причина": "полная пересборка переписала почти весь текст" if доля > 0.8 else "правка протокола"}


def пометки_на_полях(store, meeting_id: int) -> list[dict]:
    """Комментарии к версиям: частичная перегенерация, старый хэш, причина, бюджет."""
    строки = store.q("SELECT * FROM cards WHERE meeting_id=? AND kind='theme_regeneration' "
                     "ORDER BY id DESC LIMIT 30", (meeting_id,))
    итог = []
    for с in строки:
        payload = _json_dict(с.get("payload"))
        итог.append({
            "id": с.get("id"), "version": payload.get("version"),
            "old_version": payload.get("old_version"), "old_hash": (payload.get("old_hash") or "")[:12],
            "theme_ids": payload.get("theme_ids") or [], "theme_titles": payload.get("theme_titles") or [],
            "reason": payload.get("reason"), "status": payload.get("status"),
            "calls": payload.get("calls") or 0, "seconds": payload.get("seconds") or 0,
            "created_at": с.get("created_at") or "",
            "text": (f"частичная: {', '.join(payload.get('theme_titles') or payload.get('theme_ids') or [])}; "
                     f"старый хэш {(payload.get('old_hash') or '')[:12]}; причина: {payload.get('reason') or '—'}; "
                     f"вызовов {payload.get('calls') or 0}, {payload.get('seconds') or 0} с — "
                     f"{payload.get('status') or 'applied'}"),
        })
    return итог


def _блоки_снимка_без_текста(блок: dict) -> dict:
    return {k: v for k, v in блок.items() if k not in ("text", "text_z")}


def темы_для_экрана(store, meeting_id: int) -> dict:
    """Темы текущей версии + блоки + пометки затронутых по diff (для панели выбора)."""
    карта = обеспечить_карту(store, meeting_id)
    if карта is None:
        return {"available": False, "reason": "нет сохранённой карты тем", "themes": [],
                "regenerations": пометки_на_полях(store, meeting_id)}
    данные = снимок_из_карты(карта)
    by_theme: dict[str, list[dict]] = {}
    for блок in данные["blocks"]:
        if блок.get("theme_id"):
            by_theme.setdefault(блок["theme_id"], []).append(блок)
    затронутые: dict[str, dict] = {}
    try:
        for x in (дифф_источника(store, meeting_id, карта=карта).get("items") or []):
            затронутые[x["theme_id"]] = x
    except Exception:  # noqa: BLE001 — подсказка не должна блокировать экран
        log.warning("Встреча id=%s: diff источника для экрана не посчитан", meeting_id, exc_info=True)
    протокол, _v = _протокол_версии(store, meeting_id, int(карта.get("version") or 0))
    return {
        "available": True,
        "version": int(карта.get("version") or 0),
        "old_hash": _sha(протокол)[:12],
        "source_digest": данные.get("source_digest") or "",
        "protocol_digest": данные.get("protocol_digest") or "",
        "themes": [{
            # текст окон в экран не отдаём: он нужен diff/генерации, а не панели (и это транскрипт встречи)
            **{k: v for k, v in t.items() if k not in ("text", "text_z")},
            "blocks": len(by_theme.get(t.get("theme_id")) or []),
            "блоков": len(by_theme.get(t.get("theme_id")) or []),
            "блоков_уверенно": sum(1 for b in (by_theme.get(t.get("theme_id")) or [])
                                   if b.get("match", 0) >= ПОРОГ_УВЕРЕННОЙ_ПРИВЯЗКИ),
            "есть_блоки": bool(by_theme.get(t.get("theme_id"))),
            "нет_блоков": not bool(by_theme.get(t.get("theme_id"))),
            "статус": "нет блоков" if not by_theme.get(t.get("theme_id")) else "можно перегенерировать",
            "затронута": затронутые.get(t.get("theme_id")),
            "можно": bool(by_theme.get(t.get("theme_id"))),
            "причина_нельзя": "" if by_theme.get(t.get("theme_id")) else "нет блоков в протоколе",
        } for t in данные["themes"]],
        "затронутых": len(затронутые),
        "blocks_total": sum(len(v) for v in by_theme.values()),
        "themes_with_blocks": len(by_theme),
        "themes_total": len(данные["themes"]),
        "regenerations": пометки_на_полях(store, meeting_id),
    }


# ---------------------------------------------------------------------------------------------------------------------
# Фоновый запуск для экрана (пакет тем, статус в памяти процесса)
# ---------------------------------------------------------------------------------------------------------------------

_СОСТОЯНИЕ: dict[int, dict] = {}
_ЗАМОК = threading.Lock()


def состояние_перегенерации(meeting_id: int) -> dict | None:
    with _ЗАМОК:
        return dict(_СОСТОЯНИЕ.get(meeting_id) or {}) or None


def запустить_фоново(store, meeting_id: int, version: int, theme_ids: list[str] | str,
                     reason: str, model=None, работа=None) -> dict:
    """Фоновый запуск частичной перегенерации (пакет); экран опрашивает статус.

    `работа` — готовая функция прогона (веб-слой передаёт `MeetingPipeline.перегенерировать_темы`,
    чтобы бюджет модели считался его RunBudget); иначе прогон идёт через `model(system, user)`.
    """
    theme_ids = [theme_ids] if isinstance(theme_ids, str) else list(theme_ids or [])
    theme_ids = [str(x) for x in theme_ids if str(x).strip()][:МАКСИМУМ_ТЕМ_ЗА_ПРОГОН]
    if not theme_ids:
        return {"status": "skipped", "reason": "не выбрана тема"}
    with _ЗАМОК:
        if (_СОСТОЯНИЕ.get(meeting_id) or {}).get("running"):
            return {"status": "busy"}
        _СОСТОЯНИЕ[meeting_id] = {"running": True, "theme_id": theme_ids[0], "theme_ids": theme_ids,
                                   "начат": now()}

    def _работа() -> None:
        try:
            if работа is not None:
                итог = работа()
            else:
                итог = перегенерировать(store, meeting_id, version, theme_ids, reason, model=model)
        except Exception as exc:  # noqa: BLE001
            log.exception("Частичная перегенерация упала (встреча id=%s)", meeting_id)
            итог = {"status": "stopped", "reason": f"{type(exc).__name__}: {exc}"}
        finally:
            with _ЗАМОК:
                _СОСТОЯНИЕ[meeting_id] = {**(итог or {}), "running": False, "завершён": now()}

    threading.Thread(target=_работа, name=f"peregen-{meeting_id}", daemon=True).start()
    return {"status": "started"}
