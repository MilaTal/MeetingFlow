# -*- coding: utf-8 -*-
"""Golden P2-3 MF на живых протоколах 52–55 (07.12.2026) — зеркало ПЛ faa5aa04.

Что меряет на реальных встречах MF (только чтение живой базы):

    заголовки — старый алгоритм «первая содержательная фраза» против нового
                «Проект — действие — предмет»; считаются плохие (роль/время/мусор/строчная/длина);
    покрытие  — блоки протокола → смысловые темы: старый порог 0.16/3 основы против взвешенной
                привязки (основы+шинглы+цитата+заголовок+проект); mapped и confident;
    сохранность — на КОПИИ базы: частичная перегенерация одной темы с подставной моделью,
                затем сверка id задач и договорённостей/решений до/после (0 потерь).

Живую базу скрипт не меняет: она открывается `mode=ro`, копия делается sqlite backup API.
Эталон — `tests/golden_peregen2_mf_0712.json`; обновить после осознанного изменения:

    python scripts/golden_peregen2_mf_0712.py --update-baseline
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import tempfile
from pathlib import Path

КОРЕНЬ = Path(__file__).resolve().parent.parent
БАЗА = КОРЕНЬ / "data" / "meetflow.db"
ЭТАЛОН = КОРЕНЬ / "tests" / "golden_peregen2_mf_0712.json"
ВСТРЕЧИ = (52, 53, 54, 55)

_ВРЕМЯ = re.compile(r"\b\d{1,2}:\d{2}(?::\d{2})?\b")
_ЗАПОЛНИТЕЛЬ = re.compile(r"^(?:ну|так|да|вот|ага|угу|это|то есть|и вот|а вот|нет|ясно|понятно|хорошо|"
                          r"ладно|давай|значит|короче)\b", re.I)
_РОЛЬ = re.compile(r"^\s*(?:Неизвестный\s+участник|Говорящий\s*\d+|Спикер\s*\d+|Участник\s*\d+|"
                   r"Аккаунт\s*\d+|Пользователь\s*\d+)", re.I)
_МУСОР = re.compile(r"\b(?:ерунда|фигня|капец|пипец|блин|хрен)\b", re.I)
_МЕТКА = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\s+\S+(?:\s+\S+)?\s+")


def _uri(путь: Path) -> str:
    p = путь.resolve().as_posix()
    return ("file://" + p if p.startswith("//") else "file:///" + p) + "?mode=ro"


def _чистая_реплика_старая(строка: str) -> str:
    """Копия `temy_smysl._чистая_реплика` ДО P2-3 (без срезания роли) — для честного «до»."""
    s = (строка or "").strip()
    части = s.split("\t")
    if len(части) >= 3 and _ВРЕМЯ.fullmatch(части[0].strip()):
        return части[2].strip()
    if len(части) == 2 and _ВРЕМЯ.fullmatch(части[0].strip()):
        return части[1].strip()
    s = re.sub(r"^\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s*", "", s)
    s = re.sub(r"^(?:[А-ЯЁ][а-яё\-]+\s+){1,3}[А-ЯЁ][а-яё\-]+:\s+", "", s)
    return s.strip()


def _заголовок_старый(текст: str) -> str:
    """Копия `temy_smysl._заголовок` ДО P2-3: первая фраза из 4+ слов, до 80 знаков."""
    куски = []
    for строка in (текст or "").splitlines():
        t = re.sub(r"\s+", " ", _ВРЕМЯ.sub(" ", _чистая_реплика_старая(строка))).strip()
        if t:
            куски.append(t)
    t = " ".join(куски)
    предложения = [x.strip(" .,:;—-") for x in re.split(r"(?<=[.!?])\s", t) if x.strip()]
    if not предложения:
        return "Обсуждение"
    годные = [п for п in предложения if len(п.split()) >= 4]
    содержательные = [п for п in годные if not _ЗАПОЛНИТЕЛЬ.match(п)]
    выбор = содержательные or годные
    if not выбор:
        return (" ".join(предложения))[:80] or "Обсуждение"
    п = выбор[0]
    return (п[:80].rstrip() + "…") if len(п) > 80 else п


def _плохой(заголовок: str) -> str:
    """Причина, почему заголовок плох; пусто — годный."""
    з = (заголовок or "").strip()
    if not з:
        return "пусто"
    if _РОЛЬ.match(з):
        return "роль вместо темы"
    if _ВРЕМЯ.search(з):
        return "таймкод"
    if _МУСОР.search(з):
        return "мусорная оценка"
    if len(з) > 90:
        return "длиннее 90"
    if з[:1].islower():
        return "строчная буква"
    return ""


def _реестр(conn: sqlite3.Connection, meeting_id: int, aliases: dict[str, str]):
    from meetflow.core import temy_smysl
    row = conn.execute(
        "SELECT text FROM sources WHERE meeting_id=? AND kind='transcript' "
        "AND coalesce(removed_at,'')='' AND length(coalesce(text,''))>0 ORDER BY id DESC LIMIT 1",
        (meeting_id,)).fetchone()
    return (row["text"] if row else "") or "", temy_smysl


def _текст_окон(тема: dict, строки: list[str]) -> str:
    куски = []
    for s, po in тема.get("windows") or []:
        куски.append("\n".join(строки[max(0, s - 1):po]))
    return "\n".join(x for x in куски if x)


def _привязать_старый(блок: dict, темы: list[dict]) -> tuple[str | None, float, int]:
    """Копия `peregen_tem._привязать_блок` ДО P2-3: доля основ, порог 0.16, минимум 3, проект +0.10."""
    from meetflow.core.reestr_tem import _основы
    основы_блока = _основы(блок.get("раскрытие") or блок.get("текст") or "")
    if not основы_блока:
        return None, 0.0, 0
    лучшее: tuple[str | None, float, int] = (None, 0.0, 0)
    for тема in темы:
        общие = len(основы_блока & _основы(тема.get("text") or ""))
        доля = общие / max(1, len(основы_блока))
        if блок.get("проект") and блок["проект"] in (тема.get("projects") or []):
            доля += 0.10
        if (общие, доля) > (лучшее[2], лучшее[1]):
            лучшее = (тема["theme_id"], round(доля, 3), общие)
    if лучшее[2] < 3 and лучшее[1] < 0.16:
        return None, лучшее[1], лучшее[2]
    return лучшее


def _покрытие(темы: list[dict], блоки: list[dict], привязка, порог_уверенности: float) -> dict:
    """Уверенность — по порогу СВОЕГО алгоритма: старый score — доля основ (сильная ≥0.5),
    новый — взвешенная близость (порог ПЛ 0.25). Сравниваем не абсолютные числа, а «сильные» привязки."""
    карта: list[dict] = []
    for блок in блоки:
        tid, score, общих = привязка(блок, темы)
        карта.append({"theme_id": tid, "match": score, "similarity": общих})
    by_theme = {x["theme_id"] for x in карта if x["theme_id"]}
    уверенно = sum(1 for x in карта if x["theme_id"] and x["match"] >= порог_уверенности)
    return {"blocks": len(карта), "mapped": sum(1 for x in карта if x["theme_id"]),
            "confident": уверенно, "themes_with_blocks": len(by_theme),
            "block_coverage": round(sum(1 for x in карта if x["theme_id"]) / max(1, len(карта)), 3),
            "confident_coverage": round(уверенно / max(1, len(карта)), 3)}


def _сохранность(store, meeting_id: int) -> dict:
    задачи = {int(x["id"]) for x in store.q("SELECT id FROM tasks WHERE source_meeting_id=?", (meeting_id,))}
    договорённости = {int(x["id"]) for x in store.q(
        "SELECT id FROM units WHERE meeting_id=? AND kind IN ('agreement','decision')", (meeting_id,))}
    return {"tasks": задачи, "agreements": договорённости}


def _копия(база: Path, куда: Path) -> None:
    src = sqlite3.connect(_uri(база), uri=True)
    dst = sqlite3.connect(str(куда))
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()


def _подставная_модель(тема: dict):
    проект = (тема.get("projects") or [""])[0]

    def модель(system: str, user: str) -> dict:
        блок = (f"**{проект}** – {тема.get('title') or 'Обсуждение'}: обсуждение продолжено." if проект
                else f"**Решение:** {тема.get('title') or 'Обсуждение'} — обсуждение продолжено.")
        return {"protocol_md": блок}
    return модель


def _прогон_сохранности(база: Path, meeting_id: int) -> dict:
    """На копии базы: частичная перегенерация одной темы, сверка id задач/договорённостей."""
    from meetflow.core import peregen_tem
    from meetflow.core.store import Store
    временная = Path(tempfile.mkdtemp(prefix=f"mf-peregen-{meeting_id}-")) / "copy.db"
    _копия(база, временная)
    s = Store(str(временная))
    try:
        row = s.q("SELECT text FROM sources WHERE meeting_id=? AND kind='transcript' "
                  "AND coalesce(removed_at,'')='' AND length(coalesce(text,''))>0 ORDER BY id DESC LIMIT 1",
                  (meeting_id,))
        источник = row[0]["text"] if row else ""
        версия = s.q("SELECT MAX(version) AS v FROM protocol_versions WHERE meeting_id=?", (meeting_id,))
        version = int((версия[0].get("v") if версия else 0) or 0)
        протокол = (s.get("meetings", meeting_id) or {}).get("protocol_md") or ""
        if not version or not протокол:
            return {"status": "skipped", "reason": "нет версии/протокола"}
        peregen_tem.записать_снимок(s, meeting_id, version, источник, протокол)
        карта = peregen_tem.карта_версии(s, meeting_id, version)
        данные = peregen_tem.снимок_из_карты(карта)
        with_blocks = [t for t in данные["themes"] if any(b.get("theme_id") == t.get("theme_id")
                                                          for b in данные["blocks"])]
        if not with_blocks:
            return {"status": "skipped", "reason": "нет темы с блоками"}
        тема = max(with_blocks, key=lambda t: len(peregen_tem._текст_темы(t) or ""))
        до = _сохранность(s, meeting_id)
        итог = peregen_tem.перегенерировать(s, meeting_id, version, [тема["theme_id"]],
                                            "golden P2-3 MF", model=_подставная_модель(тема))
        после = _сохранность(s, meeting_id)
        return {"status": итог.get("status"), "reason": итог.get("reason"),
                "theme_id": тема["theme_id"], "theme_title": тема.get("title"),
                "calls": итог.get("calls"),
                "lost_tasks": sorted(до["tasks"] - после["tasks"]),
                "lost_agreements": sorted(до["agreements"] - после["agreements"])}
    finally:
        s.close()
        for p in временная.parent.glob("*"):
            try:
                p.unlink()
            except OSError:
                pass
        try:
            временная.parent.rmdir()
        except OSError:
            pass


def замер(conn: sqlite3.Connection, база: Path, meeting_id: int, aliases: dict[str, str],
          simulate: bool = True) -> dict:
    from meetflow.core import peregen_tem, protocol_structure
    row = conn.execute("SELECT date, label, protocol_md FROM meetings WHERE id=?", (meeting_id,)).fetchone()
    if row is None:
        raise SystemExit(f"Нет встречи {meeting_id}")
    источник, тс = _реестр(conn, meeting_id, aliases)
    строки = тс.строки_для_тем(источник)
    темы = тс.темы(источник, aliases)
    реестр = peregen_tem.реестр_с_id(источник, aliases)
    до_заголовков = [_заголовок_старый(_текст_окон(т, строки)) for т in темы]
    после_заголовков = [т.get("title") or "" for т in темы]
    плохие_до = [{"title": з, "reason": _плохой(з)} for з in до_заголовков if _плохой(з)]
    плохие_после = [{"title": з, "reason": _плохой(з)} for з in после_заголовков if _плохой(з)]
    блоки = protocol_structure.блоки_протокола(row["protocol_md"] or "")
    до_покрытия = _покрытие(реестр, блоки, _привязать_старый, 0.5)
    после_покрытия = _покрытие(реестр, блоки, lambda b, t: peregen_tem._привязать_блок(b, t)[:3],
                               peregen_tem.ПОРОГ_УВЕРЕННОЙ_ПРИВЯЗКИ)
    сохранность = _прогон_сохранности(база, meeting_id) if simulate else {}
    return {"id": meeting_id, "date": row["date"], "label": row["label"], "themes": len(темы),
            "titles": {"before_bad": len(плохие_до), "after_bad": len(плохие_после),
                       "before_examples": плохие_до[:3], "after_examples": плохие_после[:3],
                       "before_all": до_заголовков, "after_all": после_заголовков},
            "coverage_before": до_покрытия, "coverage_after": после_покрытия,
            "preservation": сохранность}


def _сводка(результаты: list[dict]) -> dict:
    return {str(р["id"]): {"themes": р["themes"],
                           "titles_bad_before": р["titles"]["before_bad"],
                           "titles_bad_after": р["titles"]["after_bad"],
                           "blocks": р["coverage_before"]["blocks"],
                           "mapped_before": р["coverage_before"]["mapped"],
                           "mapped_after": р["coverage_after"]["mapped"],
                           "confident_before": р["coverage_before"]["confident"],
                           "confident_after": р["coverage_after"]["confident"],
                           "themes_with_blocks_before": р["coverage_before"]["themes_with_blocks"],
                           "themes_with_blocks_after": р["coverage_after"]["themes_with_blocks"],
                           "lost_tasks": len(р["preservation"].get("lost_tasks") or []),
                           "lost_agreements": len(р["preservation"].get("lost_agreements") or []),
                           "preservation_status": р["preservation"].get("status")}
            for р in результаты}


def main() -> int:
    parser = argparse.ArgumentParser(description="Golden P2-3 MF 52–55 (живая база только на чтение)")
    parser.add_argument("--db", default=str(БАЗА), help="база MeetFlow (только чтение)")
    parser.add_argument("--meetings", default=",".join(str(x) for x in ВСТРЕЧИ))
    parser.add_argument("--json", help="куда записать метрики (JSON, UTF-8)")
    parser.add_argument("--baseline", default=str(ЭТАЛОН))
    parser.add_argument("--update-baseline", action="store_true")
    parser.add_argument("--no-baseline", action="store_true")
    parser.add_argument("--no-simulate", action="store_true", help="не делать копию и не гонять перегенерацию")
    args = parser.parse_args()

    sys.path.insert(0, str(КОРЕНЬ))
    база = Path(args.db).resolve()
    if not база.exists():
        print(f"Нет базы: {база}", file=sys.stderr)
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    встречи = [int(x) for x in args.meetings.split(",") if x.strip()]
    conn = sqlite3.connect(_uri(база), uri=True)
    conn.row_factory = sqlite3.Row
    try:
        aliases = {}
        for row in conn.execute("SELECT name, aliases FROM projects WHERE deleted=0"):
            try:
                варианты = json.loads(row["aliases"] or "[]")
            except (TypeError, ValueError):
                варианты = []
            aliases[row["name"]] = "; ".join(str(x) for x in варианты if x)
        результаты = [замер(conn, база, mid, aliases, simulate=not args.no_simulate) for mid in встречи]
    finally:
        conn.close()

    сводка = _сводка(результаты)
    print("Golden P2-3 MF (живая база только на чтение; копия для перегенерации)")
    for р in результаты:
        t, до, после = р["titles"], р["coverage_before"], р["coverage_after"]
        print(f"  {р['id']} ({р['date']}): тем {р['themes']}, заголовки плохие {t['before_bad']} → "
              f"{t['after_bad']}; блоков {до['blocks']}, привязано {до['mapped']} → {после['mapped']}, "
              f"уверенно {до['confident']} → {после['confident']}, тем с блоками "
              f"{до['themes_with_blocks']} → {после['themes_with_blocks']}; сохранность "
              f"{р['preservation'].get('status')}, потерь задач "
              f"{len(р['preservation'].get('lost_tasks') or [])}, договорённостей "
              f"{len(р['preservation'].get('lost_agreements') or [])}")
        for x in t["after_examples"]:
            print(f"      после всё ещё плохой: «{x['title'][:70]}» — {x['reason']}")

    плохо: list[str] = []
    for р in результаты:
        if р["titles"]["after_bad"] > р["titles"]["before_bad"]:
            плохо.append(f"{р['id']}: плохих заголовков стало больше")
        if р["coverage_after"]["mapped"] < р["coverage_before"]["mapped"]:
            плохо.append(f"{р['id']}: привязанных блоков стало меньше")
        if (р["preservation"].get("lost_tasks") or р["preservation"].get("lost_agreements")):
            плохо.append(f"{р['id']}: потеряны задачи/договорённости")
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
