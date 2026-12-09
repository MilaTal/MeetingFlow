# -*- coding: utf-8 -*-
"""Миграция существующей очереди «Разбора» MeetFlow в трёхуровневый поток (09.12.2026, зеркало Планёрки).

Что делает: открытым карточкам без `tier` проставляет уровень (`core.card_tiers.классифицировать`):
Tier 1 (unknown, glm_finding/verification_topic/fact_loss, review_finding, task_doubt, технические) —
переносит в пакетный дайджест (строка остаётся ОТКРЫТОЙ); Tier 2 (assign_person/due_unconfirmed/
closing_candidate/mass_closing, held_task — задача только в карточке) — остаётся карточкой человеку.
НИЧЕГО не закрывает и не удаляет (P0-10/11). Виды вне прежнего капа (glm_finding/verification_topic/
fact_loss) включаются в дайджест (P2 предложения).

Безопасность: по умолчанию СУХОЙ ПРОГОН. `--apply` — бэкап sqlite backup API + sidecar JSON для `--rollback`.
Живую базу массово не менять без слова: скрипт для запуска по слову владелицы/координатора.

Запуск (из meetflow):
    python -I scripts/migrate_razbor_tiers_0912.py                 # сухой прогон
    python -I scripts/migrate_razbor_tiers_0912.py --apply         # бэкап + миграция
    python -I scripts/migrate_razbor_tiers_0912.py --rollback      # откат по sidecar
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")
КОРЕНЬ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(КОРЕНЬ))

from meetflow.core import card_tiers  # noqa: E402 — только чистая классификация, без записи

НОВЫЕ_КОЛОНКИ = (("tier", "INTEGER"), ("tier_note", "TEXT DEFAULT ''"))


def _есть_колонки(con: sqlite3.Connection) -> bool:
    have = {r[1] for r in con.execute("PRAGMA table_info(cards)")}
    return all(имя in have for имя, _ in НОВЫЕ_КОЛОНКИ)


def _добавить_колонки(con: sqlite3.Connection) -> None:
    """Старая база без колонок: миграция добавляет их сама, как Store._ensure_schema."""
    have = {r[1] for r in con.execute("PRAGMA table_info(cards)")}
    for имя, ddl in НОВЫЕ_КОЛОНКИ:
        if имя not in have:
            con.execute(f"ALTER TABLE cards ADD COLUMN {имя} {ddl}")


def _подключить(путь: Path, ro: bool) -> sqlite3.Connection:
    if ro:
        con = sqlite3.connect(f"file:{путь}?mode=ro", uri=True, timeout=30)
        con.execute("PRAGMA query_only=ON")
    else:
        con = sqlite3.connect(str(путь), timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=30000")
    return con


def _бэкап(путь: Path) -> Path:
    метка = datetime.now().strftime("%Y%m%d-%H%M%S")
    копия = путь.with_name(путь.name + f".do-razbor-tiers-0912-{метка}")
    источник = sqlite3.connect(f"file:{путь}?mode=ro", uri=True, timeout=30)
    приёмник = sqlite3.connect(str(копия), timeout=30)
    with приёмник:
        источник.backup(приёмник)
    приёмник.close()
    источник.close()
    return копия


def _классификация(con: sqlite3.Connection) -> list[dict]:
    колонки = "tier, tier_note" if _есть_колонки(con) else "NULL AS tier, NULL AS tier_note"
    строки = con.execute(f"SELECT id, kind, title, payload, {колонки} FROM cards WHERE status='open'").fetchall()
    итог = []
    for с in строки:
        try:
            payload = json.loads(с["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        tier = card_tiers.классифицировать(с["kind"], payload, с["title"] or "")
        итог.append({"id": с["id"], "kind": с["kind"], "старый_tier": с["tier"],
                     "новый_tier": tier, "старая_пометка": с["tier_note"]})
    return итог


def main() -> int:
    ап = argparse.ArgumentParser(description=__doc__)
    ап.add_argument("--db", default=str(КОРЕНЬ / "data" / "meetflow.db"))
    ап.add_argument("--apply", action="store_true", help="бэкап + миграция (иначе сухой прогон)")
    ап.add_argument("--rollback", action="store_true", help="откат по sidecar JSON")
    а = ап.parse_args()
    путь = Path(а.db).resolve()
    if not путь.is_file():
        print(f"базы нет: {путь}")
        return 1
    sidecar = путь.with_name(путь.name + ".razbor-tiers-0912.json")

    if а.rollback:
        if not sidecar.is_file():
            print(f"sidecar нет: {sidecar} — откатывать нечего")
            return 1
        записи = json.loads(sidecar.read_text(encoding="utf-8"))
        con = _подключить(путь, ro=False)
        if not _есть_колонки(con):
            con.close()
            print("колонок tier нет — миграция не применялась, откат не нужен")
            return 0
        with con:
            for з in записи:
                con.execute("UPDATE cards SET tier=?, tier_note=? WHERE id=?",
                            (з["старый_tier"], з["старая_пометка"], з["id"]))
        con.close()
        print(f"откат: возвращены прежние tier/пометки у {len(записи)} карточек")
        return 0

    con = _подключить(путь, ro=True)
    план = _классификация(con)
    con.close()
    к_переносу = [з for з in план if з["новый_tier"] == card_tiers.TIER_DIGEST and з["старый_tier"] != card_tiers.TIER_DIGEST]
    человеку = [з for з in план if з["новый_tier"] == card_tiers.TIER_CARD]
    print(f"Открытых карточек: {len(план)}; в дайджест (Tier 1): {len(к_переносу)}; "
          f"останутся карточками человеку (Tier 2): {len(человеку)}")
    по_видам: dict = {}
    for з in к_переносу:
        по_видам[з["kind"]] = по_видам.get(з["kind"], 0) + 1
    print("Перенос по видам:", json.dumps(по_видам, ensure_ascii=False))
    if not а.apply:
        print("СУХОЙ ПРОГОН: база не менялась. Для применения — --apply (с бэкапом и sidecar для отката).")
        return 0

    копия = _бэкап(путь)
    print(f"бэкап: {копия}")
    con = _подключить(путь, ro=False)
    with con:
        _добавить_колонки(con)
    изменённые = []
    with con:
        for з in к_переносу:
            пометка = "Миграция 09.12: перенесено в дайджест (бэклог очереди; открыто, пакетом)"
            con.execute("UPDATE cards SET tier=?, tier_note=? WHERE id=?", (card_tiers.TIER_DIGEST, пометка, з["id"]))
            изменённые.append(з)
        for з in человеку:
            if з["старый_tier"] is None:
                con.execute("UPDATE cards SET tier=? WHERE id=?", (card_tiers.TIER_CARD, з["id"]))
                изменённые.append(з)
    con.close()
    sidecar.write_text(json.dumps(изменённые, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"миграция: {len(изменённые)} карточек; sidecar для отката: {sidecar}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
