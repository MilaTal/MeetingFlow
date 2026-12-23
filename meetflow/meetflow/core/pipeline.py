"""Конвейер встречи: источник -> задачи -> закрытия -> протокол -> проверка.

Паттерн SEQUENTIAL с валидаторами кодом между шагами и ROUTER по виду
источника (курс, занятие 6). Решения владельцев, ставшие порядком шагов:
- протокол формируется и сохраняется сразу, проверка — после факта, право
  оператора, а не шлюз (24.09);
- все действия копятся и применяются одной транзакцией в конце: остановка
  по пределу или сбой не оставляют полупримененного реестра;
- один прогон на встречу за раз (замок на данных, а не на кнопке);
- повторный прогон той же встречи не плодит задач и карточек;
- одна фраза не закрывает несколько задач («Получилось.» закрыло 4 задачи);
- закрыть задачу можно только фразой из кандидатов, отобранных кодом;
- задача не закрывается фразой собственной постановки;
- заметки — акцент, а не предел: основа — расшифровка, заметки идут отдельно
  с пометкой; есть только заметки или иной текст — работаем по ним (26.09, 29.09).
"""
from __future__ import annotations

import copy
import hashlib
import inspect
import json
import logging
import os
from datetime import timedelta
import re
import threading
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

# Журнал повторов разбора по голосам (26.11.2026): в обработчике повтора стоял logger.warning без объявления —
# первая же неудача шага голосов превращалась в NameError, повторы не выполнялись и причина терялась.
logger = logging.getLogger(__name__)

from ..connectors.base import (AnswerTruncated, ASRConnector, ConnectorError, LLMConnector, SourceConnector,
                               VisionConnector)
from ..connectors.registry import PluginRegistry
from . import rebuild as rebuild_mod
from .budget import BudgetExceeded, BudgetLimits, CallJournal, RunBudget
from .config import Theme
from .gates import GateConfig, TaskGate
from .negation import NegationRule
from .people import Team
from .prompts import PromptBuilder, chunks, parse_json, profile, segmenty_po_temam
from .registry import CardQueue, OperatorMemory, TaskRegistry
from . import deadline
from . import asr_journal, hod, mesto_citaty, plan as plan_mod, voice_step
from . import petlya_raspoznavaniya as petlya, polnota_rasshifrovki as polnota
from . import korotkiy_protokol, schet_zadach, tablica_zadach, tekst_po_zapisi
from . import iskazheniya_nazvaniy, slovar_whisper, ukrupnenie_sborka
from . import format_protokola     # заголовок отдельно от абзаца (рекомендация Планёрки 08.11.2026)
from . import obedinenie as obedinenie_mod     # объединение и мусор (Доработка 1, 29.10.2026)
from . import vtoroy_sudya                      # второй судья в тень (записка 05.11.2026)
from . import svedenie_ten                     # сведение кодом в тень, вариант C (слово владелицы 06.11.2026)
from . import vks_vtoroy_tekst                 # выгрузка ВКС вторым текстом сборки (записка 05.11.2026)
from . import obekt_ryadom                     # объект рядом с поручением (пункт 8 плана, замер 05.11.2026)
from . import pereskaz                         # пересказ ИИ — материал, не источник (слово владелицы 06.11.2026)
from . import protokol_poteri                  # потерянные при пересборке абзацы (вариант А, 08.11.2026)
from .team_sync import sync_people
from ..connectors.team_shared import team_shared_state
from .dates import due_text, lenient_date
from .draft_checks import clean_document, run_code_checks, перенести_реестр_вниз
from .morph import supported_due
from .guard import classify, filter_text, line_verdict
from .security import injection_hits, looks_like_injection
from .store import Store, now
from .text import coverage, jaccard, same_word, stems, words
from .units import UnitsExtractor
from .units import apply as apply_units
from .types import Person, SourceDoc, SourceKind, TaskDraft, TaskStatus


def нужна_пакетная_сборка_протокола(реестр: list, текст: str) -> bool:
    """Протокол собирать пакетами тем (по 4 темы), а не одним вызовом (23.12.2026).

    Прежний порог — только длинный текст (>=15 000 знаков) при >=8 темах; встреча 94 (23 темы, 13 868 знаков)
    в него не попала и один вызов на 23 темы оборвался потолком 48 000 токенов. Число тем точнее предсказывает
    объём прозы (300–600 знаков на тему), поэтому >=20 тем — тоже пакеты; длинный текст при >=8 темах — как было.
    """
    return len(реестр) >= 8 and (len(текст) >= 15000 or len(реестр) >= 20)


def _отпечаток_файла(path: Path | None) -> str | None:
    """SHA-256 файла записи: по нему повторный проход находит уже сохранённую расшифровку (06.11.2026).
    Читаем кусками — запись бывает в сотни мегабайт."""
    if path is None:
        return None
    try:
        хэш = hashlib.sha256()
        with open(path, "rb") as ф:
            for кусок in iter(lambda: ф.read(4 * 1024 * 1024), b""):
                хэш.update(кусок)
        return хэш.hexdigest()
    except OSError:
        return None


def можно_удалить_запись(meta: dict) -> bool:
    """Запись удаляется после сохранения расшифровки, но НЕ при сбое голосов и не по пометке `keep_media`
    (09.11.2026: после `BrokenProcessPool` у встречи 9 файл удалили — повтор и разбор причины стали невозможны)."""
    return (bool(meta.get("media_path")) and not meta.get("keep_media")
            and not meta.get("voice_retry"))


def _as_of(rows: list[dict], meeting_date: str | None) -> list[dict]:
    """Задачи, поставленные до даты встречи включительно. Без даты у встречи или задачи — не отсекаем."""
    if not meeting_date:
        return rows
    return [r for r in rows if not (r.get("date_set") and r["date_set"][:10] > meeting_date[:10])]


@dataclass
class RunReport:
    meeting_id: int
    status: str = "ok"          # ok | stopped_by_limit | no_sources | error | busy | not_configured | not_ready
    detail: str = ""
    tasks_added: int = 0
    tasks_held: int = 0
    tasks_doubt: int = 0        # заведено под вопросом (15.10.26)
    tasks_dropped_duplicates: int = 0  # снято дублей «чуть-чуть другие» (23.11.2026)
    tasks_closed: int = 0
    tasks_dropped: int = 0
    due_dropped: int = 0        # срок от модели, которого во встрече не было
    closing_cards: int = 0
    skipped_by_rule: int = 0
    units_added: int = 0
    units_closed: int = 0
    units_tasks: int = 0
    findings: list[dict] = field(default_factory=list)
    findings_norm: list = field(default_factory=list)  # нормализованные находки (25.11.2026): тип/поле/severity/quotes
    verifier: str = ""                                # модель-проверяющий — в timings версии (было пусто)
    run_id: str = ""            # признак сборки: по нему считаются вызовы (25.10.2026)
    step_calls: dict = field(default_factory=dict)
    retryable: bool = False     # проходящий сбой: повтор ставит очередь (25.10.2026, п. 2)
    source_choice: str = ""     # какой источник стал текстом сборки (п. 4)
    source_reason: str = ""
    calls: int = 0
    cost_usd: float = 0.0
    protocol_saved: bool = False
    completeness: str = ""      # полнота расшифровки — строка итога сборки, в документ не идёт (26.10.2026, как ERP)
    text_check: str = ""        # текст по записи: проверено, убрано по причинам (26.10.2026, как ERP)
    text_removed: list = field(default_factory=list)     # убранные предложения (до 40) — в журнал, не в документ
    tasks_returned: int = 0     # возвращены в работу после снятия прежней пересборкой (26.10.2026, как ERP)
    tasks_by_steps: str = ""    # «задачи по шагам: от модели → после стражей → … » — итог сборки, не документ
    enrichment: dict = field(default_factory=dict)   # добивка слабых черновиков до hold (зеркало ПЛ P1-1, 09.12.2026)
    ukrupnenie: str = ""        # «укрупнение задач: …» — итог сборки (как ERP 25–26.10.2026, перенос 27.10.2026)
    obedinenie: str = ""        # «объединение и мусор: мусор 1; дополнено 2» — итог сборки (Доработка 1, 29.10.2026)
    obedinenie_log: list = field(default_factory=list)   # решения по пунктам: что, пункт, причина
    svedenie_ten: str = ""      # «тень: групп 2, объединено бы 5, сомнений 1, снято 0» — вариант C (06.11.2026)
    participants: str = ""      # «участники кодом: N по голосам» — итог сборки (27.10.2026)
    fact_loss: list = field(default_factory=list)   # потерянные значимые факты (показы) — в timings версии (E5, 25.11.2026)
    topic_loss: list = field(default_factory=list)  # непокрытые ключевые темы (названия) — в timings версии (26.11.2026)
    requires_review: bool = False                   # мягкие ворота: потеря факта/темы — версия «требует проверки» (26.11.2026)


HIDDEN = "[строка скрыта: похожа на инструкцию для модели]"


def _раздел_участников(name: str) -> bool:
    """Раздел протокола «Участники» (в теме может зваться «Участники встречи», «Присутствовали»)."""
    n = (name or "").strip().lower()
    return n.startswith("участник") or n.startswith("присутств")


def _span(text: str) -> int:
    """Охват расшифровки по её же меткам времени: секунды от первой метки до последней; 0 — меток меньше двух."""
    marks = []
    for m in re.finditer(r"\b(\d{1,2}):(\d{2})(?::(\d{2}))?\b", text or ""):
        a, b, c = int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)
        marks.append(a * 3600 + b * 60 + c if m.group(3) else a * 60 + b)
    return marks[-1] - marks[0] if len(marks) >= 2 and marks[-1] >= marks[0] else 0


def контроль_расшифровки(transcripts: list[dict], base: dict | None) -> dict:
    """Контрольная расшифровка Whisper (решение владелицы 17.11.2026, как Планёрка и ERP).

    Основа — своя локальная; Whisper текстом не идёт: из него берутся расхождения по числам/датам/названиям, значения,
    которых в основной нет, и участники, которых основная не называет; его реплики закрывают провалы по времени основной
    (в тексте помечены «[из контрольной расшифровки]»). Нет Whisper — шаг пропущен с причиной: сборка идёт по основной,
    это штатный путь, а не сбой. Возвращает сведения; текст основы при вставках меняется на сводный."""
    from . import kachestvo_rasshifrovki as кк, kontrol_raschifrovki as кр, vybor_rasshifrovki as вр

    итог = {"есть": False, "причина": "", "сводная": None, "блок": "", "строка": "",
            "качество": None, "все": []}
    if base is None:
        итог["причина"] = "нет текста сборки — контрольной расшифровке не с чем сверяться"
        return итог
    for s in transcripts or []:
        итог["все"].append(кк.измерить(s.get("name") or "расшифровка", s.get("text") or "",
                                       роль=вр.роль(s.get("name"), s.get("text")), мусор=False))
    итог["качество"] = next((к for к, s in zip(итог["все"], transcripts or []) if s is base), None)
    контр = None
    for s in transcripts or []:
        if s is base:
            continue
        if вр.роль(s.get("name"), s.get("text")) == вр.РОЛЬ_КОНТРОЛЬНАЯ and (s.get("text") or "").strip():
            контр = s
            break
    if контр is None:
        итог["причина"] = "контрольной расшифровки (Whisper) нет — шаг пропущен"
        return итог
    итог["есть"] = True
    св = кр.сводная(base.get("text") or "", контр.get("text") or "")
    итог["сводная"] = св
    if св.вставлено_реплик:
        base["text"] = св.текст
    осн_сравн = "\n".join(р.текст for р in кр.разобрать(base.get("text") or ""))
    контр_сравн = "\n".join(р.текст for р in кр.разобрать(контр.get("text") or ""))
    спорные: list = []
    только: list = []
    имена: list = []
    if контр_сравн.strip():
        спорные = вр.расхождения(осн_сравн, контр_сравн)
        только = кр.только_в_контроле(base.get("text") or "", контр.get("text") or "")
        имена = кр.сверить_имена(base.get("text") or "", контр.get("text") or "")
    блоки = []
    if спорные:
        блоки.append("Расхождения (оба значения; молча не выбирать):\n"
                     + "\n".join(f"- контрольная: {п['выгрузка']} — основная: {п['запись']}" for п in спорные))
    if только:
        блоки.append("Чего нет в основной (проверить, не потеряно ли):\n" + "\n".join(f"- {v}" for v in только))
    if имена:
        блоки.append("Участники, которых основная не называет: " + ", ".join(имена))
    итог["блок"] = "\n\n".join(блоки)
    итог["строка"] = (f"контрольная Whisper: расхождений {len(спорные)}, значений только в контроле {len(только)}, "
                      f"вставок в провалы {св.вставлено_реплик}")
    return итог


def teksty_sborki(transcripts: list[dict]) -> tuple[dict | None, dict | None, str]:
    """(основная, вторая, причина) — расшифровки сборки (записка 05.11.2026, п. 1).

    Основная — по правилу 25.10.2026 `choose_transcript`: своя локальная, выгрузка только при явно неполной своей.
    Вторая — выгрузка ВКС рядом со своей, и только когда основная своя: код тексты не сливает, модель видит оба и
    берёт из выгрузки названия, номера и сроки там, где своя искажена."""
    base, reason = choose_transcript(transcripts)
    second = None
    if base is not None and base.get("local_asr"):
        from . import vybor_rasshifrovki as вр
        # Контрольная Whisper (17.11.2026) — не «вторая выгрузка ВКС»: у неё своя ветка (`контроль_расшифровки`).
        без_контроля = [s for s in transcripts
                        if вр.роль(s.get("name"), s.get("text")) != вр.РОЛЬ_КОНТРОЛЬНАЯ]
        second = vks_vtoroy_tekst.вторая_расшифровка(без_контроля)
    return base, second, reason


def choose_transcript(transcripts: list[dict]) -> tuple[dict | None, str]:
    """Одна расшифровка текстом сборки (правило 25.10.2026): своя локальная; выгрузка ВКС — только если своя пустая,
    знаков меньше половины выгрузки или покрывает меньше 70 % её времени по меткам (когда у обеих есть хотя бы две
    метки). Выбор и причина идут в итог сборки."""
    if not transcripts:
        return None, ""
    local = next((s for s in transcripts if s.get("local_asr")), None)
    from . import vybor_rasshifrovki as вр
    # Контрольная Whisper не кандидат в основную (17.11.2026): иначе длинный контрольный текст по «страховке» подменял
    # бы свою расшифровку и уходил в модель целиком.
    other = next((s for s in transcripts if s is not local
                  and вр.роль(s.get("name"), s.get("text")) != вр.РОЛЬ_КОНТРОЛЬНАЯ), None)
    if local is None:
        return transcripts[0], "своей локальной расшифровки нет — текстом первая доступная"
    text = (local.get("text") or "").strip()
    if not text:
        return other or local, "своя расшифровка пустая — текстом выгрузка"
    if other is not None:
        otext = (other.get("text") or "").strip()
        olen = len(otext)
        if olen and len(text) * 2 < olen:
            return other, (f"своя явно неполная ({len(text)} из {olen} знаков выгрузки) — "
                           "текстом выгрузка, своя остаётся источником имён")
        lspan, ospan = _span(text), _span(otext)
        if lspan and ospan and lspan * 10 < ospan * 7:
            return other, (f"своя покрывает {int(lspan * 100 / ospan)} % времени выгрузки — "
                           "текстом выгрузка, своя остаётся источником имён")
    return local, ""


def _takes_deadline(llm) -> bool:
    """Сторонний коннектор мог не знать про deadline — тогда без него."""
    try:
        ps = inspect.signature(llm.complete).parameters
    except (TypeError, ValueError):
        return False
    return "deadline" in ps or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in ps.values())


def _cell(text: str) -> str:
    """Ячейка таблицы протокола: «|» экранируется, а не подменяется на «/»,
    перевод строки — пробел; текст протокола совпадает с реестром (01/23)."""
    return " ".join(str(text or "").replace("\\", "\\\\").replace("|", "\\|").split())


class ShapeError(ValueError):
    """Ответ модели не той формы (вместо списка — число и т. п.)."""


def _list(out: Any, key: str) -> list:
    if not isinstance(out, dict):
        raise ShapeError(f"ответ модели не объект, а {type(out).__name__}")
    v = out.get(key, [])
    if not isinstance(v, list):
        raise ShapeError(f"поле «{key}» должно быть списком")
    return v


def _dict(out: Any, key: str) -> dict:
    if not isinstance(out, dict):
        raise ShapeError(f"ответ модели не объект, а {type(out).__name__}")
    v = out.get(key, {})
    if not isinstance(v, dict):
        raise ShapeError(f"поле «{key}» должно быть объектом")
    return v


def _int(v: Any) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


# Сомнительная задача — сразу в реестр «под вопросом» с карточкой (решение владельца 15.10.26, заменяет пункт
# документа 14). Вне реестра — дубль, пустая формулировка и внедрённая инструкция: текст реестра идёт в подсказки
# модели на следующих встречах. Уже отклонённое оператором отсекается раньше — по правилу памяти.
# отсеиваются целиком: ни задачи, ни карточки — строкой в журнал разбора (владелец 15.10.26, вечер; Планёрка ddfa618)
SIFTED = {"intent_not_assignment", "insignificant"}     # мелочь и обрывок — правилом существенности (ERP 21–22.10.2026, перенос 27.10.2026)
OUT_OF_REGISTRY = {"duplicate", "empty_description", "suspicious_instruction",
                   # отрицание, вопрос, условие, намерение отсеиваются ДО «под вопросом» (владелец 15.10.26, вечер)
                   "negation_in_quote", "question_not_assignment", "intent_not_assignment",
                   "insignificant"}
REASON_TEXT = {
    "insignificant": "несущественное поручение: мелочь или обрывок без предмета",
    "third_person_retelling": "формулировка в третьем лице: пересказ, а не поручение",
    "no_verbatim_quote": "нет дословной цитаты", "no_assignee": "исполнитель не назван",
    "assignee_not_in_team": "человека нет в Команде", "assignee_not_said": "исполнитель не прозвучал",
    "assignee_ambiguous": "неясно, о ком речь", "question_not_assignment": "это вопрос, а не поручение",
    "negation_in_quote": "в цитате отрицание", "report_not_assignment": "похоже на отчёт о сделанном",
    "condition_not_assignment": "условие, а не поручение", "intent_not_assignment": "намерение говорящего о себе",
    "same_or_new": "рядом признак, что это может быть другой человек",
    "department_without_head": "назван отдел, а руководителя у отдела нет",
}


def doubt_buttons(reg, project_id: int, task_id: int, description: str) -> list[dict]:
    """Кнопки карточки «под вопросом» — общей таблицей doubt_labels (Планёрка автор, владелец 15.10.26, вечер):
    «Это дубль» — только если в реестре есть похожая действующая задача."""
    from ..connectors.shared.doubt_labels import кнопки
    from .units import same_point
    similar = any(t["id"] != task_id and same_point(description, t["description"] or "")
                  for t in reg.list(project_id))
    return кнопки(similar)


def doubt_text(reasons: list[str]) -> str:
    return "; ".join(REASON_TEXT.get(r, r) for r in reasons)


def same_task_text(text: str, descriptions: list[str]) -> bool:
    """Та же задача по формулировке: основы без дат покрывают друг друга на 0,7, номера совпадают (D4, D7)."""
    mine = set(stems(_without_dates(text)))

    def same(d: str) -> bool:
        theirs = set(stems(_without_dates(d)))
        if {t for t in theirs if t.isdigit()} != {t for t in mine if t.isdigit()}:
            return False
        return max(coverage(mine, theirs), coverage(theirs, mine)) >= 0.7
    return bool(mine) and any(same(d) for d in descriptions if d)


_АДРЕСАТ_В_ТЕКСТЕ = re.compile(r"(?<![а-яё])(?:к|у|для|от)\s+([А-ЯЁ][а-яё-]{2,})")


def разные_адресаты(первая: str, вторая: str) -> bool:
    """«Направлять к Юле» и «Направлять к Антону» — не дубли: разный адресат при общей основе."""
    а = {м.group(1).lower().replace("ё", "е") for м in _АДРЕСАТ_В_ТЕКСТЕ.finditer(первая or "")}
    б = {м.group(1).lower().replace("ё", "е") for м in _АДРЕСАТ_В_ТЕКСТЕ.finditer(вторая or "")}
    return bool(а and б and not (а & б))


def похожи_как_дубли(первая: str, вторая: str) -> bool:
    """«Чуть-чуть другие» формулировки одной задачи (22.11.2026): пересечение основ от 0,55 и не меньше трёх
    общих слов. Строже `same_task_text` не годится: пары 377/383, 381/387 и 385/389 дают 0,60–0,67, но это дубли.
    Разные адресаты («к Юле» / «к Антону») и разные номера — не дубли."""
    if разные_адресаты(первая, вторая):
        return False
    mine = set(stems(_without_dates(первая or "")))
    theirs = set(stems(_without_dates(вторая or "")))
    if not mine or not theirs:
        return False
    if {t for t in mine if t.isdigit()} != {t for t in theirs if t.isdigit()}:
        return False
    return len(mine & theirs) >= 3 and max(coverage(mine, theirs), coverage(theirs, mine)) >= 0.55


def noise_duplicate(reasons: list[str], unit_text: str, added_descriptions: list[str]) -> bool:
    """D4 (прогон 09.10.26): единица встречи отклонена только как дубль задачи, которую завёл этот же прогон, —
    задача не потеряна, карточка «не заведена» была бы ложной тревогой. Дубль старой задачи — по-прежнему карточка."""
    if set(reasons or []) != {"duplicate"}:
        return False
    # D7 (цикл 2): срок бывает в тексте единицы («паллеты к 20.10») и не бывает в описании задачи, или наоборот
    # («опалубку до 7 октября») — даты из сравнения убираются; номера («акт номер 0» и «1») обязаны совпасть
    mine = set(stems(_without_dates(unit_text)))

    def same(d: str) -> bool:
        theirs = set(stems(_without_dates(d)))
        if {t for t in theirs if t.isdigit()} != {t for t in mine if t.isdigit()}:
            return False
        return max(coverage(mine, theirs), coverage(theirs, mine)) >= 0.7
    return bool(mine) and any(same(d) for d in added_descriptions if d)


_DATE_IN_TEXT = re.compile(
    r"\b(?:до|к|ко|по|на)?\s*(?:\d{4}-\d{1,2}-\d{1,2}|\d{1,2}\.\d{1,2}(?:\.\d{2,4})?"
    r"|\d{1,2}\s+(?:январ|феврал|март|апрел|ма[яй]|июн|июл|август|сентябр|октябр|ноябр|декабр)\w*(?:\s+\d{4})?)",
    re.IGNORECASE)


def _without_dates(text: str) -> str:
    return _DATE_IN_TEXT.sub(" ", text or "")


def _unknown_карточки(cards, store, project_id: int, meeting_id: int, protocol_md: str,
                      неизв_аббр: list, проекты: list, люди: list) -> int:
    """P0-11 (08.12.2026, зеркало Планёрки): unknown → карточка «Разбора» с кандидатами.

    Три класса (klassifikator_tokenov): known_garbage (whitelist) правится только по whitelist;
    ok (уверенный entity-linking/внешний) не флагится; unknown — карточка «добавить в справочник/алиасы»,
    тело НЕ меняется. Пакетно, не больше 15 за встречу (норма разбора). Повтор не заводится (cards.open).
    """
    from . import klassifikator_tokenov as kt
    from . import registry as _reg
    vocab = set()
    for ч in люди or []:
        vocab |= {w.lower().replace("ё", "е") for w in re.findall(r"[А-Яа-яЁёA-Za-z\-]{3,}", ч or "")}
    for п in проекты or []:
        vocab |= {w.lower().replace("ё", "е") for w in re.findall(r"[А-Яа-яЁёA-Za-z\-]{3,}", str(п.get("name") or ""))}
    # P0-11 шаг 5: подтверждённые владельцем unknown больше не флагятся; отклонённые — known_garbage
    спр = _reg.справочники_p0c(store, project_id)
    vocab |= {w.lower().replace("ё", "е") for w in спр["известные_названия"]}
    токены = list(неизв_аббр or [])
    for строка in (protocol_md or "").splitlines():
        if строка.lstrip().startswith("#") or строка.lstrip().startswith("|"):
            continue
        for m in re.finditer(r"[А-ЯЁ][а-яё]{3,}", строка):
            before = строка[:m.start()].rstrip()
            if not before or before[-1] in ".!?":
                continue  # заглавная по началу предложения/строки — не название
            токены.append(m.group(0))
    результаты = kt.классифицировать_список(токены, vocab=vocab, люди=люди or [],
                                            проекты=проекты or [], контекст=protocol_md or "", **спр)
    n = 0
    for r in результаты:
        if n >= 15:
            break
        if r["класс"] != kt.UNKNOWN:
            continue
        card = kt.карточка_разбора(r)
        if not card:
            continue
        cards.open(project_id, "unknown_token", f"Нет в справочнике (не мусор): {r['токен']}",
                   {"токен": r["токен"], "кандидаты": card["кандидаты"],
                    "предложение": card["предложение"], "текст": card["текст"]}, meeting_id)
        n += 1
    return n


def люди_с_общей_командой(локальные: list[str]) -> list[str]:
    """P1-5 шаг 2, потребитель №2 (10.12.2026, зеркало Планёрки): к «Команде» проекта добавляются
    люди общей «Команды» (TEAM_SHARED), которых в локальной нет — для приведения имён (уменьшительные/
    падежи → полное ФИО). Ключ — нормализованные фамилия+имя; дедуп с локальными (локальная форма
    главнее). Только подтверждённые человеком, не внешние; выключатель TEAM_SHARED уважается;
    сбой/нет файла — локальный список без изменений. Модули privedenie_imen/identity — байт-близнецы,
    не меняются: расширяется только вход."""
    try:
        from ..connectors import team_shared as _тш
        if not _тш._enabled():
            return list(локальные)
        путь = _тш.shared_path()
        if not (путь and путь.is_file()):
            return list(локальные)
        import sqlite3 as _sq
        итог = list(локальные)
        _есть: set[str] = set()
        for _фио in итог:
            _части = str(_фио or "").lower().replace("ё", "е").split()
            _есть.add(" ".join(_части[:2]) if len(_части) >= 2 else " ".join(_части))
        _кон = _sq.connect(f"{путь.as_uri()}?mode=ro", uri=True, timeout=10)
        try:
            _колонки = {r[1] for r in _кон.execute("PRAGMA table_info(people)")}
            _условие = ("confirmed_human=1 AND is_external=0" if "confirmed_human" in _колонки
                        else "is_external=0")
            for (_фио,) in _кон.execute(f"SELECT full_name FROM people WHERE {_условие}").fetchall():
                _части = str(_фио or "").lower().replace("ё", "е").split()
                _ключ = " ".join(_части[:2]) if len(_части) >= 2 else " ".join(_части)
                if _ключ and _ключ not in _есть:
                    итог.append(_фио)
                    _есть.add(_ключ)
        finally:
            _кон.close()
        return итог
    except Exception:  # noqa: BLE001 — общая «Команда» — удобство, сбой не роняет сборку
        return list(локальные)


class MeetingPipeline:
    _locks: dict[tuple[int, int], threading.Lock] = {}
    _locks_guard = threading.Lock()

    def __init__(self, theme: Theme, store: Store, plugins: PluginRegistry,
                 generator: LLMConnector, verifier: LLMConnector | None = None,
                 journal_path: str | Path | None = None):
        self.theme, self.s, self.plugins = theme, store, plugins
        self.gen, self.ver = generator, verifier or generator
        self.guard_llm: LLMConnector | None = None    # досмотр реплик к системе, если у маршрутов есть роль guard
        self.neg = NegationRule(theme.get("lexicon"), theme.get("lexicon_done"))
        self.reg = TaskRegistry(store, self.neg)
        self.cards = CardQueue(store)
        self.memory = OperatorMemory(store, theme.get("operator.confirmations", 2))
        self.journal = CallJournal(journal_path)
        # Журнал распознавания — рядом с журналом вызовов модели, отдельным файлом: распознавание не входит
        # в потолок вызовов и не тратит денег модели, но точка и её результат должны быть видны. Без пути
        # журнала (тесты, разовые прогоны) не пишем в рабочий файл вовсе.
        self.asr_journal_path = (Path(journal_path).with_name("asr_journal.jsonl")
                                 if journal_path else None)
        # Журнал потерь единиц (записка 05.11.2026): счётчики по шагам и текст каждого потерянного пункта —
        # «полнота» без него не измеряется. На экран ничего не идёт.
        self.units_journal_path = (Path(journal_path).with_name("units_losses.jsonl")
                                   if journal_path else None)
        # Журнал следа задач (записка 05.11.2026): одна строка на задачу встречи — путь, номер, статус, длины.
        # Текст формулировки и цитаты не пишем. Файл вне git: папка data/ в .gitignore.
        self.tasks_trace_path = (Path(journal_path).with_name("tasks_trace.jsonl")
                                 if journal_path else None)
        # Журнал тени сведения (вариант C, слово владелицы 06.11.2026): что снял бы способ 1 — считает рядом с
        # рабочей сборкой, задачи не снимает. Файл вне git: папка data/ в .gitignore.
        self.svedenie_ten_path = (Path(journal_path).with_name(svedenie_ten.ИМЯ_ЖУРНАЛА)
                                  if journal_path else None)
        self.prof = profile(getattr(generator, "profile", "generic"))
        self.pb = PromptBuilder(theme.get("prompts.domain_role", ""), self.prof)
        self._configure_connectors()

    @property
    def tool_info(self) -> dict:
        """Где обработана встреча: инструмент подключения и модели (письмо meeting-registry 17, п. 4)."""
        info = {"llm_tool": getattr(self.gen, "name", ""), "generator": getattr(self.gen, "model", ""),
                "verifier": getattr(self.ver, "model", "")}
        if getattr(self.ver, "borrowed", False):        # проверяет модель черновика — в сведениях о прогоне явно
            info["verifier_note"] = self.ver.display
        return info

    @property
    def stand(self) -> bool:
        """Стенд без модели: протокол собран заглушкой (01/19) — видно в протоколе,
        на экране и в журнале; такие прогоны не идут в стоимость успешного."""
        return getattr(self.gen, "name", "") == "mock"

    def _configure_connectors(self) -> None:
        """Ключи темы, которые раньше никто не читал (находка ревью)."""
        self.plugins.load_extra(self.theme.get("connectors.extra", []) or [])
        for c in self.plugins.all("asr"):
            if hasattr(c, "duration_min"):
                c.duration_min = self.theme.get("intake.duration_min")
                c.duration_max = self.theme.get("intake.duration_max")
                c.keep_media = bool(self.theme.get("asr.keep_media", False))
                # модель и язык распознавания — из темы; раньше подключение работало на своих умолчаниях (письмо 47)
                if self.theme.get("asr.model") and hasattr(c, "model_name"):
                    c.model_name = self.theme.get("asr.model")
                if self.theme.get("asr.language") and hasattr(c, "language"):
                    c.language = self.theme.get("asr.language")
        for c in self.plugins.all("vision"):
            if self.theme.get("llm.vision.model") and hasattr(c, "model"):
                c.model = self.theme.get("llm.vision.model")
        mb = int(self.theme.get("intake.max_text_mb", 20))
        for c in self.plugins.all("source"):
            c.max_bytes = mb * 2 ** 20
            if hasattr(c, "notes_markers"):
                c.notes_markers = list(self.theme.get("notes_markers", []))
                c.own_output_markers = list(self.theme.get("own_output_markers", [])) + [self.theme.word("sources_line")]

    def running_meetings(self) -> list[int]:
        """Встречи, по которым сейчас идёт сборка (замок занят) — для сообщения о смене модели."""
        with self._locks_guard:
            return [mid for (sid, mid), lock in self._locks.items() if sid == id(self.s) and lock.locked()]

    def _meeting_lock(self, meeting_id: int) -> threading.Lock:
        key = (id(self.s), meeting_id)
        with self._locks_guard:
            return self._locks.setdefault(key, threading.Lock())

    def _запомнить_отпечаток(self, отпечаток: str, meeting_id: int, filename: str) -> None:
        """Файл принят — запоминаем его отпечаток по всей базе (16.11.2026).

        Нужно, чтобы повторно положенный в приёмник файл не распознавался заново: проверка «тот же файл» идёт до
        распознавания и не зависит от того, в какую встречу его положат.
        """
        try:
            if not self.s.q("SELECT digest FROM file_digests WHERE digest=?", (отпечаток,)):
                self.s.insert("file_digests", digest=отпечаток, meeting_id=meeting_id, name=filename or "", at=now())
        except Exception:  # noqa: BLE001 — учёт отпечатков не должен мешать приёму записи
            pass

    def _сохранённая_расшифровка(self, meeting_id: int, отпечаток: str | None) -> dict | None:
        """Расшифровка этой записи, сохранённая прошлым проходом (06.11.2026). Берём только недоделанную: голоса
        «готово» — значит запись уже разобрана целиком, повторять её незачем."""
        if not отпечаток:
            return None
        for строка in self.s.q("SELECT * FROM sources WHERE meeting_id=? AND file_digest=? AND removed_at IS NULL "
                               "ORDER BY id DESC LIMIT 1", (meeting_id, отпечаток)):
            состояние = str(строка.get("voice_state") or "")
            if состояние != "готово":
                return строка
        return None

    def _is_own_protocol(self, project_id: int, text: str) -> bool:
        """Свой протокол, присланный обратно (.md или выгрузка Word). Шапка без пометок (13.10.26),
        поэтому узнаём по строкам: не меньше 60 % содержательных строк сохранённого протокола есть в файле."""
        def lines(t: str) -> set[str]:
            return {" ".join(ln.replace("|", " ").replace("#", " ").replace("*", " ").split()).lower()
                    for ln in (t or "").splitlines() if len(ln.strip()) > 12}
        got = lines(text)
        if not got:
            return False
        for r in self.s.q("SELECT protocol_md FROM meetings m "
                          "WHERE m.deleted_at IS NULL AND m.project_id=? AND m.protocol_md IS NOT NULL AND m.protocol_md != ''", (project_id,)):
            own = lines(r["protocol_md"])
            if len(own) >= 3 and len(own & got) >= 0.6 * len(own):
                return True
        return False

    def _второй_кусок(self, lines: list[str]) -> str:
        """Кусок выгрузки ВКС на то же время, что и строки своего текста (записка 05.11.2026, п. 1). Нет выгрузки
        или меток времени — пусто: узкий вызов не получает весь второй текст, только свой отрезок."""
        текст = getattr(self, "_второй_текст", "") or ""
        if not текст:
            return ""
        времена = [t for t in (vks_vtoroy_tekst.время_строки(line) for line in lines or []) if t is not None]
        if not времена:
            return ""
        return vks_vtoroy_tekst.кусок_по_времени(текст, min(времена), max(времена))

    def _edinicy_v_protokole(self, project_id: int, meeting_id: int, protocol_md: str) -> None:
        """Сколько договорённостей и решений реестра реально попало в текст протокола. Ноль при непустом реестре —
        карточка: тихая потеря единиц (рекомендация Планёрки 09.11.2026, п. 3)."""
        строки = self.s.q("SELECT text FROM units WHERE meeting_id=? AND kind IN ('agreement','decision') "
                          "AND COALESCE(status,'') != 'dropped'", (meeting_id,))
        if not строки:
            return
        md = " ".join((protocol_md or "").replace("ё", "е").lower().split())
        нашли = 0
        for r in строки:
            начало = " ".join((r["text"] or "").replace("ё", "е").lower().split())[:30]
            if начало and начало in md:
                нашли += 1
        if нашли:
            return
        title = f"Договорённости не попали в протокол: {len(строки)}"
        if not self.s.q("SELECT id FROM cards WHERE meeting_id=? AND title=? AND status='open'", (meeting_id, title)):
            self.cards.open(project_id, "technical", title,
                            {"units": len(строки), "in_text": 0,
                             "detail": "В реестре встречи есть договорённости и решения, но ни одно не найдено в тексте "
                                       "протокола по первым 30 знакам. Проверьте, что разделы протокола их содержат; "
                                       "сборка их не выдумывает."},
                            meeting_id)

    def _vks_polnota(self, project_id: int, meeting_id: int, mdate: str | None) -> int:
        """Проверка полноты по выгрузке ВКС — кодом, без модели (записка 05.11.2026, п. 4).

        Окна выгрузки по 2 минуты, где есть признаки поручения (кому-то сделать и срок или дата), а в протоколе и
        реестре на это время нет ни задачи, ни пункта, дают карточку «возможна потерянная задача, время …». Задачу
        из окна не заводят: слово в фразе не делает факта (правило отрицаний), решает человек."""
        текст = getattr(self, "_второй_текст", "") or ""
        if not текст:
            return 0
        задачи = self.s.q("SELECT source_quote FROM tasks WHERE source_meeting_id=?", (meeting_id,))
        единицы = self.s.q("SELECT ts FROM units WHERE meeting_id=?", (meeting_id,))
        времена = vks_vtoroy_tekst.времена_задач(задачи) + vks_vtoroy_tekst.времена_единиц(единицы)
        окна = vks_vtoroy_tekst.потерянные_окна(текст, времена)
        дата = ""
        if mdate:
            try:
                дата = datetime.fromisoformat(str(mdate)[:10]).strftime("%d.%m.%Y")
            except ValueError:
                дата = str(mdate)[:10]
        for окно in окна:
            время = f"{окно.от // 60:02d}:{окно.от % 60:02d}–{окно.до // 60:02d}:{окно.до % 60:02d}"
            self.cards.open(project_id, "held_task", f"Возможна потерянная задача, время {время}",
                            {"description": vks_vtoroy_tekst.фраза_поручения(окно.текст()), "reasons": ["vks_window"],
                             "quote": окно.текст()[:2000], "from": "выгрузка ВКС",
                             "window": время, "meeting_date": дата}, meeting_id)
        self.journal.write(purpose="vks_polnota", meeting_id=meeting_id, okon=len(окна),
                           опор=len(времена), знаков=len(текст))
        return len(окна)

    def _с_объектом(self, описание: str, цитата: str, project_id: int, meeting_id: int,
                    строки: list[str] | None = None) -> str:
        """Объект рядом с поручением (пункт 8 плана): в выгрузке ВКС объект назван в пределах ±2 минут от цитаты, а в
        формулировке его нет — дописываем кодом. Два объекта и больше — описание не меняется, оператору карточка."""
        текст = getattr(self, "_второй_текст", "") or ""
        t = vks_vtoroy_tekst.время_строки(цитата or "")
        if t is None and строки:
            # короткая цитата идёт без метки времени: ищем её строку в записи и берём время оттуда
            хвост = " ".join((цитата or "").split())[:60]
            t = next((vks_vtoroy_tekst.время_строки(строка) for строка in строки
                      if хвост and хвост in " ".join(строка.split())), None)
        if not текст or t is None:
            return описание
        окно = vks_vtoroy_tekst.кусок_по_времени(текст, t, t, запас=obekt_ryadom.ЗАПАС_СЕК)
        if not окно:
            return описание
        from . import proekt_zapisi as pz
        итог = obekt_ryadom.с_объектом(описание, окно, pz.проекты(self.s))
        if итог["сомнительно"]:
            self.cards.open(project_id, "technical", f"Объект рядом с поручением не ясен: {описание[:100]}",
                            {"объекты": итог["объекты"], "quote": окно[:1500], "description": описание}, meeting_id)
        return итог["описание"]

    def _имена_ролей(self, meeting_id: int) -> list[str]:
        """Люди из ролей единиц встречи — как записаны («Мария», «Светлана Барч», полное ФИО)."""
        out: list[str] = []
        видели: set[str] = set()
        for row in self.s.q("SELECT roles FROM units WHERE meeting_id=?", (meeting_id,)):
            try:
                roles = json.loads((row.get("roles") if isinstance(row, dict) else row["roles"]) or "[]")
            except (TypeError, ValueError):
                continue
            for x in roles if isinstance(roles, list) else []:
                if not isinstance(x, dict) or x.get("role") not in ("участник", "влияющий"):
                    continue
                имя = " ".join(str(x.get("person") or "").split())
                ключ = имя.replace("ё", "е").lower()
                if имя and ключ not in видели:
                    видели.add(ключ)
                    out.append(имя)
        return out

    def _участники_из_единиц(self, meeting_id: int, team) -> list[str]:
        """Полные ФИО участников из ролей единиц встречи — запасной путь, когда голоса не дали имён.
        В ролях бывают «Мария», «Светлана Барч»; берём только тех, кого `Team.find` узнаёт однозначно."""
        out: list[str] = []
        видели: set[str] = set()
        for имя_роли in self._имена_ролей(meeting_id):
            m = team.find(имя_роли)
            человек = getattr(m, "person", None)
            имя = " ".join((getattr(человек, "full_name", "") or "").split())
            ключ = имя.lower().replace("ё", "е")
            if имя and ключ not in видели:
                видели.add(ключ)
                out.append(имя)
        return out

    def _participants(self, meeting_id: int, meeting: dict) -> tuple[list[str], str]:
        """ФИО, опознанные по голосам в источниках встречи, и ведущий — для раздела «Участники».

        Источник — `voice_names` в сводке распознавания: там только имена, прошедшие правило и подтверждённые
        «Командой». Если записи не было, список пуст — модель работает по тексту, как раньше.
        """
        names: list[str] = []
        seen: set[str] = set()
        for row in self.s.q("SELECT meta FROM sources WHERE meeting_id=? AND removed_at IS NULL", (meeting_id,)):
            try:
                meta = json.loads(row.get("meta") or "{}")
            except (TypeError, ValueError):
                continue
            for name in (meta.get("voice_names") or {}).values():
                clean = " ".join(str(name or "").split())
                if clean and clean not in seen:
                    seen.add(clean)
                    names.append(clean)
        return names, " ".join(str(meeting.get("leader") or "").split())

    @staticmethod
    def _с_репликой(names: list[str], lines: list[str]) -> list[str]:
        """Только те, чьё ФИО стоит подписью хотя бы одной строки записи («[чч:мм:сс] ФИО: текст»), е = ё. Записи с
        подписями нет — список как есть (голоса без строк — прежнее поведение, раздел решает модель)."""
        from .ispolnitel_golosom import разобрать_строку
        ключ = lambda s: " ".join(str(s or "").replace("ё", "е").replace("Ё", "Е").lower().split())
        подписи = {ключ(р[0]) for р in (разобрать_строку(l) for l in lines or []) if р}
        if not подписи:
            return list(names)
        return [n for n in names if ключ(n) in подписи]

    @staticmethod
    def _с_контекстом(names: list[str], lines: list[str], team) -> list[str]:
        """Добавить участников, к которым в записи прямо обращаются и кого «Команда» знает однозначно.

        Решение владелицы 12.11.2026: участников фиксируем сразу по голосам, а если в разговоре ясно звучит обращение —
        добавляем и его. Смотрим предложения, а не целые строки распознавания (строки бывают по 5–7 тыс. знаков), и
        только `addressee`: имя в третьем лице («Анастасия сказала…») не считается.

        23.11.2026: обращение, которое «Команда» не разрешила сразу, не выбрасывается и не угадывается. Если по
        отделу/роли в контексте выбор однозначен — ставим полное ФИО (Марина + «1С» → Чекунова Марина Викторовна;
        Юля + «склад/этикетки» → Габбасова Юлия Вячеславовна). Если контекст не различает — оставляем «как услышано».
        """
        from . import identity
        out = list(names)
        услышано: list[str] = []          # обращения, которые «Команда» не разрешила: в участники — как услышано
        видели = {" ".join((n or "").replace("ё", "е").lower().split()) for n in out}
        имена_в_полных = {ч.lower().replace("ё", "е") for n in out for ч in (n or "").split()[1:2]}
        люди_по_слову: dict[str, str] = {}
        неясные: dict[str, dict] = {}

        def без_подписи(значение: str) -> str:
            return re.sub(r"(?i)^\s*предположительно\s+", "", значение or "")

        def добавить_полное(полное: str) -> None:
            чистый = без_подписи(полное)
            ключ = " ".join(чистый.replace("ё", "е").lower().split())
            if not ключ or ключ in видели:
                return
            видели.add(ключ)
            out.append(полное)
            имена_в_полных.update(ч.lower().replace("ё", "е") for ч in чистый.split()[1:2])

        def контекстное_фио(полное: str, слово: str, по_контексту: bool = False) -> str:
            """ФИО, выведенное по контексту (первое имя, отдел/роль), — с подписью «предположительно»."""
            from .ispolnitel_strazh import разобрать
            фамилия, _имя = разобрать(слово)
            метка = по_контексту or not фамилия
            return ("предположительно " if метка else "") + полное

        def добавить_услышанное(слово: str) -> None:
            ключ_слова = слово.lower().replace("ё", "е")
            if (ключ_слова in имена_в_полных or ключ_слова in видели
                    or not MeetingPipeline._похоже_на_имя(слово)):
                return
            видели.add(ключ_слова)
            услышано.append(слово)

        # Быстрый путь: слова, которые вообще могут быть именем человека «Команды» (фамилия, имя, уменьшительное), —
        # и только по ним спрашиваем `find`. Иначе на записи в 47 минут перебор всех слов занимал минуты.
        слова_команды: set[str] = set()
        for p in list(team.people) + list(team.unconfirmed):
            части = (p.full_name or "").split()
            if части:
                слова_команды.add(части[0].lower())
            if len(части) > 1:
                слова_команды.add(части[1].lower())
        for уменьш, полные in getattr(team, "_dim", {}).items():
            слова_команды.add(уменьш.lower())
            for полное in полные:
                части = (полное or "").split()
                if len(части) > 1:
                    слова_команды.add(части[1].lower())
        обращение = re.compile(r"([А-ЯЁ][а-яё-]{2,}(?:\s+[А-ЯЁ][а-яё-]{2,})?)\s*[,!]")
        # «…которую хочет Фадеева, и всё» — это не обращение, а имя в придаточном. Обращение стоит в начале фразы
        # или после запятой/тире/вводного слова. Иначе любое «Фамилия,» в середине фразы попадало в участники.
        перед_обращением = re.compile(r"(?i)(?:^|[,;:—–\-\]]|\b(?:да|ну|ай|слушай|здравствуйте|привет|спасибо))\s*$")
        for номер, строка in enumerate(lines or []):
            # Обращение без отдела в самой фразе («Да, Юля, ещё вопрос») разрешается по соседним репликам:
            # «бланк приёмки», «сказали со склада». Берём небольшое окно, а не всю запись.
            окно = " ".join((lines or [])[max(0, номер - 3): номер + 4])
            for предложение in re.split(r"(?<=[.!?…])\s+", строка):
                if len(out) >= 20:
                    break
                for найдено in обращение.finditer(предложение):
                    слово = найдено.group(1)
                    if not перед_обращением.search(предложение[:найдено.start()]):
                        continue
                    # Имя может быть из двух слов («Петрова Анастасия, подготовьте…»): в «Команде» ищем полную
                    # пару, а не только последнее слово.
                    ключ_слова = " ".join(слово.lower().replace("ё", "е").split())
                    if not any(ч.lower().replace("ё", "е") in слова_команды for ч in слово.split()):
                        continue
                    if ключ_слова in люди_по_слову:
                        полное = люди_по_слову[ключ_слова]
                        if полное:
                            добавить_полное(полное)
                        elif ключ_слова in неясные:
                            неясные[ключ_слова]["contexts"].append(окно)
                        continue
                    m = team.find(слово, context=предложение)
                    кандидаты = list(m.candidates or [])
                    if m.person is None and not кандидаты:
                        # «Юля» без темы не находится: у «Команды» в ФИО стоит «Юлия». Пробуем встроенные
                        # уменьшительные и уже их кандидатов сужаем по контексту.
                        for канон in identity.встроенные_уменьшительные().get(ключ_слова, []):
                            m2 = team.find(канон, context=предложение)
                            if m2.person is not None and (m2.person.full_name or "").strip():
                                m = m2
                                кандидаты = []
                                break
                            кандидаты += list(m2.candidates or [])
                    if m.person is not None and (m.person.full_name or "").strip():
                        полное = контекстное_фио(" ".join(m.person.full_name.split()), слово)
                        люди_по_слову[ключ_слова] = полное
                        добавить_полное(полное)
                        continue
                    if кандидаты:
                        выбрано = MeetingPipeline._выбрать_по_контексту(кандидаты, [окно])
                        if выбрано:
                            выбрано = контекстное_фио(выбрано, слово, по_контексту=True)
                            люди_по_слову[ключ_слова] = выбрано
                            добавить_полное(выбрано)
                        else:
                            # Несколько кандидатов: ждём остальные предложения, там может быть отдел/роль.
                            люди_по_слову[ключ_слова] = ""
                            неясные[ключ_слова] = {"слово": слово, "candidates": кандидаты,
                                                   "contexts": [окно]}
                        continue
                    люди_по_слову[ключ_слова] = ""
                    добавить_услышанное(слово)
        for ключ_слова, данные in неясные.items():
            if люди_по_слову.get(ключ_слова):
                continue
            выбрано = MeetingPipeline._выбрать_по_контексту(данные["candidates"], данные["contexts"])
            if выбрано:
                выбрано = контекстное_фио(выбрано, данные["слово"], по_контексту=True)
                люди_по_слову[ключ_слова] = выбрано
                добавить_полное(выбрано)
            else:
                добавить_услышанное(данные["слово"])
        # 24.11.2026: обращение из текста не делает участником, если фамилия в записи — название компании или роль
        # («водителя транспортной компании Германович», встреча 16.11). Голоса не фильтруем: у них подпись строки.
        from .ispolnitel_strazh import упомянут_компанией
        текст = "\n".join(lines or [])
        return [имя for имя in (out + услышано) if имя in names or not упомянут_компанией(текст, имя)]

    _КОНТЕКСТ_ОТДЕЛА = (
        (re.compile(r"склад|хранен|комплект|этикет|бланк|приемк|приёмк|маркир|накле|клеить|печат|расходн", re.I),
         ("хранен", "склад", "комплект")),
        (re.compile(r"1с|изи|систем|карточк|производител|номенклатур|очистк|датчик|шаблон", re.I),
         ("1с", "техническ", "ото")),
        (re.compile(r"договор|юрид|претенз|согласован", re.I), ("юрид",)),
        (re.compile(r"закуп|поставщик|счет|счёт|оплат|цена|стоимост", re.I), ("закуп",)),
        (re.compile(r"бухгал|акт|платеж|платёж", re.I), ("бухгал",)),
        (re.compile(r"коммерч|продаж|клиент|тендер", re.I), ("коммерч",)),
    )

    @staticmethod
    def _выбрать_по_контексту(candidates: list, contexts: list[str]) -> str:
        """Полное ФИО, если отдел/роль кандидата однозначно следует из контекста; иначе пусто.

        Не угадываем: голос получает только тот, у кого отдел или роль содержит признак из фразы. Одинаковые записи
        одного человека («Чекунова Марина» и «Чекунова Марина Викторовна») склеиваются, разные тёзки — нет.
        """
        def части(p) -> list[str]:
            return " ".join((getattr(p, "full_name", "") or "").replace("ё", "е").lower().split()).split()

        уникальные: list = []
        for p in candidates:
            ч = части(p)
            if len(ч) < 2:
                continue
            тот_же = False
            for q in уникальные:
                чq = части(q)
                короткий, длинный = (ч, чq) if len(ч) <= len(чq) else (чq, ч)
                if ч == чq or (len(короткий) >= 2 and длинный[:len(короткий)] == короткий):
                    тот_же = True
                    break
            if not тот_же:
                уникальные.append(p)
        if not уникальные:
            return ""
        if len(уникальные) == 1:
            return max(уникальные, key=lambda p: len(части(p))).full_name
        голоса = {id(p): 0 for p in уникальные}
        for контекст in contexts or []:
            for шаблон, признаки in MeetingPipeline._КОНТЕКСТ_ОТДЕЛА:
                if not шаблон.search(контекст or ""):
                    continue
                for p in уникальные:
                    текст = f"{getattr(p, 'department', '')} {getattr(p, 'role', '')}".lower().replace("ё", "е")
                    if any(признак in текст for признак in признаки):
                        голоса[id(p)] += 1
        максимум = max(голоса.values(), default=0)
        if максимум <= 0:
            return ""
        лучшие = [p for p in уникальные if голоса[id(p)] == максимум]
        return лучшие[0].full_name if len(лучшие) == 1 else ""

    @staticmethod
    def _похоже_на_имя(имя: str) -> bool:
        """Одна-три части с заглавной — похоже на имя человека, а не на отдел, метку или «Говорящий 1-1»."""
        т = " ".join((имя or "").split())
        if not т or re.search(r"\d", т):
            return False
        if re.match(r"(?i)^(говорящий|спикер|speaker|участник|неизвестный)\b", т):
            return False
        части = т.split()
        if not (1 <= len(части) <= 3):
            return False
        return all(re.fullmatch(r"[А-ЯЁA-Z][а-яёa-zА-ЯЁ'’\-]*", ч) for ч in части)

    @classmethod
    def _услышанные(cls, участники: list[str], люди: list[str]) -> list[str]:
        """Имена, которые не удалось однозначно сопоставить с «Командой», — как услышано (слово владелицы 20.11.2026).

        Неоднозначное имя не выбрасывается: «Мария», «Антон», «Светлана Владимировна» остаются в «Участниках»
        строкой как услышано, а карточка «Разбора» называет причину. Отделы и «Говорящий N» сюда не идут."""
        from . import identity
        out: list[str] = []
        видели: set[str] = set()
        for n in участники:
            имя = " ".join((n or "").split())
            if not cls._похоже_на_имя(имя):
                continue
            фио, _ = identity.найти_в_команде(имя, люди)
            if фио:
                continue
            ключ = " ".join(имя.replace("ё", "е").lower().split())
            if ключ not in видели:
                видели.add(ключ)
                out.append(имя)
        return out

    @staticmethod
    def _с_услышанными(полные: list[str], услышано: list[str]) -> list[str]:
        """Полные ФИО и имена как услышано — без повторов; полное ФИО важнее короткой записи того же человека."""
        out = list(полные)
        видели = {" ".join((n or "").replace("ё", "е").lower().split()) for n in out}
        for имя in услышано:
            ключ = " ".join((имя or "").replace("ё", "е").lower().split())
            if ключ and ключ not in видели:
                видели.add(ключ)
                out.append(имя)
        return out

    @staticmethod
    def _с_ручными(names: list[str], meeting: dict) -> list[str]:
        """Добавить имена, которые человек внёс вручную (`participants_manual`); сборка их не затирает."""
        out = list(names)
        видели = {" ".join((n or "").replace("ё", "е").lower().split()) for n in out}
        for часть in re.split(r"[,;\n]", str(meeting.get("participants_manual") or "")):
            имя = " ".join(часть.split())
            # Битый ручной список (12.11.2026): клиент прислал кириллицу не в UTF-8, в базе остались «???? ??????».
            # Такое имя не человек — в «Участники» его не пускаем; сама ручка теперь отвечает 422 (см. `set_participants`).
            if not any(ch.isalpha() for ch in имя):
                continue
            ключ = " ".join(имя.replace("ё", "е").lower().split())
            if имя and ключ not in видели:
                видели.add(ключ)
                out.append(имя)
        return out

    @staticmethod
    def _participants_by_code(names: list[str], leader: str) -> list[str]:
        """Состав раздела «Участники» кодом: ведущий (если задан) и ФИО, опознанные по голосам правилом 0,65 / 0,10 и
        подтверждённые «Командой» (`voice_names`), без повторов, е = ё. Голосов нет — пусто: раздел пишет модель по
        тексту, как раньше (заметки, протокол секретаря). Модель в состав никого не добавляет (замечание 27.10.2026: в
        протокол 26.10 попал человек, которого во встрече нет)."""
        if not names:
            return []
        out, seen = [], set()
        for n in ([leader] if leader else []) + list(names):
            key = " ".join((n or "").replace("ё", "е").replace("Ё", "Е").lower().split())
            if key and key not in seen:
                seen.add(key)
                out.append(" ".join(n.split()))
        return out

    # ---------------------------------------------------------------- приём
    def _карточка_адресата(self, project_id: int, meeting_id: int, task_id: int, d, g,
                           reason: str = "addressee") -> None:
        """Карточка «кто исполнитель?»: страж отклонил названного (адресат/объект или иная причина без выбора).

        01.12.2026, слово владелицы (встреча 52): Фадеева была в задачах ответственной только потому, что звучала
        адресатом. Задача остаётся без исполнителя; человек отвечает карточкой, выбор ставит исполнителя в неё же."""
        self.cards.open(project_id, "assign_person",
                        f"Кто исполнитель: {d.assignee} — {g.description[:100]}",
                        {"task_id": task_id, "description": g.description, "quote": g.quote,
                         "mention": d.assignee, "reason": reason, "marks": [], "candidates": []},
                        meeting_id)
        g.pending = None

    def _свести_дубли(self, meeting_id: int) -> list[int]:
        """Снять активные дубли задач этой встречи, отличающиеся «чуть-чуть» (слово владелицы 22.11.2026).

        Дубль — та же формулировка по `same_task_text`, если не названы разные адресаты («к Юле» / «к Антону») и
        исполнители не разные люди. Если у одной копии исполнитель есть, остаётся она; без исполнителей — первая.
        Каждое снятие — строкой истории; карточек не заводим: это не потеря задачи, а её повтор.
        """
        строки = self.s.q("SELECT id, description, assignee FROM tasks WHERE source_meeting_id=? AND status='active' "
                          "ORDER BY id", (meeting_id,))
        оставлены: list[dict] = []
        снято: list[int] = []
        карточки_дублей: set[tuple] = set()
        for r in строки:
            дубль = next((k for k in оставлены
                          if похожи_как_дубли(r["description"] or "", k["description"] or "")), None)
            if дубль is None:
                оставлены.append(dict(r))
                continue
            # Разные исполнители — разные поручения, даже если слова похожи. Политику не меняем (решение владелицы
            # «конфликт → не сливать»), но и НЕ МОЛЧА (слово 01.12.2026): одна карточка на пару — «та же формулировка,
            # разные корректные исполнители»; если один из них был адресатом, его снимет страж до этой проверки.
            if (r["assignee"] or "").strip() and (дубль["assignee"] or "").strip() \
                    and r["assignee"] != дубль["assignee"]:
                ключ = tuple(sorted((int(дубль["id"]), int(r["id"]))))
                if ключ not in карточки_дублей:
                    карточки_дублей.add(ключ)
                    встреча = self.s.q("SELECT project_id FROM meetings WHERE id=?", (meeting_id,))
                    if встреча:
                        self.cards.open(int(встреча[0]["project_id"]), "duplicate_assignees",
                                        f"Дубли с разными исполнителями: {дубль['assignee']} / {r['assignee']} — "
                                        f"{(r['description'] or '')[:80]}",
                                        {"task_ids": [int(дубль["id"]), int(r["id"])],
                                         "assignees": [дубль["assignee"], r["assignee"]],
                                         "description": r["description"]},
                                        meeting_id)
                оставлены.append(dict(r))
                continue
            if (r["assignee"] or "").strip() and not (дубль["assignee"] or "").strip():
                # У новой копии есть человек, у прежней нет — оставляем новую, прежнюю снимаем.
                self.reg.set_status(дубль["id"], TaskStatus.DROPPED, "operator",
                                    f"дубль задачи {r['id']}: та же формулировка, исполнитель есть у {r['id']}",
                                    by="сборка")
                снято.append(дубль["id"])
                оставлены[оставлены.index(дубль)] = dict(r)
            else:
                self.reg.set_status(r["id"], TaskStatus.DROPPED, "operator",
                                    f"дубль задачи {дубль['id']}: та же формулировка", by="сборка")
                снято.append(r["id"])
        return снято

    def _записать_asr_сводку(self, meeting_id: int, source_id: int, doc) -> None:
        """Сводка распознавания рядом с расшифровкой — `.asr.json` (30.11.2026, зеркало ПЛ/ERP).

        Пишется СРАЗУ после распознавания, ДО разбора по голосам: падение/снятие голосов не лишает встречу
        подписи модели и устройства. Кладём в постоянную папку данных, а не рядом с записью: запись после
        успешного прохода удаляется. Путь запоминаем в meta источника — выгрузка «Итоги распознавания»
        читает сводку, если в meta полей не хватает."""
        try:
            папка = Path(self.journal.path).parent / "asr_sidecars"
            папка.mkdir(parents=True, exist_ok=True)
            путь = папка / f"встреча-{meeting_id}-источник-{source_id}.json"
            meta = doc.meta or {}
            путь.write_text(json.dumps({
                "route": meta.get("route"), "model": meta.get("model"), "device": meta.get("device"),
                "when": datetime.now().strftime("%d.%m.%Y %H:%M"),
                "media_seconds": meta.get("media_seconds"), "elapsed_seconds": meta.get("elapsed_seconds"),
            }, ensure_ascii=False), encoding="utf-8")
            doc.meta["asr_sidecar"] = str(путь)
        except Exception:  # noqa: BLE001 — сводка не важнее самой расшифровки
            logger.warning("Сводка распознавания не записана (встреча id=%s, источник %s)", meeting_id, source_id)

    def _снять_не_людей(self, project_id: int, meeting_id: int, team, текст_записи: str = "") -> list[str]:
        """Снять исполнителей, которые не человек «Команды» и не известный отдел.

        Слово владелицы 12.11.2026: «неподтверждённая аббревиатура ОДС вообще не должна была никуда попасть».
        Проверяем и сразу (ворота), и здесь — после сборки: так ловятся и задачи из единиц, и старые записи.

        24.11.2026: здесь же снимается исполнитель, чья фамилия в записи — название компании или роль
        («водителя транспортной компании Германович», встреча 16.11). Это догоняет и ПРЕЖНИЕ задачи: они переносятся
        как есть, ворота на них уже не срабатывают, и без этой проверки ошибка живёт в реестре дальше.
        """
        from .ispolnitel_strazh import упомянут_компанией
        люди = {" ".join((r["full_name"] or "").replace("ё", "е").lower().split())
                for r in self.s.q("SELECT full_name FROM people WHERE project_id=?", (project_id,))}
        # отдел, записанный полным названием («Производственное подразделение»), — тоже известный отдел
        отделы = {" ".join((p.department or "").replace("ё", "е").lower().split())
                  for p in list(team.people) + list(team.unconfirmed) if p.department}
        снятые: list[str] = []
        for t in self.s.q("SELECT id, status, assignee FROM tasks WHERE source_meeting_id=? AND status!='dropped'",
                          (meeting_id,)):
            кто = (t["assignee"] or "").strip()
            if not кто:
                continue
            m = team.find(кто)
            кто_н = " ".join(кто.replace("ё", "е").lower().split())
            # несколько ответственных в одной графе: «Чекунова М.В., Макарова А.» — оставляем, если каждый человек
            части = [ч.strip() for ч in кто.replace(";", ",").split(",") if ч.strip()]
            все_люди = len(части) > 1 and all(team.find(ч).person is not None for ч in части)
            ок = (m.person is not None or (m.via == "department_without_head" and bool(m.candidates))
                  or кто_н in люди or кто_н in отделы or все_люди)
            if ок:
                # 24.11.2026 — «название компании/роль»; 01.12.2026 (реверс-аудит, п.3): догоняющая проверка
                # «объект/адресат — не исполнитель» («с Фадеевой», «у Фадеевой») в формулировке или цитате.
                # Иначе старые записи, заведённые до фикса ворот, живут с ошибкой навсегда.
                from .ispolnitel_strazh import упомянут_объектом as _объектом
                строка = self.s.get("tasks", t["id"]) or {}
                фам = кто.split()[0] if кто else ""
                объект = bool(фам) and (_объектом(строка.get("description") or "", фам)
                                        or _объектом(строка.get("source_quote") or "", фам))
                компания = bool(текст_записи and упомянут_компанией(текст_записи, кто))
                if not объект and not компания:
                    continue
                причина = ("в записи это название компании или роль, а не человек" if компания else
                           "назван адресатом/объектом («с …», «у …»), а не исполнителем")
                self.s.update("tasks", t["id"], assignee=None)
                try:
                    self.reg._history(t["id"], t["status"], t["status"], "meeting",
                                      f"исполнитель снят: «{кто}» — {причина}")
                except Exception:  # noqa: BLE001 — история не должна ронять проверку
                    pass
                снятые.append(кто)
                continue
            self.s.update("tasks", t["id"], assignee=None)
            try:
                self.reg._history(t["id"], t["status"], t["status"], "meeting",
                                  f"исполнитель снят: «{кто}» — не человек и не отдел «Команды»")
            except Exception:  # noqa: BLE001 — история не должна ронять проверку
                pass
            снятые.append(кто)
        return снятые

    def _voice_step(self, project_id: int, meeting_id: int, wav_path: Path | None, doc, filename: str) -> None:
        """Разделение по голосам, ФИО по общей базе и вклад в базу — с записью в журнал распознавания.

        Всё, что известно о распознавании, пишется всегда, даже если голоса не разобрались: оператор должен
        видеть точку, длительность и число реплик (замечание к тестовой встрече 26.10.2026).
        """
        meta = doc.meta
        # 02.12.2026: прошлый сбой голосов не должен «отравлять» успешную попытку. У source22 (89 мин) разбор
        # завершился (подписи 1412, ФИО 5), но в meta с 26.11 лежал voice_error «NameError: logger» — очередь
        # прочитала его как новый сбой, протокол не пересобрался, запись встала на повтор ещё на 3 часа.
        meta.pop("voice_error", None)
        record = {
            "meeting_id": meeting_id, "file": filename, "route": meta.get("route") or meta.get("model") or "",
            "model": meta.get("model") or "", "device": meta.get("device") or "",
            "media_seconds": meta.get("media_seconds"), "segments": len(meta.get("segment_lines") or []),
            "text_chars": len(doc.text or ""),
            # сколько ответа ждали от точки распознавания (06.11.2026): без этого числа нельзя отделить «Транс»
            # от разделения по голосам — при разборе записи с тендерами его пришлось оценивать по времени шага
            "asr_seconds": meta.get("elapsed_seconds"),
        }
        # петли распознавания и доля распознанного — в журнал распознавания (как ERP, 26.10.2026)
        if meta.get("asr_loops"):
            record["loops"] = meta["asr_loops"].get("петель", 0)
            record["loops_line"] = meta.get("asr_loops_line", "")
            # подряд одинаковые строки, свёрнутые в первую (как ERP, 27.10.2026)
            if meta["asr_loops"].get("свёрнуто_строк"):
                record["collapsed_lines"] = meta["asr_loops"]["свёрнуто_строк"]
                record["line_series"] = meta["asr_loops"].get("серий_строк", 0)
        if meta.get("recognized_share") is not None:
            record["recognized_share"] = meta["recognized_share"]
        # подсказка распознаванию: токенов из 223, словарь вошло / отброшено (как ERP, 25.10.2026)
        if meta.get("asr_prompt_journal"):
            record["prompt_line"] = meta["asr_prompt_journal"]
        try:
            if wav_path is None or not Path(wav_path).is_file():
                meta["voice_error"] = "записи нет на диске — голоса не разобраны"
                meta["voice_retry"] = False
                return
            if not meta.get("segment_lines") or not meta.get("segment_times"):
                meta["voice_error"] = "точка распознавания не вернула времена реплик — голоса не разобраны"
                meta["voice_retry"] = False
                return
            row = self.s.q("SELECT date FROM meetings WHERE id=?", (meeting_id,))
            meeting_date = (row[0]["date"] if row else "") or ""
            base = self.s.get_setting("voice_base_path") or os.environ.get("VOICE_BASE_PATH") or None
            team: list[str] = []
            try:
                st = team_shared_state(voice_base_path=base)
                team = [p.get("full_name") or "" for p in (st.get("people_list") or [])]
            except Exception:  # noqa: BLE001 — без «Команды» имена не подставляются, разбор продолжается
                team = []
            result = None
            последняя = ""
            for попытка in range(1, 6):
                try:
                    result = voice_step.process(
                        wav_path, doc.text, meta, meeting_id=meeting_id, meeting_date=meeting_date,
                        base_path=base, team=team, settings=None)
                    break
                except voice_step.VoiceStepError as exc:
                    последняя = str(exc)
                    meta["voice_retry"] = False
                    break                         # нет инструментов/настройки — повтор не поможет
                except Exception as exc:  # noqa: BLE001 — BrokenProcessPool и др. повторяем до 5 раз
                    последняя = f"{type(exc).__name__}: {str(exc)[:300]}"
                    meta["voice_retry"] = True
                    logger.warning("Голоса: попытка %s из 5 не удалась (встреча id=%s): %s",
                                   попытка, meeting_id, последняя)
                    if попытка < 5:
                        time.sleep(min(2 * попытка, 10))
            if result is None:
                meta["voice_error"] = последняя
                meta["keep_media"] = True          # повтор без новой отправки записи
                record["error"] = последняя
                self.cards.open(project_id, "technical",
                                f"Голоса не разобраны после 5 попыток: запись «{filename}»",
                                {"detail": последняя[:400],
                                 "деградация": "протокол собирается без разделения по голосам; запись сохранена"},
                                meeting_id)
                return
            doc.text = result["text"]
            meta.update({
                "speakers": result.get("speakers"), "signed_lines": result.get("signed_lines"),
                "voice_names": result.get("names") or {}, "voice_base": result.get("base") or {},
                "voice_contribution": result.get("contribution") or {}, "voice_clips": result.get("clips"),
                "diarization_seconds": (result.get("diarization") or {}).get("seconds"),
                "diarization_device": (result.get("diarization") or {}).get("device"),
                "voice_notes": result.get("notes") or [],
            })
            record.update({
                "speakers": result.get("speakers"), "signed_lines": result.get("signed_lines"),
                "voice_total": (result.get("base") or {}).get("lyudey"),
                "voice_samples": (result.get("contribution") or {}).get("samples"),
                "voice_hinted": (result.get("contribution") or {}).get("hinted"),
                "clips": result.get("clips"),
                "diarization_seconds": (result.get("diarization") or {}).get("seconds"),
                "diarization_device": (result.get("diarization") or {}).get("device"),
                "notes": result.get("notes") or [],
            })
        except voice_step.VoiceStepError as exc:
            meta["voice_error"] = str(exc)
            meta["voice_retry"] = False
            record["error"] = str(exc)
            self.cards.open(project_id, "technical",
                            f"Голоса не разобраны: запись «{filename}»", {"detail": str(exc)[:400]}, meeting_id)
        except Exception as exc:  # noqa: BLE001 — шаг голосов не отменяет распознавание
            meta["voice_error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            meta["voice_retry"] = True          # сбой самого разбора (BrokenProcessPool и др.) — повторяем, запись храним
            record["error"] = meta["voice_error"]
            self.cards.open(project_id, "technical",
                            f"Голоса не разобраны: запись «{filename}»",
                            {"detail": meta["voice_error"][:400]}, meeting_id)
        finally:
            meta["asr"] = record
            asr_journal.write(self.asr_journal_path, **record)

    def _podpis(self, meeting_id: int) -> str:
        """«Встреча 22.10.2026» — подпись карточек «Система» (слово встречи — из темы)."""
        row = self.s.get("meetings", meeting_id) or {}
        d = lenient_date(row.get("date"))
        return f"{self.theme.get('vocabulary.meeting', 'Встреча')} {d:%d.%m.%Y}" if d else \
            str(self.theme.get("vocabulary.meeting", "Встреча"))

    def _petli(self, project_id: int, meeting_id: int, doc) -> dict:
        """Петли распознавания: текст и строки сегментов чистятся (`petlya_raspoznavaniya`, близнец ERP), итог — в
        сводку и журнал распознавания; доля распознанного записи — туда же; карточка «Система» — по доле петель."""
        doc.text, итог = petlya.очистить(doc.text)
        meta = petlya.очистить_сводку(doc.meta, итог)
        if petlya.есть_находки(итог):        # петли и подряд одинаковые строки (как ERP, 27.10.2026)
            meta["asr_loops_line"] = petlya.строка_итога(итог)
        мера = polnota.по_записи(doc.text, meta.get("media_seconds"))
        if мера is not None:
            meta["recognized_share"] = мера["доля"]
        doc.meta.clear()
        doc.meta.update(meta)
        try:
            petlya.отметить(self.s, self.cards, project_id, meeting_id, self._podpis(meeting_id), итог)
        except Exception as exc:  # noqa: BLE001 — карточка не отменяет распознанный текст
            self.step_failed(project_id, meeting_id, "Карточка петель распознавания", exc)
        return итог

    def _polnota(self, project_id: int, meeting_id: int, meeting: dict, base: dict) -> str:
        """Полнота расшифровки сборки (`polnota_rasshifrovki`, близнец ERP): последняя метка против длительности
        записи; меньше 80 % — карточка «Система», снова полная — открытая карточка закрывается сама. Длительности нет —
        длина против медианы последних встреч проекта того же дня недели, только строка итога. В документ — ничего."""
        try:
            meta = json.loads(base.get("meta") or "{}")
        except (TypeError, ValueError):
            meta = {}
        мера = polnota.по_записи(base.get("text") or "", meta.get("media_seconds"))
        if мера is not None:
            polnota.отметить(self.s, self.cards, project_id, meeting_id, self._podpis(meeting_id), мера)
            return polnota.строка_итога(мера)
        d = lenient_date(meeting.get("date"))
        if d is None:
            return ""
        # соседи — прошлые встречи той же темы, а без темы — того же дня недели; у встречи — самая длинная расшифровка
        # (как ERP _длины_расшифровок_соседей, тема планёрки 24.10.2026)
        from .topics import тема_встречи
        tp = тема_встречи(self.s, meeting)
        обычные: list[int] = []
        for m in self.s.q("SELECT * FROM meetings WHERE deleted_at IS NULL AND project_id=? AND id<>? AND date<? ORDER BY date DESC, id DESC",
                          (project_id, meeting_id, d.isoformat())):
            if len(обычные) >= polnota.ПРЕДЕЛ_ОБЫЧНЫХ:
                break
            md = lenient_date(m["date"])
            if tp is not None:
                tm = тема_встречи(self.s, m)
                if not tm or tm["id"] != tp["id"]:
                    continue
            elif md is None or md.isoweekday() != d.isoweekday():
                continue
            лучшая = max([len((r["text"] or "").strip()) for r in self.s.q(
                "SELECT text FROM sources WHERE meeting_id=? AND kind=? AND removed_at IS NULL",
                (m["id"], SourceKind.TRANSCRIPT.value))] or [0])
            if лучшая:
                обычные.append(лучшая)
        return polnota.короче_обычной(len(base.get("text") or ""), обычные,
                                      polnota.основа_сравнения(tp["name"] if tp else None, d.isoweekday()))

    def _контрольная_расшифровка(self, project_id: int, meeting_id: int, path: Path | None, filename: str,
                                 основной) -> int:
        """Вторая расшифровка той же записи — контрольная Whisper (решение владелицы 17.11.2026; прод-контроль 26.11).

        С 26.11.2026 (слово владелицы) контроль идёт на сервисной точке whisper-large-v3 из цепочки роли `asr`
        (как в Планёрке и ERP), а не на местном faster-whisper: местный на процессоре шёл часами и был выключен
        25.11. Контроль — на 100 % записей, ЕСЛИ точка доступна; протокол его не ждёт (шаг после сохранения
        основной расшифровки), недоступна/в охлаждении/таймаут — пропуск без сброса, сборка идёт по основной.
        Её текст протокол не заменяет: из него берутся расхождения по числам/датам/названиям (карточка/вопрос
        человеку, не перезапись), «чего нет в основной» и провалы по времени. Если основная уже распознана
        whisper-точкой — контроль не нужен (та же расшифровка). Возвращает id источника (0 — шаг пропущен)."""
        from ..connectors import llm_routes
        from ..connectors.shared import model_routes as _mr

        if os.environ.get("WEBAPP_CONTROL_TRANSCRIPT", "1").strip().lower() in ("0", "false", "нет"):
            return 0
        if path is None:
            return 0
        routes = llm_routes.asr_chain()
        if not routes:
            return 0
        points, _cooldown = routes
        control_route = (os.environ.get("WEBAPP_CONTROL_ROUTE", "whisper").strip() or "whisper").lower()
        # Контрольная точка — сервис whisper-large-v3 в цепочке asr. Местный faster-whisper контролем не служит
        # (решение 26.11: контроль на сервисной точке; местный слишком долгий). Нет сервисной точки — пропуск.
        whisper_pts = [(n, e) for n, e in points
                       if control_route in n.lower() and e.get("kind") == "asr-service"]
        if not whisper_pts:
            return 0
        # Основная уже распознана whisper-точкой — контроль был бы той же расшифровкой, пропускаем.
        main_route = (getattr(основной, "last_route", "") or "").lower()
        if main_route and control_route in main_route:
            return 0
        # Точка в охлаждении после сбоя — пропускаем без ожидания (предохранитель model_routes).
        сейчас = time.time()
        with _mr._lock:
            доступные = [(n, e) for n, e in whisper_pts if _mr._state.down_until.get(n, 0) <= сейчас]
        if not доступные:
            return 0
        if self.s.q("SELECT id FROM sources WHERE meeting_id=? AND name LIKE '%контрольная Whisper%' "
                    "AND removed_at IS NULL", (meeting_id,)):
            return 0
        имя_точки, ep = доступные[0]
        try:
            hod.ход.подшаг("контрольная расшифровка Whisper")
            route = _mr._route(имя_точки, ep)
            # 17.12.2026 (m89, карточка 1465): у точки с нарезкой (`chunk_seconds`) общий вызов режет только wav,
            # а запись ogg/m4a уходила в whisper целиком (33,7 МБ) → HTTP 400. Конвертируем во временный wav
            # (16 кГц моно, как `extract_audio` Планёрки) — тогда нарезка и времена работают, как у Планёрки.
            try:
                кусочная = int(str(route.opt("chunk_seconds") or "").strip() or 0) > 0
            except ValueError:
                кусочная = False
            if кусочная:
                from ..connectors import asr_service
                try:
                    with asr_service.временный_wav(Path(path)) as wav_путь:
                        текст, meta = _mr.asr_callable(route)(Path(wav_путь), language="ru")
                except asr_service.НеWav:
                    текст, meta = _mr.asr_callable(route)(Path(path), language="ru")
            else:
                текст, meta = _mr.asr_callable(route)(Path(path), language="ru")
        except Exception as exc:  # noqa: BLE001 — контроль не должен ронять основную сборку
            self.journal.write(purpose="control_transcript", meeting_id=meeting_id, ok=False,
                               reason=f"{type(exc).__name__}: {str(exc)[:500]}")
            self.cards.open(project_id, "technical", "Контрольная расшифровка не удалась",
                            {"detail": "Основная расшифровка на месте, протокол собран по ней. Техническая причина: "
                                       f"{type(exc).__name__}: {str(exc)[:500]}"}, meeting_id)
            return 0
        finally:
            hod.ход.сбросить()
        # Формат для сверки: сервис отдаёт «ЧЧ:ММ:СС<TAB>текст» без говорящего — `kontrol_raschifrovki.разобрать`
        # такой не читает. Подставляем обезличенного «Говорящий 1» (из имён он отсеивается) в скобочный формат
        # «[ЧЧ:ММ:СС] Говорящий 1: текст», как у основной после разбора голосов. Текст речи не меняется.
        строки = []
        for ln in str(текст or "").splitlines():
            ts, tab, rest = ln.partition("\t")
            if tab and ts.count(":") == 2 and rest.strip():
                строки.append(f"[{ts}] Говорящий 1: {rest.strip()}")
            elif ln.strip():
                строки.append(ln)
        текст = "\n".join(строки)
        if not текст.strip():
            return 0
        имя = f"{Path(filename).stem} — контрольная Whisper.txt"
        meta = dict(meta or {}, route=имя_точки, control=True)
        doc = SourceDoc(имя, SourceKind.TRANSCRIPT, текст, meta)
        sid = self.s.insert("sources", meeting_id=meeting_id, name=имя, kind=SourceKind.TRANSCRIPT.value,
                            text=doc.text, digest=doc.content_digest, created_at=now(), local_asr=0,
                            voice_state="", meta=json.dumps(doc.meta, ensure_ascii=False))
        self.journal.write(purpose="control_transcript", meeting_id=meeting_id, ok=True, name=имя,
                           знаков=len(текст))
        return sid

    def ingest(self, project_id: int, meeting_id: int, filename: str, data: bytes | None = None,
               path: Path | None = None, окно_мин: float | None = None, голоса_потом: bool = False) -> dict:
        """Ручная загрузка / папка-приёмник. Возвращает {"status", ...}.

        `окно_мин` — нижняя граница длительности для этой записи (переговорка, 12.11.2026): у комнаты нормальны и
        минутные фрагменты, а окно темы (3 мин) отсекало их как «не запись встречи». Верхняя граница темы остаётся.

        `голоса_потом` — двухэтапный разбор (12.11.2026): сейчас только расшифровка (и протокол сразу), разделение
        по голосам — фоном очередью, затем пересборка. Запись сохраняется до шага голосов.
        """
        c = self.plugins.resolve_source(filename)
        if c is None:
            return {"status": "rejected", "reason": f"Формат файла «{filename}» не поддерживается."}
        # P0-1 (30.11): `resolve_source` отдаёт ОБЩИЙ экземпляр коннектора; параллельный ASR (пул до
        # MEETFLOW_ASR_PARALLEL) мутирует initial_prompt/duration_min — клонируем на вызов, чтобы две записи,
        # распознаваемые одновременно, не гоняли поля друг у друга. Служебные поля (пути/кэш модели) копия сохраняет.
        c = copy.copy(c)
        # Расшифровка сохраняется ДО голосов (06.11.2026). Раньше источник писался только после разделения по
        # голосам, и любая остановка на этом шаге начинала запись с нуля: 06.11 так потеряли 2,5 часа. Теперь по
        # отпечатку файла видно, что текст уже есть, — «Транс» второй раз не зовём, идём сразу в голоса.
        отпечаток = _отпечаток_файла(path) if isinstance(c, ASRConnector) and path is not None else None
        # Тот же файл уже принят в другой встрече (16.11.2026): владелица повторно кладёт запись в приёмник, и раньше
        # она распознавалась заново — часы работы и встреча-дубль. Проверка по всей базе, не по одной встрече.
        if отпечаток:
            было = self.s.q("SELECT meeting_id, name FROM file_digests WHERE digest=?", (отпечаток,))
            if было and int(было[0]["meeting_id"]) != int(meeting_id):
                return {"status": "duplicate",
                        "reason": f"этот файл уже обработан — встреча {int(было[0]['meeting_id'])}",
                        "existing_meeting": int(было[0]["meeting_id"])}
        сохранено = self._сохранённая_расшифровка(meeting_id, отпечаток) if отпечаток else None
        try:
            if isinstance(c, ASRConnector):
                if path is None:
                    return {"status": "rejected", "reason": "Для записи нужен путь к файлу."}
                if сохранено:
                    doc = SourceDoc(сохранено["name"], SourceKind.TRANSCRIPT, сохранено["text"],
                                    json.loads(сохранено["meta"] or "{}"))
                    doc.meta["продолжение"] = "расшифровка взята из сохранённой, сервис распознавания не вызывался"
                    # Путь к звуку — тот, что передан сейчас (12.11.2026): в сохранённом meta лежал прежний адрес,
                    # а исходник уже уехал в «обработано». Из-за этого второй этап голосов отвечал «записи нет
                    # на диске». Текущий файл и есть звук этой встречи.
                    if path is not None:
                        doc.meta["media_path"] = str(path)
                else:
                    # словарь проектов в подсказке распознавания — по выключателю «Параметров системы» (как ERP)
                    сборка = slovar_whisper.подсказка_сборка(self.s, project_id)
                    if сборка.текст and hasattr(c, "initial_prompt"):
                        c.initial_prompt = сборка.текст
                    # подшаг для прибора «завис» (06.11.2026): видно, что идёт распознавание, и сколько оно идёт
                    hod.ход.подшаг("распознавание записи")
                    прежний_мин = getattr(c, "duration_min", None)
                    if окно_мин is not None and прежний_мин is not None:
                        c.duration_min = окно_мин        # переговорка: минутный фрагмент — тоже запись
                    try:
                        doc = c.transcribe(path)
                    finally:
                        if прежний_мин is not None:
                            c.duration_min = прежний_мин
                        if hasattr(c, "initial_prompt"):
                            c.initial_prompt = ""
                        hod.ход.сбросить()
                    if doc.meta.get("asr_prompt_sent"):
                        doc.meta.update(сборка.meta())
                        doc.meta["asr_project_vocab"] = bool(сборка.словарь_вошло)
            elif isinstance(c, VisionConnector):
                doc = c.describe(data or b"", filename)
            else:
                assert isinstance(c, SourceConnector)
                doc = c.read(data or b"", filename)
        except ConnectorError as e:
            msg = str(e)
            if msg.startswith(("held_recording", "waiting_tools")):
                kind, _, text = msg.partition(":")
                self.cards.open(project_id, kind, f"Запись «{filename}»: {text.strip()}", {"file": filename},
                                meeting_id)
                return {"status": "held", "reason": msg}
            return {"status": "rejected", "reason": msg}
        if doc.meta.get("own_output") or self._is_own_protocol(project_id, doc.text):
            return {"status": "rejected", "reason": "Это выгрузка самой системы — она не может быть источником встречи."}
        if pereskaz.это_пересказ(filename, doc.text):
            # Пересказ ИИ — материал, не источник (слово владелицы 06.11.2026): может быть ошибочным и выложен по
            # ошибке; в сборку, задачи, карточки, поиск и сверку не идёт. Строка — в журнал сборки, файл остаётся
            # материалом встречи и виден человеку в «Материалах». Вид «расшифровка» понижается до материала — иначе
            # пересказ с таймкодами прошёл бы в сборку как запись.
            doc.meta["pereskaz"] = pereskaz.ПОМЕТКА
            if doc.kind == SourceKind.TRANSCRIPT:
                doc.kind = SourceKind.OTHER
            self.journal.write(purpose="pereskaz", meeting_id=meeting_id, file=filename)
        sid = 0
        if isinstance(c, ASRConnector):
            if сохранено:
                sid = int(сохранено["id"])          # строка уже есть: расшифровка сохранилась в прошлый раз
            else:
                # Петли распознавания — сразу после распознавания, до голосов (как ERP, 26.10.2026): повторы сверх
                # двух убираются, строки и их времена остаются; доля убранного больше 1 % — карточка.
                self._petli(project_id, meeting_id, doc)
                # Текст «Транса» — в базу сразу, до голосов: остановка на голосах больше не теряет расшифровку
                sid = self.s.insert("sources", meeting_id=meeting_id, name=doc.name, kind=doc.kind.value,
                                    text=doc.text, digest=doc.content_digest, created_at=now(), local_asr=1,
                                    file_digest=отпечаток, voice_state="ожидают голоса",
                                    meta=json.dumps(doc.meta, ensure_ascii=False))
                # Сводка `.asr.json` (route/model/device/when) — СРАЗУ, до голосов (30.11.2026): падение или
                # снятие разбора по голосам не должно лишать встречу подписи модели и устройства.
                self._записать_asr_сводку(meeting_id, sid, doc)
                self.s.update("sources", sid, meta=json.dumps(doc.meta, ensure_ascii=False))
            # Контрольная расшифровка той же записи (решение владелицы 17.11.2026): второй проход на локальном Whisper,
            # пока запись на диске. Шаг необязательный: нет Whisper — пропускается, сборка идёт по основной.
            if not сохранено:
                self._контрольная_расшифровка(project_id, meeting_id, path, filename, c)
            # Голоса — после сохранения текста и до удаления записи: разделению и отрывкам нужен звук. Сбой шага не
            # отменяет распознанный текст, причина уходит в журнал и карточку.
            if голоса_потом:
                # Двухэтапный разбор (12.11.2026): голоса — фоном, после протокола. Запись не удаляем: она нужна шагу
                # голосов; путь и состояние хранятся в источнике, очередь `core/golosa_ochered` подберёт.
                doc.meta["keep_media"] = True
                doc.meta["voices_deferred"] = True
                self.s.update("sources", sid, meta=json.dumps(doc.meta, ensure_ascii=False),
                              voice_state="ждут голоса (потом)")
            else:
                try:
                    self._voice_step(project_id, meeting_id, path, doc, filename)
                finally:
                    причина = str(doc.meta.get("voice_error") or "")
                    # Текст с именами говорящих — в ТОТ ЖЕ источник, созданный сразу после ASR (30.11.2026):
                    # до правки строка источника оставалась без имён, хотя протокол их уже видел.
                    self.s.update("sources", sid, text=doc.text, meta=json.dumps(doc.meta, ensure_ascii=False),
                                  voice_state=("сбой: " + причина[:300]) if причина else "готово")
        dup = self.s.q("SELECT id FROM sources WHERE meeting_id=? AND digest=? AND removed_at IS NULL",
                       (meeting_id, doc.content_digest)) if not sid else []
        if dup:
            return {"status": "duplicate", "source_id": dup[0]["id"]}
        if not sid:
            sid = self.s.insert("sources", meeting_id=meeting_id, name=doc.name, kind=doc.kind.value, text=doc.text,
                                digest=doc.content_digest, created_at=now(), local_asr=int(isinstance(c, ASRConnector)),
                                meta=json.dumps(doc.meta, ensure_ascii=False))
        # Отпечаток принятого файла — в общий список (16.11.2026): повторная загрузка того же файла в приёмник
        # распознаётся как «уже обработано», а не как новая встреча
        if отпечаток:
            self._запомнить_отпечаток(отпечаток, meeting_id, filename)
        media = doc.meta.get("media_path")
        # 09.11.2026: если голоса не разобрались, запись НЕ удаляем — иначе повтор невозможен без новой отправки
        # (встреча 9: сбой `BrokenProcessPool`, файл удалён, причину смерти процесса уже не проверить).
        if можно_удалить_запись(doc.meta):
            try:  # запись удаляется только после сохранения расшифровки
                Path(media).unlink()
                self.s.update("sources", sid, removed_reason="запись распознана, файл удалён")
            except OSError:
                self.cards.open(project_id, "technical", f"Не удалось удалить запись «{filename}»", {}, meeting_id)
        elif media and doc.meta.get("voice_retry"):
            doc.meta["keep_media"] = True
            self.s.update("sources", sid, meta=json.dumps(doc.meta, ensure_ascii=False))
        hits = injection_hits(doc.text)
        if hits:  # встреча не блокируется, но человек узнаёт о попытке
            self.cards.open(project_id, "suspicious_source",
                            f"В источнике «{filename}» есть текст, похожий на инструкцию для модели",
                            {"source_id": sid, "patterns": hits[:5]}, meeting_id)
        if doc.meta.get("ambiguous"):
            self.cards.open(project_id, "source_kind", f"Вид источника «{filename}» неочевиден — проверьте",
                            {"source_id": sid, "guess": doc.kind.value}, meeting_id)
        return {"status": "ok", "source_id": sid, "kind": doc.kind.value}

    # ---------------------------------------------------------------- вызов модели
    def step_failed(self, project_id: int, meeting_id: int, step: str, e: BaseException | str) -> None:
        """Одна точка для сбоев шагов сборки (стенд 40, ERP 9e8af1a): ошибка шага не глотается — оператор
        получает техническую карточку с причиной; прогон и сохранённое при этом не отменяются."""
        detail = e if isinstance(e, str) else f"{type(e).__name__}: {str(e)[:400]}"
        self.cards.open(project_id, "technical", f"Шаг сборки не выполнен: {step}", {"detail": detail}, meeting_id)

    def _call(self, llm: LLMConnector, budget: RunBudget, purpose: str, system: str, user: str,
              meeting_id: int, fix_json=None, primary_price: bool = False) -> Any:
        for attempt in (0, 1):
            # Для правки по замечаниям (17.11.2026) прогноз — по первой точке роли, а не по самой дорогой
            # запасной: Qwen4 в проверке делал прогноз 0,33 $ и не пускал дешёвый DeepSeek.
            if primary_price:
                worst_fn = getattr(llm, "worst_call_usd_primary", None) or getattr(llm, "worst_call_usd", None)
            else:
                worst_fn = getattr(llm, "worst_call_usd", None)
            worst = worst_fn(len(system) + len(user)) if worst_fn else None
            budget.check(len(system) + len(user), purpose, worst_usd=worst)
            try:
                # остаток времени прогона — в вызов: один вызов не живёт дольше прогона (01/17)
                kw = {"deadline": budget.deadline} if _takes_deadline(llm) else {}
                res = llm.complete(system, user, json_mode=True, purpose=purpose, **kw)
            except ConnectorError as e:
                self.journal.write(purpose=purpose, meeting_id=meeting_id, model=llm.model, error=str(e))
                raise
            budget.add_cost(res.cost_usd, len(system) + len(user))
            budget.answered.setdefault(purpose, []).append(res.model)
            if isinstance(res.raw, dict) and res.raw.get("provider"):
                budget.answered.setdefault("_external", []).append(f"{res.raw.get('route') or res.model} ({res.raw['provider']})")
            raw = res.raw if isinstance(res.raw, dict) else {}
            # поставщик и вид цены — для предела расхода по поставщику и «поставщик / расчёт / не задан» (стенд 46)
            self.journal.write(purpose=purpose, meeting_id=meeting_id, model=res.model, attempt=attempt,
                               prompt_tokens=res.prompt_tokens, completion_tokens=res.completion_tokens,
                               cost_usd=res.cost_usd, seconds=round(res.seconds, 2), chars=len(system) + len(user),
                               **{k: raw[k] for k in ("route", "provider", "cost_source", "cached_tokens",
                                                      "reasoning_effort",   # рассуждение вызова (27.10.2026)
                                                      # почему модель остановилась — как журнал ERP (orchestrator_qwen,
                                                      # 25.10.2026): «length» отличает обрыв по потолку от обычного ответа
                                                      "finish_reason")
                                  if raw.get(k) is not None},
                               chars_out=len(res.text or ""))
            try:
                # fix_json — правка ответа до разбора (единицы: модель пишет L1 вместо числа, 05.11.2026)
                return parse_json(fix_json(res.text) if fix_json else res.text, self.prof.strip_think)
            except (ValueError, json.JSONDecodeError) as e:
                self.journal.bad_answer(purpose, meeting_id, res.model, res.text, f"{type(e).__name__}: {e}")
                if attempt:
                    raise
                user = user + "\n\nНапоминание: только JSON по схеме."
        raise AssertionError("unreachable")

    # ---------------------------------------------------------------- прогон
    def build_plan(self, project_id: int, meeting_id: int) -> dict:
        """План встречи до её начала — один вызов модели, как «Подготовка встречи» в ERP."""
        meeting = self.s.get("meetings", meeting_id)
        if not meeting or meeting.get("project_id") != project_id:
            raise ValueError("Встреча не найдена.")
        data = plan_mod.collect(self.s, meeting)
        source = plan_mod.source_text(data)
        if not source.strip():
            source = "Прошлого протокола, открытых пунктов, задач и материалов пока нет."
        budget = RunBudget(BudgetLimits(**self.theme.get("budget", {})))
        names = [str(m.get("name") or "") for m in data.get("materials") or []]
        sysm, user = self.pb.plan(plan_mod.SECTIONS, source, names)
        out = self._call(self.gen, budget, "plan", sysm, user, meeting_id)
        sections = {name: str(_dict(out, "sections").get(name) or "") for name in plan_mod.SECTIONS}
        gist = plan_mod.суть_модели(out.get("materials_gist") if isinstance(out, dict) else None, names)
        markdown = plan_mod.render(meeting, sections, data.get("materials") or [], gist)
        self.s.update("meetings", meeting_id, plan_md=markdown, plan_built_at=now())
        return {"markdown": markdown, "sections": sections, "calls": budget.calls,
                "cost_usd": round(budget.cost_usd, 4), "model": self.gen.model}

    def перегенерировать_темы(self, meeting_id: int, version: int, theme_ids: list[str],
                              reason: str = "") -> dict:
        """Частичная перегенерация выбранных тем (P2-3 MF, 07.12.2026 — зеркало ПЛ).

        Модель получает только окно темы и возвращает блоки этой темы; формат проверяется до замены,
        факты/опора сверяются по окну, задачи и договорённости не пересобираются — проверяется их
        сохранность. Бюджет — общий на пакет: не больше 10 тем и 10 вызовов, время и деньги по пределу
        полной сборки, но не меньше минуты на тему.
        """
        from . import peregen_tem
        meeting = self.s.get("meetings", meeting_id)
        if not meeting:
            raise ValueError("Встреча не найдена.")
        theme_ids = [str(x) for x in (theme_ids or []) if str(x).strip()][:peregen_tem.МАКСИМУМ_ТЕМ_ЗА_ПРОГОН]
        base = BudgetLimits(**self.theme.get("budget", {}))
        limits = replace(base, max_calls=min(peregen_tem.МАКСИМУМ_ТЕМ_ЗА_ПРОГОН, base.max_calls),
                         max_calls_per_step=min(peregen_tem.МАКСИМУМ_ТЕМ_ЗА_ПРОГОН, base.max_calls_per_step),
                         max_cost_usd=min(peregen_tem.ПРЕДЕЛ_СТОИМОСТИ_НА_ТЕМУ * len(theme_ids), base.max_cost_usd),
                         max_seconds=min(peregen_tem.ПРЕДЕЛ_СЕКУНД_НА_ТЕМУ * max(1, len(theme_ids)), base.max_seconds),
                         max_chars_per_call=min(200_000, base.max_chars_per_call))
        budget = RunBudget(limits)

        def модель(system: str, user: str) -> dict:
            return self._call(self.gen, budget, "theme_regenerate", system, user, meeting_id)

        итог = peregen_tem.перегенерировать(self.s, meeting_id, version, theme_ids, reason, model=модель)
        итог["calls"] = int(итог.get("calls") or budget.calls)
        итог["cost_usd"] = round(budget.cost_usd, 4)
        return итог

    def _журнал_итога(self, meeting_id: int, rep: RunReport, budget, closing_mentioned: int) -> None:
        """Итог прогона в журнал вызовов — общий путь для обычной сборки и для пустого протокола (18.11.2026):
        пустой протокол выходит раньше, и без этого записи с `run` не было — тесты и разбор не видели прогон."""
        rep.calls, rep.cost_usd = budget.calls, round(budget.cost_usd, 4)
        rep.step_calls = dict(budget.steps)
        self.journal.write(run=meeting_id, status=rep.status, calls=rep.calls, step_calls=rep.step_calls,
                           cost_usd=rep.cost_usd,
                           added=rep.tasks_added, held=rep.tasks_held, closed=rep.tasks_closed,
                           dropped=rep.tasks_dropped, skipped_by_rule=rep.skipped_by_rule,
                           stopped_by=budget.stopped_by, stand=self.stand, closing_mentioned=closing_mentioned,
                           **({"polnota_rasshifrovki": rep.completeness} if rep.completeness else {}),
                           **({"tekst_po_zapisi": rep.text_check, "tekst_ubrano": rep.text_removed}
                              if rep.text_check else {}),
                           **({"zadachi_po_shagam": rep.tasks_by_steps} if rep.tasks_by_steps else {}),
                           **({"ukrupnenie": rep.ukrupnenie} if rep.ukrupnenie else {}),
                           **({"uchastniki": rep.participants} if rep.participants else {}),
                           answered_by={k: sorted(set(v)) for k, v in budget.answered.items() if not k.startswith("_")},
                           **self.tool_info)

    def run(self, project_id: int, meeting_id: int, limits: BudgetLimits | None = None) -> RunReport:
        lock = self._meeting_lock(meeting_id)
        if not lock.acquire(blocking=False):
            return RunReport(meeting_id, status="busy", detail="Протокол этой встречи уже формируется.")
        try:
            начало = now()
            rep = self._run(project_id, meeting_id, limits)
            # узкий порог (как ERP 24.10.2026, перенос 27.10.2026): задача без адресата — строкой «Возможных поручений»
            if getattr(rep, "protocol_saved", False):
                from . import vozmozhnye
                try:
                    vozmozhnye.разделить_после_сборки(self.s, self.reg, project_id, meeting_id, начало)
                except Exception as e:  # noqa: BLE001 — сбой порога не отменяет сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Возможные поручения", e)
            return rep
        finally:
            lock.release()

    def _run(self, project_id: int, meeting_id: int, limits: BudgetLimits | None) -> RunReport:
        rep = RunReport(meeting_id)
        self._второй_текст = ""          # выгрузка ВКС вторым текстом — по источникам, ниже (записка 05.11.2026)
        self._контроль_блок = ""         # сверка с контрольной Whisper (17.11.2026) — не речь, отдельным блоком
        # Пометка об участниках для шапки (18.11.2026): присваивалась только в ветке сочинённого протокола, а читается
        # ниже при любом исходе. Остановка по пределу оставляла её несвязанной, и сохранение падало
        # UnboundLocalError — прогон отдавал «Сбой при сохранении» вместо «остановлено по пределу».
        участники_примечание = ""
        # признак сборки: номер встречи повторяется (стенд, удаление), по нему счёт вызовов не складывается
        self.journal.run_id = f"{meeting_id}-{datetime.now():%Y%m%dT%H%M%S}-{threading.get_ident()}"
        rep.run_id = self.journal.run_id
        if getattr(self.gen, "configured", True) is False:
            # модели по умолчанию нет (13.10.26, 15.10.26): роль не назначена — ни одного вызова, оператору карточка
            rep.status, rep.detail = "not_configured", self.gen.not_configured_text
            self.cards.open(project_id, "technical", "Сборка не начата: модель не настроена",
                            {"detail": rep.detail}, meeting_id)
            return rep
        # чистка нерешённых карточек по сроку (operator.card_cleanup_days): была написана, но не вызывалась (письмо 47)
        # порог с экрана «Параметры системы → Пороги» важнее темы (владелец 11.10.26, как в Планёрке)
        days = self.s.get_setting("card_cleanup_days")
        self.cards.cleanup(project_id, int(days if days is not None else self.theme.get("operator.card_cleanup_days", 0) or 0))
        self.cards.expire_assign()      # карточки исполнителя старше 7 дней (решение владелицы 25.10.2026, 05.11.2026)
        budget = RunBudget(limits or BudgetLimits(**self.theme.get("budget", {})))
        meeting = self.s.get("meetings", meeting_id) or {}
        # Проект записи из общей папки не определён: сборка идёт сразу в проекте папки (решение владелицы 28.10.2026:
        # «запись вне проекта также должна сразу запускаться на создание протокола»); карточка выбора проекта остаётся,
        # выбор переносит встречу и пересобирает. Было (27.10.2026): ни одного вызова до выбора — «waiting_project».
        if meeting.get("date"):          # дата не в ISO не ломает сравнения и единицы (01/24)
            d0 = lenient_date(meeting["date"])
            meeting = {**meeting, "date": d0.isoformat() if d0 else None}
        # P0-6 (аудит 03–08.12.2026, зеркало Планёрки): ручная версия владелицы не затирается автопересборкой
        # без явного слова. Признак — флаг protocol_hand_edited ИЛИ последняя версия protocol_versions с
        # model like 'owner_hand%' (импорт версии владелицы флаг не ставил, поэтому пересборка её перекрывала).
        _посл = self.s.q("SELECT model FROM protocol_versions WHERE meeting_id=? ORDER BY version DESC, id DESC LIMIT 1",
                         (meeting_id,))
        _owner_hand = bool(_посл) and str(_посл[0].get("model") or "").lower().startswith("owner_hand")
        if meeting.get("protocol_hand_edited") or _owner_hand:
            rep.status = "hand_edited"
            rep.detail = ("Текущая версия — ручная версия владелицы; автопересборка её не затирает. "
                          "Пересобрать поверх ручных правок можно только явным действием человека.")
            self._журнал_итога(meeting_id, rep, RunBudget(BudgetLimits(**self.theme.get("budget", {}))), 0)
            return rep
        srcs = self.s.q("SELECT * FROM sources WHERE meeting_id=? AND removed_at IS NULL ORDER BY id", (meeting_id,))
        transcripts = [s for s in srcs if s["kind"] == SourceKind.TRANSCRIPT.value]
        notes = [s for s in srcs if s["kind"] == SourceKind.NOTES.value]
        # Тема планёрки (как ERP 26.10.2026): тема стоит по дню недели или её нет, а у встречи есть протокол секретаря —
        # тема по его шапке; шапка без темы — «Общие вопросы» (её нет — встреча без темы). Выбор человека не трогается.
        if meeting.get("id"):
            from . import topics
            topics.сверить_со_сборкой(self.s, meeting, [s.get("text") for s in notes])
        if not transcripts and not notes:
            # Пересказ ИИ в этот запасной путь не идёт: он материал, а не источник (слово владелицы 06.11.2026)
            notes = [s for s in srcs if s["kind"] == SourceKind.OTHER.value
                     and not s["name"].endswith("(описание изображения)")
                     and not pereskaz.помечен(s.get("meta"))]
        if not transcripts and not notes:
            rep.status, rep.detail = "no_sources", "У встречи нет читаемых источников — протокол не собирается."
            return rep
        # Тексты сборки (записка 05.11.2026, п. 1): основа — правило 25.10.2026 `choose_transcript`; выгрузка ВКС идёт
        # вторым текстом рядом со своей, не вместо неё. Код тексты не сливает — модель видит два и помечает расхождение.
        base, вторая, rep.source_reason = teksty_sborki(transcripts) if transcripts else (None, None, "")
        if base is None:
            base = notes[0]
        # Контрольная расшифровка Whisper (решение владелицы 17.11.2026, как Планёрка и ERP): сводная (вставки в провалы
        # по времени), расхождения по числам/датам/названиям и качество основы. Нет Whisper — шаг пропущен с причиной.
        контроль = контроль_расшифровки(transcripts, base) if transcripts else {}
        self._контроль_блок = (контроль.get("блок") or "") if контроль else ""
        if контроль:
            if контроль.get("строка"):
                rep.source_reason = "; ".join(x for x in (rep.source_reason, контроль["строка"]) if x)
            elif контроль.get("причина"):
                pass        # штатный пропуск шага: в журнал вызовов не пишем (18.11.2026)
            _к = контроль.get("качество")
            if _к is not None and _к.замечания:
                _заголовок = "Качество расшифровки ниже нормы"
                if not self.s.q("SELECT id FROM cards WHERE meeting_id=? AND title=? AND status='open'",
                                (meeting_id, _заголовок)):
                    self.cards.open(project_id, "technical", _заголовок,
                                    {"transcript": _к.имя, "metrics": _к.строка(),
                                     "detail": "; ".join(_к.замечания),
                                     "note": "Протокол собран по этой расшифровке; проверьте запись или приложите "
                                             "расшифровку получше."}, meeting_id)
        self._второй_текст = (вторая.get("text") or "") if вторая is not None else ""
        if self._второй_текст:
            rep.source_reason = "; ".join(x for x in (rep.source_reason, "выгрузка ВКС вторым текстом") if x)
        rep.source_choice = base.get("name") or ""
        if base.get("kind") == SourceKind.TRANSCRIPT.value:
            try:
                rep.completeness = self._polnota(project_id, meeting_id, meeting, base)
            except Exception as exc:  # noqa: BLE001 — мера полноты не останавливает сборку
                self.step_failed(project_id, meeting_id, "Полнота расшифровки", exc)
        source = SourceDoc(base["name"], SourceKind(base["kind"]), base["text"])
        notes_text = "\n".join(n["text"] for n in notes) if transcripts else ""
        # пробный запрос перед сборкой (стенд 39, ERP 689c739): готова ли модель принять запрос такого размера;
        # не готова — следующая точка; не готова ни одна — сборка не начинается, одна карточка на встречу
        if hasattr(self.gen, "probe"):
            ready, tries = self.gen.probe(chars=min(len(source.text) + len(notes_text), 200_000))
            for t in tries:
                self.journal.write(purpose="probe", meeting_id=meeting_id, point=t.get("point"), ok=t.get("ok"),
                                   reason=t.get("reason", ""), seconds=t.get("seconds"))
            if not ready:
                rep.status = "not_ready"
                rep.detail = "Модель не готова: " + "; ".join(f"{t.get('point')}: {t.get('reason')}" for t in tries)
                title = "Сборка не начата: модель не готова"
                if not self.s.q("SELECT id FROM cards WHERE meeting_id=? AND title=? AND status='open'",
                                (meeting_id, title)):
                    self.cards.open(project_id, "technical", title,
                                    {"detail": "пробный запрос перед сборкой — ни одна точка роли генерации не ответила",
                                     "points": [{"point": t.get("point"), "reason": t.get("reason")} for t in tries]},
                                    meeting_id)
                return rep

        # Общая «Команда» → проектная: без этого подсказка модели и страж исполнителя работают по пустому
        # списку, хотя подтверждённые люди есть (задание владелицы 26.10.2026).
        неоднозначные: list[dict] = []
        sync_people(self.s, project_id, self.s.get_setting("voice_base_path") or os.environ.get("VOICE_BASE_PATH"),
                    неоднозначные=неоднозначные)
        if неоднозначные:
            # «Фамилия + имя» без отчества, а в проекте таких двое с разными отчествами: запись не угадывается и
            # третья не заводится — оператор видит карточку (правка 09.11.2026 к остатку отчёта 07.11).
            title = "В «Команде» тёзки — кто именно, не понятно"
            if not self.s.q("SELECT id FROM cards WHERE project_id=? AND title=? AND status='open'", (project_id, title)):
                self.cards.open(project_id, "technical", title,
                                {"items": [{"name": x["name"], "candidates": x["candidates"]}
                                           for x in неоднозначные[:10]],
                                 "detail": "В общей «Команде» человек записан без отчества, а в проекте таких двое с "
                                           "разными отчествами. Запись не угадывалась и не заводилась — уточните "
                                           "отчество в «Команде» проекта."},
                                meeting_id)
        people = [Person(p["full_name"], p["role"], p["department"], json.loads(p["aliases"] or "[]"),
                         bool(p["external"]), bool(p["confirmed"]), p["id"], p.get("organization") or "",
                         json.loads(p.get("known_marks") or "[]"))
                  for p in self.s.q("SELECT * FROM people WHERE project_id=?", (project_id,))]
        team = Team(people, self.theme.get("people.diminutives"), self.theme.get("people.department_heads"),
                    tasks=_as_of(self.reg.list(project_id, None), meeting.get("date")), today=meeting.get("date"),
                    voice=self._participants(meeting_id, meeting)[0])
        gate = TaskGate(team, self.neg, GateConfig(**self.theme.get("gates", {})))

        planned: list[tuple[TaskDraft, Any]] = []
        merged_history: dict[int, str] = {}     # id черновика объединённой задачи → «Объединено из: …» (укрупнение)
        due_unconfirmed: dict[int, str] = {}
        due_kinds: dict[int, str] = {}           # id черновика → вид срока: «сегодня» / «оценка» (12.10.26)     # id черновика → срок модели, не прозвучавший рядом (12.10.26)
        held: list[tuple[TaskDraft, list[str], str, Any]] = []
        doubt = 0                         # заведено под вопросом этим прогоном (15.10.26)
        closings: list[tuple[int, str]] = []
        closing_cards: list = []          # (задача, цитата, почему[, описание])
        removals: list[tuple[int, str]] = []
        sections: dict[str, str] = {}
        версия_id: int | None = None      # строка версии этого прогона — итог сборки пишется в неё в конце
        stopped: BudgetExceeded | None = None     # остановка по пределу: сделанное сохраняется (01/10)
        closing_mentioned = 0                     # «названо больше 60» — в журнал прогона, не в документ (13.10)
        limited = False                           # дополнение (единицы, проверка) остановлено пределом (01/8)
        # P0-6 (02.12.2026, реверс-аудит): `_реестр` и `скелет_модели` заполняются только в ветке протокола/пакетов;
        # при остановке по пределу ветка пропускается, а постпроцессор структуры ниже (2727) их читает →
        # UnboundLocalError («Сбой при сохранении») и graceful-предел превращался в error. Инициализируем заранее:
        # пустой реестр и обычный скелет (без раздела «Участники») дают корректный постпроцессор на пустых разделах.
        _реестр: list = []
        скелет_модели: list = [s for s in self._skeleton(meeting) if not _раздел_участников(s)]
        mass_closing = None
        участники_кодом: list[str] = []
        голоса_ждут = False               # «идёт разбор голосов» — для примечания в итоге; ставится в ветке протокола,
        #                                   а читается и при остановке по пределу (18.11.2026: UnboundLocalError)
        ures = None
        active: list[dict] = []
        try:
            # 1. поручения — узкими вызовами по кускам
            drafts: list[TaskDraft] = []
            cut = 0
            names = [p.full_name for p in team.people]
            # общая база компании (28.10.2026): встреча общей тематики — внешние контакты Планёрки по правилу
            # `vneshnie_kontakty.в_подсказку` и названия проектов компании строкой «для написания»; выключено — пусто
            from . import obshchaya_baza
            names += obshchaya_baza.внешние_в_подсказку(self.s, project_id, [source.text, notes_text])
            проекты_компании = obshchaya_baza.строка_проектов(self.s, project_id)

            def extract(first: int, part: list[str], depth: int = 0) -> list:
                """Ответ оборван потолком 4096 — кусок делится пополам (прогон ERP 03.10.26: на 08.09 обрыв
                ронял всю встречу). Делить нечего — кусок пропускается с пометкой, встреча не теряется."""
                sysm, user = self.pb.extract_tasks(first, part, names, проекты_компании,
                                                   второй=self._второй_кусок(part))
                try:
                    return _list(self._call(self.gen, budget, "extract_tasks", sysm, user, meeting_id), "tasks")
                except AnswerTruncated:
                    if len(part) < 2 or depth >= 4:
                        self.cards.open(project_id, "limit_cut", f"Строки {first}–{first + len(part) - 1}: ответ "
                                        f"модели длиннее потолка, поручения не разобраны", {"what": "поручения"},
                                        meeting_id)
                        return []
                    half = len(part) // 2
                    return extract(first, part[:half], depth + 1) + extract(first + half, part[half:], depth + 1)
            try:
                # Опыт 09.11.2026 (слово владелицы, только на копии): извлечение по темам — режем запись по паузам,
                # а не по 12 тыс. знаков. По умолчанию выключено.
                _по_темам = (os.environ.get("WEBAPP_IZVLECHENIE_PO_TEMAM") or "").strip().lower() in ("1", "on", "true", "да")
                _резать = segmenty_po_temam if _по_темам else chunks
                for first, part in _резать(source.lines, self.prof.chunk_chars):
                    items = extract(first, part)
                    cut += max(0, len(items) - 40)
                    for t in items[:40]:
                        if not isinstance(t, dict) or not isinstance(t.get("description"), str) or not t["description"]:
                            continue
                        who, due = t.get("assignee"), t.get("due_date")
                        drafts.append(TaskDraft(t["description"][:4000], who if isinstance(who, str) else None,
                                                str(t.get("quote") or "")[:4000], _int(t.get("line")),
                                                due if isinstance(due, str) else None, source.name))
            except BudgetExceeded as e:
                stopped = e                       # что успели извлечь — проверяется и сохраняется
            if cut:                               # срез не молча (01/22)
                self.cards.open(project_id, "limit_cut", f"Модель предложила больше 40 задач на кусок — {cut} не "
                                f"рассмотрены", {"cut": cut, "what": "поручения"}, meeting_id)
            # «Проект только при прозвучавшем названии» (выключатель «Параметров системы», как ERP 24.10.2026): другой
            # проект справочника в начале формулировки без опоры в записи снимается; проект встречи не снимается
            if drafts:
                _md, описания, _св = iskazheniya_nazvaniy.применить_к_встрече(
                    self.s, project_id, "", [d.description for d in drafts], source.text)
                drafts = [replace(d, description=о) if о != d.description else d for d, о in zip(drafts, описания)]
            # реестр «на дату встречи»: поставленное позже D не делает поручение D дублем (стенд 42, 371f967)
            existing = [(r["description"], r["assignee"]) for r in _as_of(self.reg.list(project_id), meeting.get("date"))]
            this_meeting = self.s.q("SELECT id, source_quote, description, assignee, status FROM tasks "
                                    "WHERE source_meeting_id=?", (meeting_id,))
            # уже заведённое этой встречей: (номер задачи, цитата, исполнитель, основы описания). Ключ только
            # по цитате терял второе поручение из той же строки, в том числе другому человеку (01/4)
            known = [(r["id"], r["source_quote"], r["assignee"] or "", set(stems(r["description"])))
                     for r in this_meeting]
            kept_ids: set[int] = set()      # задачи прежней сборки, которые новая сборка подтвердила
            back_ids: set[int] = set()      # снятые прежней пересборкой и найденные снова — вернуть с прежним номером
            repeats = 0                     # поручения, которые сборка узнала как свою прежнюю задачу

            def hit_kept(tid: int) -> None:
                """Узнали задачу этой встречи: в работе — подтверждена; снята пересборкой — вернуть (26.10.2026)."""
                kept_ids.add(tid)
                if rebuild_mod.снята_пересборкой(self.s, tid):
                    back_ids.add(tid)

            def already_set(quote: str, who: str, desc: str) -> int | None:
                """Номер уже заведённой задачи этой встречи или -1, если совпала с заведённой в этом же прогоне;
                None — не совпала ни с чем. Прежняя без исполнителя, новая с ним — та же задача (28.10.2026, отчёт ЛМ
                2469aec: исполнитель по голосу находился, а прежняя пустая строка оставалась пустой)."""
                ds = set(stems(desc))
                hits = [tid for tid, q, a, s0 in known
                        if q == quote and (a == who or (not a and who)) and jaccard(ds, s0) >= 0.5]
                if not hits:
                    return None
                # действующая задача прежде снятой пересборкой: иначе снятая 87 возвращалась рядом с действующей 101
                # с той же цитатой — дубль (28.10.2026, отчёт ЛМ d096df6)
                живые = [t for t in hits if t is None or not rebuild_mod.снята_пересборкой(self.s, t)]
                tid = (живые or hits)[0]
                return tid if tid is not None else -1

            def дополнить_исполнителя(tid: int, who: str | None) -> None:
                """Прежняя задача этой встречи без исполнителя, новая сборка его нашла (ворота: голос, адресат) —
                исполнитель ставится в прежнюю строку, с историей. Заданного исполнителя не меняем (28.10.2026)."""
                if not who or not tid or tid < 0:
                    return
                t = self.s.get("tasks", tid)
                if t and not (t.get("assignee") or "").strip():
                    self.s.update("tasks", tid, assignee=who)
                    self.reg._history(tid, t["status"], t["status"], "meeting",
                                      f"исполнитель найден при пересборке: {who}")
            # P1-1 (09.12.2026, зеркало Планёрки `obogashchenie_zadach`): кодовая добивка слабых черновиков
            # (пусто исполнитель/срок) ДО ворот и стража — для ВСЕХ, без предела (предел 15 — только на
            # модельный проход). Срок ставится фразой из цитаты и резолвится штатным путём ниже; исполнитель
            # из контекста — только подтверждённый, спорное — «предположительно» в doubt_reason. Мягкий:
            # сбой/предел — черновики как есть, сборка не блокируется. Выключатель OBOGASHCHENIE_ZADACH.
            from . import obogashchenie_zadach
            def _вызов_обогащения(system: str, user: str):
                return self._call(self.gen, budget, "obogashchenie_zadach", system, user, meeting_id)
            drafts, стат_обогащения = obogashchenie_zadach.обогатить(
                drafts, source.text, team, leaders=meeting.get("leader"),
                вызов=_вызов_обогащения)
            rep.enrichment = стат_обогащения
            for d in drafts:
                if self.memory.lookup(project_id, "not_a_task", " ".join(sorted(set(stems(d.description))))):
                    rep.skipped_by_rule += 1
                    continue
                g = gate.check(d, source, existing)
                # Правило владелицы 16.10 и 20.10 (записка 2588f5b): вопрос-просьба и отрицание внутри содержания —
                # обычная задача без карточки; условие остаётся «под вопросом» с карточкой. Убираем эти два кода из
                # причин сразу после сторожа — иначе они уводили черновик в held_task (карточка без задачи).
                if g.reasons:
                    g.reasons = [r for r in g.reasons if r not in ("question_not_assignment", "negation_in_quote")]
                # 01.12.2026 (встреча 52, слово владелицы): страж отклонил исполнителя как адресата/объекта
                # («переговорить с Фадеевой», «уточнить у Фадеевой») — пересборка обязана СНЯТЬ уже записанного
                # ошибочного исполнителя, а не только не ставить нового. Прежде `дополнить_исполнителя` заполнял
                # лишь пустого, и Фадеева оставалась в прежних задачах.
                _pend = g.pending or {}
                if _pend.get("reason") in ("addressee", "assignee_rejected") and _pend.get("name"):
                    _откл = " ".join(str(_pend["name"]).lower().replace("ё", "е").split())
                    for _i, (_tid, _q, _a, _s0) in enumerate(known):
                        _aн = " ".join((_a or "").lower().replace("ё", "е").split())
                        # Совпадение — по цитате ИЛИ по формулировке (модель при пересборке переписывает цитату
                        # чуть иначе; проверено на встрече 52: три задачи не снялись из-за разницы цитат).
                        _похоже = _q == g.quote or jaccard(set(stems(g.description)), _s0) >= 0.6
                        if _похоже and _aн and (_aн == _откл or _aн.split()[0] == _откл.split()[0]):
                            _t = self.s.get("tasks", _tid)
                            if _t and _t.get("status") == "active" and (_t.get("assignee") or "").strip():
                                self.s.update("tasks", _tid, assignee=None)
                                self.reg._history(_tid, _t["status"], _t["status"], "meeting",
                                                  f"исполнитель снят при пересборке: «{_a}» — адресат/объект, "
                                                  "а не исполнитель")
                            known[_i] = (_tid, _q, "", _s0)
                who = g.assignee.label if g.assignee else ""
                # След исполнителя (записка 06.11.2026): что вернула модель и какое правило сняло имя. Бесплатно, и
                # без этого разбивка «почему исполнителя нет» делается только чтением записи по каждой задаче.
                if self.tasks_trace_path:
                    asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts", шаг="исполнитель",
                                      assignee_model=str(d.assignee or "")[:120],
                                      assignee_final=who[:120],
                                      assignee_dropped_by=";".join(g.reasons)[:200] if not who else "")
                if g.quote and (hit := already_set(g.quote, who, g.description)) is not None:
                    if hit > 0:
                        hit_kept(hit)
                        дополнить_исполнителя(hit, who)
                        # 01.12.2026: исполнителя сняли стражем — человек должен узнать об этом карточкой,
                        # даже когда задача уже заведена (иначе правка «молча» меняет ответственного).
                        _пр = (g.pending or {}).get("reason")
                        if _пр in ("addressee", "assignee_rejected"):
                            self._карточка_адресата(project_id, meeting_id, hit, d, g, reason=_пр)
                    repeats += 1
                    continue  # повторный прогон той же встречи: эта задача уже заведена
                срок_след: dict = {}
                if d.due_date:            # срок — только если прозвучал рядом с цитатой (01/6)
                    said = supported_due(d.due_date, self._window(source.lines, g.quote or d.quote), meeting.get("date"))
                    proposed = d.due_date
                    kind = None
                    срок_след = {"due_phrase": d.due_date, "due_supported": said}
                    md = lenient_date(meeting.get("date"))
                    if md is not None:
                        # относительный срок — в дату от даты встречи; «к следующей встрече» — маркер без даты
                        # (решение владелицы 20.10.2026); фраза из записи важнее даты модели (deadline.py из ERP,
                        # 06.11.2026: файл перенесён 1 в 1, поэтому `marker=True` передаём здесь — в ERP он по умолчанию выкл.)
                        win = self._window(source.lines, g.quote or d.quote)
                        # Решение владелицы 07.11.2026: срок одним словом «неделя» без предлога — 7 дней от даты
                        # встречи (03.11 -> 10.11). Дополняем фразу до «через неделю», чтобы не править файл ERP 1 в 1;
                        # «за неделю», «на этой неделе», «неделю назад», «каждую неделю» сюда не попадают.
                        голое = " ".join(str(said or "").lower().replace("ё", "е").split()).strip(" .,;:!?—-")
                        if голое in ("неделя", "неделю", "одна неделя", "срок неделя"):
                            said = f"{(md + timedelta(days=7)):%d.%m.%Y}"
                        if said is not None and lenient_date(said) is None:
                            dl = deadline.resolve(said, md, deadline.дата_модели(said), marker=True)
                            срок_след.update(due_resolved=(f"{dl.due:%d.%m.%Y}" if dl.due else ""),
                                             due_issue=dl.issue or "")
                            if dl.due is not None:
                                said, kind = f"{dl.due:%d.%m.%Y}", dl.kind
                            elif dl.kind == deadline.NEXT_MEETING:
                                said, kind = None, deadline.NEXT_MEETING
                            else:
                                # код не перевёл фразу («неделя», «за 2 дня»): не оставляем слово в сроке и не молчим —
                                # задача без срока и карточка «срок под вопросом» (записка 06.11.2026, п. 3)
                                said = None
                        elif said is None:
                            heard = {(x, k) for x, k, _p in deadline._candidates(win, md, marker=True)}
                            if len({x for x, _k in heard}) == 1:
                                x, kind = next(iter(heard))
                                said = f"{x:%d.%m.%Y}" if x is not None else None
                        if said is not None and kind is None:
                            same = [k for x, k, _p in deadline._candidates(win, md, marker=True) if x == lenient_date(said)]
                            kind = same[0] if same else None
                        if said is not None and lenient_date(said) == md:
                            kind = deadline.TODAY
                    срок_след["due_final"] = said or ""
                    if self.tasks_trace_path:
                        asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts", шаг="срок",
                                          **срок_след)
                    d = replace(d, due_date=said)
                    if kind is not None:
                        due_kinds[id(d)] = kind
                    if said is None and kind != deadline.NEXT_MEETING:
                        # не молча: задача без срока и карточка, как в Планёрке (владелец 12.10.26)
                        rep.due_dropped += 1
                        due_unconfirmed[id(d)] = proposed
                # След черновика целиком (записка 7208bf3): правило сторожа, была ли дословная цитата и нашлась ли она
                # в записи, что стало со сроком. Без этого «почему черновик со сроком не стал задачей» не видно:
                # снятые черновики раньше не попадали в след вовсе. Текст — только в журнал вне git.
                if self.tasks_trace_path:
                    цитата = (g.quote or d.quote or "").strip()
                    asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts", шаг="черновик",
                                      принят=int(bool(g.accepted)), guard_rule=";".join(g.reasons)[:200],
                                      цитата_есть=int(bool(цитата)),
                                      # 06.11.2026 (п. 1б): место цитаты по ERP, а не «целая строка в цитате»
                                      цитата_найдена=int(bool(цитата) and
                                                         mesto_citaty._место(цитата, "\n".join(source.lines)) is not None),
                                      due_phrase=str(d.due_date or "")[:60],
                                      due_final=str(срок_след.get("due_final") or "")[:40],
                                      assignee_model=str(d.assignee or "")[:80],
                                      цитата=цитата[:300])
                if g.accepted:
                    planned.append((d, g))
                    existing.append((g.description, who))
                    known.append((None, g.quote, who, set(stems(g.description))))
                else:
                    held.append((d, g.reasons, g.quote, g))

            # След по черновикам (записка e76073e): путь drafts и решение сторожа — до укрупнения.
            if self.tasks_trace_path:
                for d_, g_ in planned:
                    asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts", шаг="сторож",
                                      решение="принят", причина="", дл_формулировки=len(d_.description or ""))
                for d_, причины_, _ц_, _g_ in held:
                    asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts", шаг="сторож",
                                      решение="отказ", причина=", ".join(причины_)[:200],
                                      дл_формулировки=len(d_.description or ""))
            # Укрупнение задач (ERP 25–26.10.2026, близнец `ukrupnenie_zadach`, перенос 27.10.2026): после ворот и стража
            # исполнителя, до реестра и таблицы документа — сведение с открытыми задачами того же исполнителя, затем
            # соседние поручения одного предмета или контрагента одной строкой. Сбой укрупнения сборку не роняет.
            try:
                ук = ukrupnenie_sborka.применить(self.s, project_id, meeting_id, planned, source.text,
                                                 set(due_unconfirmed), meeting.get("date"))
                planned = ук["planned"]
                merged_history.update(ук["истории"])
                # След шага укрупнения (записка 1d67734): что сведено и почему.
                if self.tasks_trace_path:
                    for з_ in ук.get("журнал") or []:
                        if isinstance(з_, dict):
                            asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts",
                                              шаг="укрупнение", решение="сведена",
                                              причина=str(з_.get("почему") or з_.get("причина") or з_.get("что") or "")[:200])
                for новый, прежний in ук["замены"].items():     # вид срока объединённой — от первой части
                    if прежний in due_kinds:
                        due_kinds[новый] = due_kinds[прежний]
                rep.ukrupnenie = ук["строка"]
                if self.tasks_trace_path:
                    for t_ in ук["сведённые"]:
                        asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts", шаг="повтор реестра",
                                          решение="сведена", причина=f"с открытой задачей №{t_.get('duplicate_of')}",
                                          дл_формулировки=len(str(t_.get('description') or "")))
                for t in ук["сведённые"]:      # та же открытая задача прошлой встречи — не новая, строкой журнала
                    self.journal.write(purpose="triage", meeting_id=meeting_id, verdict="сведено с реестром",
                                       task_id=t.get("duplicate_of"), description=str(t.get("description"))[:300])
            except Exception as exc:  # noqa: BLE001
                self.step_failed(project_id, meeting_id, "Укрупнение задач", exc)

            # Объединение и мусор (Доработка 1, близнец `obedinenie`, решение владелицы 29.10.2026; как Планёрка и ERP):
            # мусор не выводится, короткая формулировка с предметом дополняется по окну записи одним вызовом модели.
            # Решения — в отчёт прогона (`obedinenie`, `obedinenie_log`): журнал прогона — строка на вызов модели и итог
            # (тест test_journal_records_every_call). Сбой сборку не роняет и поручений не теряет.
            def _дополнение(system: str, user: str):
                # Дополнение уступает протоколу, проверке и закрытиям: если вызовов прогона осталось только на них —
                # пропускается, короткие задачи остаются как были (тест test_verify_stopped_by_limit_is_reported)
                if budget.calls + 3 >= budget.limits.max_calls:
                    raise RuntimeError("предел вызовов прогона — дополнение пропущено")
                return self._call(self.gen, budget, "obedinenie", system, user, meeting_id)
            # Базовая линия тени (08.11.2026): что сделала обычная сборка. Модель дала `drafts` черновиков, после
            # укрупнения и объединения осталось `planned`; счёт «сведено/дополнено/мусор» добавляется ниже. Без базовой
            # линии недельная таблица показывала бы числа способа 1 без сравнения — непонятно, добавляет ли он что-то.
            сейчас: dict = {"черновиков": len(drafts), "после_сборки": len(planned)}
            try:
                об = ukrupnenie_sborka.объединение(self.s, project_id, planned, source.text, _дополнение,
                                                   meeting_id, meeting.get("date"))
                if self.tasks_trace_path:
                    for з_ in (об or {}).get("журнал") or []:
                        if isinstance(з_, dict):
                            asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts",
                                              шаг="объединение", решение=str(з_.get("решение") or "объединена")[:80],
                                              причина=str(з_.get("почему") or з_.get("причина") or "")[:200])
                planned = об["planned"]
                сейчас.update(obedinenie_mod.счёт(об["журнал"]))
                сейчас["после_сборки"] = len(planned)
                for t in об["сведённые"]:      # повтор открытой задачи по правилу повторов реестра (29.10.2026)
                    self.journal.write(purpose="triage", meeting_id=meeting_id, verdict="сведено с реестром",
                                       task_id=t.get("duplicate_of"), description=str(t.get("description"))[:300])
                rep.obedinenie = obedinenie_mod.строка_итога(об["журнал"])
                rep.obedinenie_log = об["журнал"]
            except Exception as exc:  # noqa: BLE001
                self.step_failed(project_id, meeting_id, "Объединение и мусор", exc)

            # 09.11.2026 (встреча 9): дополнение формулировок могло сделать две задачи одной по смыслу — сведение
            # повторяем уже по итоговым текстам. Первый проход идёт до дополнения; здесь — второй, только если он
            # что-то объединил: иначе текст итога не меняется и лишних строк в журнале нет.
            try:
                if len(planned) > 1:
                    ук2 = ukrupnenie_sborka.применить(self.s, project_id, meeting_id, planned, source.text,
                                                     set(due_unconfirmed), meeting.get("date"))
                    # только если второй проход действительно что-то свёл: иначе итог и журнал не трогаем
                    # (выключатель укрупнения тоже даёт строку «выключено» — её второй раз не пишем)
                    if len(ук2["planned"]) < len(planned):
                        planned = ук2["planned"]
                        merged_history.update(ук2["истории"])
                        rep.ukrupnenie = (((rep.ukrupnenie + "; ") if rep.ukrupnenie else "")
                                          + "после дополнения: " + ук2["строка"])
                        for новый, прежний in ук2["замены"].items():
                            if прежний in due_kinds:
                                due_kinds[новый] = due_kinds[прежний]
                        if self.tasks_trace_path:
                            for з_ in ук2.get("журнал") or []:
                                if isinstance(з_, dict):
                                    asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, путь="drafts",
                                                      шаг="укрупнение после дополнения", решение="сведена",
                                                      причина=str(з_.get("почему") or "")[:200])
            except Exception as exc:  # noqa: BLE001
                self.step_failed(project_id, meeting_id, "Укрупнение после дополнения", exc)

            # Тень сведения (вариант C, слово владелицы 06.11.2026): способ 1 — все задачи всех путей и прежние
            # задачи встречи через `укрупнить` — считает рядом с рабочей сборкой и пишет числа в журнал. Задачи не
            # снимаются: «ошибочно снятых 0» жёстко. Числа за неделю — 13.11.2026 одной таблицей.
            if svedenie_ten.включена():
                try:
                    проект_встречи_имя = (self.s.get("projects", project_id) or {}).get("name") or ""
                    все = [{"description": g.description or d.description, "quote": g.quote or d.quote or "",
                            "responsible": (g.assignee.label if g.assignee else ""), "project": проект_встречи_имя}
                           for d, g in planned]
                    все += [{"description": r["description"] or "", "quote": r.get("source_quote") or "",
                             "responsible": r.get("assignee") or "", "project": проект_встречи_имя}
                            for r in self.s.q("SELECT description, source_quote, assignee FROM tasks WHERE "
                                              "source_meeting_id=? AND status='active'", (meeting_id,))]
                    t0 = time.perf_counter()
                    счёт = svedenie_ten.посчитать(все, запись=source.text, сейчас=сейчас,
                                                  сравнение=svedenie_ten.сравнение_включено())
                    счёт["секунд"] = round(time.perf_counter() - t0, 3)   # цена тени в сборке (13.11: честная цена)
                    rep.svedenie_ten = svedenie_ten.строка_итога(счёт)
                    svedenie_ten.записать(self.svedenie_ten_path, meeting_id, счёт,
                                          чем="сборка" if self.svedenie_ten_path else "")
                except Exception as exc:  # noqa: BLE001 — тень не должна ронять сборку
                    rep.svedenie_ten = f"тень не посчиталась: {type(exc).__name__}: {str(exc)[:200]}"

            # строки, похожие на внедрённую инструкцию, не становятся основанием закрытия (01/12)
            inj_lines = {i for i, ln in enumerate(source.lines) if looks_like_injection(ln)}
            if self.guard_llm:   # обращение к системе без явной темы — досмотр моделью, не больше 10 строк за прогон
                unsure = [i for i, ln in enumerate(source.lines) if i not in inj_lines and line_verdict(ln)["unsure"]]
                for i in unsure[:10]:
                    said = classify(self.guard_llm, source.lines[i])
                    if said:
                        inj_lines.add(i)
                    elif said is None:
                        self.cards.open(project_id, "suspicious_source", "Досмотр не ответил: реплика обращена к "
                                        "системе, решите, деловая ли она", {"line": i + 1, "quote": source.lines[i][:200]},
                                        meeting_id)
                if any(i in inj_lines for i in unsure[:10]):
                    self.cards.open(project_id, "suspicious_source", "Досмотр пометил реплики, обращённые к системе",
                                    {"lines": sorted(i + 1 for i in unsure[:10] if i in inj_lines)}, meeting_id)
            # и не идут в протокол, единицы и проверку: строка заменяется пометкой, нумерация та же
            safe_text = "\n".join(HIDDEN if i in inj_lines else ln for i, ln in enumerate(source.lines))
            safe_source = SourceDoc(source.name, source.kind, safe_text) if inj_lines else source
            if inj_lines:   # протокол не отказываем; пометка — оператору карточкой, документ чистый (владелец 13.10.26)
                nums = ", ".join(str(i + 1) for i in sorted(inj_lines)[:10]) + ("…" if len(inj_lines) > 10 else "")
                self.cards.open(project_id, "suspicious_source",
                                f"В записи {len(inj_lines)} реплик(и) обращены к самой системе, а не к участникам",
                                {"lines": nums, "note": "в разбор не взяты"}, meeting_id)
            try:
                if stopped is None:
                    # 2. закрытия — код отбирает фразы-кандидаты, модель называет номер
                    own_lines = {r["source_quote"] for r in this_meeting} | {g.quote for _, g in planned}
                    # задача, поставленная позже встречи, этой встречей не закрывается (01/3)
                    md0 = meeting.get("date")
                    active = [t for t in self.reg.list(project_id) if t["source_meeting_id"] != meeting_id
                              and not (md0 and t["date_set"] and t["date_set"] > md0)]
                    cstats: dict = {}
                    cands = self._closing_candidates(active, source.lines, exclude=own_lines, skip=inj_lines,
                                                     stats=cstats)
                    if cstats.get("mentioned", 0) > 60:   # в журнал прогона: не документ и не карточка (03.10, 13.10)
                        closing_mentioned = cstats["mentioned"]
                    allowed = {(c["task_ref"], ph["n"]) for c in cands for ph in c["phrases"]}
                    titles = {t["id"]: t["description"] for t in active}
                    if cands:
                        sysm, user = self.pb.closing_check(cands)
                        out = self._call(self.gen, budget, "closing_check", sysm, user, meeting_id)
                        by_phrase: dict[int, set[int]] = {}
                        for c in _list(out, "closed"):
                            if not isinstance(c, dict):
                                continue
                            ph, ref = _int(c.get("phrase")), _int(c.get("task_ref"))
                            if ph is not None and ref is not None and (ref, ph) in allowed:
                                by_phrase.setdefault(ph, set()).add(ref)
                        for ph, refs in by_phrase.items():
                            quote = source.lines[ph]
                            if len(refs) != 1:
                                for r in refs:
                                    closing_cards.append((r, quote, "одна фраза указана для нескольких задач"))
                                continue
                            ref = next(iter(refs))
                            if self.neg.states_removal(quote):     # снятие раньше выполнения: «отменили» — не «сделали»
                                removals.append((ref, quote))      # снятие по голосу (решение владельца 03.10.26)
                            elif self.neg.check(quote).states_fact:
                                closings.append((ref, quote))
                            else:
                                closing_cards.append((ref, quote, "фраза не утверждает ни выполнение, ни снятие"))
                    closing_cards = [(r, q, w, titles.get(r, "")) for r, q, w in closing_cards]

                    # 2а. массовое закрытие — человеку одной карточкой, не в реестр (01/2,
                    # порог утверждён владельцем 03.10.26: больше трёх и больше половины открытых)
                    mass_max = int(self.theme.get("closing.mass_max", 3))
                    mass_share = float(self.theme.get("closing.mass_share", 0.5))
                    n_changes = len(closings) + len(removals)
                    if n_changes > mass_max and n_changes > mass_share * len(active):
                        mass_closing = [{"task_id": tid, "quote": q, "status": "done"} for tid, q in closings]
                        mass_closing += [{"task_id": tid, "quote": q, "status": "dropped"} for tid, q in removals]
                        closings, removals = [], []

                    # 3. протокол — разделы пишет модель, таблицы и шапку — код
                    participants, leader = self._participants(meeting_id, meeting)
                    if not participants:
                        # Голосов с именами нет — участники из ролей единиц встречи. Роли уже прошли «Команду»,
                        # поэтому в раздел идут полные ФИО, а не имена «как услышано» (решение владелицы 20.11.2026).
                        participants = self._участники_из_единиц(meeting_id, team)
                    # участник — тот, у кого в записи есть реплика (решение владелицы 28.10.2026: опознанный голос без
                    # единой строки расшифровки — ошибка опознания, а не участник; 26.10 — «Говорящий 6», 0 реплик)
                    participants = self._с_репликой(participants, source.lines)
                    # 12.11.2026: к голосам добавляем однозначные обращения из разговора и ручной список владелицы
                    participants = self._с_контекстом(participants, source.lines, team)
                    # 24.11.2026: фамилия, которая в записи означает компанию или роль, участником не становится —
                    # ни из голосов, ни из единиц, ни из обращений («водителя транспортной компании Германович»).
                    from .ispolnitel_strazh import упомянут_компанией as _это_компания
                    _запись = source.text or ""
                    названия = [п for п in participants if _это_компания(_запись, п)]
                    if названия:
                        participants = [п for п in participants if п not in названия]
                        отброшены_как_компания = [f"{п} (название компании или роль)" for п in названия]
                    else:
                        отброшены_как_компания = []
                    from . import identity
                    # P1-5 шаг 2, потребитель №2 (10.12.2026, зеркало Планёрки): люди общей
                    # «Команды» (TEAM_SHARED) — тоже в приведение имён; модуль privedenie_imen —
                    # байт-близнец, расширяется только вход.
                    люди_команды = люди_с_общей_командой(
                        [p.full_name for p in list(team.people) + list(team.unconfirmed) if p.full_name])
                    участники_кодом, отброшены = identity.имена_в_строю(
                        self._participants_by_code(participants, leader), люди_команды)
                    if not участники_кодом:
                        # Голоса дали только «Говорящий N» или пусто — берём роли единиц, уже сверенные с «Командой».
                        из_единиц = self._участники_из_единиц(meeting_id, team)
                        if из_единиц:
                            участники_кодом, ещё_отброшены = identity.имена_в_строю(из_единиц, люди_команды)
                            отброшены += ещё_отброшены
                    # 20.11.2026: неоднозначное имя не выбрасываем — показываем как услышано. Полное ФИО, если оно
                    # нашлось, важнее короткой записи; «Мария», «Антон», «Светлана Владимировна» остаются строкой.
                    участники_кодом = self._с_услышанными(
                        участники_кодом,
                        self._услышанные(participants + self._имена_ролей(meeting_id), люди_команды))
                    # 24.11.2026: в показ не идут названия компаний/роли — то же правило, что у участников выше
                    участники_кодом = [п for п in участники_кодом if not _это_компания(_запись, п)]
                    if отброшены_как_компания:
                        отброшены += отброшены_как_компания
                    участники_кодом = self._с_ручными(участники_кодом, meeting)
                    participants = self._с_ручными(participants, meeting)
                    if отброшены:
                        self.cards.open(project_id, "technical",
                                        "В «Участниках» имена как услышано — нет однозначной «Команды»",
                                        {"как_услышано": отброшены[:20]}, meeting_id)
                    голоса_ждут = bool(self.s.q("SELECT id FROM sources WHERE meeting_id=? AND removed_at IS NULL "
                                                "AND voice_state LIKE 'ждут%'", (meeting_id,)))
                    участники_примечание = ""
                    if not участники_кодом:
                        участники_примечание = ("уточняются: идёт разбор записи по голосам" if голоса_ждут
                                                else "не опознаны: в записи нет подписей по голосам")
                    скелет_модели = [s for s in self._skeleton(meeting) if not _раздел_участников(s)]
                    from . import topics
                    from . import kontekst_protokola
                    from . import reestr_tem as _рт, fakty_protokola as _фп
                    from . import temy_smysl as _тс
                    from .source_windows import окна_текста as _окна_текста
                    # 01.12.2026: длинные строки распознавания (по 7–8 минут) режем на окна 300–500 знаков
                    # ТОЛЬКО для реестра тем/подсказки; задачи и цитаты продолжают работать по исходному тексту.
                    _текст_модели = _окна_текста(safe_source.text)
                    # 01.12.2026, зеркало Планёрки (её meeting_pipeline.py:2580+): каркас тем и чек-лист фактов
                    # идут в ПЕРВЫЙ запрос черновика. Без них модель не обязана закрывать середину записи —
                    # именно поэтому в MF повторялись ошибки, уже исправленные в ПЛ.
                    _aliases = {}
                    for _p in self.s.q("SELECT name, aliases FROM projects WHERE deleted=0 AND archived=0"):
                        if not _p.get("name"):
                            continue
                        try:
                            _aliases[_p["name"]] = ", ".join(json.loads(_p["aliases"] or "[]"))
                        except (ValueError, TypeError):
                            _aliases[_p["name"]] = ""
                    _реестр = _тс.темы(_текст_модели, _aliases)
                    _каркас_тем = ""
                    if _реестр:
                        _тем = len(_реестр)
                        _норма_мин = max(300 * _тем, 3000)
                        _норма_макс = max(600 * _тем, _норма_мин)
                        _каркас_тем = (
                            "### Реестр тем обсуждения — каркас покрытия (составлен кодом из записи)\n"
                            f"Тем в реестре: {_тем}. Покрой КАЖДУЮ тему списка абзацем протокола — пропуск темы "
                            "недопустим. Пиши от тем реестра, а не только от разделов скелета: тема — один абзац, "
                            "ориентир 300–600 знаков на тему; ориентир общего объёма прозы — "
                            f"{_норма_мин}–{_норма_макс} знаков. Несколько вопросов одной темы — подтемы. "
                            "Решения и поручения с исполнителем и сроком, если названы, сохраняются в финальной "
                            "редакции; цифры, сроки, имена не теряются.\n"
                            + _рт.краткий_список(_реестр) + "\n\n")
                    _факты_чек = _фп.чек_лист(_текст_модели)
                    _факты_блок = (
                        "### Факты, которые прозвучали — ВНЕСИ КАЖДЫЙ в текст соответствующей темы\n"
                        f"{_факты_чек}\n\n" if _факты_чек else "")
                    контекст = kontekst_protokola.паспорт(self.s, project_id, meeting, safe_source.text)
                    def _собрать_пакетами(_пакеты: list) -> tuple[dict, int]:
                        # B (01.12.2026): длинная запись — генерация по пакетам 3–5 тем. Каждый вызов видит
                        # только окна своих тем и обязан закрыть их; середины больше не «теряется в целом».
                        _строки_модели = _тс.строки_для_тем(_текст_модели)   # те же строки, по которым считаны темы
                        _части: dict[str, list[str]] = {s: [] for s in скелет_модели}
                        _ошибок = 0
                        for _н, _пакет in enumerate(_пакеты, 1):
                            _окна = [w for _т in _пакет for w in (_т.get("windows") or [])]
                            _фрагмент = "\n".join(
                                "\n".join(_строки_модели[max(0, s - 1):po]) for s, po in _окна)
                            _каркас_пакета = (
                                f"### Реестр тем — часть {_н} из {len(_пакеты)} (покрой каждую в этой части)\n"
                                + _рт.краткий_список(_пакет) + "\n\n")
                            sysm, user = self.pb.protocol(
                                скелет_модели, _фрагмент, notes_text, participants=participants, leader=leader,
                                topic_hint=(topics.подсказка_протокола(self._topic(meeting))
                                            + _каркас_пакета + _факты_блок),
                                второй=getattr(self, "_второй_текст", ""),
                                контроль=getattr(self, "_контроль_блок", ""), context=контекст)
                            try:
                                out = self._call(self.gen, budget, f"protocol:{_н}", sysm, user, meeting_id)
                                часть_разделов = 0
                                for k, v in _dict(out, "sections").items():
                                    if k in _части and str(v or "").strip():
                                        _части[k].append(str(v).strip()[:20000])
                                        часть_разделов += 1
                                if not часть_разделов:
                                    _ошибок += 1
                                    logger.warning("Протокол, пакет тем %s/%s: пустые разделы (ключи: %s)",
                                                   _н, len(_пакеты), list(_dict(out, "sections"))[:8])
                            except BudgetExceeded:
                                # P0-6 (02.12.2026, реверс-аудит): предел вызовов/объёма — НЕ «ошибка пакета».
                                # Прежде BudgetExceeded ловился общим except и терялся → сборка продолжалась и
                                # завершалась `error`; теперь пробрасываем до внешнего `except BudgetExceeded` →
                                # graceful `stopped_by_limit` (диагностика пустых пакетов ниже сохраняется).
                                raise
                            except Exception as exc:  # noqa: BLE001 — один пакет не отменяет остальные
                                _ошибок += 1
                                self.step_failed(project_id, meeting_id, f"Протокол, пакет тем {_н}", exc)
                        return {k: ("\n\n".join(v) or None) for k, v in _части.items()}, _ошибок

                    def _карточка_пакетов(_пакеты: list, _ошибок: int) -> None:
                        if _ошибок:
                            self.cards.open(project_id, "technical",
                                            "Протокол собирался пакетами тем — часть не собрана",
                                            {"пакетов": len(_пакеты), "ошибок": _ошибок,
                                             "detail": "Непокрытые темы — в карточках покрытия; протокол сохранён."},
                                            meeting_id)

                    _пакеты_тем = (_тс.пакеты(_реестр, 4)
                                   if нужна_пакетная_сборка_протокола(_реестр, _текст_модели) else [])
                    if _пакеты_тем:
                        sections, _ошибок_пакетов = _собрать_пакетами(_пакеты_тем)
                        logger.info("Протокол пакетами тем (встреча id=%s): пакетов %s, ошибок %s",
                                    meeting_id, len(_пакеты_тем), _ошибок_пакетов)
                        _карточка_пакетов(_пакеты_тем, _ошибок_пакетов)
                    else:
                        sysm, user = self.pb.protocol(скелет_модели, _текст_модели, notes_text,
                                                      participants=participants, leader=leader,
                                                      topic_hint=(topics.подсказка_протокола(self._topic(meeting))
                                                                  + _каркас_тем + _факты_блок),
                                                      второй=getattr(self, "_второй_текст", ""),
                                                      контроль=getattr(self, "_контроль_блок", ""),
                                                      context=контекст)
                        try:
                            out = self._call(self.gen, budget, "protocol", sysm, user, meeting_id)
                            sections = {k: str(v)[:20000] for k, v in _dict(out, "sections").items()
                                        if k in self._skeleton(meeting)}
                        except AnswerTruncated as _обрыв:
                            # 23.12.2026 (встреча 94): одиночный ответ оборван потолком — не оставляем разделы
                            # пустыми, а собираем пакетами тем. Если тем мало — прежнее поведение (карточка).
                            _пакеты_обрыв = _тс.пакеты(_реестр, 4) if len(_реестр) >= 2 else []
                            if _пакеты_обрыв:
                                sections, _ошибок_пакетов = _собрать_пакетами(_пакеты_обрыв)
                                logger.info("Протокол после обрыва ответа — пакетами тем (встреча id=%s): "
                                            "пакетов %s, ошибок %s", meeting_id, len(_пакеты_обрыв), _ошибок_пакетов)
                                _карточка_пакетов(_пакеты_обрыв, _ошибок_пакетов)
                                if not _ошибок_пакетов:
                                    self.cards.open(project_id, "event",
                                                    "Протокол собран пакетами тем после обрыва ответа модели",
                                                    {"пакетов": len(_пакеты_обрыв), "detail": str(_обрыв)[:300]},
                                                    meeting_id)
                            else:
                                sections = {s: None for s in self._skeleton(meeting)}   # None — раздел не собран
                                self.cards.open(project_id, "technical", "Разделы протокола не собраны",
                                                {"detail": str(_обрыв)[:300]}, meeting_id)
                                limited = True

                    # 3а. единицы встречи (решения, договорённости, вопросы, вехи) — по флагу темы
                    if self.theme.get("units.enabled"):
                        try:
                            ures = UnitsExtractor(self, team, gate).run(project_id, {**meeting, "id": meeting_id},
                                                                         safe_source, budget, existing)
                            if ures["failed_ranges"]:     # неразобранный кусок виден (01/22) — и карточкой (стенд 40)
                                rep.detail = (f"Единицы встречи: не разобрано кусков {len(ures['failed_ranges'])} "
                                              f"из {ures['chunks']}.")
                                self.step_failed(project_id, meeting_id, "Единицы встречи: разбор части записи",
                                                 rep.detail)
                        except BudgetExceeded as e:
                            # единицы — дополнение: протокол сохраняется и без них
                            rep.detail, limited = f"Единицы встречи не собраны: {e}", True
            except BudgetExceeded as e:
                stopped = e
        except Exception as e:  # сбой модели, ответ не той формы, любой сбой коннектора — не наружу (01/7)
            model_err = isinstance(e, (ConnectorError, ValueError, json.JSONDecodeError))
            # проходящий сбой — недоступность модели и сети; формат, потолок и обрыв ответа сами не пройдут
            rep.retryable = isinstance(e, ConnectorError) and not isinstance(e, (AnswerTruncated, BudgetExceeded))
            rep.status = "error"
            rep.detail = f"Сбой при обращении к модели: {e}" if model_err else f"Сбой прогона: {type(e).__name__}"
            rep.calls, rep.cost_usd = budget.calls, round(budget.cost_usd, 4)
            self.cards.open(project_id, "technical", "Сбой прогона встречи",
                            {"detail": str(e)[:500], "error": type(e).__name__}, meeting_id)
            self.journal.write(run=meeting_id, status="error", error=type(e).__name__, calls=budget.calls,
                               cost_usd=budget.cost_usd, stand=self.stand, **self.tool_info)
            return rep
        if stopped is not None:
            rep.status, rep.detail = "stopped_by_limit", str(stopped)
            sections = {s: None for s in self._skeleton(meeting)}   # причина — в карточке ниже
            self.cards.open(project_id, "stopped_by_limit", "Прогон остановлен по пределу — протокол неполный",
                            {"detail": str(stopped), "stopped_by": budget.stopped_by}, meeting_id)

        # 4. применение — одной транзакцией
        mdate = meeting.get("date")
        try:
            with self.s.tx():
                added = []
                new_people: dict[str, int] = {}
                # Контекст задачи (перенос требования Планёрки 22.11.2026): проект, тема встречи и говорящий.
                # Раньше в реестре была только формулировка, и было непонятно, откуда она.
                project_text = ((self.s.get("projects", project_id) or {}).get("name") or "").strip()
                topic_text = ((self._topic(meeting) or {}).get("name") or meeting.get("topic") or "").strip()
                from .ispolnitel_strazh import говорящий_цитаты

                def speaker_of(quote: str | None) -> str:
                    try:
                        return (говорящий_цитаты(quote, source.text)[0] or "").strip()
                    except Exception:  # noqa: BLE001 — контекст не должен ронять сборку
                        return ""

                def new_person(name: str) -> tuple[str, int, bool]:
                    """Новый «не подтверждён» в этом прогоне: одна запись на человека, сверка по основам слов
                    («Сидоровой Ольге» = «Сидорова Ольга»), карточка — только при заведении (письмо 45)."""
                    nw = words(name)
                    for known, pid_ in new_people.items():
                        kw = words(known)
                        if len(kw) == len(nw) and all(same_word(a, b) for a, b in zip(kw, nw)):
                            return known, pid_, False
                    new_people[name] = self.s.insert("people", project_id=project_id, full_name=name, confirmed=0)
                    return name, new_people[name], True
                не_люди_сокращения: set[str] = set()
                for d, g in planned:
                    who = g.assignee.label if g.assignee else None
                    pend = g.pending or {}
                    # Объект рядом с поручением (пункт 8 плана, находка замера 05.11.2026): в выгрузке ВКС объект
                    # назван в пределах ±2 минут от цитаты, а в формулировке его нет — дописываем кодом; два объекта —
                    # карточка, описание не меняется.
                    g.description = self._с_объектом(g.description, g.quote, project_id, meeting_id, source.lines)
                    # отдел без руководителя: исполнитель пустой, отдел — в карточке (владелец 10.10.26 при сверке
                    # скиллов: так в скилле meetflow и движке; отменяет «в графе исполнителя — отдел», письмо 36)
                    if pend.get("reason") == "new_person":
                        # документ 14: фамилия и имя, похожих нет — сразу в «Команду» «не подтверждён», задача на
                        # него, оператору карточка на подтверждение; в одном прогоне — одна запись на человека
                        who, np_id, np_new = new_person(pend["name"])
                    elif pend.get("reason") == "department":
                        # отдел без руководителя — исполнителем название отдела текстом, как у секретаря, без карточки
                        # (решение владелицы 16.10.2026 и 24.10.2026, ERP `test_otdel_tekstom_1610`; перенос 27.10.2026)
                        who = (pend.get("name") or "").strip() or None
                    elif pend.get("reason") == "not_a_person":
                        # 12.11.2026: сокращение вне «Команды» (ТМЦ, ОДС) — исполнитель пустой, одной карточкой на встречу
                        who = None
                        if (pend.get("name") or "").strip():
                            не_люди_сокращения.add(pend["name"].strip())
                    tid = self.reg.add(project_id, g.description, who, meeting_id, g.quote, d.due_date, mdate,
                                       due_kinds.get(id(d)), doubt_reason=d.doubt_reason,
                                       project_text=project_text, topic_text=topic_text,
                                       speaker=speaker_of(g.quote))
                    added.append((tid, d, g))
                    if id(d) in merged_history:
                        ukrupnenie_sborka.записать_историю(self.s, tid, merged_history[id(d)])
                    if id(d) in due_unconfirmed:
                        self._due_card(project_id, meeting_id, tid, g, due_unconfirmed[id(d)], mdate)
                    if pend.get("reason") == "new_person":
                        if np_new:
                            self.cards.open(project_id, "confirm_person",
                                            f"Новый человек в «Команде»: {who} — подтвердите",
                                            {"person_id": np_id, "full_name": who, "task_id": tid, "quote": g.quote},
                                            meeting_id)
                        g.pending = None
                    elif pend.get("reason") == "department":
                        g.pending = None          # отдел записан исполнителем текстом, карточки нет (16.10.2026)
                    elif pend.get("reason") == "not_a_person":
                        g.pending = None          # сокращение — не исполнитель; карточка одна на встречу
                    elif pend.get("reason") == "unknown":
                        self.cards.open(project_id, "assign_person",
                                        f"Кто исполнитель: {d.assignee} — {g.description[:100]}",
                                        {"task_id": tid, "description": g.description, "quote": g.quote,
                                         "mention": d.assignee, "reason": "unknown", "marks": [], "candidates": []},
                                        meeting_id)
                        g.pending = None
                    if d.assignee and g.assignee:
                        # другой отдел в фразе: задача заведена, рядом карточка (решение владельца 03.10.26)
                        dm = team.find(d.assignee, context=g.quote, description=g.description).dept_marks
                        if dm:
                            self.cards.open(project_id, "department_mismatch",
                                            f"Отдел не совпадает: {who} — рядом назван «{dm[0]}»",
                                            {"task_id": tid, "assignee": who, "marks": dm, "quote": g.quote,
                                             "description": g.description}, meeting_id)
                    if g.pending:
                        # задача заведена без исполнителя, рядом карточка: выбор ставит исполнителя
                        # в эту же задачу (решение владельца 03.10.26, письмо 30 оркестратора)
                        pend = g.pending
                        if pend["reason"] == "same_or_new":
                            cands = [{"id": p.id, "name": p.label, "hints": [f"рядом: {x}" for x in pend["marks"]]}
                                     for p in pend["candidates"]]
                            title = f"Тот же или новый: {d.assignee} — {g.description[:100]}"
                        elif pend["reason"] == "addressee":
                            # 01.12.2026: названный — адресат/объект («с Фадеевой», «у Фадеевой»), а не исполнитель:
                            # задача заведена без него, человек отвечает карточкой «кто исполнитель?».
                            self._карточка_адресата(project_id, meeting_id, tid, d, g)
                            continue
                        elif pend["reason"] == "assignee_rejected" and not pend["candidates"]:
                            # иной отказ стража без списка выбора (например, «фамилия не названа») — та же карточка
                            self._карточка_адресата(project_id, meeting_id, tid, d, g, reason="assignee_rejected")
                            continue
                        else:
                            all_t = self.reg.list(project_id, None)
                            hints = {h["name"]: h for h in team.candidate_hints(d.assignee or "", g.description,
                                                                                source.lines, notes_text, all_t)}
                            cands = [hints.get(p.label) or {"id": p.id, "name": p.label, "hints": []}
                                     for p in pend["candidates"]]
                            cands.sort(key=lambda x: (-len(x["hints"]), x["name"]))
                            title = f"Кто из них: {d.assignee} — {g.description[:100]}"
                        self.cards.open(project_id, "assign_person", title,
                                        {"task_id": tid, "description": g.description, "quote": g.quote,
                                         "mention": d.assignee, "reason": pend["reason"], "marks": pend["marks"],
                                         "candidates": cands}, meeting_id)
                all_tasks = None
                seen_held: set[tuple] = set()
                for d, reasons, quote, g in held:
                    # уверенная близняшка этого прогона вытесняет сомнительную — без карточки (15.10.26, Планёрка b85d70f)
                    if same_task_text(d.description, [getattr(x[2], "description", "") for x in added]):
                        continue
                    # одна задача, исполнитель в разных падежах («Соболева» / «Соболевой») — одна карточка;
                    # сверка по основам и по карточкам этого же прогона (письма 27 и 28)
                    key = (" ".join(sorted(set(stems(d.description)))), " ".join(sorted(set(stems(d.assignee or "")))))
                    if key in seen_held:
                        continue
                    seen_held.add(key)
                    payload = {"description": d.description[:2000], "assignee": d.assignee,
                               "reasons": reasons, "quote": quote, "due_date": d.due_date}
                    title = f"Задача не заведена: {d.description[:120]}"
                    if "department_without_head" in reasons:
                        # R15: понятная карточка — отдел, цитата, сотрудники отдела кандидатами (письмо 14)
                        m = team.find(d.assignee or "")
                        title = f"Отдел без руководителя: назначьте ответственного — {d.description[:100]}"
                        payload["department"] = d.assignee
                        payload["candidates"] = [{"id": p.id, "name": p.label, "hints": [f"отдел «{p.department}»"]}
                                                 for p in m.candidates]
                    elif "same_or_new" in reasons:
                        # «тот же или новый»: рядом признак несовпадения; ответ «это он» запоминает его
                        m = team.find(d.assignee or "", context=quote or d.quote, description=d.description)
                        payload["marks"] = m.marks
                        payload["candidates"] = [{"id": p.id, "name": p.label, "hints": [f"рядом: {x}" for x in m.marks]}
                                                 for p in m.candidates]
                    elif "assignee_ambiguous" in reasons:
                        # спорное имя: кандидаты с подсказками, выбирает человек (решение владельца 03.10.26)
                        all_tasks = all_tasks if all_tasks is not None else self.reg.list(project_id, None)
                        payload["candidates"] = team.candidate_hints(d.assignee or "", d.description, source.lines,
                                                                     notes_text, all_tasks)
                    if set(reasons) & SIFTED:
                        self.journal.write(purpose="triage", meeting_id=meeting_id, verdict="отсеяно",
                                           reasons=sorted(set(reasons) & SIFTED), description=d.description[:300],
                                           quote=(quote or d.quote or "")[:300])
                        continue
                    if not set(reasons) & OUT_OF_REGISTRY:
                        # под вопросом: в реестр и в протокол как обычная, причина — служебная, карточка обязательна
                        who = g.assignee.label if g.assignee else None
                        # объект рядом с поручением — и на этом пути (пункт 8 плана)
                        g.description = self._с_объектом(g.description or d.description, quote or d.quote,
                                                         project_id, meeting_id, source.lines)
                        # пересборка: та же задача этой встречи уже заведена — без цитаты повтор узнаётся по
                        # формулировке и исполнителю (находка циклов ролей ERP и Планёрки, 15.10.26)
                        hit = next((r["id"] for r in this_meeting
                                    if (r["assignee"] or None) == who
                                    and same_task_text(g.description or d.description, [r["description"]])), None)
                        if hit is not None:
                            hit_kept(hit)
                            continue
                        tid = self.reg.add(project_id, g.description or d.description, who, meeting_id, quote,
                                           d.due_date, mdate, due_kinds.get(id(d)), doubt_reason=doubt_text(reasons),
                                           project_text=project_text, topic_text=topic_text,
                                           speaker=speaker_of(quote or d.quote))
                        added.append((tid, d, g))
                        doubt += 1
                        payload["task_id"] = tid
                        payload["buttons"] = doubt_buttons(self.reg, project_id, tid, g.description or d.description)
                        self.cards.open(project_id, "task_doubt", f"Задача под вопросом: {d.description[:120]}",
                                        payload, meeting_id)
                        continue
                    self.cards.open(project_id, "held_task", title, payload, meeting_id)
                closed = 0
                for tid, quote in closings:
                    if self.reg.set_status(tid, TaskStatus.DONE, "meeting", quote, meeting_date=mdate):
                        closed += 1
                # Счёт в отчёт — сразу: пустой протокол выходит раньше общей сборки отчёта (18.11.2026),
                # и без этого закрытые задачи показывались как «0 закрыто».
                rep.tasks_closed = closed
                for tid, quote in removals:
                    if self.reg.set_status(tid, TaskStatus.DROPPED, "meeting", quote, meeting_date=mdate):
                        rep.tasks_dropped += 1
                if mass_closing:
                    self.cards.open(project_id, "mass_closing",
                                    f"Встреча закрывает сразу {len(mass_closing)} задач — подтвердите",
                                    {"closings": mass_closing, "open_tasks": len(active),
                                     "why": f"больше {mass_max} и больше {int(mass_share * 100)} % открытых"},
                                    meeting_id)
                for tid, quote, why, desc in closing_cards:
                    # в заголовке — описание задачи, внутренний номер только в данных карточки
                    self.cards.open(project_id, "closing_candidate", f"Возможно выполнено: {desc[:120]}",
                                    {"task_id": tid, "quote": quote, "why": why, "description": desc}, meeting_id)
                if ures:
                    u = apply_units(self.s, project_id, meeting_id, ures, now())
                    rep.units_added, rep.units_closed = u["added"], u["closed"]
                    for unit, g in ures["tasks"]:
                        if g.quote in {q for _, gg in planned for q in [gg.quote]}:
                            continue
                        who = g.assignee.label if g.assignee else None
                        pend = g.pending or {}
                        if pend.get("reason") == "new_person":       # документ 14 — тот же путь, что у протокола
                            who, np_id, np_new = new_person(pend["name"])
                        elif pend.get("reason") == "department":     # отдел текстом, без карточки (16.10.2026)
                            who, pend = (pend.get("name") or "").strip() or None, {}
                        elif pend.get("reason") == "not_a_person":   # сокращение вне «Команды» (12.11.2026)
                            if (pend.get("name") or "").strip():
                                не_люди_сокращения.add(pend["name"].strip())
                            who, pend = None, {}
                        # объект рядом с поручением — и на этом пути (пункт 8 плана)
                        g.description = self._с_объектом(g.description, g.quote, project_id, meeting_id, source.lines)
                        tid = self.reg.add(project_id, g.description, who, meeting_id, g.quote, None, mdate,
                                           project_text=project_text, topic_text=topic_text,
                                           speaker=speaker_of(g.quote))
                        added.append((tid, TaskDraft(unit.text, None), g))
                        rep.units_tasks += 1
                        if pend.get("reason") == "new_person" and np_new:
                            self.cards.open(project_id, "confirm_person", f"Новый человек в «Команде»: {who} — подтвердите",
                                            {"person_id": np_id, "full_name": who, "task_id": tid,
                                             "quote": g.quote}, meeting_id)
                        elif pend:
                            self.cards.open(project_id, "assign_person",
                                            f"Кто исполнитель: {g.description[:100]}",
                                            {"task_id": tid, "description": g.description, "quote": g.quote,
                                             "reason": pend.get("reason"), "marks": pend.get("marks", []),
                                             "candidates": [{"id": p.id, "name": p.label, "hints": []}
                                                            for p in pend.get("candidates", [])]}, meeting_id)
                    for unit, g in ures["held"]:
                        if same_task_text(unit.text, [getattr(x[2], "description", "") for x in added]):
                            continue        # D4: та же задача уже заведена этим прогоном — карточка была бы ложной тревогой
                        hit = next((r["id"] for r in this_meeting
                                    if same_task_text(g.description or unit.text, [r["description"]])), None)
                        if hit is not None:
                            hit_kept(hit)
                            дополнить_исполнителя(hit, g.assignee.label if g.assignee else None)
                            continue        # пересборка: эта задача встречи уже заведена
                        if set(g.reasons) & SIFTED:                  # отсеяно — строкой в журнал разбора
                            self.journal.write(purpose="triage", meeting_id=meeting_id, verdict="отсеяно",
                                               reasons=sorted(set(g.reasons) & SIFTED), description=unit.text[:300])
                            continue
                        if not set(g.reasons) & OUT_OF_REGISTRY:     # под вопросом — и на этом пути (15.10.26)
                            tid = self.reg.add(project_id, g.description or unit.text,
                                               g.assignee.label if g.assignee else None, meeting_id, unit.quote,
                                               None, mdate, doubt_reason=doubt_text(g.reasons),
                                               project_text=project_text, topic_text=topic_text,
                                               speaker=speaker_of(unit.quote))
                            added.append((tid, TaskDraft(unit.text, None), g))
                            doubt += 1
                            self.cards.open(project_id, "task_doubt", f"Задача под вопросом: {unit.text[:120]}",
                                            {"task_id": tid, "description": unit.text, "reasons": g.reasons,
                                             "quote": unit.quote, "from": "единицы встречи",
                                             "buttons": doubt_buttons(self.reg, project_id, tid, unit.text)},
                                            meeting_id)
                            continue
                        self.cards.open(project_id, "held_task", f"Задача из записи не заведена: {unit.text[:120]}",
                                        {"description": unit.text, "reasons": g.reasons, "quote": unit.quote,
                                         "from": "единицы встречи"}, meeting_id)
                # Снятая прежней пересборкой и найденная снова — в работу с прежним номером (ERP 26.10.2026); до
                # снятия «не вошедших» и до сборки таблицы: строка задачи в документе не теряется.
                # Последующая проверка исполнителей (слово владелицы 12.11.2026): в задачах не должно быть
                # сокращений и отделов, которых нет в «Команде». Снимаем такие имена и говорим одной карточкой.
                try:
                    не_люди_сокращения |= set(self._снять_не_людей(project_id, meeting_id, team,
                                                                    текст_записи=source.text))
                except Exception as exc:  # noqa: BLE001 — проверка не отменяет собранное
                    self.step_failed(project_id, meeting_id, "Проверка исполнителей", exc)
                if не_люди_сокращения:
                    # В заголовке карточки сокращений нет: владелица 12.11.2026 — «неподтверждённая аббревиатура
                    # не должна попасть никуда». Сами слова — только в данных карточки, для разбора.
                    self.cards.open(project_id, "technical",
                                    "Исполнитель не назначен: в записи сокращения вне «Команды»",
                                    {"mentions": sorted(не_люди_сокращения)}, meeting_id)
                when_rb = rebuild_mod.когда_сейчас()
                for tid in sorted(back_ids):
                    if rebuild_mod.цитата_занята(self.s, meeting_id, tid, self.s.get("tasks", tid).get("source_quote")):
                        continue          # ту же цитату несёт действующая задача — замена, не возвращаем (d096df6)
                    if rebuild_mod.вернуть(self.s, self.reg, tid, when_rb):
                        rep.tasks_returned += 1
                # Пересборка снимает задачи прежней сборки, которых нет в новой (решение владелицы 21.10.2026).
                # Неполное извлечение (остановка по пределу) ничего не снимает: «не найдена» не доказано.
                res = rebuild_mod.drop_missing(self.s, self.reg, meeting_id, mdate,
                                               kept_ids | {tid for tid, _d, _g in added},
                                               incomplete=stopped is not None or limited, текст_записи=source.text,
                                               new_ids={tid for tid, _d, _g in added})
                # Дубли «чуть-чуть другие» (пункт 22.11.2026): после всех веток задач, до таблицы протокола.
                try:
                    снятые_дубли = self._свести_дубли(meeting_id)
                    if снятые_дубли:
                        rep.tasks_dropped_duplicates = len(снятые_дубли)
                except Exception as exc:  # noqa: BLE001 — дубли не отменяют протокол
                    self.step_failed(project_id, meeting_id, "Сведение дублей задач", exc)
                if res.get("near_pairs"):
                    from . import asr_journal as _журнал
                    _журнал.write(self.units_journal_path, meeting_id=meeting_id, near_pairs=res["near_pairs"])
                if self.tasks_trace_path:
                    новые_id = {tid for tid, _d, _g in added}
                    снятые_ид = {d["id"] for d in res.get("dropped") or []}
                    сохранены = {x["id"]: x["новая"] for x in res.get("kept_number") or []}
                    for r in self.s.q("SELECT id, status, description, source_quote, assignee FROM tasks "
                                      "WHERE source_meeting_id=?", (meeting_id,)):
                        asr_journal.write(self.tasks_trace_path, meeting_id=meeting_id, task_id=r["id"],
                                          путь="новая" if r["id"] in новые_id else "прежняя",
                                          статус=r["status"], дл_формулировки=len(r["description"] or ""),
                                          дл_цитаты=len(r["source_quote"] or ""),
                                          исполнитель=bool((r["assignee"] or "").strip()),
                                          сохранён_номер=сохранены.get(r["id"]),
                                          снят_правилом=r["id"] in снятые_ид)
                for t, edits in res["kept"]:
                    # одна карточка на задачу за всё время: повторная пересборка новых не заводит
                    if any(json.loads(c["payload"] or "{}").get("task_id") == t["id"]
                           for c in self.s.q("SELECT payload FROM cards WHERE kind='rebuild_kept' AND meeting_id=?",
                                             (meeting_id,))):
                        continue
                    self.cards.open(project_id, "rebuild_kept",
                                    f"Задача не вошла в пересборку, но правилась человеком: {(t['description'] or '')[:100]}",
                                    {"task_id": t["id"], "description": t["description"], "edits": edits,
                                     "when": res["when"]}, meeting_id)
                # Проверка полноты по выгрузке ВКС — кодом, после того как задачи и единицы легли в базу
                # (записка 05.11.2026, п. 4): окно без опоры в протоколе и реестре — карточка, не задача
                try:
                    self._vks_polnota(project_id, meeting_id, mdate)
                except Exception as exc:  # noqa: BLE001 — проверка полноты не отменяет собранный протокол
                    self.step_failed(project_id, meeting_id, "Проверка полноты по выгрузке ВКС", exc)
                # Второй судья в тень: один вызов на сборку, пары своей встречи от 0,4; ничего не снимает
                # и не меняет — только строка в `vtoroy_sudya.jsonl` (записка 05.11.2026).
                vtoroy_sudya.прогнать(self, project_id, meeting_id, budget)
                # пометка «оперативная» из раздела секретаря — сама, до таблицы (как ERP, 26.10.2026)
                if notes:
                    self._operativnye_po_sekretaryu(project_id, notes)
                if участники_кодом:
                    rep.participants = f"участники кодом: {len(участники_кодом)} по голосам и «Команде»"
                # 02.12.2026 (замечание владелицы по 53): структурный контракт — один блок на тему реестра,
                # метки по смыслу раздела, без пустых «Предмет»-блоков и сырого транскрипта. Постпроцессор
                # детерминированный; нарушения видны карточкой, а не молчаливой публикацией.
                from . import protocol_structure as _пс
                sections, _структ = _пс.починить(sections, _реестр, скелет_модели)
                _пров = _пс.проверить(sections, _реестр, скелет_модели)
                self._структура_отчёт = {**_структ, **_пров}
                logger.info("Структура протокола (встреча id=%s): блоков %s при темах %s, «Предмет» %s, "
                            "коротких %s, средняя длина %s",
                            meeting_id, _пров.get("blocks"), _пров.get("themes"), _пров.get("predmet"),
                            _пров.get("short"), _пров.get("avg_chars"))
                if _пров.get("issues"):
                    self.cards.open(project_id, "technical",
                                    "Структура протокола: " + "; ".join(_пров["issues"])[:180],
                                    {**_структ, **_пров}, meeting_id)
                protocol_md = self._render_protocol(meeting, sections, added, closings, srcs, removals,
                                                    record=safe_source.text + ("\n" + notes_text if notes_text else ""),
                                                    people=[p.full_name for p in team.people], rep=rep,
                                                    base_kind=source.kind.value, participants=участники_кодом,
                                                    participants_note=участники_примечание)
                # модель иногда склеивает «## Решения **Тема:** текст» в одну строку — в markdown это заголовок
                # целиком; разрезаем кодом, текст не меняя (рекомендация Планёрки, нормализация заголовков)
                protocol_md = format_protokola.нормализовать(protocol_md)
                # 02.12.2026: после рендера склеиваем соседние короткие блоки раздела до 300 знаков — модель
                # часто даёт «микротему + фразу»; содержимое и метки сохраняются, таблицы не трогаем.
                from . import protocol_structure as _пс2
                protocol_md = _пс2.уплотнить(protocol_md)
                # Стиль — единый свод (доработка владелицы 11.11.2026): обрывок фразы в начале абзаца убирается,
                # двусмысленные термины приводятся к однозначному написанию.
                from . import stil_protokola
                protocol_md, _обрывки = stil_protokola.убрать_обрывки(protocol_md)
                protocol_md, _термины = stil_protokola.однозначные_термины(protocol_md)
                # то же правило для абзацев «**Проект** – …» тела: без опоры — «Проект не определён» (как ERP)
                protocol_md, _оп, _св = iskazheniya_nazvaniy.применить_к_встрече(self.s, project_id, protocol_md, [],
                                                                                 safe_source.text)
                protocol_md, marks = clean_document(protocol_md)   # проверка кодом до сохранения (13.10.26)
                # задачи по шагам — одной строкой итога сборки (schet_zadach, близнец ERP 26.10.2026). Шага «после
                # фильтра опоры» у MeetFlow нет: таблица документа строится из реестра, а не из таблицы черновика.
                mine = self.s.q("SELECT id FROM tasks WHERE source_meeting_id=? AND status='active'", (meeting_id,))
                md_h = lenient_date(mdate)
                rep.tasks_by_steps = schet_zadach.строка({
                    "от модели": len(drafts), "после стражей": len(planned) + doubt + repeats,
                    "заведено в реестр": len(mine),
                    "строк в таблице документа": schet_zadach.строк_задач(
                        protocol_md, f"{md_h:%d.%m.%Y}" if md_h else None),
                    "пояснение": f"новых {len(added)}, возвращено {rep.tasks_returned}"})
                if marks:
                    self.cards.open(project_id, "event", "Из протокола убрана системная пометка",
                                    {"marks": marks[:10]}, meeting_id)
                role = self.theme.get("prompts.domain_role")
                protocol_md, filtered = filter_text(protocol_md, (role,) if isinstance(role, str) else ())
                if filtered:   # модель пересказала служебное — заменено, оператор знает (письмо 10.10, строки 15–20)
                    self.cards.open(project_id, "suspicious_source", "В протоколе скрыт служебный текст системы",
                                    {"filter": "output"}, meeting_id)
                built = now()
                # Пустой протокол не сохраняем (слово владелицы 12.11.2026: «не выводить ошибочную информацию о
                # готовности»). По минутной записи переговорки сборка писала шапку и «Новых задач не зафиксировано» —
                # реестр показывал «протокол готов», а внутри было пусто. Прежний непустой протокол не стираем.
                from .protokol_sostoyanie import пустой as _протокол_пустой
                # «Договорённости» — собранные единицы встречи: протокол с решениями, но без новых задач не пустой
                # (18.11.2026: без этого протокол с четырьмя единицами считался пустым и не сохранялся)
                if not added and _протокол_пустой(protocol_md, задач=0,
                                                  договорённостей=int(rep.units_added or 0)):
                    прежний = meeting.get("protocol_md") or ""
                    self.s.update("meetings", meeting_id,
                                  protocol_md=прежний or None,
                                  protocol_built_at=meeting.get("protocol_built_at") if прежний else None,
                                  build_note="пустой протокол не сохранён: в записи нет ни задач, ни решений")
                    rep.protocol_saved = False
                    # Причина остановки по пределу важнее: «пустой протокол» её не затирает (18.11.2026).
                    if not rep.detail:
                        rep.detail = "пустой протокол не сохранён: в записи нет ни задач, ни решений"
                    if rep.status == "ok" and limited:
                        rep.status = "ok_limited"
                    # Итог прогона в журнал — до выхода: иначе записи с `run` не остаётся (18.11.2026)
                    self._журнал_итога(meeting_id, rep, budget, closing_mentioned)
                    return rep
                # Пересборка потеряла абзацы (слово владелицы 08.11.2026): сравнение дословное и кодом. Потерю
                # показываем карточкой, чтобы она не была молчаливой, но В ПРОТОКОЛ ничего не возвращаем: блок
                # «Из прежней версии» — техническое сообщение, а в итоговом протоколе технических сообщений быть не
                # должно (слово владелицы 19.11.2026). Прежняя версия целиком остаётся в «Версиях протокола».
                прежний_протокол = meeting.get("protocol_md") or ""
                потеряно: list[str] = []
                вернулось = 0
                if прежний_протокол:
                    потеряно = protokol_poteri.потерянные(прежний_протокол, protocol_md)
                # «Не Ира, а Ирина» (слово владелицы 12.11.2026): уменьшительные в тексте заменяем полным именем, а где
                # человек в «Команде» один и падеж именительный — полным ФИО. Замены — в карточку, чтобы не молча.
                замены_имён: list[str] = []
                try:
                    from . import identity as _ид0
                    protocol_md, замены_имён = _ид0.привести_имена(protocol_md, люди_команды)
                except Exception as exc:  # noqa: BLE001 — замена не отменяет собранный протокол
                    self.step_failed(project_id, meeting_id, "Приведение имён", exc)
                if замены_имён:
                    self.cards.open(project_id, "event", "В протоколе имена приведены к полным",
                                    {"заменено": замены_имён[:20]}, meeting_id)
                # P0-1/P0-4 (аудит 03–08.12.2026, зеркало Планёрки): привязка проекта по справочнику с
                # нечётким матчем (Пинеф→Кинеф, Рассу→РАСУ) и whitelist мусорных аббревиатур в теле.
                try:
                    from . import privedenie_imen, chistka_protokola
                    _проекты_спр = []
                    for _p in self.s.q("SELECT id, name, aliases FROM projects WHERE deleted=0 AND archived=0"):
                        _al = _p["aliases"] or ""
                        try:
                            _al = ", ".join(json.loads(_al)) if _al.strip().startswith("[") else _al
                        except Exception:  # noqa: BLE001
                            pass
                        _проекты_спр.append({"name": _p["name"], "aliases": _al, "id": _p["id"]})
                    protocol_md, _замены_пр = privedenie_imen.привести_проекты(protocol_md, _проекты_спр)
                    protocol_md, _замены_аббр, _неизв_аббр = chistka_protokola.whitelist_аббревиатур(protocol_md)
                    if _замены_пр:
                        self.cards.open(project_id, "event", "В протоколе проекты приведены по справочнику",
                                        {"заменено": _замены_пр[:20]}, meeting_id)
                    if _замены_аббр:
                        self.cards.open(project_id, "event", "В протоколе аббревиатуры приведены по справочнику",
                                        {"заменено": _замены_аббр[:20]}, meeting_id)
                    if _неизв_аббр:
                        self.cards.open(project_id, "technical", "Неизвестные аббревиатуры (проверить по справочнику)",
                                        {"аббревиатуры": _неизв_аббр[:20]}, meeting_id)
                    # P0-11 (08.12.2026, зеркало Планёрки): unknown → карточка «Разбора» с кандидатами и
                    # «добавить в справочник/алиасы», а не молчаливая пометка «мусор». Тело не меняется.
                    _unknown_карточки(self.cards, self.s, project_id, meeting_id, protocol_md,
                                      _неизв_аббр, _проекты_спр, люди_команды)
                except Exception as exc:  # noqa: BLE001 — приведение не отменяет собранный протокол
                    self.step_failed(project_id, meeting_id, "Приведение проектов/аббревиатур", exc)
                # Проверка фамилий по «Команде» (слово владелицы 12.11.2026): «Песковнов» при «Пискунов» в справочнике
                # не должен уходить в готовый протокол молча. Найденное вне «Команды» — карточка и черновик.
                чужие_фамилии: list[str] = []
                имена_разговорные: list[str] = []
                try:
                    from . import identity as _ид
                    # P0-11 (шаг 6): внешние контрагенты разрешаются через проектный vocab/алиасы и
                    # признак «внешний участник» — наличия в «Команде» не требуем.
                    _vocab_p0c = set()
                    for _ч in люди_команды:
                        _vocab_p0c |= {w.lower().replace("ё", "е") for w in re.findall(r"[А-Яа-яЁёA-Za-z\-]{3,}", _ч or "")}
                    _проекты_p0c = locals().get("_проекты_спр", [])
                    for _п in _проекты_p0c:
                        _vocab_p0c |= {w.lower().replace("ё", "е")
                                       for w in re.findall(r"[А-Яа-яЁёA-Za-z\-]{3,}", str(_п.get("name") or ""))}
                    чужие_фамилии = _ид.подозрительные_фамилии(protocol_md, люди_команды,
                                                               vocab=_vocab_p0c, проекты=_проекты_p0c)
                    имена_разговорные = _ид.имена_не_по_шаблону(protocol_md, люди_команды)
                except Exception as exc:  # noqa: BLE001 — проверка не отменяет собранный протокол
                    self.step_failed(project_id, meeting_id, "Проверка фамилий", exc)
                if чужие_фамилии or имена_разговорные:
                    self.cards.open(project_id, "technical", "Проверка имён: в протоколе имена не по шаблону",
                                    {"фамилии_вне_команды": чужие_фамилии[:10],
                                     "имена_и_уменьшительные": имена_разговорные[:10],
                                     "что_делать": "замените на «Фамилия Имя Отчество» из «Команды»; до решения протокол — "
                                                   "черновик"}, meeting_id)
                _беда = чужие_фамилии or имена_разговорные
                # Слово владелицы 16.11.2026: «протокол должен собираться автоматически, ничего не ждать». Примечание —
                # только справка в журнале сборки; готовность протокола от него не зависит (как в Планёрке и ERP).
                _примечание = ("имена уточняются: идёт разбор записи по голосам" if голоса_ждут else
                               ("проверка имён: замечания — " + ", ".join((чужие_фамилии + имена_разговорные)[:3])
                                if _беда else ""))
                # 4.4 Проверка моделью и правка по замечаниям — ДО сохранения (слово владелицы 17.11.2026).
                # Находки с цитатой правит та же сборка патчами; что не исправилось — остаётся карточкой человеку.
                rep.findings = []
                try:
                    if stopped is not None:
                        raise BudgetExceeded(str(stopped))
                    # 25.11.2026 (решение владелицы): проверка по кускам, как в Планёрке и ERP. Куски — общий
                    # файл-близнец `narezka_proverki`; в каждый кусок идёт только нужный источник.
                    from . import narezka_proverki as нарезка
                    куски = нарезка.куски_проверки(protocol_md)
                    собранные: list[dict] = []
                    for номер_куска, (раздел, текст_куска) in enumerate(куски, 1):
                        источник_куска, _нарезан = нарезка.источник_для_куска(текст_куска, safe_source.text)
                        sysm, user = self.pb.verify(текст_куска, источник_куска)
                        out = self._call(self.ver, budget, "verify", sysm, user, meeting_id)
                        порция = [{"issue": str(f.get("issue", ""))[:500], "quote": str(f.get("quote", ""))[:500],
                                   "severity": str(f.get("severity", "minor"))[:10]}
                                  for f in _list(out, "findings") if isinstance(f, dict)]
                        собранные += порция[:нарезка.VERIFY_CHUNK_FINDINGS]
                        if len(собранные) >= нарезка.VERIFY_TOTAL_FINDINGS:
                            break
                    rep.findings = собранные[:нарезка.VERIFY_TOTAL_FINDINGS]
                    rep.verifier = getattr(self.ver, "model", "") or getattr(self.ver, "point", "") or ""
                except BudgetExceeded as e:
                    limited = True
                    rep.findings = [{"issue": f"Проверка не выполнена: {e}", "severity": "minor"}]
                    if stopped is None:
                        rep.detail = " ".join(x for x in (
                            "Протокол сохранён, проверка остановлена по пределу; протокол проверен кодом "
                            "(проект, исполнитель, срок, алфавит названий) — повторите пересборку.", rep.detail) if x)
                except Exception as e:  # noqa: BLE001 — сбой проверки не отменяет сохранённое; оператору — карточка
                    rep.findings = [{"issue": f"Проверка не выполнена: {type(e).__name__}", "severity": "minor"}]
                    self.step_failed(project_id, meeting_id, "Проверка протокола", e)
                    rep.detail = " ".join(x for x in (
                        "Протокол сохранён, проверка не выполнена; протокол проверен кодом (проект, исполнитель, "
                        "срок, алфавит названий) — повторите пересборку.", rep.detail) if x)
                # 4.5 Правка по замечаниям: только пары «цитата → замена», протокол целиком не пересобираем.
                try:
                    from . import pravka_po_zamechaniyam as пз
                    находки = пз.отобрать({"findings": rep.findings}, protocol_md)
                    if находки:
                        # 29.11 (п2 владелицы, зеркало Планёрки): контекст источника → авто-правка атрибуции.
                        sysm, user = пз.промпт(protocol_md, находки,
                                               источник=пз.контекст_источника(safe_source.text, находки))
                        ответ = self._call(self.gen, budget, "fix_findings", sysm, user, meeting_id,
                                           primary_price=True)
                        патчи = (ответ.get("patches") if isinstance(ответ, dict)
                                 else (ответ if isinstance(ответ, list) else []))
                        новый, применённые, пропущенные = пз.применить(protocol_md, патчи or [])
                        причина = пз.стало_хуже(protocol_md, новый)
                        if причина:
                            self.cards.open(project_id, "technical",
                                            f"Правка протокола по замечаниям не применена: {причина}",
                                            {"reason": причина, "пропущено": пропущенные[:20]}, meeting_id)
                        else:
                            protocol_md = новый
                            n_fixed = пз.отметить_исправленные(rep.findings, применённые)
                            if n_fixed:
                                строка = f"исправлено замечаний проверки — {n_fixed}"
                                _примечание = "; ".join(x for x in (_примечание, строка) if x)
                                self.cards.open(project_id, "technical",
                                                f"Протокол встречи {meeting.get('date') or ''}: {строка}",
                                                {"исправлено": n_fixed,
                                                 "замены": [{"quote": (п.get("quote") or "")[:300],
                                                             "replacement": (п.get("replacement") or "")[:300],
                                                             "why": (п.get("why") or "")[:200]}
                                                            for п in применённые][:20]}, meeting_id)
                except BudgetExceeded as exc:
                    limited = True
                    self.step_failed(project_id, meeting_id, "Правка по замечаниям", exc)
                except Exception as exc:  # noqa: BLE001 — правка не отменяет собранный протокол
                    self.step_failed(project_id, meeting_id, "Правка по замечаниям", exc)
                # Таблица задач принадлежит реестру (21.11.2026): правка по замечаниям не может вернуть прежнюю
                # формулировку или исполнителя. Пересобираем её кодом после всех правок — уже с текущими задачами.
                try:
                    строки_таблицы = tablica_zadach.строки_встречи(
                        self.s, meeting,
                        lambda t: due_text(t.get("due_date"), t.get("date_set"), t.get("due_kind")) or "",
                        "запись" if source.kind.value == SourceKind.TRANSCRIPT.value else "заметки",
                        текст_записи=safe_source.text if source.kind.value == SourceKind.TRANSCRIPT.value else None)
                    protocol_md = tablica_zadach.пересобрать_раздел_задач(
                        protocol_md, строки_таблицы, колонки=tablica_zadach.колонки(self.theme))
                except Exception as exc:  # noqa: BLE001 — таблица не должна отменять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Таблица задач из реестра", exc)
                # Второй проход-дополнение (27.11.2026, слово владелицы «усиль генерацию, не терять контекст»;
                # близнец Планёрки `_дополнить_пропуски`): код сверяет потерянные факты/непокрытые темы и ОДНИМ
                # дешёвым вызовом дописывает ТОЛЬКО пропуски, не пересобирая протокол. Мягкий: нет пропусков —
                # вызова нет; сбой/предел вызовов — черновик остаётся как есть, сохранение НЕ блокируется.
                try:
                    from . import fakty_protokola as _fp, reestr_tem as _rt
                    _источник = ""
                    if protocol_md and (source.text or "").strip():
                        _источник = source.text + ("\n" + notes_text if notes_text else "")
                        _проекты = self.s.q("SELECT name, aliases FROM projects WHERE deleted=0 AND archived=0")
                        _aliases = {p["name"]: ", ".join(json.loads(p["aliases"] or "[]"))
                                    for p in _проекты if p["name"]}
                        _реестр = _rt.темы(_источник, _aliases)
                        _факты_проп = _fp.потерянные(_источник, protocol_md)[:20]
                        _темы_проп = _rt.покрытие(_реестр, protocol_md)["непокрытые"][:12]
                        if _факты_проп or _темы_проп:
                            _lines = _источник.split("\n")
                            _куски, _накоп = [], 0
                            for _t in _темы_проп:
                                for _s, _po in _t.get("windows") or []:
                                    _фрагмент = "\n".join(_lines[max(0, _s - 1):_po]).strip()
                                    if _фрагмент:
                                        _куски.append(_фрагмент)
                                        _накоп += len(_фрагмент)
                                        if _накоп >= 6000:
                                            break
                                if _накоп >= 6000:
                                    break
                            _опора = "\n".join(_куски)[:6000]
                            _факты_блок = "\n".join(f"- {ф['показ']} — {ф['строка'][:160]}" for ф in _факты_проп)
                            _темы_блок = "\n".join(f"- {t.get('title') or ''} — цитата: {(t.get('цитата') or '')[:160]}"
                                                   for t in _темы_проп)
                            _sys = ("Ты дополняешь протокол встречи. Черновик уже написан, но потерял часть фактов и тем. "
                                    "Допиши ТОЛЬКО недостающие абзацы — не переписывай и не повторяй существующее. Формат "
                                    "абзаца: **Проект** – текст (проект первым, жирным, затем тире); 3–6 предложений, "
                                    "300–600 знаков. ВНЕСИ КАЖДЫЙ пропущенный факт (сумму, процент, количество, дату) в текст "
                                    "своей темы и закрой КАЖДУЮ пропущенную тему. Решения и поручения с исполнителем и сроком, "
                                    "если названы в источнике, сохрани. Опирайся ТОЛЬКО на строки источника ниже, ничего не "
                                    'выдумывай. Верни JSON: {"protocol_md": "недостающие абзацы"}.')
                            _user = ((f"### Пропущенные факты — внеси каждый в текст своей темы\n{_факты_блок}\n\n" if _факты_блок else "")
                                     + (f"### Пропущенные темы — закрой каждую абзацем\n{_темы_блок}\n\n" if _темы_блок else "")
                                     + (f"### Строки источника по пропущенным темам (опора)\n{_опора}\n" if _опора else ""))
                            _ответ = self._call(self.gen, budget, "дополнение", _sys, _user, meeting_id)
                            _добавка = ((_ответ.get("protocol_md") if isinstance(_ответ, dict) else "") or "").strip()
                            if _добавка:
                                # 01.12.2026 (P0-2): ответ «дополнения» проходит сито — короткие абзацы
                                # «**Проект** – …», без таймкодов и без сырого транскрипта, с опорой в записи
                                # (tekst_po_zapisi, как в ПЛ/ERP). Раньше 6025 знаков сырой записи попали в 53.
                                from .dopolnenie_protokola import подготовить as _подготовить
                                _добавка = _подготовить(_добавка, _источник)
                            if _добавка:
                                protocol_md = protocol_md.rstrip() + "\n\n" + _добавка
                except Exception as exc:  # noqa: BLE001 — дополнение пропусков не должно ронять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Дополнение пропусков", exc)
                # 29.11 (п8 владелицы, зеркало Планёрки): реестр после повествования, контроль-блок в самый конец.
                protocol_md = перенести_реестр_вниз(protocol_md)
                # 03.12.2026 (зеркало ПЛ 68): внешний preliminary — подсказка «Дягунов [Тягунов]» в теле и
                # карточка «Возможно, Тягунов — подтвердить»; молчаливой замены нет (слово владелицы 22.11).
                try:
                    from . import vneshnie_imena as _vi
                    _люди_внеш = self.s.q("SELECT id, full_name, external, confirmed FROM people "
                                          "WHERE external=1 AND confirmed=0")
                    if _люди_внеш:
                        _до_внеш = protocol_md
                        protocol_md = _vi.аннотировать(protocol_md, _люди_внеш)
                        for _h in _vi.подсказки(_до_внеш, _люди_внеш):
                            self.cards.open(project_id, "external_name",
                                            f"Возможно, {_h['правильно']} — подтвердить",
                                            {"услышано": _h["услышано"], "правильно": _h["правильно"],
                                             "цитата": _h["цитата"][:500]}, meeting_id)
                except Exception as exc:  # noqa: BLE001 — подсказка не должна ронять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Внешние имена", exc)
                # 03.12.2026 (слово владелицы): GLM-проверка полноты ДО контроля Клода — контроль видит уже
                # исправленный текст. Патчи «цитата→замена» с откатом; неразрешимые находки — карточками;
                # сбой/таймаут GLM сборку не блокирует; вызов учитывается в бюджете прогона.
                try:
                    from . import glm_proverka as _glm
                    from ..connectors.llm_routes import PointLLM as _PointLLM
                    _glm_имя, _glm_ep = _glm.точка_glm()
                    if _glm_ep:
                        _glm_эп = {**_glm_ep, "max_tokens": 16000, "timeout_sec": 600, "reasoning": "none"}
                        _glm_точка = _PointLLM(_glm_имя, _glm_эп)
                        _glm_реестр = None
                        try:
                            from . import reestr_tem as _rt_glm
                            _проекты_glm = self.s.q("SELECT name, aliases FROM projects WHERE deleted=0 AND archived=0")
                            _aliases_glm = {p["name"]: ", ".join(json.loads(p["aliases"] or "[]"))
                                            for p in _проекты_glm if p["name"]}
                            _glm_реестр = _rt_glm.темы(_источник, _aliases_glm)
                        except Exception:  # noqa: BLE001 — без реестра GLM проверит по фрагменту источника
                            _glm_реестр = None

                        def _glm_карточка(находка: dict) -> None:
                            self.cards.open(project_id, "glm_finding",
                                            f"GLM-проверка: {(находка.get('what') or 'проверить')[:120]}",
                                            {"quote": (находка.get("quote") or "")[:500],
                                             "why": (находка.get("why") or "")[:300]}, meeting_id)

                        protocol_md, _glm_стат = _glm.проверить(
                            встреча=meeting_id, источник=_источник, протокол=protocol_md, реестр=_glm_реестр,
                            вызвать=lambda s, u: self._call(_glm_точка, budget, "glm_проверка", s, u, meeting_id,
                                                            fix_json=_glm.первый_json),
                            завести_карточку=_glm_карточка, модель=_glm_эп.get("model") or _glm_имя)
                        _glm_строка = _glm.строка(_glm_стат)
                        if _glm_строка:
                            _примечание = (_примечание + "; " + _glm_строка).strip("; ")
                except Exception as exc:  # noqa: BLE001 — GLM не должен ронять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "GLM-проверка", exc)
                # 01.12.2026 (паритет с ПЛ, слово владелицы): контроль итогового протокола тремя точками
                # (Anthropic → Qwen API → DeepSeek). Сбой/отказ не роняет сборку; блок честно говорит «не выполнен».
                try:
                    from . import control_kachestva as _кк
                    _строка_контроля = _кк.контролировать(встреча=meeting_id, источник=_источник,
                                                          протокол=protocol_md)
                    # P0-2 (аудит 08.12.2026, слово владелицы «убрать сервисные элементы»): служебный блок
                    # «Контроль качества» с моделью и сырыми JSON 402 в тело протокола НЕ дописывается —
                    # он живёт в build_note (строка ниже) и журнале/карточках. Тело документа — факты/задачи.
                    _доп_строка = _кк.строка_build_note(_строка_контроля)
                    if _доп_строка:
                        _примечание = (_примечание + "; " + _доп_строка).strip("; ")
                except Exception as exc:  # noqa: BLE001 — контроль не должен отменять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Контроль качества", exc)
                # P0-3 (аудит 03–08.12.2026, зеркало Планёрки): пост-саммари дедупликация таблицы задач
                # документа — смысловые дубли строк (№8≈26, №11≈30) сливаются в одну, не плодятся.
                try:
                    from . import chistka_protokola as _чп
                    protocol_md, _журнал_дедуп = _чп.свести_дубли_в_таблице(protocol_md)
                    if _журнал_дедуп:
                        self.cards.open(project_id, "event", "Дубли задач в протоколе сведены",
                                        {"сведено": _журнал_дедуп[:20]}, meeting_id)
                except Exception as exc:  # noqa: BLE001 — дедуп не отменяет сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Дедупликация задач", exc)
                # P1-4 (10.12.2026, зеркало Планёрки, критерий «0 мета-блоков в теле»): сито мета-фраз —
                # строка ВКС «Встреча/планёрка состоялась …» и предложения о приветствии в тело не идут;
                # каждое удаление — в build_note и журнал (не молча). Сбой сита сохранение не роняет.
                try:
                    _протокол, _мета_убрано = _чп.сито_мета_фраз(protocol_md)
                    if _мета_убрано:
                        protocol_md = _протокол
                        _примечание = (_примечание + f"; мета-сито: убрано {len(_мета_убрано)} "
                                       f"(первое: «{_мета_убрано[0][:80]}»)").strip("; ")
                        self.cards.open(project_id, "event", "Мета-сито убрало мета-предложения из тела",
                                        {"убрано": [x[:120] for x in _мета_убрано[:10]]}, meeting_id)
                except Exception as exc:  # noqa: BLE001 — сито не роняет сохранение
                    self.step_failed(project_id, meeting_id, "Мета-сито", exc)
                # P1-1 (09.12.2026, зеркало Планёрки): итог добивки слабых задач — в build_note, как timings в ПЛ.
                if rep.enrichment.get("слабых"):
                    _эн = (f"обогащение задач: слабых {rep.enrichment.get('слабых', 0)}"
                           f", срок {rep.enrichment.get('срок', 0)}"
                           f", исполнитель (Н4) {rep.enrichment.get('исполнитель_н4', 0)}"
                           f", на модельный проход {rep.enrichment.get('слабых_модель', 0)}"
                           + (f", вызовов {rep.enrichment.get('вызовов', 0)}" if rep.enrichment.get("вызовов") else "")
                           + (f"; причина: {rep.enrichment.get('причина')}" if rep.enrichment.get("причина") else ""))
                    _примечание = (_примечание + "; " + _эн).strip("; ")
                self.s.update("meetings", meeting_id, protocol_md=protocol_md, protocol_built_at=built,
                              built_from=[s["name"] for s in srcs], build_note=_примечание)
                # паспорт принятого протокола (12.11.2026): после пересборки сверяем числа и фразы; расхождение —
                # карточка «Разбора», сборку не отменяет
                try:
                    from .pasport_protokola import карточка_при_расхождении
                    карточка_при_расхождении(self, project_id, meeting_id)
                except Exception as exc:  # noqa: BLE001 — сверка не должна ронять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Паспорт протокола", exc)
                # 09.11.2026: пустое название встречи, заведённой приёмом, берём из содержания протокола — «тема по
                # содержанию + дата» (записка 08.11.2026, пункт 3). Ручное название не трогаем: заполняем только пустое,
                # и только у встречи с именем файла (значит, её завёл приём, а не человек).
                try:
                    from .nazvanie_vstrechi import для_показа, тема_из_протокола
                    # «Запись2026» — тоже пустое название (техническое): сравниваем то, что видно на экране
                    if not (для_показа(meeting.get("label")) or "").strip() and (meeting.get("file_name") or "").strip():
                        # 09.11.2026 (слово владелицы): название — фраза по содержанию встречи, а не заголовок
                        # протокола («Итоги синка»). Один дешёвый вызов; не вышло — прежний путь по «Предмету».
                        тема = ""
                        try:
                            sysm, user = self.pb.название_встречи(protocol_md)
                            ответ = self._call(self.gen, budget, "nazvanie", sysm, user, meeting_id)
                            сырое = ответ.get("name") if isinstance(ответ, dict) else ""
                            тема = re.sub(r"\s+", " ", str(сырое or "")).strip(' .,:;—-\"«»')
                            if len(тема) > 90 or not re.search(r"[^\W\d_]{3}", тема):
                                тема = ""
                        except Exception:  # noqa: BLE001 — название не отменяет собранный протокол
                            тема = ""
                        if not тема:
                            тема = тема_из_протокола(protocol_md)
                        if not тема:
                            from .topics import тема_встречи
                            тема = (тема_встречи(self.s, meeting) or "").strip()
                        if тема:
                            # 01.12.2026, слово владелицы: название — по содержанию протокола; дата стоит
                            # отдельной колонкой (канон 09.11.2026: «в метке — только фраза»).
                            self.s.update("meetings", meeting_id, label=тема)
                except Exception as exc:  # noqa: BLE001 — название не отменяет собранный протокол
                    self.step_failed(project_id, meeting_id, "Название из протокола", exc)
                # 23.12.2026 (слово владелицы): две РАЗНЫЕ встречи одного дня с одинаковым названием — различаем
                # коротким подзаголовком из содержания (один вызов; label сохраняется и при пересборке не пересчитывается).
                # Нет подзаголовка — при известном времени начала добавим его (start_time из имени/метаданных).
                try:
                    from .nazvanie_vstrechi import для_показа
                    m_now = self.s.get("meetings", meeting_id) or {}
                    моё = (для_показа(m_now.get("label")) or "").strip()
                    if моё and (m_now.get("file_name") or "").strip():
                        другие = self.s.q(
                            "SELECT id, label FROM meetings WHERE project_id=? AND date=? AND id<>? AND deleted_at IS NULL",
                            (project_id, m_now.get("date"), meeting_id))
                        if any((для_показа(r.get("label")) or "").strip() == моё for r in другие):
                            подзаголовок = ""
                            try:
                                s2, u2 = self.pb.подзаголовок_встречи(protocol_md)
                                о2 = self._call(self.gen, budget, "название", s2, u2, meeting_id)
                                сырое2 = о2.get("subtitle") if isinstance(о2, dict) else ""
                                подзаголовок = re.sub(r"\s+", " ", str(сырое2 or "")).strip(' .,:;—-\"«»')
                                if (len(подзаголовок) > 60 or len(подзаголовок.split()) > 6
                                        or not re.search(r"[^\W\d_]{3}", подзаголовок)):
                                    подзаголовок = ""
                            except Exception:  # noqa: BLE001 — подзаголовок не отменяет протокол
                                подзаголовок = ""
                            новая = ""
                            if подзаголовок:
                                новая = f"{моё} — {подзаголовок}"
                            elif m_now.get("start_time"):
                                новая = f"{моё} · {m_now.get('start_time')}"
                            if новая and новая != (m_now.get("label") or ""):
                                self.s.update("meetings", meeting_id, label=новая)
                except Exception as exc:  # noqa: BLE001 — различение не отменяет собранный протокол
                    self.step_failed(project_id, meeting_id, "Подзаголовок встречи", exc)
                # Договорённости и решения из реестра могут не попасть в текст молча (рекомендация Планёрки 09.11.2026):
                # считаем N в реестре и M в документе; N>0 при M=0 — карточка, а не тишина
                try:
                    self._edinicy_v_protokole(project_id, meeting_id, protocol_md)
                except Exception as exc:  # noqa: BLE001 — проверка не отменяет собранный протокол
                    self.step_failed(project_id, meeting_id, "Единицы в протоколе", exc)
                if потеряно:
                    ещё_не_сохранена = self.s.q(
                        "SELECT COUNT(*) AS n FROM protocol_versions WHERE meeting_id=?", (meeting_id,))[0]["n"] + 1
                    self.cards.open(project_id, "technical", protokol_poteri.заголовок(len(потеряно)),
                                    protokol_poteri.данные(потеряно, ещё_не_сохранена, вернулось), meeting_id)
                # Значимые факты (E5, 25.11.2026; близнец Планёрки `fakty_protokola`): суммы, проценты оплаты и
                # количества из источника против протокола. Потерянные — карточкой «Разбора» (fact_loss) и строкой в
                # примечании сборки; текст протокола не меняется. Сбой сверки сохранение не роняет (как паспорт протокола).
                источник_фактов = source.text + ("\n" + notes_text if notes_text else "")
                try:
                    from . import fakty_protokola
                    потерянные_факты = fakty_protokola.потерянные(источник_фактов, protocol_md)
                    if потерянные_факты:
                        показы = [ф["показ"] for ф in потерянные_факты]
                        rep.fact_loss = показы[:20]
                        self.cards.open(project_id, "fact_loss",
                                        f"Протокол встречи {meeting.get('date') or ''}: не вошли факты — {len(потерянные_факты)}",
                                        {"потеряно": len(потерянные_факты),
                                         "факты": [{"показ": ф["показ"], "вид": ф["вид"], "строка": ф["строка"][:300]}
                                                   for ф in потерянные_факты][:20]}, meeting_id)
                        строка_фактов = "неполный протокол: не вошли факты: " + ", ".join(показы)[:180]
                        _примечание = "; ".join(x for x in (_примечание, строка_фактов) if x)
                        self.s.update("meetings", meeting_id, build_note=_примечание)
                except Exception as exc:  # noqa: BLE001 — сверка фактов не должна ронять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Сверка фактов", exc)
                # Факты без опоры (P1-2, 04.12.2026; зеркало Планёрки `fakty_protokola.карточки`): число/сумма
                # протокола, которых нет ни в источнике, ни в прежних протоколах. Прежде MF проверял только
                # потерю фактов, а «лишние» проходили молча — это и есть фабрикация. Карточка + строка в build_note.
                try:
                    from . import fakty_protokola
                    источник_опоры = source.text + ("\n" + notes_text if notes_text else "")
                    лишние_факты = fakty_protokola.без_опоры(protocol_md, источник_опоры)
                    # Факт из прежнего протокола — перенос, а не фабрикация (правило 6, сверка 27.11): в ПЛ
                    # такие помечаются отдельно; в MF карточку не заводим, чтобы не заваливать «Разбор»
                    # перенесёнными сроками/суммами.
                    прежние_ключи, прежние_числа = set(), set()
                    try:
                        for ряд in self.s.q(
                                "SELECT p.protocol_md FROM protocol_versions p JOIN meetings m ON m.id=p.meeting_id "
                                "WHERE m.project_id=? AND m.date<? ORDER BY m.date DESC, p.version DESC LIMIT 5",
                                (project_id, meeting.get("date"))):
                            прежний = ряд["protocol_md"] or ""
                            прежние_ключи |= {ф["ключ"] for ф in fakty_protokola.факты(прежний)}
                            прежние_числа |= fakty_protokola._числа_источника(прежний)
                    except Exception:  # noqa: BLE001 — без прежних протоколов проверка тоже работает
                        pass
                    лишние_факты = [ф for ф in лишние_факты
                                    if not (ф["ключ"] in прежние_ключи or ф.get("основа") in прежние_числа)]
                    if лишние_факты:
                        показы = [ф["показ"] for ф in лишние_факты]
                        self.cards.open(project_id, "fact_no_source",
                                        f"Протокол встречи {meeting.get('date') or ''}: факты без опоры — {len(лишние_факты)}",
                                        {"факты": [{"показ": ф["показ"], "вид": ф["вид"], "строка": ф["строка"][:300]}
                                                   for ф in лишние_факты][:20]}, meeting_id)
                        _примечание = "; ".join(x for x in (
                            _примечание, "факты без опоры в источнике: " + ", ".join(показы)[:180]) if x)
                        self.s.update("meetings", meeting_id, build_note=_примечание)
                except Exception as exc:  # noqa: BLE001 — проверка не должна ронять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Факты без опоры", exc)
                # Опора блоков (P1-2, 04.12.2026): у каждого содержательного абзаца — цитата/таймкод источника.
                # В документ пометки не идут: журнал data/logs/protocol_evidence.jsonl; блок без опоры и с
                # конкретикой (число/дата/имя) — карточкой. Сбой привязки сохранение не роняет.
                try:
                    from . import evidence_blokov
                    итог_опоры = evidence_blokov.привязать(protocol_md, источник_фактов)
                    evidence_blokov.записать(итог_опоры, evidence_blokov.журнал_путь(), meeting_id)
                    if итог_опоры["без_опоры"]:
                        for б in evidence_blokov.для_карточек(итог_опоры):
                            self.cards.open(project_id, "block_no_source",
                                            f"Протокол встречи {meeting.get('date') or ''}: блок без опоры в источнике",
                                            {"блок": б["блок"], "причина": б["причина"]}, meeting_id)
                        _примечание = "; ".join(x for x in (
                            _примечание, f"блоков без опоры в источнике: {итог_опоры['без_опоры']}") if x)
                    elif итог_опоры["блоков"]:
                        _примечание = "; ".join(x for x in (
                            _примечание, evidence_blokov.строка(итог_опоры)) if x)
                    self.s.update("meetings", meeting_id, build_note=_примечание)
                except Exception as exc:  # noqa: BLE001 — привязка опоры не должна ронять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Опора блоков", exc)
                # Покрытие тем (26.11.2026; близнец Планёрки E4): реестр тем источника (`reestr_tem`) против абзацев
                # протокола. Непокрытые ключевые темы (вес ≥ порога) — карточкой «Разбора» (verification_topic) и
                # строкой в примечании сборки; текст протокола не меняется. Сбой сверки сохранение не роняет.
                try:
                    from . import reestr_tem
                    проекты = self.s.q("SELECT name, aliases FROM projects WHERE deleted=0 AND archived=0")
                    aliases = {p["name"]: ", ".join(json.loads(p["aliases"] or "[]"))
                               for p in проекты if p["name"]}
                    источник_тем = source.text + ("\n" + notes_text if notes_text else "")
                    реестр = reestr_tem.темы(источник_тем, aliases)
                    pokr = reestr_tem.покрытие(реестр, protocol_md)
                    ключевые = [t for t in pokr["непокрытые"] if t.get("weight", 0) >= reestr_tem.ПОРОГ_ВЕСА]
                    if ключевые:
                        rep.topic_loss = [t.get("title") or "" for t in ключевые][:20]
                        self.cards.open(project_id, "verification_topic",
                                        f"Протокол встречи {meeting.get('date') or ''}: не покрыты темы — {len(ключевые)}",
                                        {"покрыто": pokr["покрыто"], "всего": pokr["всего"],
                                         "темы": [{"title": t.get("title"), "weight": t.get("weight", 0),
                                                   "цитата": (t.get("цитата") or "")[:300]} for t in ключевые][:20]},
                                        meeting_id)
                        строка_покрытия = (f"неполный протокол: не покрыты темы ({pokr['покрыто']} из {pokr['всего']}): "
                                           + ", ".join(t.get("title") or "" for t in ключевые))[:280]
                        _примечание = "; ".join(x for x in (_примечание, строка_покрытия) if x)
                        self.s.update("meetings", meeting_id, build_note=_примечание)
                except Exception as exc:  # noqa: BLE001 — контроль покрытия не должен ронять сохранённый протокол
                    self.step_failed(project_id, meeting_id, "Покрытие тем", exc)
                # Мягкие ворота по фактам/темам (26.11.2026): потеря факта или непокрытая ключевая тема — версия
                # «требует проверки». Сохранение НЕ блокируется (главное — без сброса): пометка в build_note и
                # timings версии (rep.requires_review), карточки заведены выше.
                if rep.fact_loss or rep.topic_loss:
                    rep.requires_review = True
                    if not (_примечание or "").startswith("требует проверки:"):
                        _примечание = ("требует проверки: " + (_примечание or ""))[:2000]
                        self.s.update("meetings", meeting_id, build_note=_примечание)
                # версия: прежняя остаётся в истории; модель — та, что написала текст (43, 47)
                wrote = budget.answered.get("protocol") or budget.answered.get("extract_tasks") or []
                if budget.answered.get("_external"):
                    # собран внешней моделью — строкой в системных сообщениях, в документе пометки нет (инструкция 14.10.26)
                    self.cards.open(project_id, "event", f"Протокол встречи {meeting.get('date') or ''} собран внешней моделью",
                                    {"points": sorted(set(budget.answered["_external"]))}, meeting_id)
                n = self.s.q("SELECT COUNT(*) AS n FROM protocol_versions WHERE meeting_id=?", (meeting_id,))[0]["n"]
                версия_id = self.s.insert("protocol_versions", meeting_id=meeting_id, version=n + 1,
                                         protocol_md=protocol_md, model=", ".join(dict.fromkeys(wrote)),
                                         built_at=built)
                # P2-3 MF (07.12.2026, зеркало ПЛ faa5aa04): карта тем рядом с версией — реестр смысловых
                # тем, block→theme с уверенностью и метрики покрытия. Нужна частичной перегенерации и Quick.
                # Сбой карты не отменяет сохранённый протокол: карточка шага и полная сборка остаются.
                try:
                    from . import peregen_tem as _переген
                    _переген.записать_снимок(self.s, meeting_id, n + 1, safe_source.text, protocol_md)
                except Exception as exc:  # noqa: BLE001 — карта не должна ронять сохранение
                    self.step_failed(project_id, meeting_id, "Карта тем версии", exc)
        except Exception as e:  # всё откатилось — реестр не наполовину
            rep.status, rep.detail = "error", f"Сбой при сохранении — изменения не применены ({type(e).__name__}: {e})."
            self.cards.open(project_id, "technical", "Сбой сохранения прогона",
                            {"error": f"{type(e).__name__}: {e}"}, meeting_id)
            return rep
        rep.tasks_added, rep.tasks_closed = len(added), closed
        if stopped is None and "ноль на шаге" in rep.tasks_by_steps:
            self.cards.open(project_id, "technical", "Сборка: задачи пропали между шагами",
                            {"detail": rep.tasks_by_steps}, meeting_id)
        rep.tasks_held = len(held) - doubt          # вне реестра: дубли и отсечённое; под вопросом — в реестре
        rep.tasks_doubt = doubt
        rep.closing_cards, rep.protocol_saved = len(closing_cards), True

        # 5. кодовые проверки после сохранения — то, что модель почти не ловит (письмо meeting-registry 18):
        # модельные находки и правка уже прошли ДО сохранения (17.11.2026), здесь только детерминированные проверки.
        # оценочное слово без опоры в записи, факт из эпизода другого проекта. Справка, не шлюз.
        full_source = source.text + ("\n" + notes_text if notes_text else "")
        rep.findings = [{"issue": f["note"], "quote": f["quote"], "source_line": f["source_line"],
                         "severity": "major", "by": "код", "kind": f["kind"]}
                        for f in run_code_checks(protocol_md, full_source)] + rep.findings
        # Нормализация находок (25.11.2026, как в Планёрке): тип, поле, severity по влиянию, сведение дублей.
        # Карточки получает только то, что меняет факт; остальное — справкой в timings версии.
        from . import normalizaciya_nahodok as нормализация
        _норм = нормализация.нормализовать([f for f in rep.findings if not f.get("исправлено")])
        rep.findings_norm = _норм
        self.s.update("meetings", meeting_id, review_notes=rep.findings)
        # каждая неприменённая существенная находка проверяющей модели — карточкой оператору; исправленные
        # правкой уже помечены и карточек не получают (17.11.2026). Протокол сохранён после правки
        # (решение владельца 03.10.26, письмо 38: в Планёрке находки 25.09 никуда не дошли)
        # и существенная находка кодовой проверки черновика — тоже карточка (письмо 40); мелкие — справкой
        for f in rep.findings:
            if f.get("исправлено"):          # правка по замечанию применена — карточка не нужна (17.11.2026)
                continue
            if f.get("by") != "код":
                continue                     # находки модели — ниже, по правилу «меняет факт»
            if str(f.get("severity", "")).lower() != "major":
                continue
            self.cards.open(project_id, "review_finding", f"Проверка кодом: {f['issue'][:150]}",
                            {"issue": f["issue"], "quote": f.get("quote", ""), "severity": "major",
                             "by": "проверка кодом", "source_line": f.get("source_line", "")}, meeting_id)
        # находки проверяющей модели — только по правилу «меняет факт» (задача B инструкции 25.11.2026)
        for н in _норм:
            if not нормализация.в_карточку(н):
                continue
            self.cards.open(project_id, "review_finding", f"Проверка: {н['issue'][:150]}",
                            {"issue": н["issue"], "quote": (н.get("quotes") or [""])[0],
                             "severity": н["severity"], "type": н["type"], "field": н["field"],
                             "by": "проверяющая модель"}, meeting_id)
        if rep.status == "ok" and limited:
            rep.status = "ok_limited"         # сохранено, но часть остановлена пределом — не «успешный» (01/8)
        self._журнал_итога(meeting_id, rep, budget, closing_mentioned)
        # Итог сборки — к версии протокола (правки ERP/Планёрки 03–06.11, п. 12): у каждой версии свой, чтобы
        # «почему так вышло» воспроизводилось. Пишется в конце: к этому месту итог уже сложился целиком.
        if версия_id is not None:
            from .build_queue import итог_в_json
            self.s.update("protocol_versions", версия_id,
                          timings=итог_в_json(getattr(rep, "__dict__", {})))   # всегда валидный JSON ≤ 20000
        return rep

    # ---------------------------------------------------------------- помощники
    def _due_card(self, project_id: int, meeting_id: int, task_id: int, g, proposed: str, mdate: str | None) -> None:
        """Карточка «срок под вопросом» — те же текст и поля, что в Планёрке (92498b5): задача заведена без срока,
        предложенный моделью срок — на решение. «Подтвердить» ставит его в задачу."""
        md = lenient_date(mdate)
        word = self.theme.get("vocabulary.meeting", "Встреча")
        when = f"{md:%d.%m.%y}" if md else ""
        iso = lenient_date(proposed)
        evidence = (f"{word} {when}. Модель предложила срок {proposed}, но рядом с поручением в записи он не прозвучал "
                    "— задача заведена без срока." + (f" Цитата: «{(g.quote or '')[:300]}»" if g.quote else ""))[:2000]
        self.cards.open(project_id, "due_unconfirmed", f"Срок под вопросом: {g.description[:100]}",
                        {"task_id": task_id, "field": "due_date", "current_value": None,
                         "proposed_value": iso.isoformat() if iso else None, "proposed_text": proposed,
                         "source": "due_unconfirmed", "confidence": "low", "evidence_quote": evidence,
                         "quote": g.quote}, meeting_id)

    @staticmethod
    def _window(lines: list[str], quote: str) -> str:
        """Цитата и соседние строки записи — где должен прозвучать срок.

        06.11.2026 (записка `86a7917`, п. 1б): место цитаты ищет `mesto_citaty._место` из ERP — дословно, затем по
        плотности основ. Раньше строка считалась найденной, только если целиком входила в цитату; строки записи —
        длинные абзацы, поэтому окно почти всегда оставалось одной цитатой, и сверка срока не работала.
        """
        return mesto_citaty.окно_цитаты(quote, "\n".join(lines), 1)

    @staticmethod
    def _closing_candidates(active: list[dict], lines: list[str], per_task: int = 4,
                            exclude: set[str] | None = None, skip: set[int] | None = None,
                            max_tasks: int = 60, stats: dict | None = None) -> list[dict]:
        """До 4 фраз на задачу по редким основам — модель видит 14-23 тыс.
        знаков вместо всей встречи (Планёрка closing_check). Строки постановки
        задач этой встречи кандидатами не бывают."""
        excl = {e for e in (exclude or set()) if e}
        line_stems = [set(stems(ln)) for ln in lines]
        freq: dict[str, int] = {}
        for st in line_stems:
            for w in st:
                freq[w] = freq.get(w, 0) + 1
        # 60 задач, ближе всего к сказанному на встрече, а не первые 60 по порядку; карточку «проверены первые 60»
        # убрали — оператору она ничего не давала (решение владельца 03.10.26, после прогона ERP)
        out = []
        for t in active:
            ts = {w for w in stems(t["description"]) if len(w) > 3}
            scored = []
            for i, st in enumerate(line_stems):
                if any(lines[i] in e for e in excl) or i in (skip or ()):
                    continue
                common = ts & st
                if len(common) >= 2:
                    scored.append((sum(1 / freq[w] for w in common), i))
            scored.sort(reverse=True)
            if scored:
                out.append({"task_ref": t["id"], "task": t["description"][:300], "_score": scored[0][0],
                            "phrases": [{"n": i, "text": lines[i][:400]} for _, i in scored[:per_task]]})
        out.sort(key=lambda c: -c["_score"])
        if stats is not None:
            stats["mentioned"] = len(out)            # сколько задач названо на встрече (письмо 42)
        for c in out:
            c.pop("_score")
        return out[:max_tasks]

    def _operativnye_po_sekretaryu(self, project_id: int, notes: list[dict]) -> dict:
        """Строка раздела «Оперативные задачи» протокола секретаря (заметки встречи) ставит пометку сама; ручное решение
        человека главнее (`tablica_zadach.отметить_по_секретарю`, как ERP 26.10.2026). Сбой разбора сохранение не роняет."""
        try:
            строки = [x for n in notes for x in tablica_zadach.строки_раздела_секретаря(n.get("text"))]

            def похожая(a: str, b: str) -> float:
                sa, sb = set(stems(_without_dates(a))), set(stems(_without_dates(b)))
                return max(coverage(sa, sb), coverage(sb, sa)) if sa and sb else 0.0
            return tablica_zadach.отметить_по_секретарю(self.s, строки, похожая=похожая, project_id=project_id)
        except Exception as exc:  # noqa: BLE001
            self.step_failed(project_id, None, "Пометка «оперативная» по протоколу секретаря", exc)
            return {}

    def _topic(self, meeting: dict) -> dict | None:
        """Тема планёрки встречи (как ERP 24.10.2026, перенос 27.10.2026): выключенная тема не действует."""
        from .topics import тема_встречи
        return тема_встречи(self.s, meeting)

    def _skeleton(self, meeting: dict) -> list[str]:
        """Разделы протокола: у темы со своей структурой — её разделы по порядку, иначе — разделы темы проекта."""
        tp = self._topic(meeting)
        try:
            secs = [s for s in json.loads((tp or {}).get("sections") or "[]") if str(s).strip()]
        except (TypeError, ValueError):
            secs = []
        from .topics import РАЗДЕЛ_ЗАДАЧ          # таблицу задач собирает программа, модель её не пишет (как ERP)
        secs = [str(s).strip() for s in secs if str(s).strip() != РАЗДЕЛ_ЗАДАЧ]
        return secs or list(self.theme["protocol_skeleton"])

    def _render_protocol(self, meeting: dict, sections: dict[str, str | None], added, closings, srcs,
                         removals=(), *, record: str | None = None, people=(), rep: RunReport | None = None,
                         base_kind: str = "transcript", participants: list[str] | None = None,
                         participants_note: str = "") -> str:
        """Документ для читателя — без системных пометок: модель, стенд, файлы, пределы и замечания
        уходят в карточки и журнал (правило владельца 13.10.26 для всех систем).

        С 27.10.2026 (перенос решений ERP 25–26.10.2026): каждое предложение разделов проверяется по записи
        (`tekst_po_zapisi`: без опоры, заглушки, утверждение из вопроса и повторы не пишутся; раздел без строк — не
        пишется), заглушка «Не обсуждалось» не ставится, длинные абзацы делятся (`korotkiy_protokol.разбить_длинные`);
        таблица задач — как у секретаря (`tablica_zadach`: семь колонок, «Поставленные на встрече» и «Оперативные
        задачи», горизонт двух встреч); снятые задачи в документ не идут (раздела «Снято по встрече» нет)."""
        th = self.theme
        date_s = meeting.get("date") or datetime.now().strftime("%Y-%m-%d")
        try:
            date_h = datetime.strptime(date_s, "%Y-%m-%d").strftime(th.get("formats.date", "%d.%m.%Y"))
        except ValueError:
            date_h = date_s
        tp = self._topic(meeting)
        # тема — в шапку протокола кодом: «# Протокол 01.10.2026. Стройка.» (как ERP, оформить_протокол).
        # Слово владелицы 09.11.2026: в документе заказчику темы в шапке нет — только «Протокол встречи» и дата,
        # поэтому тема `mf_protocol` выключает её флагом `protocol.title_with_topic: false`.
        с_темой = (tp and self.theme.get("protocol.title_with_topic", True))
        out = [f"# {th.word('protocol')} {date_h}" + (f". {tp['name'].strip().rstrip('.')}." if с_темой else ""), ""]
        if participants and people:
            # Последняя страховка: полное ФИО из «Команды» — каноническим видом; неоднозначное имя не выбрасываем,
            # а оставляем как услышано (слово владелицы 20.11.2026). «Говорящий N» и отделы сюда не попадают.
            from . import identity
            полные, _ = identity.имена_в_строю(participants, list(people))
            новые = self._с_услышанными(полные, self._услышанные(participants, list(people)))
            if новые:
                participants = новые
        участники_строкой: list[str] = []
        for sec in self._skeleton(meeting):
            if _раздел_участников(sec):
                # кодом и после проверки опоры (ФИО — не речь, проверять нечего); раздел участников — первым после шапки.
                # Имён «как услышано» здесь быть не может: либо ФИО из «Команды», либо честная строка-примечание.
                if participants:
                    участники_строкой = [f"## {sec}", ", ".join(participants) + ".", ""]
                elif participants_note:
                    участники_строкой = [f"## {sec}", f"{participants_note}.", ""]
                continue
            body = sections.get(sec, "")
            if body is None:              # не собран (предел, потолок ответа) — пусто, причина в карточке
                out += [f"## {sec}", ""]
                continue
            if not (body or "").strip():  # пусто — раздел не пишется: заглушка «Не обсуждалось» — системное слово
                continue
            out += [f"## {sec}", body.strip(), ""]
        head = "\n".join(out)
        if record is not None:
            head, отчёт = tekst_po_zapisi.очистить(head, record, people)
            if rep is not None:
                rep.text_check = tekst_po_zapisi.строка_хода(отчёт)
                rep.text_removed = list(отчёт.get("предложения") or [])
        head = korotkiy_protokol.разбить_длинные(head).rstrip("\n")
        if участники_строкой:
            строки_шапки = head.split("\n")
            head = "\n".join(строки_шапки[:2] + участники_строкой + строки_шапки[2:]).rstrip("\n")
        out = head.split("\n") + [""]
        откуда = "запись" if base_kind == SourceKind.TRANSCRIPT.value else "заметки"
        строки = tablica_zadach.строки_встречи(
            self.s, meeting,
            lambda t: due_text(t.get("due_date"), t.get("date_set"), t.get("due_kind")) or "", откуда,
            текст_записи=record if base_kind == SourceKind.TRANSCRIPT.value else None)
        out += tablica_zadach.раздел_задач(строки, колонки=tablica_zadach.колонки(self.theme))
        # 21.11.2026: раздел «Закрытые задачи» не пишем — выполненные после завершения в протоколе не показываем.
        return "\n".join(out).rstrip("\n") + "\n"
