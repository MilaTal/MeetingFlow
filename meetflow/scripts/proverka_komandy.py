# -*- coding: utf-8 -*-
"""Проверка «Команды» проекта после правки отчеств (10–11.11.2026).

Владелица дописывает отчества вручную (46 записей). Руками легко получить двойника («Иванов Пётр» и «Иванов Пётр
Сергеевич» рядом) или, наоборот, склеить тёзок. Скрипт читает базу **только на чтение** и печатает по живым проектам:

- **дубли** — одна и та же запись дважды (после «ё» = «е», регистра и лишних пробелов) — это ошибка, код возврата 2;
- **тёзки** — одна фамилия и имя, разные отчества: это нормально (разные люди), но полезно видеть списком;
- **без отчества** — записи из двух слов (что ещё не дописано);
- **одно слово** — не человек «Команды»: фамилия без имени, подсказка модели по такой записи не сработает.

Имена печатаются в консоль и в репозиторий не попадают.

    python scripts/proverka_komandy.py
    python scripts/proverka_komandy.py --кратко
    python scripts/proverka_komandy.py --проект 6
"""
from __future__ import annotations

import argparse
import importlib.util
import sqlite3
import sys
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parents[1]
БАЗА = КОРЕНЬ / "data" / "meetflow.db"


def _слова_из_соседа():
    """`слова` из `kto_bez_otchestva.py` — рядом, в `scripts/` (пакетом скрипты не являются)."""
    путь = Path(__file__).with_name("kto_bez_otchestva.py")
    spec = importlib.util.spec_from_file_location("kto_bez_otchestva", путь)
    м = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(м)
    return м.слова


слова = _слова_из_соседа()


def _ключ(фио: str | None) -> str:
    """Полное ФИО без регистра, лишних пробелов и «ё»: так ловятся двойники, записанные по-разному."""
    return " ".join(слова(фио)).lower()


def проверить(люди: list[dict]) -> dict:
    """Дубли, тёзки, без отчества, одно слово. Всё по нормализованному ФИО, порядок строк сохраняется.

    18.12.2026: добавлены «пары» — тот же человек дважды, но в одной записи без отчества («Иванов Пётр»), а в другой
    с отчеством («Иванов Пётр Сергеевич»). Это тоже дубль, хотя полные ФИО не совпадают (именно так 11.11.2026 после
    правки отчеств появились 42 двойника в «Команде» MeetFlow). Тёзки с разными отчествами парой не считаются.
    """
    группы: dict[str, list[str]] = {}
    for ч in люди:
        полное = _ключ(ч.get("full_name"))
        if полное:
            группы.setdefault(полное, []).append(ч.get("full_name") or "")
    дубли = {ф: имена for ф, имена in группы.items() if len(имена) > 1}

    тёзки_карта: dict[str, dict[str, str]] = {}
    без_отчества: list[str] = []
    одно_слово: list[str] = []
    по_ключу: dict[str, list[tuple[int, str]]] = {}
    for ч in люди:
        части = слова(ч.get("full_name"))
        if len(части) == 1:
            одно_слово.append(ч.get("full_name") or "")
            continue
        if len(части) >= 2:
            ключ_двух = " ".join(sorted(ч.lower() for ч in части[:2]))
            по_ключу.setdefault(ключ_двух, []).append((len(части), ч.get("full_name") or ""))
        if len(части) == 2:
            без_отчества.append(ч.get("full_name") or "")
            continue
        ключ = " ".join(sorted(ч.lower() for ч in части[:2]))
        тёзки_карта.setdefault(ключ, {}).setdefault(части[2].lower(), ч.get("full_name") or "")
    тёзки = {к: list(в.values()) for к, в in тёзки_карта.items() if len(в) > 1}
    пары = {к: [имя for _, имя in в] for к, в in по_ключу.items()
            if any(д == 2 for д, _ in в) and any(д >= 3 for д, _ in в)}
    return {"всего": len(люди), "дубли": дубли, "тёзки": тёзки, "пары": пары,
            "без_отчества": без_отчества, "одно_слово": одно_слово}


def собрать(путь: str | Path, проект: int | None = None) -> dict:
    p = Path(путь).expanduser().resolve()
    if not p.is_file():
        raise SystemExit(f"базы нет: {p}")
    con = sqlite3.connect(str(p))
    con.execute("PRAGMA query_only=ON")
    con.row_factory = sqlite3.Row
    try:
        запрос = "SELECT id, name FROM projects WHERE COALESCE(archived,0)=0 AND COALESCE(deleted,0)=0"
        параметры: tuple = ()
        if проект is not None:
            запрос += " AND id=?"
            параметры = (проект,)
        итог: dict = {}
        for п in con.execute(запрос + " ORDER BY id", параметры).fetchall():
            люди = [dict(r) for r in con.execute(
                "SELECT id, full_name FROM people WHERE project_id=? ORDER BY full_name", (п["id"],))]
            if люди:
                итог[п["id"]] = {"проект": п["name"], **проверить(люди)}
        return итог
    finally:
        con.close()


def собрать_команду(путь: str | Path) -> dict:
    """Записи «Команды» проекта (accounts, внутренние) — то, что показывает экран «Команда проекта».

    С 18.12.2026: раньше проверка смотрела только людей проектов (people) и не видела двойников в самой «Команде» —
    после правки отчеств 11.11.2026 их было 42 пары «без отчества + с отчеством». Теперь проверяются обе таблицы.
    """
    p = Path(путь).expanduser().resolve()
    if not p.is_file():
        raise SystemExit(f"базы нет: {p}")
    con = sqlite3.connect(str(p))
    con.execute("PRAGMA query_only=ON")
    con.row_factory = sqlite3.Row
    try:
        люди = [dict(r) for r in con.execute(
            "SELECT id, full_name FROM accounts WHERE COALESCE(external,0)=0 ORDER BY full_name")]
        return проверить(люди)
    finally:
        con.close()


def отчёт_команды(п: dict, кратко: bool = False) -> str:
    строки = [f"Команда проекта (учётные записи): людей {п['всего']}, дублей {len(п['дубли'])}, пар без отчества "
              f"{len(п['пары'])}, тёзок {len(п['тёзки'])}, без отчества {len(п['без_отчества'])}, одно слово "
              f"{len(п['одно_слово'])}"]
    if кратко:
        return "\n".join(строки)
    for имена in п["дубли"].values():
        строки.append("  дубль: " + " / ".join(имена))
    for имена in п["пары"].values():
        строки.append("  пара без отчества: " + " / ".join(имена))
    for имена in п["тёзки"].values():
        строки.append("  тёзки: " + " / ".join(имена))
    return "\n".join(строки)


def отчёт(разбор: dict, кратко: bool = False) -> str:
    if not разбор:
        return "живых проектов с людьми нет"
    строки: list[str] = []
    for pid in sorted(разбор):
        п = разбор[pid]
        строки.append(f"Проект {pid} «{п['проект']}»: людей {п['всего']}, дублей {len(п['дубли'])}, пар без отчества "
                      f"{len(п.get('пары', {}))}, тёзок {len(п['тёзки'])}, без отчества {len(п['без_отчества'])}, "
                      f"одно слово {len(п['одно_слово'])}")
        if кратко:
            continue
        for имена in п["дубли"].values():
            строки.append("  дубль: " + " / ".join(имена))
        for имена in п.get("пары", {}).values():
            строки.append("  пара без отчества: " + " / ".join(имена))
        for имена in п["тёзки"].values():
            строки.append("  тёзки: " + " / ".join(имена))
        for фио in п["без_отчества"]:
            строки.append(f"  без отчества: {фио}")
        for фио in п["одно_слово"]:
            строки.append(f"  одно слово: {фио}")
    дублей = sum(len(п["дубли"]) + len(п.get("пары", {})) for п in разбор.values())
    строки.append("")
    строки.append(f"Итог: дублей {дублей} — " + ("есть, разобрать" if дублей else "нет"))
    return "\n".join(строки)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Проверка «Команды» после правки отчеств (только чтение)")
    ap.add_argument("--db", default=str(БАЗА))
    ap.add_argument("--проект", type=int, default=None)
    ap.add_argument("--кратко", action="store_true", help="только числа и итог")
    a = ap.parse_args(argv)
    разбор = собрать(a.db, a.проект)
    команда = собрать_команду(a.db)
    print(отчёт(разбор, a.кратко))
    print()
    print(отчёт_команды(команда, a.кратко))
    if not разбор and not команда["всего"]:
        return 1
    дублей = (sum(len(п["дубли"]) + len(п.get("пары", {})) for п in разбор.values())
              + len(команда["дубли"]) + len(команда["пары"]))
    if дублей:
        print("ВНИМАНИЕ: есть дубли — их быть не должно", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
