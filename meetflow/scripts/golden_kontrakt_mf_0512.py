# -*- coding: utf-8 -*-
"""Golden-проверка структурного контракта MF на живых протоколах 53/54/55 (05.12.2026).

Только чтение базы: SQLite открывается в режиме `mode=ro`, ни задач, ни протоколов скрипт не меняет.
Для каждой встречи берётся протокол из `meetings.protocol_md`, реестр тем — из расшифровки
(`sources.text`, как в сборке: `temy_smysl.темы`), затем прогоняется `protocol_structure`:

    до  — `проверить` исходных разделов;
    после — `починить` + `проверить`.

Печатает метрики и сверяет их с эталоном `tests/golden_kontrakt_mf_0512.json` (если файл есть).
Нарушения инвариантов (пустые/сырые/точные дубли/повторы проекта, двойные метки, «Предмет») — код возврата 1.
Обновить эталон после осознанного изменения протоколов/контракта:

    python scripts/golden_kontrakt_mf_0512.py --update-baseline
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parent.parent
БАЗА = КОРЕНЬ / "data" / "meetflow.db"
ЭТАЛОН = КОРЕНЬ / "tests" / "golden_kontrakt_mf_0512.json"
ВСТРЕЧИ = (53, 54, 55)
СЛУЖЕБНЫЕ = ("Участники", "Поставленные на встрече", "Контроль качества", "Задачи", "Блокеры")
ДВОЙНАЯ_МЕТКА = ("**Сделано:** Сделано:", "**Решение:** Решение:",
                 "**Блокирующий фактор:** Блокирующий фактор:",
                 "**Открытый вопрос:** Открытый вопрос:", "**Сделано:** Обсуждено:",
                 "**Предмет:**")


def _uri(путь: Path) -> str:
    """SQLite URI только для чтения; UNC-путь — четыре слэша."""
    p = путь.resolve().as_posix()
    return ("file://" + p if p.startswith("//") else "file:///" + p) + "?mode=ro"


def _сечения(md: str) -> dict[str, str]:
    """H2-разделы протокола в порядке документа; служебные не входят в контракт."""
    out: dict[str, str] = {}
    cur: str | None = None
    buf: list[str] = []
    for строка in (md or "").splitlines():
        if строка.strip().startswith("## "):
            if cur is not None:
                out[cur] = "\n".join(buf).strip()
            cur = строка.strip()[3:].strip()
            buf = []
        elif cur is not None:
            buf.append(строка)
    if cur is not None:
        out[cur] = "\n".join(buf).strip()
    return {k: v for k, v in out.items()
            if k not in СЛУЖЕБНЫЕ and not k.startswith("Решения **")}


def _реестр(conn: sqlite3.Connection, meeting_id: int, aliases: dict[str, str]):
    """Темы — по той же расшифровке, что берёт сборка (последняя действующая запись встречи)."""
    from meetflow.core import temy_smysl
    row = conn.execute(
        "SELECT text FROM sources WHERE meeting_id=? AND kind='transcript' "
        "AND coalesce(removed_at,'')='' AND length(coalesce(text,''))>0 ORDER BY id DESC LIMIT 1",
        (meeting_id,)).fetchone()
    return temy_smysl.темы(row["text"] if row else "", aliases)


def _проекты(conn: sqlite3.Connection) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for row in conn.execute("SELECT name, aliases FROM projects WHERE deleted=0"):
        try:
            варианты = json.loads(row["aliases"] or "[]")
        except (TypeError, ValueError):
            варианты = []
        aliases[row["name"]] = "; ".join(str(x) for x in варианты if x)
    return aliases


def _двойные_метки(разделы: dict[str, str]) -> list[str]:
    плохие: list[str] = []
    for имя, тело in разделы.items():
        for б in (тело or "").split("\n\n"):
            б = б.strip()
            if any(б.startswith(x) for x in ДВОЙНАЯ_МЕТКА):
                плохие.append(f"{имя}: {б[:80]}")
    return плохие


def замер(conn: sqlite3.Connection, meeting_id: int, aliases: dict[str, str]) -> dict:
    from meetflow.core import protocol_structure as пс
    row = conn.execute("SELECT date, protocol_md FROM meetings WHERE id=?", (meeting_id,)).fetchone()
    if row is None:
        raise SystemExit(f"Нет встречи {meeting_id}")
    разделы = _сечения(row["protocol_md"] or "")
    темы = _реестр(conn, meeting_id, aliases)
    скелет = list(разделы)
    до = пс.проверить(разделы, темы, скелет)
    исправленные, отчёт = пс.починить(разделы, темы, скелет)
    после = пс.проверить(исправленные, темы, скелет)
    return {"id": meeting_id, "date": row["date"], "themes": len(темы),
            "sections": list(разделы), "before": до, "report": {k: v for k, v in отчёт.items() if k != "по_разделам"},
            "after": после, "double_labels": _двойные_метки(исправленные)}


def _нарушения(результаты: list[dict]) -> list[str]:
    плохо: list[str] = []
    for р in результаты:
        mid = р["id"]
        if р["after"]["issues"]:
            плохо.append(f"{mid}: остались нарушения: {'; '.join(р['after']['issues'])}")
        for поле in ("empty", "raw", "duplicates", "duplicate_sentences", "project_repeats", "predmet"):
            if р["after"].get(поле):
                плохо.append(f"{mid}: после починки {поле}={р['after'][поле]}")
        if р["double_labels"]:
            плохо.append(f"{mid}: двойные метки: {'; '.join(р['double_labels'][:3])}")
        if р["after"]["blocks"] > р["before"]["blocks"]:
            плохо.append(f"{mid}: блоков стало больше ({р['before']['blocks']} → {р['after']['blocks']})")
    return плохо


def _сводка(результаты: list[dict]) -> dict:
    return {str(р["id"]): {"themes": р["themes"], "before_blocks": р["before"]["blocks"],
                           "after_blocks": р["after"]["blocks"],
                           "duplicates": р["report"]["дублей"],
                           "exact_duplicates": р["report"]["точных_дублей"],
                           "sentence_duplicates": р["report"]["дублей_предложений"],
                           "project_repeats": р["report"]["склеено_проектов"],
                           "empty": р["after"]["empty"], "raw": р["after"]["raw"]}
            for р in результаты}


def main() -> int:
    parser = argparse.ArgumentParser(description="Golden контракта MF на протоколах 53/54/55 (только чтение)")
    parser.add_argument("--db", default=str(БАЗА), help="база MeetFlow (только чтение)")
    parser.add_argument("--meetings", default=",".join(str(x) for x in ВСТРЕЧИ),
                        help="id встреч через запятую (по умолчанию 53,54,55)")
    parser.add_argument("--json", help="куда записать метрики (JSON, UTF-8)")
    parser.add_argument("--baseline", default=str(ЭТАЛОН), help="файл эталона")
    parser.add_argument("--update-baseline", action="store_true", help="записать текущие метрики как эталон")
    parser.add_argument("--no-baseline", action="store_true", help="не сверять с эталоном")
    args = parser.parse_args()

    sys.path.insert(0, str(КОРЕНЬ))
    база = Path(args.db).resolve()
    if not база.exists():
        print(f"Нет базы: {база}", file=sys.stderr)
        return 2
    встречи = [int(x) for x in args.meetings.split(",") if x.strip()]
    conn = sqlite3.connect(_uri(база), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        aliases = _проекты(conn)
        результаты = [замер(conn, mid, aliases) for mid in встречи]
    finally:
        conn.close()

    сводка = _сводка(результаты)
    print("Golden контракта MF (только чтение; темы — temy_smysl по расшифровке)")
    for р in результаты:
        print(f"  {р['id']} ({р['date']}): тем {р['themes']}, блоков {р['before']['blocks']} → "
              f"{р['after']['blocks']}, дублей {р['report']['дублей']}, "
              f"точных {р['report']['точных_дублей']}, предложений {р['report']['дублей_предложений']}, "
              f"проектов {р['report']['склеено_проектов']}, "
              f"issues {len(р['after']['issues'])}, warnings {len(р['after']['warnings'])}")
    плохо = _нарушения(результаты)
    if плохо:
        print("\nНАРУШЕНИЯ:")
        for x in плохо:
            print("  - " + x)

    if args.json:
        Path(args.json).write_text(json.dumps(сводка, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    эталон = Path(args.baseline)
    if args.update_baseline:
        эталон.write_text(json.dumps(сводка, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nЭталон записан: {эталон}")
    elif not args.no_baseline and эталон.exists():
        ожидание = json.loads(эталон.read_text(encoding="utf-8"))
        if ожидание != сводка:
            print("\nРАСХОЖДЕНИЕ С ЭТАЛОНОМ:")
            for mid in sorted(set(ожидание) | set(сводка), key=str):
                if ожидание.get(mid) != сводка.get(mid):
                    print(f"  {mid}: эталон {ожидание.get(mid)} → сейчас {сводка.get(mid)}")
            плохо.append("эталон")
    return 1 if плохо else 0


if __name__ == "__main__":
    raise SystemExit(main())
