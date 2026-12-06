# -*- coding: utf-8 -*-
"""P2-3 MF, второй прогон (07.12.2026): зеркало Планёрки faa5aa04 — пять пунктов.

1. Заголовки тем — детерминированное «Проект — действие — предмет», без «Неизвестный участник».
2. Привязка блок→тема — основы/шинглы/цитата/проект, тема без блоков помечена «нет блоков».
3. Частичная проверка — формат нового блока, факты/опора только по окну темы, чужие задачи целы.
4. Позиционирование — тема из разных H2 не переезжает молча, перенос фиксируется в build_note.
5. Пакет тем за прогон, Quick «по темам» одним ответом, TTL/сжатие снимков.

Только стенд: модель подменена функцией, база — `:memory:` или временная.
"""
from __future__ import annotations

import datetime
import json
from pathlib import Path

from fastapi.testclient import TestClient

from meetflow.core import peregen_tem, protocol_structure, temy_smysl
from meetflow.web.app import create_app

ИСТОЧНИК = "\n".join([
    "00:00:10\tИванов Иван\tОбсудили поставку окон на Курск, доставка завтра, 500 коробок.",
    "00:00:20\tПетров Пётр\tПо монтажу заканчиваем ШМР, мебель после воды.",
    "00:01:00\tИванов Иван\tНачали тему бюджета, 70 процентов оплаты, срок 20.12.2026.",
    "00:01:20\tПетров Пётр\tБюджет согласован, директор Соколов подтвердил.",
])

ПРОТОКОЛ = (
    "## Общие вопросы\n\n"
    "**Курск** – Завтра доставка окон на Курск, 500 коробок.\n\n"
    "## Бюджет\n\n"
    "**Бюджет** – Оплата 70 процентов, срок 20.12.2026.\n"
)

H = {"X-Requested-With": "erp-webapp", "X-User-Role": "super_admin", "X-User-Name": "admin"}


def _простое(store, дата="2026-12-07", протокол=ПРОТОКОЛ, источник=ИСТОЧНИК):
    pid = store.insert("projects", name="Курск", theme="erp_rollout")
    mid = store.insert("meetings", project_id=pid, date=дата, label="Планёрка", protocol_md=протокол,
                       protocol_built_at="2026-12-07T10:00:00", build_note="")
    store.insert("protocol_versions", meeting_id=mid, version=1, protocol_md=протокол, built_at="2026-12-07T10:00:00")
    store.insert("sources", meeting_id=mid, name="запись.txt", kind="transcript", text=источник)
    return pid, mid


def _тема(tid: str, title: str, text: str, project: str = "", windows=None) -> dict:
    return {"theme_id": tid, "title": title,
            "подпись": (project + " — " if project else "") + title,
            "line_from": 1, "line_to": 1, "windows": windows or [[1, 1]],
            "weight": len(text), "реплик": 1, "projects": [project] if project else [],
            "kind": "обсуждение", "цитата": text[:100],
            "text_sha": peregen_tem._sha(peregen_tem._норм(text)), "text": text}


def _блок(bid: str, tid: str, version: int, line: int, text: str, section: str = "",
          project: str = "", match: float = 1.0) -> dict:
    return {"block_id": bid, "theme_id": tid, "version": version, "index": line, "line": line,
            "section": section, "project": project, "text": text,
            "text_sha": peregen_tem._sha(peregen_tem._норм(text)), "match": match,
            "similarity": 9, "match_reason": "тест"}


def _карта(store, mid: int, version: int, темы: list[dict], блоки: list[dict],
           протокол: str | None = None) -> int:
    реестр = {"version": 2, "themes": темы, "source_digest": peregen_tem._sha(ИСТОЧНИК),
              "protocol_digest": peregen_tem._sha(протокол if протокол is not None else ПРОТОКОЛ)}
    return store.insert("theme_snapshots", meeting_id=mid, version=version,
                        source_digest=реестр["source_digest"], protocol_digest=реестр["protocol_digest"],
                        registry_json=json.dumps(реестр, ensure_ascii=False),
                        blocks_json=json.dumps(блоки, ensure_ascii=False),
                        created_at="2026-12-07T10:00:00")


def _карта_по_умолчанию(store, mid: int, version: int = 1) -> int:
    темы = [_тема("t-a", "Курск — обсудить поставку окон", "поставка окон на Курск доставка завтра 500 коробок", "Курск"),
            _тема("t-b", "Бюджет — согласовать оплату", "бюджет оплата 70 процентов срок 20.12.2026", "Бюджет")]
    блоки = [
        _блок("b-a", "t-a", version, 2, "**Курск** – Завтра доставка окон на Курск, 500 коробок.",
              "Общие вопросы", "Курск"),
        _блок("b-b", "t-b", version, 6, "**Бюджет** – Оплата 70 процентов, срок 20.12.2026.",
              "Бюджет", "Бюджет"),
    ]
    return _карта(store, mid, version, темы, блоки)


def _модель_по_теме(system: str, user: str) -> dict:
    if "Курск" in user:
        return {"protocol_md": "**Курск** – Поставка окон на Курск подтверждена, 500 коробок."}
    return {"protocol_md": "**Бюджет** – Оплата 70 процентов согласована, срок 20.12.2026."}


# ---------------------------------------------------------------------------------------------------------------------
# 1. Заголовки тем
# ---------------------------------------------------------------------------------------------------------------------

def test_заголовок_проект_действие_объект():
    текст = ("00:00:10\tИванов Иван\tПосмотрели замечания по договору с проектировщиками.\n"
             "00:00:20\tПетров Пётр\tЗаключили договор с архитектором по Курску, оплата 50 процентов.")
    заголовок = temy_smysl.заголовок_темы(текст, ["Курск261"])
    assert заголовок.startswith("Курск261 — ")
    assert "заключить" in заголовок
    assert "договор" in заголовок
    assert "Посмотрели" not in заголовок


def test_заголовок_срезает_неизвестного_участника():
    текст = ("[00:00:02] Неизвестный участник: Но.\n"
             "[00:00:14] Неизвестный участник: Угу.\n"
             "[00:00:20] Минеев Анатолий: Заключили договор с архитектором.")
    заголовок = temy_smysl.заголовок_темы(текст, ["Курск261"])
    assert "Неизвестный" not in заголовок
    assert "участник" not in заголовок.lower()
    assert заголовок.startswith("Курск261 — ")


def test_заголовок_срезает_говорящего():
    заголовок = temy_smysl.заголовок_темы("Говорящий 1: Согласовали бюджет на завтра.", [])
    assert "Говорящий" not in заголовок
    assert "Согласовали" not in заголовок or "согласовать" in заголовок.lower()


def test_заголовок_без_проекта_начинается_с_общего():
    заголовок = temy_smysl.заголовок_темы("Согласовали бюджет на завтра, 70 процентов.", [])
    assert заголовок.startswith("Общее — ")


def test_заголовок_мусорная_фраза_не_становится_названием():
    заголовок = temy_smysl.заголовок_темы("Какая ерунда, там какой-то Ферри Кучеренко, еще что-то.", [])
    assert "ерунда" not in заголовок.lower()
    assert "Ферри" not in заголовок
    assert заголовок in ("Обсуждение", "Общее — обсуждение")


def test_заголовок_не_начинается_со_строчной_буквы():
    for текст in ("надо посмотреть замечания по договору", "и вот, заключили договор"):
        заголовок = temy_smysl.заголовок_темы(текст, [])
        assert заголовок[0].isupper()


def test_заголовок_не_длиннее_90_знаков():
    длинный = "Заключили договор с архитектором " + "по объекту " * 30
    заголовок = temy_smysl.заголовок_темы(длинный, ["Курск261"])
    assert len(заголовок) <= 90


def test_стабильный_id_не_меняется_от_заголовка():
    а = {"title": "Старое имя", "windows": [[5, 8]], "projects": ["Курск261"]}
    б = {"title": "Новое имя", "windows": [[5, 8]], "projects": ["Курск261"]}
    assert peregen_tem.стабильный_id(а) == peregen_tem.стабильный_id(б)


def test_стабильный_id_меняется_от_окна_и_проекта():
    а = {"title": "Тема", "windows": [[5, 8]], "projects": ["Курск261"]}
    б = {"title": "Тема", "windows": [[9, 12]], "projects": ["Курск261"]}
    в = {"title": "Тема", "windows": [[5, 8]], "projects": ["Другой"]}
    assert peregen_tem.стабильный_id(а) != peregen_tem.стабильный_id(б)
    assert peregen_tem.стабильный_id(а) != peregen_tem.стабильный_id(в)


# ---------------------------------------------------------------------------------------------------------------------
# 2. Привязка блок→тема и покрытие
# ---------------------------------------------------------------------------------------------------------------------

def test_блок_привязан_к_теме_по_основам():
    темы = peregen_tem.реестр_с_id(ИСТОЧНИК, {})
    блок = {"раскрытие": "Завтра доставка окон на Курск, 500 коробок.", "проект": "Курск"}
    tid, score, общих, причина = peregen_tem._привязать_блок(блок, темы)
    assert tid and score >= peregen_tem.ПОРОГ_БЛОК_ТЕМА and общих >= 2


def test_блок_о_другом_предмете_не_привязан():
    тема = _тема("t-a", "Окна", "поставка окон на Курск доставка завтра 500 коробок", "Курск")
    блок = {"раскрытие": "Кровля фасад стропила водосток утеплитель пароизоляция мембрана.", "проект": ""}
    tid, score, общих, _ = peregen_tem._привязать_блок(блок, [тема])
    assert tid is None


def test_проектный_сигнал_сильнее_лексики():
    тема = _тема("t-a", "Курск", "совсем другие слова про объект", "Курск")
    блок = {"раскрытие": "**Курск** – Работы идут по графику.", "проект": "Курск"}
    tid, score, _, причина = peregen_tem._привязать_блок(блок, [тема])
    assert tid == "t-a" and причина == "проект"


def test_снимок_считает_метрики_покрытия():
    данные = peregen_tem.снимок(ИСТОЧНИК, ПРОТОКОЛ, 1, {},
                                peregen_tem.реестр_с_id(ИСТОЧНИК, {}))
    for ключ in ("blocks_total", "blocks_mapped", "blocks_confident", "block_coverage",
                 "confident_coverage", "themes_total", "themes_with_blocks", "theme_coverage"):
        assert ключ in данные
    assert данные["blocks_total"] >= данные["blocks_mapped"] >= данные["blocks_confident"] >= 0
    assert 0.0 <= данные["block_coverage"] <= 1.0


def test_тема_без_блоков_помечена_на_экране(store):
    _pid, mid = _простое(store)
    _карта(store, mid, 1, [_тема("t-empty", "Пустая", "нет блоков")], [])
    экран = peregen_tem.темы_для_экрана(store, mid)
    тема = экран["themes"][0]
    assert тема["нет_блоков"] is True and тема["можно"] is False
    assert тема["статус"] == "нет блоков"
    assert "text" not in тема and "text_z" not in тема


def test_diff_помечает_тему_без_блоков_нельзя(store):
    _pid, mid = _простое(store)
    тема = _тема("t-empty", "Пустая", "старое окно без блока", windows=[[1, 2]])
    _карта(store, mid, 1, [тема], [])
    итог = peregen_tem.дифф_источника(store, mid, "00:00:10\tИванов Иван\tНовое окно, 999 коробок.")
    if итог["items"]:
        assert all(x["можно"] is False for x in итог["items"])


def test_ручка_отказывает_теме_без_блоков(tmp_path):
    c, st, pid, mid = _клиент(tmp_path)
    _карта(st, mid, 1, [_тема("t-empty", "Пустая", "нет блоков")], [])
    r = c.post(f"/meetings/{mid}/themes/regenerate", json={"theme_ids": ["t-empty"], "confirm": True},
               headers={**H, "X-User-Id": str(_админ(st))})
    assert r.status_code == 422 and "нет блоков" in r.text


# ---------------------------------------------------------------------------------------------------------------------
# 3. Частичная проверка нового блока/темы
# ---------------------------------------------------------------------------------------------------------------------

def test_блоки_протокола_видят_разделы_и_проекты():
    блоки = protocol_structure.блоки_протокола(ПРОТОКОЛ)
    assert [b["section"] if "section" in b else b["раздел"] for b in блоки] == ["Общие вопросы", "Бюджет"]
    assert блоки[0]["проект"] == "Курск" and блоки[1]["проект"] == "Бюджет"
    assert блоки[0]["line"] == 2 and блоки[1]["line"] == 6


def test_блоки_протокола_не_берут_таблицу_задач():
    md = ("## Поставленные на встрече\n\n| № | Задача |\n|---|---|\n| 1 | Сделать |\n\n"
          "## Решения\n\n**Решение:** Утвердили бюджет.\n")
    блоки = protocol_structure.блоки_протокола(md)
    assert len(блоки) == 1 and блоки[0]["раскрытие"] == "Утвердили бюджет."


def test_проверить_блоки_видит_пустое_сырое_и_длинное():
    отчёт = protocol_structure.проверить_блоки(
        ["", "**Курск** – [00:01:00] Говорящий 1: сырой текст", "**Курск** – " + "очень длинный " * 100])
    assert отчёт["ok"] is False
    assert any("пуст" in x for x in отчёт["issues"])
    assert any("сыр" in x for x in отчёт["issues"])
    assert any("длиннее" in x for x in отчёт["issues"])


def test_частичная_останавливается_на_плохом_формате(store):
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)

    def плохая(system, user):
        return {"protocol_md": "**Курск** – " + "слово " * 200}

    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a"], "тест", model=плохая)
    assert итог["status"] == "stopped"
    assert "проверка" in итог["reason"].lower() or "длиннее" in итог["reason"]
    assert store.q("SELECT id FROM protocol_versions WHERE meeting_id=?", (mid,)).__len__() == 1
    assert store.q("SELECT id FROM cards WHERE meeting_id=? AND kind='theme_check'", (mid,))


def test_частичная_сверяет_факты_только_по_окну_темы(store):
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)

    def без_фактов(system, user):
        return {"protocol_md": "**Курск** – Поставка подтверждена."}

    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a"], "тест", model=без_фактов)
    assert итог["status"] == "applied"
    заметка = store.get("meetings", mid)["build_note"] or ""
    assert "частичная проверка" in заметка
    assert "факты" in заметка.lower()


def test_частичная_не_теряет_чужие_задачи_и_договорённости(store):
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)
    своя = store.insert("tasks", description="Чужая задача другой темы", status="active", source_meeting_id=mid,
                        date_set="2026-12-07")
    дог = store.insert("units", meeting_id=mid, kind="agreement", text="Чужая договорённость другой темы",
                       status="active")
    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a"], "тест", model=_модель_по_теме)
    assert итог["status"] == "applied"
    assert store.get("tasks", своя)["status"] == "active"
    assert store.get("units", дог)["status"] == "active"
    assert "lost_tasks" not in (итог.get("save_check") or {})


def test_частичное_сохранение_не_теряет_блоки(store):
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)
    было = len(protocol_structure.блоки_протокола(store.get("meetings", mid)["protocol_md"]))
    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a"], "тест", model=_модель_по_теме)
    assert итог["status"] == "applied"
    после = len(protocol_structure.блоки_протокола(store.get("meetings", mid)["protocol_md"]))
    assert после >= было


def test_проверка_новых_блоков_даёт_мягкую_строку_фактов():
    проверка = peregen_tem.проверить_новые_блоки(
        ["**Курск** – Поставка подтверждена."], "00:00:10\tИванов\t500 коробок, срок 20.12.2026.",
        _тема("t-a", "Курск", "500 коробок срок 20.12.2026"))
    assert проверка["ok"] is True
    assert проверка["facts_lost"]
    assert "частичная проверка" in проверка["note"]


def test_проверка_новых_блоков_видит_смешанный_алфавит():
    проверка = peregen_tem.проверить_новые_блоки(
        ["**Курск** – Quadrosоft запущен в работу по объекту."], "Курск Quadrosоft запуск")
    assert проверка["ok"] is False
    assert any("смешан" in x.lower() for x in проверка["issues"])


# ---------------------------------------------------------------------------------------------------------------------
# 4. Позиционирование темы из разных H2
# ---------------------------------------------------------------------------------------------------------------------

def test_замена_не_переезжает_молча_и_фиксирует_перенос():
    content = ("## Общие вопросы\n\n**Курск** – Первый блок темы.\n\n"
               "## Стройка\n\n**Курск** – Второй блок темы.\n")
    записи = [
        _блок("b1", "t-a", 1, 2, "**Курск** – Первый блок темы.", "Общие вопросы", "Курск"),
        _блок("b2", "t-a", 1, 6, "**Курск** – Второй блок темы.", "Стройка", "Курск"),
    ]
    чистые, конфликты = peregen_tem._индексы(content, записи)
    новый, перенос = peregen_tem._заменить_с_переносом(content, чистые, конфликты,
                                                       ["**Курск** – Новый блок темы."])
    assert "**Курск** – Новый блок темы." in новый
    assert "Первый блок темы" not in новый and "Второй блок темы" not in новый
    assert перенос and перенос[0]["из"] == "Стройка" and перенос[0]["в"] == "Общие вопросы"
    assert новый.index("Новый блок темы") < новый.index("## Стройка")


def test_перенос_попадает_в_build_note(store):
    content = ("## Общие вопросы\n\n**Курск** – Первый блок темы.\n\n"
               "## Стройка\n\n**Курск** – Второй блок темы.\n")
    _pid, mid = _простое(store, протокол=content)
    темы = [_тема("t-a", "Курск", "поставка окон Курск 500 коробок", "Курск")]
    блоки = [
        _блок("b1", "t-a", 1, 2, "**Курск** – Первый блок темы.", "Общие вопросы", "Курск"),
        _блок("b2", "t-a", 1, 6, "**Курск** – Второй блок темы.", "Стройка", "Курск"),
    ]
    _карта(store, mid, 1, темы, блоки, протокол=content)

    def модель(system, user):
        return {"protocol_md": "**Курск** – Новый блок темы."}

    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a"], "тест", model=модель)
    assert итог["status"] == "applied"
    assert итог["section_moves"]
    заметка = store.get("meetings", mid)["build_note"] or ""
    assert "перенос разделов" in заметка


# ---------------------------------------------------------------------------------------------------------------------
# 5. Пакет тем, Quick «по темам», TTL/сжатие
# ---------------------------------------------------------------------------------------------------------------------

def test_пакет_двух_тем_одна_версия(store):
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)
    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a", "t-b"], "тест", model=_модель_по_теме)
    assert итог["status"] == "applied" and итог["applied_themes"] == 2
    assert len(store.q("SELECT id FROM protocol_versions WHERE meeting_id=?", (mid,))) == 2
    текст = store.get("meetings", mid)["protocol_md"]
    assert "Поставка окон на Курск подтверждена" in текст
    assert "Оплата 70 процентов согласована" in текст


def test_пакет_уважает_общий_бюджет(store):
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)
    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a", "t-b"], "тест", model=_модель_по_теме,
                                        бюджет=peregen_tem._Бюджет(вызовов=-1))
    assert итог["status"] == "stopped" and "бюджет" in итог["reason"]
    assert len(store.q("SELECT id FROM protocol_versions WHERE meeting_id=?", (mid,))) == 1


def test_пакет_пропускает_тему_без_блоков_и_делает_остальные(store):
    _pid, mid = _простое(store)
    темы = [_тема("t-empty", "Пустая", "нет блоков"),
            _тема("t-a", "Курск", "поставка окон Курск 500 коробок", "Курск")]
    блоки = [_блок("b-a", "t-a", 1, 2, "**Курск** – Завтра доставка окон на Курск, 500 коробок.",
                   "Общие вопросы", "Курск")]
    _карта(store, mid, 1, темы, блоки)
    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-empty", "t-a"], "тест", model=_модель_по_теме)
    assert итог["status"] == "applied"
    статусы = {x["theme_id"]: x["status"] for x in итог["themes"]}
    assert статусы["t-empty"] == "conflict" and статусы["t-a"] == "applied"


def test_модель_не_подключена_протокол_не_меняется(store):
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)
    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a"], "тест")
    assert итог["status"] == "stopped" and "модель" in итог["reason"]
    assert len(store.q("SELECT id FROM protocol_versions WHERE meeting_id=?", (mid,))) == 1


def test_ручка_пакета_принимает_несколько_тем(tmp_path, monkeypatch):
    c, st, pid, mid = _клиент(tmp_path)
    _карта_по_умолчанию(st, mid)
    monkeypatch.setattr(peregen_tem, "запустить_фоново", lambda *a, **k: {"status": "started"})
    r = c.post(f"/meetings/{mid}/themes/regenerate", json={"theme_ids": ["t-a", "t-b"], "confirm": True},
               headers={**H, "X-User-Id": str(_админ(st))})
    assert r.status_code == 202 and r.json()["status"] == "started"


def test_ручка_пакета_ограничивает_число_тем(tmp_path):
    c, st, pid, mid = _клиент(tmp_path)
    _карта_по_умолчанию(st, mid)
    много = [f"t-{i}" for i in range(peregen_tem.МАКСИМУМ_ТЕМ_ЗА_ПРОГОН + 1)]
    r = c.post(f"/meetings/{mid}/themes/regenerate", json={"theme_ids": много, "confirm": True},
               headers={**H, "X-User-Id": str(_админ(st))})
    assert r.status_code == 422


def test_quick_по_темам_фильтрует_и_группирует(store):
    _pid, mid = _простое(store)
    новая = ПРОТОКОЛ + "\n**Курск** – Добавили абзац про кровлю.\n"
    store.insert("protocol_versions", meeting_id=mid, version=2, protocol_md=новая, built_at="2026-12-07T11:00:00")
    store.update("meetings", mid, protocol_md=новая)
    _карта_по_умолчанию(store, mid, 1)
    блоки_новые = [
        _блок("b-a", "t-a", 2, 2, "**Курск** – Завтра доставка окон на Курск, 500 коробок.",
              "Общие вопросы", "Курск"),
        _блок("b-c", "t-a", 2, 4, "**Курск** – Добавили абзац про кровлю.", "Общие вопросы", "Курск"),
    ]
    _карта(store, mid, 2, [_тема("t-a", "Курск", "поставка окон Курск 500 коробок", "Курск")], блоки_новые,
           протокол=новая)
    итог = peregen_tem.изменения_протокола(store, mid, ["t-a"])
    assert итог["available"] and итог["по_темам"]
    assert all(x["theme_id"] == "t-a" for x in итог["items"])
    assert итог["по_темам"][0]["title"] == "Курск"


def test_ручка_quick_по_темам_одним_запросом(tmp_path):
    c, st, pid, mid = _клиент(tmp_path)
    новая = ПРОТОКОЛ + "\n**Курск** – Добавили абзац про кровлю.\n"
    st.insert("protocol_versions", meeting_id=mid, version=2, protocol_md=новая, built_at="2026-12-07T11:00:00")
    st.update("meetings", mid, protocol_md=новая)
    _карта(st, mid, 1, [], [])
    _карта(st, mid, 2, [_тема("t-a", "Курск", "окна")],
           [_блок("b-c", "t-a", 2, 4, "**Курск** – Добавили абзац про кровлю.", "Общие вопросы", "Курск")],
           протокол=новая)
    r = c.get(f"/meetings/{mid}/changes?themes=t-a", headers={**H, "X-User-Id": str(_админ(st))})
    assert r.status_code == 200
    assert r.json()["по_темам"] and r.json()["по_темам"][0]["theme_id"] == "t-a"


def test_quick_без_фильтра_группирует_все(store):
    _pid, mid = _простое(store)
    новая = ПРОТОКОЛ + "\n**Курск** – Добавили абзац про кровлю.\n"
    store.insert("protocol_versions", meeting_id=mid, version=2, protocol_md=новая, built_at="2026-12-07T11:00:00")
    _карта(store, mid, 2, [], [])
    итог = peregen_tem.изменения_протокола(store, mid)
    assert "по_темам" in итог and isinstance(итог["по_темам"], list)


def test_снимок_хранит_сжатый_текст(store):
    _pid, mid = _простое(store)
    peregen_tem.записать_снимок(store, mid, 1, ИСТОЧНИК, ПРОТОКОЛ)
    карта = peregen_tem.карта_версии(store, mid, 1)
    тема = peregen_tem.снимок_из_карты(карта)["themes"][0]
    assert "text_z" in тема and "text" not in тема
    assert peregen_tem._текст_темы(тема)
    блок = peregen_tem.снимок_из_карты(карта)["blocks"][0]
    assert блок.get("text_z")


def test_старый_снимок_читается_и_сжимается(store):
    _pid, mid = _простое(store)
    тема = _тема("t-a", "Курск", "старый полный текст")
    блок = _блок("b-a", "t-a", 1, 2, "**Курск** – Старый блок.")
    карта_id = _карта(store, mid, 1, [тема], [блок])
    карта = store.get("theme_snapshots", карта_id)
    assert peregen_tem.сжать_снимок(store, карта) is True
    карта = store.get("theme_snapshots", карта_id)
    тема_хранение = peregen_tem.снимок_из_карты(карта)["themes"][0]
    assert "text_z" in тема_хранение
    assert peregen_tem._текст_темы(тема_хранение) == "старый полный текст"


def test_ttl_удаляет_старые_снимки_и_хранит_текущий(store):
    _pid, mid = _простое(store)
    for version in range(1, 6):
        store.insert("protocol_versions", meeting_id=mid, version=version, protocol_md=ПРОТОКОЛ,
                     built_at="2026-12-07T10:00:00")
        карта = _карта(store, mid, version, [], [])
        store.update("theme_snapshots", карта,
                     created_at=(datetime.datetime.now() - datetime.timedelta(days=200)).isoformat(timespec="seconds"))
    итог = peregen_tem.почистить_снимки(store, mid, ttl_days=90, keep_versions=2)
    assert итог["удалено"] >= 3
    assert peregen_tem.карта_версии(store, mid, 5) is not None


def test_миграция_снимков_возвращает_счётчики(store):
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)
    итог = peregen_tem.мигрировать_снимки(store)
    assert set(итог) == {"удалено", "сжато", "осталось"}


def test_таблица_снимков_есть_в_схеме(store):
    rows = store.q("SELECT name FROM sqlite_master WHERE type='table' AND name='theme_snapshots'")
    assert rows and rows[0]["name"] == "theme_snapshots"


# ---------------------------------------------------------------------------------------------------------------------
# Веб-стенд
# ---------------------------------------------------------------------------------------------------------------------

def _админ(store) -> int:
    return store.insert("accounts", login=None, full_name="Админ", role="super_admin", password_hash="",
                        active=1, confirmed=1)


def _клиент(tmp_path):
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    c = TestClient(app)
    st = app.state.store
    pid, mid = _простое(st)
    return c, st, pid, mid


def test_pipeline_метод_частичной_перегенерации(store, make_pipe, monkeypatch):
    """Веб-слой идёт через MeetingPipeline: бюджет прогона, JSON модели и замена блоков."""
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)
    pipe = make_pipe()
    monkeypatch.setattr(pipe, "_call",
                        lambda *a, **k: {"protocol_md": "**Курск** – Поставка окон на Курск подтверждена, 500 коробок."})
    итог = pipe.перегенерировать_темы(mid, 1, ["t-a"], "тест пайплайна")
    assert итог["status"] == "applied" and итог["applied_themes"] == 1
    assert "Поставка окон на Курск подтверждена" in store.get("meetings", mid)["protocol_md"]


def test_карта_пересобирается_после_правки_полотна(store):
    """Ручная правка подняла версию, карты у неё нет — чтение не показывает устаревшую карту."""
    _pid, mid = _простое(store)
    новое = ПРОТОКОЛ.replace("500 коробок", "480 коробок")
    store.insert("protocol_versions", meeting_id=mid, version=2, protocol_md=новое,
                 model="правка на полотне", built_at="2026-12-07T12:00:00")
    store.update("meetings", mid, protocol_md=новое)
    карта = peregen_tem.обеспечить_карту(store, mid, 2)
    assert карта and int(карта["version"]) == 2
    данные = peregen_tem.снимок_из_карты(карта)
    assert данные["protocol_digest"] == peregen_tem._sha(новое)
    assert store.q("SELECT id FROM theme_snapshots WHERE meeting_id=? AND version=2", (mid,))


def test_пакет_вторая_тема_после_сдвига_строк(store):
    """Первая тема дала два блока (строки сдвинулись) — вторая всё равно заменяется в своём месте."""
    _pid, mid = _простое(store)
    _карта_по_умолчанию(store, mid)

    def две_темы(system, user):
        if "Курск" in user:
            return {"protocol_md": ("**Курск** – Поставка окон подтверждена, 500 коробок.\n\n"
                                    "**Курск** – Монтаж ШМР закончен, мебель после воды.")}
        return {"protocol_md": "**Бюджет** – Оплата 70 процентов согласована, срок 20.12.2026."}

    итог = peregen_tem.перегенерировать(store, mid, 1, ["t-a", "t-b"], "тест сдвига", model=две_темы)
    assert итог["status"] == "applied" and итог["applied_themes"] == 2
    текст = store.get("meetings", mid)["protocol_md"]
    assert "Монтаж ШМР закончен" in текст
    assert "Оплата 70 процентов согласована" in текст
    assert "Завтра доставка окон" not in текст
