# -*- coding: utf-8 -*-
"""Замер и применение «источника задачи» в MF на копии базы (05.12.2026, зеркало ПЛ).

Запуск (по умолчанию только чтение и расчёт, база не меняется):
    python scripts/istochnik_zadach_mf_0512.py --db <копия meetflow.db>

Применить на КОПИИ (живую базу скрипт не трогает):
    python scripts/istochnik_zadach_mf_0512.py --db <копия meetflow.db> --apply

Сделать копию и применить одной командой:
    python scripts/istochnik_zadach_mf_0512.py --copy-to <новая копия meetflow.db> --apply

Правила безопасности:
* по умолчанию dry-run: считает заполнения, но не пишет;
* `--apply` отказывается работать с боевой `meetflow/data/meetflow.db`, пока не указан `--allow-live`;
* никаких вызовов модели: только чтение источников и справочников.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parent.parent
БОЕВЫЕ = {
    (КОРЕНЬ / "data" / "meetflow.db").resolve(),
    Path("P:/Technical/AI Projects/MeetFlow/meetflow/data/meetflow.db").resolve(),
}


def _uri(путь: Path, *, только_чтение: bool = True) -> str:
    """SQLite URI для диска и UNC. `file:///P:/…` для диска, `file:////SD2/…` для сетевой шары."""
    p = путь.resolve().as_posix()
    uri = ("file://" + p) if p.startswith("//") else ("file:///" + p)
    return uri + ("?mode=ro" if только_чтение else "")


def _копия(источник: Path, назначение: Path) -> None:
    """Согласованная копия SQLite (backup API читает и WAL, и основные страницы)."""
    назначение.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(_uri(источник), uri=True)
    dst = sqlite3.connect(назначение)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _json(значение) -> str:
    return json.dumps(значение, ensure_ascii=False, indent=2, default=str)


def main() -> int:
    parser = argparse.ArgumentParser(description="Источник задачи MF: замер и применение на копии базы")
    parser.add_argument("--db", help="путь к базе (по умолчанию боевая — только чтение)")
    parser.add_argument("--copy-to", help="сделать согласованную копию и работать с ней")
    parser.add_argument("--meeting", type=int, help="только одна встреча (id)")
    parser.add_argument("--limit", type=int, help="не больше N активных задач")
    parser.add_argument("--apply", action="store_true", help="записать изменения (на копии)")
    parser.add_argument("--no-topic", action="store_true",
                        help="строгий проект: не брать название из темы задачи (только формулировка и цитата)")
    parser.add_argument("--allow-live", action="store_true", help="разрешить запись в боевую базу (не использовать)")
    parser.add_argument("--json", action="store_true", help="только JSON")
    args = parser.parse_args()

    sys.path.insert(0, str(КОРЕНЬ))
    if args.copy_to:
        источник = Path(args.db).resolve() if args.db else (КОРЕНЬ / "data" / "meetflow.db").resolve()
        if not источник.exists():
            print(f"Нет базы: {источник}", file=sys.stderr)
            return 2
        _копия(источник, Path(args.copy_to))
        база = Path(args.copy_to).resolve()
    else:
        база = Path(args.db).resolve() if args.db else (КОРЕНЬ / "data" / "meetflow.db").resolve()

    if not база.exists():
        print(f"Нет базы: {база}", file=sys.stderr)
        return 2
    if args.apply and база in БОЕВЫЕ and not args.allow_live:
        print("Отказ: --apply для боевой базы запрещён. Сделайте копию (--copy-to) и применяйте на ней.",
              file=sys.stderr)
        return 3

    os.environ.setdefault("MEETFLOW_AUTOBACKUP", "off")
    from meetflow.core import istochnik_zadach
    from meetflow.core.store import Store

    store = Store(база)
    try:
        до = istochnik_zadach.отчёт_по_базе(store, meeting_id=args.meeting)
        стат = istochnik_zadach.применить_к_реестру(
            store, meeting_id=args.meeting, dry_run=not args.apply, limit=args.limit,
            project_from_topic=not args.no_topic)
        после = istochnik_zadach.отчёт_по_базе(store, meeting_id=args.meeting)
    finally:
        store.close()

    результат = {
        "база": str(база),
        "режим": "apply" if args.apply else "dry-run",
        "до": до,
        "прогон": стат,
        "после": после,
        "разница": {
            "исполнитель": после["исполнитель"] - до["исполнитель"],
            "исполнитель_подтверждённо": (после.get("исполнитель_подтверждённо", 0)
                                          - до.get("исполнитель_подтверждённо", 0)),
            "исполнитель_предположительно": (после.get("исполнитель_предположительно", 0)
                                             - до.get("исполнитель_предположительно", 0)),
            "срок": после["срок"] - до["срок"],
            "срок_точный": после.get("срок_точный", 0) - до.get("срок_точный", 0),
            "проект": после["проект"] - до["проект"],
            "проект_связью": после.get("проект_связью", 0) - до.get("проект_связью", 0),
            "слабых_без_исполнителя": после["слабых_без_исполнителя"] - до["слабых_без_исполнителя"],
            "слабых_все_три": после["слабых_все_три"] - до["слабых_все_три"],
            "слабых_два_из_трёх": после["слабых_два_из_трёх"] - до["слабых_два_из_трёх"],
        },
    }
    if args.json:
        print(_json(результат))
    else:
        print("Источник задачи MF — замер")
        print(f"  база: {база}")
        print(f"  режим: {результат['режим']}")
        print("  до:    " + _json(до).replace("\n", " "))
        print("  прогон: " + _json(стат).replace("\n", " "))
        print("  после: " + _json(после).replace("\n", " "))
        print("  разница: " + _json(результат["разница"]).replace("\n", " "))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
