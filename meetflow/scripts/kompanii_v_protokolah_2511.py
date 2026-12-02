# -*- coding: utf-8 -*-
"""Проверка всех протоколов MeetFlow: не попал ли в участники или в исполнители «упомянутый компанией».

Повод (владелица, 25.11.2026): во встрече 16.11 единственным участником и ответственным стал «Германович» —
в записи это водитель и транспортная компания, а не человек. Правило «упомянут как компания» есть в сборке
(`core/ispolnitel_strazh.упомянут_компанией`), но уже собранные протоколы и задачи им не перепроверяются.

Скрипт проверяет по факту: участников в «Участниках» протокола и активных исполнителей задач — по расшифровке
встречи. По умолчанию только показывает; `--fix` убирает такое имя из участников и снимает исполнителя (с записью
в историю задачи и карточкой), протокол не пересобирает.

Запуск:
    python scripts/kompanii_v_protokolah_2511.py                    # все встречи, только отчёт
    python scripts/kompanii_v_protokolah_2511.py --с 2026-11-17     # только после даты
    python scripts/kompanii_v_protokolah_2511.py --fix
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parents[1]                  # .../MeetFlow/meetflow
sys.path.insert(0, str(КОРЕНЬ))
from meetflow.core import ispolnitel_strazh as страж           # noqa: E402

БАЗА = КОРЕНЬ / "data" / "meetflow.db"
УЧАСТНИКИ = re.compile(r"##\s*Участники\s*\n(.+?)(?:\n\s*\n|\Z)", re.S)
СЛУЖЕБНЫЕ = {"участники", "предположительно", "и", "др", "ведущая", "ведущий"}


def _бд(только_чтение: bool) -> sqlite3.Connection:
    if только_чтение:
        return sqlite3.connect(f"file:{БАЗА}?mode=ro", uri=True)
    return sqlite3.connect(БАЗА)


def _расшифровка(б: sqlite3.Connection, встреча: int) -> str:
    строка = б.execute(
        "SELECT text FROM sources WHERE meeting_id=? AND kind='transcript' AND removed_at IS NULL "
        "ORDER BY id DESC LIMIT 1", (встреча,)).fetchone()
    return (строка[0] if строка else "") or ""


def _участники(протокол: str) -> list[str]:
    м = УЧАСТНИКИ.search(протокол or "")
    if not м:
        return []
    кусок = " ".join(м.group(1).split())
    имена = []
    for часть in re.split(r"[,;]", кусок):
        имя = часть.strip().strip(".")
        имя = re.sub(r"^(предположительно|возможно)\s+", "", имя, flags=re.I)
        if not имя or имя.lower() in СЛУЖЕБНЫЕ:
            continue
        имена.append(имя)
    return имена


def _фамилия(фио: str) -> str:
    слова = [с for с in re.split(r"\s+", фио.strip()) if с]
    return слова[0] if слова else ""


def main() -> int:
    ап = argparse.ArgumentParser()
    ап.add_argument("--с", dest="с_даты", default="")
    ап.add_argument("--fix", action="store_true")
    args = ап.parse_args()
    б = _бд(только_чтение=not args.fix)
    где = " AND date>=?" if args.с_даты else ""
    параметры = (args.с_даты,) if args.с_даты else ()
    встречи = б.execute(
        "SELECT id, date, label, protocol_md FROM meetings "
        "WHERE protocol_md IS NOT NULL AND deleted_at IS NULL" + где + " ORDER BY date, id",
        параметры).fetchall()
    найдено = 0
    for встреча, дата, метка, протокол in встречи:
        запись = _расшифровка(б, встреча)
        if not запись:
            continue
        for имя in _участники(протокол):
            if not страж.упомянут_компанией(запись, имя):
                continue
            найдено += 1
            print(f"[участник] встреча {встреча} ({дата}, {метка}): «{имя}» — по записи это компания/роль")
            if args.fix:
                строки = [с for с in протокол.splitlines() if имя not in с]
                б.execute("UPDATE meetings SET protocol_md=? WHERE id=?", ("\n".join(строки), встреча))
                б.commit()
        for задача, исполнитель, описание in б.execute(
                "SELECT id, assignee, description FROM tasks WHERE source_meeting_id=? AND status='active' "
                "AND assignee IS NOT NULL AND assignee<>''", (встреча,)).fetchall():
            if not страж.упомянут_компанией(запись, исполнитель):
                continue
            найдено += 1
            print(f"[исполнитель] встреча {встреча} ({дата}): задача {задача} — «{исполнитель}» "
                  f"компания/роль, не человек: {(описание or '')[:60]}")
            if args.fix:
                from meetflow.core.store import now as _сейчас  # noqa: WPS433
                б.execute("UPDATE tasks SET assignee=NULL, updated_at=? WHERE id=?", (_сейчас(), задача))
                б.execute("INSERT INTO task_history (task_id, text, created_at) VALUES (?,?,?)",
                          (задача, "исполнитель снят: в записи это название компании или роль", _сейчас()))
                б.commit()
    print(f"\nвсего встреч: {len(встречи)}; находок: {найдено}" + ("" if not args.fix else " (исправлено)"))
    б.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
