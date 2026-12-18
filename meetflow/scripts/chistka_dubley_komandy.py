# -*- coding: utf-8 -*-
"""Чистка дублей «Команды» MeetFlow (18.12.2026).

Почему появились: 10–11.11.2026 в общей «Команде» дописали отчества; `team_sync.sync_people` обновил `people`
(правило 09.11 работало), но `lyudi_v_komandu` (people → accounts) сравнивал ФИО строго, завёл 42 новые учётные
записи с отчеством и оставил старые без отчества; обратная синхронизация вернула короткие записи в проекты.
Плюс в проекте «СМК» (13) в `people` нашлись 48 точных повторов.

Скрипт сводит пары:
- `accounts`: «Иванов Пётр» (2 слова, запись 27.10) + «Иванов Пётр Сергеевич» (3 слова, запись 11.11) — одна запись:
  остаётся полное ФИО, из короткой переносятся роль (super_admin/project_admin/director важнее member), активность,
  логин/пароль и заполненные поля; сессии и ведущий встреч переводятся на оставшуюся запись;
- `people`: по каждому проекту точные повторы (оставляем запись с бо́льшим числом заполненных полей, остальные
  удаляем, пустые поля дополняем) и пары «2 слова + 3 слова» (остаётся полное ФИО, пустые поля — из короткой).

Спорные случаи (разные отчества у обоих, несколько полных вариантов) скрипт НЕ трогает — они идут в отчёт.
Имена в отчёт не выводятся — только числа.

    python scripts/chistka_dubley_komandy.py            # сухой ход (ничего не пишет)
    python scripts/chistka_dubley_komandy.py --apply    # сначала копия базы (sqlite backup API), затем чистка
"""
from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parents[1]
БАЗА = КОРЕНЬ / "data" / "meetflow.db"

_РОЛЬ_ВЕС = {"member": 1, "director": 2, "project_admin": 3, "super_admin": 4}


def _слова(фио: str | None) -> list[str]:
    return " ".join((фио or "").replace("ё", "е").replace("Ё", "Е").lower().split()).split()


def _полное(фио: str | None) -> str:
    return " ".join((фио or "").replace("ё", "е").replace("Ё", "Е").lower().split())


def _ключ(фио: str | None) -> str:
    ч = _слова(фио)
    return " ".join(sorted(ч[:2])) if len(ч) >= 2 else " ".join(ч)


def _отчество(фио: str | None) -> str:
    ч = _слова(фио)
    return ч[2] if len(ч) >= 3 else ""


def _бэкап(путь: Path) -> Path:
    """Копия базы штатным sqlite3 backup API (согласованный снимок, даже если сервер работает)."""
    цель = путь.with_name(f"{путь.name}.до-чистки-дублей-{datetime.now():%d%m-%H%M}")
    src = sqlite3.connect(str(путь))
    dst = sqlite3.connect(str(цель))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    return цель


def план_команд(store) -> dict:
    """Что сделать с `accounts`. Возвращает списки действий (без имён в тексте — только id)."""
    rows = store.q("SELECT * FROM accounts WHERE COALESCE(external,0)=0 ORDER BY id")
    группы: dict[str, list[dict]] = {}
    for r in rows:
        ч = _слова(r.get("full_name"))
        if len(ч) >= 2:
            группы.setdefault(_ключ(r["full_name"]), []).append(r)
    действия = {"свести": [], "спорно": []}
    for _, группа in группы.items():
        if len(группа) < 2:
            continue
        короткие = [r for r in группа if len(_слова(r.get("full_name"))) == 2]
        полные = [r for r in группа if len(_слова(r.get("full_name"))) >= 3]
        if len(короткие) == 1 and len(полные) == 1:
            действия["свести"].append({"короткая": короткие[0], "полная": полные[0]})
        elif len(короткие) >= 1 or len(полные) > 1:
            действия["спорно"].append({"ids": [r["id"] for r in группа],
                                      "причина": "несколько вариантов — решить человеком"})
    return действия


def _план_людей_проекта(people_rows: list[dict]) -> dict:
    """Точные повторы + пары «2 слова + 3 слова» в одном проекте."""
    по_полному: dict[str, list[dict]] = {}
    for r in people_rows:
        по_полному.setdefault(_полное(r.get("full_name")), []).append(r)
    точные = [гр for гр in по_полному.values() if len(гр) > 1]

    def _богатство(r: dict) -> tuple:
        заполнено = sum(1 for k in ("role", "department", "organization") if (r.get(k) or "").strip())
        return (заполнено, int(bool(r.get("confirmed", 1))), -r.get("id", 0))

    # после слияния точных остаётся по одной записи на полное ФИО
    остаток: dict[str, dict] = {}
    for ключ, гр in по_полному.items():
        if len(гр) > 1:
            остаток[ключ] = max(гр, key=_богатство)
        else:
            остаток[ключ] = гр[0]
    по_ключу: dict[str, list[dict]] = {}
    for r in остаток.values():
        ч = _слова(r.get("full_name"))
        if len(ч) >= 2:
            по_ключу.setdefault(_ключ(r["full_name"]), []).append(r)
    пары, спорно = [], []
    for ключ, гр in по_ключу.items():
        if len(гр) < 2:
            continue
        короткие = [r for r in гр if len(_слова(r.get("full_name"))) == 2]
        полные = [r for r in гр if len(_слова(r.get("full_name"))) >= 3]
        if len(короткие) == 1 and len(полные) == 1:
            пары.append({"короткая": короткие[0], "полная": полные[0]})
        elif короткие and len(полные) > 1:
            спорно.append({"ids": [r["id"] for r in гр], "причина": "несколько полных ФИО — решить человеком"})
    return {"точные": точные, "пары": пары, "спорно": спорно}


def _слить_поля(цель: dict, источник: dict, *, роль_вес: bool = False) -> dict:
    """Поля, которые переносим из удаляемой записи в остающуюся (заполненные у источника при пустых у цели)."""
    изменения: dict = {}
    for поле in ("position", "project_role", "department", "organization", "name_short_reason",
                 "confirmed_source", "login", "password_hash", "must_change_password",
                 "temp_expires_at", "last_login_at"):
        if not (цель.get(поле) or "") and (источник.get(поле) or ""):
            изменения[поле] = источник[поле]
    for поле in ("active", "confirmed", "leads_meetings"):
        if int(источник.get(поле) or 0) > int(цель.get(поле) or 0):
            изменения[поле] = int(источник.get(поле) or 0)
    if роль_вес:
        if _РОЛЬ_ВЕС.get(источник.get("role") or "member", 0) > _РОЛЬ_ВЕС.get(цель.get("role") or "member", 0):
            изменения["role"] = источник["role"]
    return изменения


def применить_команду(store, действия: dict) -> dict:
    итог = {"сведено": 0, "удалено": 0, "сессий_перенесено": 0, "встреч_перенесено": 0}
    for п in действия["свести"]:
        короткая, полная = п["короткая"], п["полная"]
        изменения = _слить_поля(полная, короткая, роль_вес=True)
        изменения["full_name"] = " ".join((полная["full_name"] or "").split())
        store.update("accounts", полная["id"], **изменения)
        for t, поле in (("sessions", "account_id"), ("meetings", "leader_user_id")):
            rows = store.q(f"SELECT id FROM {t} WHERE {поле}=?", (короткая["id"],))
            for r in rows:
                store.update(t, r["id"], **{поле: полная["id"]})
                итог["сессий_перенесено" if t == "sessions" else "встреч_перенесено"] += 1
        store.delete("accounts", короткая["id"])
        итог["сведено"] += 1
        итог["удалено"] += 1
    return итог


def _слить_поля_людей(цель: dict, источник: dict) -> dict:
    """Для `people`: пустые role/department/organization — из удаляемой записи, confirmed — максимум."""
    изменения: dict = {}
    for поле in ("role", "department", "organization"):
        if not (цель.get(поле) or "").strip() and (источник.get(поле) or "").strip():
            изменения[поле] = источник[поле]
    if int(источник.get("confirmed") or 0) > int(цель.get("confirmed") or 0):
        изменения["confirmed"] = int(источник.get("confirmed") or 0)
    return изменения


def применить_людей(store, план: dict) -> dict:
    итог = {"точных_сведено": 0, "пар_сведено": 0, "удалено": 0}
    for гр in план["точные"]:
        цель = max(гр, key=lambda r: (sum(1 for k in ("role", "department", "organization")
                                          if (r.get(k) or "").strip()), int(bool(r.get("confirmed", 1))), -r.get("id", 0)))
        for r in гр:
            if r["id"] == цель["id"]:
                continue
            изменения = _слить_поля_людей(цель, r)
            if изменения:
                store.update("people", цель["id"], **изменения)
                цель.update(изменения)
            store.delete("people", r["id"])
            итог["удалено"] += 1
        итог["точных_сведено"] += 1
    for п in план["пары"]:
        короткая, полная = п["короткая"], п["полная"]
        изменения = _слить_поля_людей(полная, короткая)
        изменения["full_name"] = " ".join((полная["full_name"] or "").split())
        store.update("people", полная["id"], **изменения)
        store.delete("people", короткая["id"])
        итог["пар_сведено"] += 1
        итог["удалено"] += 1
    return итог


def собрать_план(store) -> dict:
    проекты = store.q("SELECT id, name FROM projects ORDER BY id")
    люди = {}
    for п in проекты:
        rows = store.q("SELECT * FROM people WHERE project_id=? ORDER BY id", (п["id"],))
        if not rows:
            continue
        план = _план_людей_проекта(rows)
        if план["точные"] or план["пары"] or план["спорно"]:
            люди[п["id"]] = {"проект": п["name"], **план}
    return {"команда": план_команд(store), "люди": люди}


def отчёт(план: dict, кратко: bool = False) -> str:
    к = план["команда"]
    строки = [f"Команда (accounts): свести пар «без отчества + с отчеством» {len(к['свести'])}, "
              f"спорных групп {len(к['спорно'])}"]
    for п in план["люди"].values():
        строки.append(f"Проект «{п['проект']}»: точных повторов свести {len(п['точные'])}, пар «2+3» свести "
                      f"{len(п['пары'])}, спорных {len(п['спорно'])}")
    return "\n".join(строки)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Чистка дублей «Команды» MeetFlow (сухой ход по умолчанию)")
    ap.add_argument("--db", default=str(БАЗА))
    ap.add_argument("--apply", action="store_true", help="применить (сначала sqlite backup)")
    ap.add_argument("--кратко", action="store_true")
    a = ap.parse_args(argv)

    from meetflow.core.store import Store

    путь = Path(a.db).expanduser().resolve()
    if not путь.is_file():
        raise SystemExit(f"базы нет: {путь}")
    store = Store(str(путь))
    try:
        план = собрать_план(store)
        print(отчёт(план, a.кратко))
        if not a.apply:
            print("\nСухой ход: ничего не изменено. Применить — с ключом --apply.")
            return 0
        копия = _бэкап(путь)
        print(f"\nКопия базы: {копия.name}")
        итог = применить_команду(store, план["команда"])
        print("accounts: сведено %(сведено)s, удалено %(удалено)s, сессий перенесено %(сессий_перенесено)s, "
              "встреч перенесено %(встреч_перенесено)s" % итог)
        всего = {"точных_сведено": 0, "пар_сведено": 0, "удалено": 0}
        for п in план["люди"].values():
            и = применить_людей(store, п)
            for k in всего:
                всего[k] += и[k]
        print("people: точных сведено %(точных_сведено)s, пар 2+3 сведено %(пар_сведено)s, "
              "удалено записей %(удалено)s" % всего)
        print("Спорные группы не тронуты: %d (решение человека)" % len(план["команда"]["спорно"]))
        return 0
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
