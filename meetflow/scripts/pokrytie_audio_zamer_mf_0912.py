# -*- coding: utf-8 -*-
"""P1-6 (09.12.2026), зеркало MF: замер покрытия протокола против АУДИО + golden-калибровка.

Судья — локальный не-LLM mDeBERTa NLI (`meetflow/core/pokrytie_audio.py`, байт-близнец ПЛ
`app/services/pokrytie_audio.py`). Premise = чанк расшифровки (аудио — первичный источник),
hypothesis = утверждение протокола; агрегация max-mean. Офлайн-пакет ПОСЛЕ сборки.
Эталон секретаря НЕ используется: golden размечается против аудио/расшифровки.

Живая база — ТОЛЬКО чтение (mode=ro). Запись — лишь явный --write-build-note (с бэкапом):
строка метрики дописывается в meetings.build_note. Конвейер (core/pipeline.py) НЕ меняется:
hook-инструкция — в конце файла и в отчёте сессии ПЛ.

Запуск (из корня meetflow):
  python -I scripts/pokrytie_audio_zamer_mf_0912.py --last 20 --out data/logs/pokrytie_report.json
  python -I scripts/pokrytie_audio_zamer_mf_0912.py --init-golden data/pokrytie_golden.json --last 25
  python -I scripts/pokrytie_audio_zamer_mf_0912.py --golden data/pokrytie_golden.json
  python -I scripts/pokrytie_audio_zamer_mf_0912.py --meetings 54,55 --write-build-note

Golden-разметка (20–30 встреч): человеку — против АУДИО ставить метки «покрыто» /
«непокрыто» / «искажено» (искажено = противоречит аудио; для метрики непокрыто).
Порог entailment калибруется sweep'ом по F1 на размеченных встречах.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parents[1]
БАЗА = Path(os.environ.get("MEETFLOW_DB_PATH", КОРЕНЬ / "data" / "meetflow.db"))
ЖУРНАЛ = КОРЕНЬ / "data" / "logs" / "pokrytie_audio.jsonl"
СХЕМА_GOLDEN = "pokrytie-golden-1"
ИНСТРУКЦИЯ = [
    "Размечать ПРОТИВ АУДИО (расшифровки), не против эталона секретаря.",
    "Для каждого утверждения: найти место в расшифровке/записи; метка 'покрыто' — аудио подтверждает;",
    "'непокрыто' — в аудио нет; 'искажено' — аудио противоречит (числа/сроки/имена/отрицания).",
    "Спорные — 'непокрыто' + комментарий. Цель 20–30 встреч; порог калибруется sweep'ом по F1.",
]


def _env_из_env_local() -> None:
    """VOICE_MODELS_DIR/POKRYTIE_MODEL_DIR из .env.local, если не заданы в окружении.
    Секреты не читаем и не печатаем."""
    файл = КОРЕНЬ / ".env.local"
    if not файл.is_file():
        return
    for строка in файл.read_text(encoding="utf-8", errors="replace").splitlines():
        строка = строка.strip()
        for ключ in ("POKRYTIE_MODEL_DIR", "VOICE_MODELS_DIR", "POKRYTIE_THRESHOLD"):
            if строка.startswith(ключ + "=") and not os.environ.get(ключ):
                os.environ[ключ] = строка.split("=", 1)[1].strip().strip('"').strip("'")


def _подключить_базу(только_чтение: bool = True) -> sqlite3.Connection:
    # resolve() может дать UNC (//SD2/...): в sqlite-URI authority пустой — file:////server/share
    путь = БАЗА.as_posix()
    if путь.startswith("//"):
        путь = "//" + путь
    uri = f"file:{путь}?mode=ro" if только_чтение else f"file:{путь}"
    return sqlite3.connect(uri, uri=True, timeout=30)


def _встречи(con, арг) -> list[dict]:
    строки = con.execute(
        "SELECT id, date, protocol_md FROM meetings WHERE deleted_at IS NULL "
        "AND protocol_md IS NOT NULL AND length(protocol_md) > 0 "
        "ORDER BY date DESC, id DESC").fetchall()
    if арг.meetings:
        нужные = {int(x) for x in арг.meetings.split(",")}
        строки = [r for r in строки if r[0] in нужные]
    elif not арг.all:
        строки = строки[:арг.last]
    return [{"meeting_id": r[0], "date": r[1], "minutes_id": r[0], "content_md": r[2]} for r in строки]


def _текст_записи(con, meeting_id: int) -> str:
    """Расшифровки встречи: текст хранится в sources.text (kind=transcript)."""
    строки = con.execute(
        "SELECT text FROM sources WHERE meeting_id=? AND kind='transcript' "
        "AND removed_at IS NULL AND text IS NOT NULL", (meeting_id,)).fetchall()
    return "\n".join(r[0] for r in строки if r[0])


def _дописать(прежнее: str | None, строка: str, предел: int = 300) -> str:
    """Метрика обязана поместиться целиком: если прежняя строка длинная, подрезаем её хвост,
    а не новую метрику (находка 09.12: встреча MF 54 — покрытие срезалось truncation'ом)."""
    прежнее = прежнее or ""
    if len(прежнее) + 2 + len(строка) > предел:
        прежнее = прежнее[:max(0, предел - len(строка) - 2)]
    return ((прежнее + "; ") if прежнее else "") + строка


def _бэкап_базы() -> Path:
    папка = БАЗА.parent / "backups"
    папка.mkdir(parents=True, exist_ok=True)
    копия = папка / f"meetflow.db.do-pokrytie-{time.strftime('%d%m-%H%M%S')}"
    shutil.copy2(БАЗА, копия)
    return копия


def _замер(арг) -> dict:
    from meetflow.core import pokrytie_audio as па
    con = _подключить_базу()
    встречи = _встречи(con, арг)
    if арг.init_golden_structure:
        # Структура golden БЕЗ замера (модель не нужна): утверждения с оценка_судьи=null,
        # метки null — разметчик против АУДИО; оценки появятся при замере этих встреч.
        golden = {"схема": СХЕМА_GOLDEN, "инструкция": ИНСТРУКЦИЯ, "встречи": []}
        for в in встречи:
            golden["встречи"].append({
                "meeting_id": в["meeting_id"], "date": в["date"], "minutes_id": в["minutes_id"],
                "утверждения": [{"текст": u, "оценка_судьи": None, "метка": None, "комментарий": ""}
                                for u in па.утверждения(в["content_md"])],
            })
        Path(арг.init_golden_structure).parent.mkdir(parents=True, exist_ok=True)
        Path(арг.init_golden_structure).write_text(json.dumps(golden, ensure_ascii=False, indent=1),
                                                   encoding="utf-8")
        всего = sum(len(v["утверждения"]) for v in golden["встречи"])
        print(f"golden-структура: {арг.init_golden_structure} ({len(golden['встречи'])} встреч, "
              f"{всего} утверждений). Разметка против АУДИО по инструкции внутри файла.")
        con.close()
        return {"схема": "pokrytie-report-1", "встречи": []}
    судья = па.СудьяПокрытия(размер_пакета=арг.batch)
    готов = судья.готовность()
    print(f"судья: {готов['модель']}\nпапка: {готов['папка']}\nготов: {готов['готов']} {готов['причина']}")
    отчёт = {"схема": "pokrytie-report-1", "модель": па.МОДЕЛЬ_ID, "порог": арг.threshold,
             "готовность": готов, "встречи": [], "секунды": 0.0}
    начало = time.monotonic()
    golden = {"схема": СХЕМА_GOLDEN, "инструкция": ИНСТРУКЦИЯ, "встречи": []}
    for в in встречи:
        текст = _текст_записи(con, в["meeting_id"])
        print(f"встреча {в['meeting_id']} ({в['date']}): чанков {len(па.чанки(текст))}, "
              f"утверждений {len(па.утверждения(в['content_md']))} — считаю…", flush=True)
        итог = па.оценить_покрытие(текст, в["content_md"], судья=судья, порог=арг.threshold,
                                   предел_пар=арг.limit_pairs)
        итог.update(meeting_id=в["meeting_id"], date=в["date"], minutes_id=в["minutes_id"])
        отчёт["встречи"].append(итог)
        па.записать_журнал(ЖУРНАЛ, итог)
        print(f"встреча {в['meeting_id']} ({в['date']}): {па.строка_покрытия(итог)} "
              f"[{итог['пар']} пар, {итог['секунды']}с]", flush=True)
        if арг.write_build_note and итог["состояние"] == "ок":
            строка = па.строка_покрытия(итог, предел=140)
            con2 = _подключить_базу(только_чтение=False)
            try:
                прежнее = con2.execute("SELECT build_note FROM meetings WHERE id=?",
                                       (в["meeting_id"],)).fetchone()[0] or ""
                if "покрытие аудио:" not in прежнее:      # не дублируем при повторном замере
                    con2.execute("UPDATE meetings SET build_note=? WHERE id=?",
                                 (_дописать(прежнее, строка), в["meeting_id"]))
                    con2.commit()
                    print("  build_note дополнен")
            finally:
                con2.close()
        if арг.init_golden:
            golden["встречи"].append({
                "meeting_id": в["meeting_id"], "date": в["date"], "minutes_id": в["minutes_id"],
                "утверждения": [{"текст": s["текст"], "оценка_судьи": s["оценка"],
                                 "метка": None, "комментарий": ""} for s in итог["утверждения"]],
            })
    отчёт["секунды"] = round(time.monotonic() - начало, 1)
    ок = [v for v in отчёт["встречи"] if v["состояние"] == "ок"]
    if ок:
        отчёт["среднее_покрытие"] = round(sum(v["покрытие"] for v in ок) / len(ок), 4)
        отчёт["всего_непокрытых"] = sum(len(v["непокрытые"]) for v in ок)
        print(f"ИТОГО: встреч замерено {len(ок)}/{len(встречи)}, среднее покрытие "
              f"{отчёт['среднее_покрытие']}, непокрытых утверждений {отчёт['всего_непокрытых']} "
              f"(кандидаты в дайджест), {отчёт['секунды']}с")
    if арг.out:
        Path(арг.out).parent.mkdir(parents=True, exist_ok=True)
        Path(арг.out).write_text(json.dumps(отчёт, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"отчёт: {арг.out}")
    if арг.init_golden:
        Path(арг.init_golden).parent.mkdir(parents=True, exist_ok=True)
        Path(арг.init_golden).write_text(json.dumps(golden, ensure_ascii=False, indent=1), encoding="utf-8")
        размечено = sum(1 for v in golden["встречи"] for u in v["утверждения"])
        print(f"golden-структура: {арг.init_golden} ({len(golden['встречи'])} встреч, "
              f"{размечено} утверждений на разметку). Инструкция внутри файла.")
    con.close()
    return отчёт


def _калибровка(арг) -> int:
    """Sweep порога entailment по human-меткам golden: precision/recall/F1 «покрыто».
    «искажено» считается непокрытым и показывается отдельно."""
    данные = json.loads(Path(арг.golden).read_text(encoding="utf-8"))
    пары: list[tuple[float, bool, str]] = []
    for в in данные.get("встречи", []):
        for у in в.get("утверждения", []):
            if у.get("метка") in ("покрыто", "непокрыто", "искажено") and у.get("оценка_судьи") is not None:
                пары.append((float(у["оценка_судьи"]), у["метка"] == "покрыто", у["метка"]))
    if not пары:
        print("golden не размечен (метки null) — калибровать не на чем. Разметьте против АУДИО "
              "по инструкции внутри файла и повторите --golden.")
        return 1
    искажено = sum(1 for _, _, м in пары if м == "искажено")
    строки = []
    for порог in [round(0.1 + 0.05 * i, 2) for i in range(17)]:
        tp = sum(1 for о, з, _ in пары if о >= порог and з)
        fp = sum(1 for о, з, _ in пары if о >= порог and not з)
        fn = sum(1 for о, з, _ in пары if о < порог and з)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        строки.append({"порог": порог, "precision": round(precision, 3), "recall": round(recall, 3),
                       "f1": round(f1, 3), "tp": tp, "fp": fp, "fn": fn})
    лучший = max(строки, key=lambda s: s["f1"])
    отчёт = {"схема": "pokrytie-calibration-1", "утверждений_размечено": len(пары),
             "искажено": искажено, "sweep": строки, "лучший_порог": лучший["порог"],
             "лучший_f1": лучший["f1"]}
    print(f"размечено утверждений: {len(пары)} (искажено: {искажено})")
    for s in строки:
        print(f"  порог {s['порог']:.2f}: P={s['precision']:.3f} R={s['recall']:.3f} F1={s['f1']:.3f}")
    print(f"ЛУЧШИЙ ПОРОГ: {лучший['порог']} (F1={лучший['f1']}) — задать POKRYTIE_THRESHOLD "
          f"или порог= в вызовах; текущий по умолчанию 0.50")
    if арг.out:
        Path(арг.out).write_text(json.dumps(отчёт, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"отчёт калибровки: {арг.out}")
    return 0


def _применить_отчёт(арг) -> int:
    """Дописать строки покрытия из готового JSON-отчёта в meetings.build_note —
    без повторного замера. Бэкап базы делается в главное(). Повтор не дублирует строку."""
    from meetflow.core import pokrytie_audio as па
    отчёт = json.loads(Path(арг.apply_report).read_text(encoding="utf-8"))
    con = _подключить_базу(только_чтение=False)
    записано = 0
    try:
        for в in отчёт.get("встречи", []):
            if в.get("состояние") != "ок" or not в.get("meeting_id"):
                continue
            строка = па.строка_покрытия(в, предел=140)
            прежнее = con.execute("SELECT build_note FROM meetings WHERE id=?",
                                  (в["meeting_id"],)).fetchone()[0] or ""
            if "покрытие аудио:" in прежнее:
                continue
            con.execute("UPDATE meetings SET build_note=? WHERE id=?",
                        (_дописать(прежнее, строка), в["meeting_id"]))
            записано += 1
        con.commit()
    finally:
        con.close()
    print(f"build_note дополнен у {записано} встреч (отчёт {арг.apply_report})")
    return 0


def главное() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    _env_из_env_local()
    sys.path.insert(0, str(КОРЕНЬ))
    разбор = argparse.ArgumentParser(description="P1-6 MF: покрытие протокола против АУДИО (локальный NLI-судья)")
    разбор.add_argument("--meetings", help="id встреч через запятую")
    разбор.add_argument("--last", type=int, default=20, help="последние N встреч (по умолчанию 20)")
    разбор.add_argument("--all", action="store_true", help="все встречи")
    разбор.add_argument("--threshold", type=float, default=None, help="порог «покрыто» (по умолчанию из модуля)")
    разбор.add_argument("--limit-pairs", type=int, default=12000, help="бюджет пар чанк×утверждение на встречу")
    разбор.add_argument("--batch", type=int, default=8, help="размер пакета инференса")
    разбор.add_argument("--out", help="JSON-отчёт замера/калибровки")
    разбор.add_argument("--init-golden", help="golden-структура с оценками судьи (нужна модель)")
    разбор.add_argument("--init-golden-structure", help="golden-структура БЕЗ замера (модель не нужна)")
    разбор.add_argument("--golden", help="размеченный golden-файл → калибровка порога (sweep F1)")
    разбор.add_argument("--write-build-note", action="store_true",
                        help="дописать строку покрытия в meetings.build_note (с бэкапом базы)")
    разбор.add_argument("--apply-report", help="готовый JSON-отчёт замера → build_note без повторного замера")
    арг = разбор.parse_args()
    if арг.threshold is None:
        from meetflow.core import pokrytie_audio as па
        арг.threshold = па.ПОРОГ_ПОКРЫТО
    if арг.write_build_note or арг.apply_report:
        копия = _бэкап_базы()
        print(f"бэкап базы до записи: {копия}")
    if арг.apply_report:
        return _применить_отчёт(арг)
    if арг.golden:
        return _калибровка(арг)
    _замер(арг)
    return 0


# HOOK для production-интеграции (когда core/pipeline.py можно будет править без конфликта сессий):
# после сохранения протокола, офлайн-шагом (не блокируя показ):
#   from meetflow.core import pokrytie_audio
#   итог = pokrytie_audio.оценить_покрытие(текст_расшифровки, meeting["protocol_md"])
#   строка = pokrytie_audio.строка_покрытия(итог)          # → в meetings.build_note
#   pokrytie_audio.записать_журнал(ЖУРНАЛ, итог)           # data/logs/pokrytie_audio.jsonl
#   кандидаты = pokrytie_audio.дайджест_кандидаты(итог)    # → дайджест Tier 1, НЕ карточки
# Судья отдельный от control-цепочки; models.json не меняется. Нет модели — «не мерялось»,
# сборка продолжается.
if __name__ == "__main__":
    raise SystemExit(главное())