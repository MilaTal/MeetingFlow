# -*- coding: utf-8 -*-
"""Повтор по ИСТОЧНИКУ, а не проход моделью (05.12.2026, слово владелицы; зеркало ПЛ Н3/Н4 в MF).

Повод. По Н3/Н4 замер 03.12 показал потолок: из 68 пустых сроков полная цитата даёт 3, окно темы — 0;
Н4 добавляет 0. Владелица 05.12: «идём по варианту — нужен источник (диаризация/секретарь), не ещё
проход». Здесь источник и есть: запись с метками говорящих (диаризация) и таблица задач протокола
секретаря. Ни одного вызова модели — только чтение источников и сверка со справочниками.

Что делает (порядок старшинства источников):
1. **Секретарь** — строка таблицы задач того же протокола (ответственный, срок). Секретарь — эталон
   (решение владелицы 20.10.2026), поэтому его поля старше записи. Берётся только строка ЭТОЙ встречи:
   переносить старую строку секретаря на сегодняшнюю задачу нельзя — получится фантомный срок.
2. **Диаризация** — говорящий цитаты из записи с метками (`ispolnitel_strazh.говорящий_цитаты`). Имя
   заполняет `speaker`; если человек сам берёт работу («подготовлю», «запрошу») и он подтверждён в
   «Команде» и не ведущий — исполнитель ставится «предположительно» с карточкой (решение владелицы:
   не молча).
3. **Запись** — явная фраза срока в цитате («к пятнице», «до 15.12»), переводится в дату
   `deadline.resolve` от даты встречи. Только прозвучавшее; срок раньше встречи и «оценка» не ставятся.
4. **Тема/цитата** — проект, если в окне задачи назван ровно один проект справочника (Н2).

Зона ответственности проверяется кодом по «Команде» (`zone_check`): отдел/роль кандидата против текста
задачи. Совпала — основание сильнее; чужая зона — «предположительно» и карточка с причиной; не названа —
«предположительно» и карточка. Никакой тихой подстановки.

Границы:
* только активные задачи; заполняются только ПУСТЫЕ поля, заполненное не переписывается;
* карточка `assign_person` одна на задачу (повторный прогон не плодит карточки);
* `dry_run=True` по умолчанию: считает, но не пишет;
* выключатель `ISTOCHNIK_ZADACH` (по умолчанию выключен — это ручной/скриптовый проход, не сборка).

Скрипт замера/применения: `scripts/istochnik_zadach_mf_0512.py`. Прогон на КОПИИ базы; живую базу не
трогать.
"""
from __future__ import annotations

import json
import os
import re
from datetime import date

from . import deadline, ispolnitel_golosom as golos, ispolnitel_strazh as strazh, reestr_tem, zone_check
from .registry import CardQueue
from .types import Person

ПЕРЕМЕННАЯ = "ISTOCHNIK_ZADACH"
ИСТОЧНИК_КАРТОЧКИ = "istochnik_zadach"
ПУСТЫЕ = {"", "не назначен", "не указан", "—", "-", "нет", "не определён", "не определен"}
_МЕСТА_СПИКЕРА = re.compile(r"(?i)^(неизвестн|говорящ|спикер|участник|speaker|unknown|голос\s*\d)")
_СТРОКА_МЕТКИ = re.compile(r"^\s*(?:\[[^\]]*\]\s*)?([А-ЯЁA-Z][А-Яа-яЁёA-Za-z.\- ]{1,79}):\s*(.*)$", re.M)
# «Беру на себя» — только будущее/совершенное действие от первого лица. Голое «я» не годится: в длинной
# цитате «я вчера докладывал» — это рассказ, а не обязательство. Список — тот же, что у Н4, без `\bя\b`.
_САМ_ВОЗЬМУ = re.compile(
    r"\b(?:подготовлю|запрошу|сделаю|привезу|отправлю|соберу|проверю|уточню|согласую|направлю|"
    r"предоставлю|вышлю|получу|закрою|отгружу|приму|передам|сверю|обновлю|заполню|посчитаю|рассчитаю|"
    r"организую|проведу|напишу|позвоню|наберу|скажу|покажу|расскажу|свяжусь|договорюсь|разберусь|узнаю|"
    r"закажу|оплачу|верну|сдам|подниму|спущу|перенесу|поставлю|сниму|добавлю|уберу|поправлю|исправлю|"
    r"доделаю|начну|закончу|выясню|отвечу)\b", re.I)

# «до 15.12», «к 20.12.2026», «не позднее 5 декабря», «срок — 30.12». Голая дата без слова срока —
# не срок (правило 12.10.2026: дата в тексте может быть датой постановки или чужой датой).
_СРОК_АБС = re.compile(
    r"(?i)\b(?:до|к|ко|не\s+позднее|не\s+позже|срок\w*\s*[-—–:]?\s*(?:до)?)\s*"
    r"(\d{1,2}\s*[./]\s*\d{1,2}(?:\s*[./]\s*\d{2,4})?"
    r"|\d{1,2}\s+(?:январ|феврал|март|апрел|ма[яе]|июн|июл|август|сентябр|октябр|ноябр|декабр)\w*)"
)
# Фраза-кандидат для относительного срока: «к пятнице», «до конца недели», «через две недели», «завтра».
_СРОК_ОТНОС = re.compile(
    r"(?i)(?:\b(?:до|к|ко|не\s+позднее|не\s+позже|срок\w*)\b[^.;!?\n]{0,60}"
    r"|\b(?:завтра|послезавтра|через\s+[^.;!?\n]{1,40}))"
)


def включено() -> bool:
    return (os.environ.get(ПЕРЕМЕННАЯ) or "0").strip().lower() not in ("0", "false", "no", "off", "нет", "выкл")


def _пусто(значение) -> bool:
    return str(значение or "").strip().lower() in ПУСТЫЕ


def _спикер_пустой(значение) -> bool:
    текст = str(значение or "").strip()
    return not текст or bool(_МЕСТА_СПИКЕРА.match(текст))


def _поле(задача, имя: str, по_умолчанию=""):
    if isinstance(задача, dict):
        return задача.get(имя, по_умолчанию)
    return getattr(задача, имя, по_умолчанию)


def _описание(задача) -> str:
    return str(_поле(задача, "description", "") or "")


def _цитата(задача) -> str:
    return str(_поле(задача, "source_quote", "") or _поле(задача, "quote", "") or "")


def _тема(задача) -> str:
    return str(_поле(задача, "topic_text", "") or _поле(задача, "topic", "") or "")


def _спикер(задача) -> str:
    return str(_поле(задача, "speaker", "") or "")


def _исполнитель(задача) -> str:
    return str(_поле(задача, "assignee", "") or _поле(задача, "responsible", "") or "")


def _срок(задача):
    return _поле(задача, "due_date", None)


def _проект_id(задача):
    return _поле(задача, "project_id", None)


def _проект_text(задача) -> str:
    текст = str(_поле(задача, "project_text", "") or _поле(задача, "project", "") or "")
    return текст


def _под_вопросом(задача) -> str:
    return str(_поле(задача, "doubt_reason", "") or _поле(задача, "под_вопросом", "") or "")


def _норм(текст: str) -> str:
    return " ".join((текст or "").lower().replace("ё", "е").split())


def _значимые(текст: str) -> set[str]:
    return {w for w in re.findall(r"[А-Яа-яЁёA-Za-z]{4,}", _норм(текст))}


def _совпадение(а: str, б: str) -> float:
    """Доля значимых слов первой формулировки, прозвучавших во второй."""
    свои = _значимые(а)
    if not свои:
        return 0.0
    return len(свои & _значимые(б)) / len(свои)


def _основа(слово: str) -> str:
    return _норм(слово)[:5]


def _найти_по_фио(users: list, mention: str) -> Person | None:
    """Однозначный человек по ФИО/фамилии без тяжёлого нечёткого поиска `people.Team`.

    Источник (голос/секретарь) даёт имя, которое уже подтверждено; здесь нужна сверка со справочником,
    а не распознавание искажений. Совпали двое — None (карточка), не подстановка.
    """
    ключ = _норм(mention)
    if not ключ:
        return None
    точные = [u for u in users
              if _норм(_поле(u, "full_name", "")) == ключ
              or ключ in {_норм(x) for x in (_поле(u, "aliases", []) or [])}]
    if len(точные) == 1:
        return точные[0]
    слова = [w for w in re.findall(r"[А-Яа-яЁёA-Za-z\-]{2,}", ключ) if w not in ("из", "от")]
    if not слова:
        return None
    if len(слова) == 1:
        основа = _основа(слова[0])
        свои = [u for u in users
                if _основа((_поле(u, "full_name", "") or "").split()[0] if (_поле(u, "full_name", "") or "").split() else "")
                == основа]
        return свои[0] if len(свои) == 1 else None
    пары = {_основа(слова[0]), _основа(слова[1])}
    свои = []
    for u in users:
        части = (_поле(u, "full_name", "") or "").split()
        if len(части) < 2:
            continue
        if {_основа(части[0]), _основа(части[1])} == пары:
            свои.append(u)
    return свои[0] if len(свои) == 1 else None


def _человек(team, users: list, mention: str, *, context: str = "", description: str = "") -> Person | None:
    """Однозначный человек «Команды» по упоминанию; неоднозначное — None (карточка, не подстановка)."""
    mention = (mention or "").replace("предположительно ", "").strip()
    if not mention:
        return None
    return _найти_по_фио(users, mention)


def _сам_возьмёт(реплика: str) -> bool:
    """Говорящий сам берёт работу (первое лицо, будущее/совершенное действие из списка Н4)."""
    return bool(реплика and _САМ_ВОЗЬМУ.search(реплика))


def _адрес_кандидату(реплика: str, человек) -> bool:
    """В начале реплики звучит имя кандидата — к нему обращаются, а не он берёт работу."""
    начало = " ".join((реплика or "").strip().split())[:160].lower()
    if not начало:
        return False
    части = (_поле(человек, "full_name", "") or "").lower().split()
    if not части:
        return False
    if части[0] in начало:
        return True
    имя_отчество = " ".join(части[1:3]).strip()
    return bool(имя_отчество) and имя_отчество in начало


def _предложение_по_задаче(реплика: str, описание: str) -> str:
    """Предложение реплики с общим значимым словом формулировки (хотя бы одним); иначе пусто.

    Строже, чем «вся реплика»: в длинном сегменте говорящий может обещать совсем другое.
    """
    нужно = {w[:5] for w in _значимые(описание)}
    if not нужно or not реплика:
        return ""
    лучшее, счёт = "", 0
    for п in re.split(r"(?<=[.!?…])\s+", реплика):
        общих = len(нужно & {w[:5] for w in _значимые(п)})
        if not общих:
            continue
        # предложение с обещанием («подготовлю», «уточню») важнее простого совпадения слов
        вес = общих + (100 if _САМ_ВОЗЬМУ.search(п) else 0)
        if вес > счёт:
            лучшее, счёт = п.strip(), вес
    return лучшее


def _похоже_на_имя(имя: str) -> bool:
    """Метка — имя человека, а не «Говорящий 1-2»/«Спикер 1»/аккаунт ВКС."""
    имя = (имя or "").strip()
    return bool(имя) and not _МЕСТА_СПИКЕРА.match(имя) and bool(re.search(r"[А-Яа-яЁёA-Za-z]", имя))


def _подпись_и_реплика(цитата: str, запись: str) -> tuple[str, str]:
    """(ФИО, реплика) из записи; иначе — из единственной метки в самой цитате. Иначе ("", "").

    Формат записи MF — «[чч:мм:сс] ФИО: текст» (не tab-выгрузка, под которую сделан
    `ispolnitel_strazh.говорящий_цитаты`), поэтому строку разбирает `ispolnitel_golosom.разобрать_строку`.
    """
    цитата = цитата or ""
    if not цитата.strip():
        return "", ""
    if запись:
        место = strazh._место(" ".join(цитата.split()), запись)
        if место is not None:
            строки = запись.splitlines()
            лучшая, счёт = None, -1
            for k in range(место[0], min(место[1] + 1, len(строки))):
                разобрано = golos.разобрать_строку(строки[k])
                if not разобрано:
                    continue
                общих = len(_значимые(цитата) & _значимые(разобрано[1]))
                if общих > счёт:
                    лучшая, счёт = разобрано, общих
            if лучшая and _похоже_на_имя(лучшая[0]) and strazh.подпись_голосом(лучшая[0]):
                return лучшая[0].strip(), лучшая[1]
    метки = _СТРОКА_МЕТКИ.findall(цитата)
    if len(метки) != 1:
        return "", ""       # несколько говорящих в цитате — не ставим исполнителя по чужой реплике
    имя, реплика = (x.strip() for x in метки[0])
    if not _похоже_на_имя(имя) or not strazh.подпись_голосом(имя):
        return "", ""
    return имя, реплика


def _ведущий(имя: str, leaders: set[str] | None) -> bool:
    """Ведущий встречи — по полному ФИО или по фамилии и имени (в записи метка часто короче)."""
    слова = _значимые(имя)
    if not слова:
        return False
    for лидер in leaders or set():
        if not лидер:
            continue
        if _норм(лидер) == _норм(имя):
            return True
        части = _значимые(лидер)
        if len(слова) == 1 and слова <= части:
            return True
        if len(слова) >= 2 and len(слова & части) >= 2:
            return True
    return False


def срок_из_цитаты(цитата: str, meeting_date: date | None) -> deadline.Deadline | None:
    """Явный срок из цитаты: относительная фраза Н3 или абсолютная дата со словом срока. Иначе None."""
    if meeting_date is None or not (цитата or "").strip():
        return None
    найдено: list[tuple[int, str]] = []
    for m in _СРОК_АБС.finditer(цитата):
        найдено.append((m.start(), " ".join((m.group(0) or "").split())))
    for m in _СРОК_ОТНОС.finditer(цитата):
        найдено.append((m.start(), " ".join((m.group(0) or "").split())))
    видели: set[str] = set()
    for _поз, фраза in sorted(найдено, key=lambda x: x[0]):
        ключ = _норм(фраза)
        if not фраза or ключ in видели:
            continue
        видели.add(ключ)
        d = deadline.resolve(фраза, meeting_date)
        if (d.due is not None and d.due >= meeting_date
                and d.kind not in (deadline.BEFORE_MEETING, deadline.ESTIMATE)):
            return d
    return None


def _поставить_исполнителя(задача, person, *, предположительно: bool = True) -> None:
    фио = _поле(person, "full_name", "") or ""
    текст = ("предположительно " + фио) if предположительно else фио
    if isinstance(задача, dict):
        задача["assignee"] = текст
        if предположительно:
            задача["исполнитель_предположительно"] = True
            if not str(задача.get("doubt_reason") or "").strip():
                задача["doubt_reason"] = ("исполнитель предположительно: по голосу цитаты (диаризация) — "
                                          "подтвердить или снять")
        return
    задача.assignee = текст[:300]
    if предположительно and not str(getattr(задача, "doubt_reason", "") or "").strip():
        задача.doubt_reason = ("исполнитель предположительно: по голосу цитаты (диаризация) — "
                               "подтвердить или снять")


def _поставить_срок(задача, d) -> None:
    if d.due is None:
        return
    if isinstance(задача, dict):
        задача["due_date"] = d.due.strftime("%d.%m.%Y")
        задача["due_kind"] = d.kind
        return
    задача.due_date = d.due.strftime("%d.%m.%Y")
    задача.due_kind = d.kind


def _поставить_проект(задача, проект) -> None:
    if isinstance(задача, dict):
        задача["project_id"] = _поле(проект, "id", None)
        задача["project_text"] = _поле(проект, "name", "") or ""
        return
    задача.project_id = _поле(проект, "id", None)
    задача.project_text = _поле(проект, "name", "") or ""


def _текст_записи(store, meeting_id: int) -> str:
    """Расшифровки встречи (действующие), склеенные в одну запись."""
    rows = store.q("SELECT text FROM sources WHERE meeting_id=? AND kind IN ('transcript','recording') "
                   "AND coalesce(removed_at,'')='' AND length(coalesce(text,''))>0 ORDER BY id", (meeting_id,))
    return "\n".join(str(r["text"] or "") for r in rows)


def _секретарь_тексты(store, meeting: dict) -> list[str]:
    """Протокол встречи и текстовые заметки секретаря (в MF протокол — `meetings.protocol_md`)."""
    куски: list[str] = []
    протокол = str(meeting.get("protocol_md") or "")
    if протокол.strip():
        куски.append(протокол)
    for r in store.q("SELECT text FROM sources WHERE meeting_id=? AND kind IN ('protocol','notes') "
                     "AND coalesce(removed_at,'')='' AND length(coalesce(text,''))>0 ORDER BY id",
                     (meeting.get("id"),)):
        if str(r["text"] or "").strip():
            куски.append(str(r["text"]))
    return куски


def строки_секретаря_из_текста(text: str) -> list[dict]:
    """Строки таблиц задач: колонки по заголовку («Задача», «Ответственный», «Срок»).

    Таблица без строки-раздела читается: заголовок сам задаёт таблицу (правка ПЛ 05.12.2026). Строка без
    номера (ячеек на одну меньше заголовка) сдвигается на одну.
    """
    rows: list[dict] = []
    колонки: dict[str, int] | None = None
    длина_заголовка = 0
    for line in (text or "").splitlines():
        s = line.strip()
        if "|" not in s:
            колонки = None
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        low = [c.lower() for c in cells]
        if any("задач" in c and len(c) <= 30 for c in low) and any("ответствен" in c and len(c) <= 30 for c in low):
            колонки = {}
            длина_заголовка = len(cells)
            for i, c in enumerate(low):
                if "задач" in c and len(c) <= 30 and "task" not in колонки:
                    колонки["task"] = i
                elif "ответствен" in c and len(c) <= 30 and "resp" not in колонки:
                    колонки["resp"] = i
                elif c.startswith("срок") and "постанов" not in c and "due" not in колонки:
                    колонки["due"] = i
            continue
        if колонки is None:
            continue
        if all(c and set(c) <= {"-", ":", " "} for c in cells):
            continue
        if "task" not in колонки or "resp" not in колонки:
            continue
        if len(cells) < длина_заголовка and (len(cells) == длина_заголовка - 1):
            # пропущен «№»: первая ячейка — задача, а не номер
            if not (cells and cells[0].isdigit()):
                cells = [""] + cells
        if len(cells) < длина_заголовка:
            continue
        задача = cells[колонки["task"]] if колонки["task"] < len(cells) else ""
        ответственный = cells[колонки["resp"]] if колонки["resp"] < len(cells) else ""
        срок = cells[колонки["due"]] if "due" in колонки and колонки["due"] < len(cells) else ""
        if задача.strip():
            rows.append({"description": задача.strip(), "responsible": ответственный.strip(),
                         "due_date": срок.strip()})
    return rows


def строки_секретаря(store, meeting: dict) -> list[dict]:
    """Все строки таблиц задач этой встречи (протокол/заметки секретаря)."""
    rows: list[dict] = []
    for текст in _секретарь_тексты(store, meeting):
        rows.extend(строки_секретаря_из_текста(текст))
    return rows


def _лучшая_строка_секретаря(описание: str, строки: list[dict]) -> dict | None:
    """Строка таблицы, совпадающая с задачей по смыслу; только уверенное совпадение (≥0,6)."""
    if not описание or not строки:
        return None
    лучшая, покрытие = None, 0.0
    for строка in строки:
        if not str(строка.get("description") or "").strip():
            continue
        score = _совпадение(описание, строка["description"])
        if score >= 0.6 and score > покрытие:
            лучшая, покрытие = строка, score
    return лучшая


def _проекты_в_тексте(text: str, проекты: list) -> list:
    """Проекты, названные в тексте (название или объявленный вариант), без догадок по похожести."""
    найдены: list = []
    н = _норм(text)
    for p in проекты or []:
        имя = str(_поле(p, "name", "") or "")
        варианты = _поле(p, "aliases", "") or ""
        if isinstance(варианты, (list, tuple)):
            варианты = "; ".join(str(x) for x in варианты if x)
        elif isinstance(варианты, str) and варианты.strip().startswith("["):
            try:
                варианты = "; ".join(str(x) for x in json.loads(варианты) if x)
            except (TypeError, ValueError):
                pass
        if имя and reestr_tem._проект_в_строке(н, имя, str(варианты)):
            найдены.append(p)
    return найдены


def _адрес_в_цитате(цитата: str, человек) -> bool:
    """В самой цитате к кандидату обращаются: «Попков, подготовь…» (метка говорящего снята)."""
    без_метки = _СТРОКА_МЕТКИ.sub("", цитата or "", count=1)
    return _адрес_кандидату(без_метки, человек)


def _дата_встречи(meeting: dict | None) -> date | None:
    if not meeting:
        return None
    try:
        return date.fromisoformat(str(meeting.get("date") or "")[:10])
    except ValueError:
        return None


def дополнить_задачу(задача, *, тексты_речи: str = "", строки_секретаря: list[dict] | None = None,
                     users: list, проекты: list, meeting_date: date | None = None, leaders=None,
                     проект_объект=None, имена_проектов: set[str] | None = None,
                     team=None, project_from_topic: bool = True) -> dict:
    """Дополняет одну задачу из источников. Возвращает {изменения, карточка, зона, спикер, секретарь}.

    Меняет задачу на месте (dict или объект); в базу не пишет. Карточка — словарём для вызывающего.
    """
    итог = {"изменения": [], "карточка": None, "зона": None, "спикер": "", "секретарь": False}
    описание = _описание(задача)
    цитата = _цитата(задача)
    тема = _тема(задача)
    дата = meeting_date

    # 1. Секретарь — старший источник: срок и ответственный из строки этой же встречи.
    строка = _лучшая_строка_секретаря(описание, строки_секретаря or [])
    if строка is not None:
        итог["секретарь"] = True
        if _пусто(_срок(задача)) and строка.get("due_date") and дата is not None:
            d = deadline.resolve(str(строка["due_date"]), дата)
            if (d.due is not None and d.due >= дата
                    and d.kind not in (deadline.BEFORE_MEETING, deadline.ESTIMATE)):
                _поставить_срок(задача, d)
                итог["изменения"].append("срок_секретарь")
        if _пусто(_исполнитель(задача)) and строка.get("responsible"):
            человек = _человек(team, users, str(строка["responsible"]), context=f"{цитата} {тема}",
                               description=описание)
            if человек is not None:
                _поставить_исполнителя(задача, человек, предположительно=False)
                итог["изменения"].append("исполнитель_секретарь")

    # 2. Говорящий цитаты (диаризация). Пустая метка или «Неизвестный участник» — не имя.
    if _спикер_пустой(_спикер(задача)) and цитата.strip():
        имя, _реплика = _подпись_и_реплика(цитата, тексты_речи)
        if имя:
            метка = имя
            if isinstance(задача, dict):
                задача["speaker"] = метка[:200]
            else:
                задача.speaker = метка[:200]
            итог["спикер"] = метка
            итог["изменения"].append("говорящий")

    # 3. Срок из цитаты (Н3) — если секретарь срока не дал. Только прозвучавшее, без фантомов.
    if _пусто(_срок(задача)) and цитата.strip() and дата is not None:
        d = срок_из_цитаты(цитата, дата)
        if d is not None:
            _поставить_срок(задача, d)
            итог["изменения"].append("срок")

    # 4. Исполнитель из говорящего: только self-obligation, подтверждённый, не ведущий, не под вопросом.
    if _пусто(_исполнитель(задача)) and not _под_вопросом(задача) and цитата.strip():
        говорящий = _спикер(задача).replace("предположительно ", "").strip()
        if говорящий and not _ведущий(говорящий, leaders):
            человек = _человек(team, users, говорящий, context=f"{цитата} {тема}", description=описание)
            if человек is not None:
                _имя_ист, реплика = _подпись_и_реплика(цитата, тексты_речи)
                # «Беру на себя» проверяем в предложении реплики, ближайшем к формулировке задачи, а не во
                # всей длинной реплике: в ней говорящий может обещать совсем другое («поставлю перегородки»).
                предложение = _предложение_по_задаче(реплика, описание) if реплика else ""
                if (предложение and _сам_возьмёт(предложение)
                        and not _адрес_кандидату(предложение, человек)
                        and not _адрес_в_цитате(цитата, человек)):
                    зона = zone_check.проверить(человек, f"{описание} {тема} {цитата}", users,
                                                проект=проект_объект, имена_проектов=имена_проектов)
                    итог["зона"] = зона
                    _поставить_исполнителя(задача, человек)
                    if зона["status"] == "mismatch":
                        причина = ("исполнитель предположительно: по голосу, но зона не совпала — "
                                   + зона["reason"] + "; подтвердить или снять")[:500]
                        if isinstance(задача, dict):
                            задача["doubt_reason"] = причина
                        else:
                            задача.doubt_reason = причина
                    итог["изменения"].append("исполнитель")
                    итог["карточка"] = {
                        "field": "assignee",
                        "proposed_value": _поле(человек, "full_name", ""),
                        "person_id": _поле(человек, "id", None),
                        "confidence": "medium",
                        "evidence_quote": (
                            f"Исполнитель поставлен по голосу цитаты (диаризация): {говорящий}. "
                            f"Зона: {зона['status']} — {зона['reason']}. "
                            f"Цитата: «{цитата[:300]}»"
                        )[:2000],
                    }

    # 5. Проект — ровно одно название в окне задачи (Н2). Не догадка по похожести.
    if _пусто(_проект_id(задача)):
        части = [описание, цитата[:300]]
        if project_from_topic:
            части.insert(1, тема)
        найдены = _проекты_в_тексте(" ".join(x for x in части if x), проекты or [])
        if len(найдены) == 1:
            _поставить_проект(задача, найдены[0])
            итог["изменения"].append("проект")

    return итог


def _карточка_уже_есть(store, task_id: int) -> bool:
    for row in store.q("SELECT payload FROM cards WHERE kind='assign_person' AND status='open'"):
        try:
            if int(json.loads(row["payload"] or "{}").get("task_id") or 0) == int(task_id):
                return True
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    return False


def _люди(store) -> list[Person]:
    out: list[Person] = []
    видели: set[tuple[str, tuple[str, ...]]] = set()
    for row in store.q("SELECT id, full_name, role, department, aliases, external, confirmed, organization "
                       "FROM people WHERE confirmed=1 ORDER BY id"):
        try:
            aliases = json.loads(row["aliases"] or "[]")
        except (TypeError, ValueError):
            aliases = []
        ключ = (_норм(row["full_name"] or ""), tuple(sorted(_норм(str(x)) for x in aliases)))
        if ключ in видели:
            continue          # «Команда» хранит человека в нескольких проектах — для сверки это один человек
        видели.add(ключ)
        out.append(Person(full_name=row["full_name"] or "", role=row["role"] or "",
                          department=row["department"] or "", aliases=[str(x) for x in aliases],
                          external=bool(row["external"]), confirmed=True, id=row["id"],
                          organization=row["organization"] or ""))
    return out


def _проекты(store) -> list[dict]:
    return store.q("SELECT id, name, aliases FROM projects WHERE deleted=0 AND active=1 ORDER BY id")


def применить_к_реестру(store, *, meeting_id: int | None = None, dry_run: bool = True,
                        limit: int | None = None, project_from_topic: bool = True) -> dict:
    """Проход по активным задачам: заполнить пустые поля из источников. В базу пишет только при dry_run=False."""
    запрос = "SELECT * FROM tasks WHERE status='active'"
    args: tuple = ()
    if meeting_id is not None:
        запрос += " AND source_meeting_id=?"
        args = (meeting_id,)
    запрос += " ORDER BY id" + (" LIMIT ?" if limit else "")
    if limit:
        args += (limit,)
    задачи = store.q(запрос, args)
    users = _люди(store)
    team = None
    проекты = _проекты(store)
    имена_проектов = zone_check.основы_проектов(проекты)
    кэш_речи: dict[int, str] = {}
    кэш_секретаря: dict[int, list[dict]] = {}
    кэш_встречи: dict[int, dict | None] = {}
    лидеры: dict[int, set[str]] = {}
    учтено_секретаря: set[int] = set()
    стат = {
        "задач": len(задачи), "пусто_исполнитель": 0, "пусто_срок": 0, "пусто_проект": 0,
        "заполнено_исполнитель": 0, "заполнено_срок": 0, "заполнено_проект": 0,
        "заполнено_говорящий": 0, "секретарь_строк": 0, "секретарь_встреч": 0,
        "секретарь_заполнено": 0, "карточек": 0, "зон_совпало": 0, "зон_чужих": 0,
        "зон_неизвестно": 0, "пропущено_без_встречи": 0, "изменено_задач": 0,
    }
    for задача in задачи:
        mid = _поле(задача, "source_meeting_id", None)
        if not mid:
            стат["пропущено_без_встречи"] += 1
            continue
        if mid not in кэш_встречи:
            кэш_встречи[mid] = store.get("meetings", int(mid))
        встреча = кэш_встречи[mid]
        if встреча is None:
            стат["пропущено_без_встречи"] += 1
            continue
        if _пусто(_исполнитель(задача)):
            стат["пусто_исполнитель"] += 1
        if _пусто(_срок(задача)):
            стат["пусто_срок"] += 1
        if _пусто(_проект_id(задача)):
            стат["пусто_проект"] += 1
        if mid not in кэш_речи:
            кэш_речи[mid] = _текст_записи(store, int(mid))
            кэш_секретаря[mid] = строки_секретаря(store, встреча)
            лидер = str(встреча.get("leader") or "").strip()
            лидеры[mid] = {лидер} if лидер else set()
        проект_объект = store.get("projects", int(_проект_id(задача))) if _проект_id(задача) else None
        итог = дополнить_задачу(
            задача, тексты_речи=кэш_речи[mid], строки_секретаря=кэш_секретаря[mid], users=users,
            проекты=проекты, meeting_date=_дата_встречи(встреча), leaders=лидеры[mid],
            проект_объект=проект_объект, имена_проектов=имена_проектов, team=team,
            project_from_topic=project_from_topic,
        )
        if mid not in учтено_секретаря:
            стат["секретарь_строк"] += len(кэш_секретаря[mid])
            if кэш_секретаря[mid]:
                стат["секретарь_встреч"] += 1
            учтено_секретаря.add(mid)
        if not итог["изменения"]:
            continue
        стат["изменено_задач"] += 1
        for изменение in итог["изменения"]:
            if изменение in ("исполнитель", "исполнитель_секретарь"):
                стат["заполнено_исполнитель"] += 1
                if изменение != "исполнитель":
                    стат["секретарь_заполнено"] += 1
            elif изменение in ("срок", "срок_секретарь"):
                стат["заполнено_срок"] += 1
                if изменение == "срок_секретарь":
                    стат["секретарь_заполнено"] += 1
            elif изменение == "проект":
                стат["заполнено_проект"] += 1
            elif изменение == "говорящий":
                стат["заполнено_говорящий"] += 1
        зона = итог.get("зона") or {}
        if зона.get("status") == "match":
            стат["зон_совпало"] += 1
        elif зона.get("status") == "mismatch":
            стат["зон_чужих"] += 1
        elif зона.get("status") == "unknown":
            стат["зон_неизвестно"] += 1
        if not dry_run:
            поля = {k: задача.get(k) for k in ("assignee", "due_date", "due_kind", "project_id",
                                               "project_text", "speaker", "doubt_reason")
                    if задача.get(k) is not None}
            store.update("tasks", int(задача["id"]), **поля)
            карточка = итог.get("карточка")
            if карточка and not _карточка_уже_есть(store, int(задача["id"])):
                CardQueue(store).open(
                    int(_поле(задача, "project_id", 0) or 0), "assign_person",
                    f"Кто исполнитель (источник): {_описание(задача)[:100]}",
                    {"task_id": int(задача["id"]), "description": _описание(задача),
                     "quote": _цитата(задача)[:2000], "proposed": карточка["proposed_value"],
                     "source": ИСТОЧНИК_КАРТОЧКИ, "reason": итог["зона"]["reason"] if итог.get("зона") else "",
                     "candidates": [{"id": карточка.get("person_id"), "name": карточка["proposed_value"],
                                     "hints": []}]},
                    int(mid))
                стат["карточек"] += 1
        elif итог.get("карточка"):
            стат["карточек"] += 1
    return стат


def отчёт_по_базе(store, *, meeting_id: int | None = None) -> dict:
    """Заполняемость активных задач по единому определению (для замера до/после)."""
    запрос = "SELECT * FROM tasks WHERE status='active'"
    args: tuple = ()
    if meeting_id is not None:
        запрос += " AND source_meeting_id=?"
        args = (meeting_id,)
    задачи = store.q(запрос, args)
    всего = len(задачи)
    пусто_исп = sum(1 for t in задачи if _пусто(_исполнитель(t)))
    пусто_срок = sum(1 for t in задачи if _пусто(_срок(t)))
    пусто_проект = sum(1 for t in задачи if _пусто(_проект_id(t)))
    предположительно = sum(1 for t in задачи if "предположительно" in _исполнитель(t).lower())
    слабых_все_три = sum(1 for t in задачи if _пусто(_исполнитель(t)) and _пусто(_срок(t)) and _пусто(_проект_id(t)))
    слабых_два = sum(1 for t in задачи
                     if sum((_пусто(_исполнитель(t)), _пусто(_срок(t)), _пусто(_проект_id(t)))) >= 2)
    return {
        "всего": всего,
        "исполнитель": всего - пусто_исп,
        "исполнитель_доля": round((всего - пусто_исп) / всего, 4) if всего else 0.0,
        "срок": всего - пусто_срок,
        "срок_доля": round((всего - пусто_срок) / всего, 4) if всего else 0.0,
        "проект": всего - пусто_проект,
        "проект_доля": round((всего - пусто_проект) / всего, 4) if всего else 0.0,
        "пусто_исполнитель": пусто_исп,
        "слабых_без_исполнителя": пусто_исп,
        "пусто_срок": пусто_срок,
        "пусто_проект": пусто_проект,
        "предположительно": предположительно,
        "слабых_все_три": слабых_все_три,
        "слабых_два_из_трёх": слабых_два,
    }
