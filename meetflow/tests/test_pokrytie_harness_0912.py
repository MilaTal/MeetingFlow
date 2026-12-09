# -*- coding: utf-8 -*-
"""P1-6 (09.12.2026), зеркало MF: тесты харнесса замера/калибровки покрытия против АУДИО.

Модель не требуется: выбор встреч, golden-структура без замера, sweep-калибровка порога
по human-меткам, честный отказ калибровать неразмеченный golden. База — временная sqlite.
Зеркало ПЛ: planerka/webapp/tests/test_pokrytie_harness_0912.py (та же логика, схема MF).
"""
import argparse
import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

СКРИПТ = Path(__file__).resolve().parents[1] / "scripts" / "pokrytie_audio_zamer_mf_0912.py"


@pytest.fixture()
def харнесс():
    spec = importlib.util.spec_from_file_location("pokrytie_zamer_mf_test", СКРИПТ)
    модуль = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(модуль)
    return модуль


@pytest.fixture()
def база(tmp_path, харнесс, monkeypatch):
    путь = tmp_path / "meetflow.db"
    con = sqlite3.connect(путь)
    con.executescript("""
        CREATE TABLE meetings (id INTEGER PRIMARY KEY, date TEXT, protocol_md TEXT,
            build_note TEXT, deleted_at TEXT);
        CREATE TABLE sources (id INTEGER PRIMARY KEY, meeting_id INTEGER, kind TEXT,
            text TEXT, removed_at TEXT);
        INSERT INTO meetings VALUES (1, '2026-12-01', '## Раздел\n\nГруз передан на склад сегодня.', NULL, NULL);
        INSERT INTO meetings VALUES (2, '2026-12-02', '## Раздел\n\nМонтаж уголков закончен вчера.', NULL, NULL);
        INSERT INTO meetings VALUES (3, '2026-12-03', '## Раздел\n\nУдалённая встреча.', NULL, '2026-12-04');
    """)
    con.commit()
    con.close()
    monkeypatch.setattr(харнесс, "БАЗА", путь)
    return путь


def _арг(**kw):
    base = dict(meetings=None, last=20, all=False, threshold=0.5, limit_pairs=12000, batch=8,
                out=None, init_golden=None, init_golden_structure=None, golden=None,
                write_build_note=False, apply_report=None)
    base.update(kw)
    return argparse.Namespace(**base)


def test_выбор_встреч_последние_и_по_списку(харнесс, база):
    con = sqlite3.connect(база)
    все = харнесс._встречи(con, _арг(all=True))
    assert [v["meeting_id"] for v in все] == [2, 1]  # удалённая не берётся, порядок date DESC
    последние = харнесс._встречи(con, _арг(last=1))
    assert [v["meeting_id"] for v in последние] == [2]
    по_списку = харнесс._встречи(con, _арг(meetings="1"))
    assert [v["meeting_id"] for v in по_списку] == [1]
    con.close()


def test_golden_структура_без_модели(харнесс, база, tmp_path):
    путь = tmp_path / "golden.json"
    харнесс._замер(_арг(init_golden_structure=str(путь), all=True))
    данные = json.loads(путь.read_text(encoding="utf-8"))
    assert данные["схема"] == харнесс.СХЕМА_GOLDEN
    assert данные["инструкция"] and len(данные["встречи"]) == 2
    у = данные["встречи"][0]["утверждения"][0]
    assert у["метка"] is None and у["оценка_судьи"] is None and у["текст"]


def test_текст_записи_из_sources(харнесс, база):
    con = sqlite3.connect(база)
    con.execute("INSERT INTO sources VALUES (1, 1, 'transcript', "
                "'[00:01:00] Минеев Анатолий: Груз передан на склад сегодня.', NULL)")
    con.commit()
    текст = харнесс._текст_записи(con, 1)
    assert "Груз передан на склад" in текст
    con.close()


def test_калибровка_sweep_по_меткам(харнесс, tmp_path):
    golden = {"схема": "pokrytie-golden-1", "встречи": [{"meeting_id": 1, "утверждения": [
        {"текст": "а", "оценка_судьи": 0.92, "метка": "покрыто"},
        {"текст": "б", "оценка_судьи": 0.81, "метка": "покрыто"},
        {"текст": "в", "оценка_судьи": 0.12, "метка": "непокрыто"},
        {"текст": "г", "оценка_судьи": 0.31, "метка": "искажено"},
        {"текст": "д", "оценка_судьи": 0.44, "метка": "непокрыто"},
    ]}]}
    путь = tmp_path / "golden.json"
    путь.write_text(json.dumps(golden, ensure_ascii=False), encoding="utf-8")
    отчёт = tmp_path / "calibration.json"
    код = харнесс._калибровка(_арг(golden=str(путь), out=str(отчёт)))
    assert код == 0
    данные = json.loads(отчёт.read_text(encoding="utf-8"))
    assert данные["утверждений_размечено"] == 5 and данные["искажено"] == 1
    assert 0.45 <= данные["лучший_порог"] <= 0.81 and данные["лучший_f1"] == 1.0
    assert len(данные["sweep"]) == 17


def test_калибровка_неразмеченный_golden_честный_отказ(харнесс, tmp_path):
    golden = {"встречи": [{"утверждения": [{"текст": "а", "оценка_судьи": 0.9, "метка": None}]}]}
    путь = tmp_path / "golden.json"
    путь.write_text(json.dumps(golden), encoding="utf-8")
    assert харнесс._калибровка(_арг(golden=str(путь))) == 1


def test_калибровка_без_оценок_судьи_не_берёт_метки(харнесс, tmp_path):
    golden = {"встречи": [{"утверждения": [{"текст": "а", "оценка_судьи": None, "метка": "покрыто"}]}]}
    путь = tmp_path / "golden.json"
    путь.write_text(json.dumps(golden), encoding="utf-8")
    assert харнесс._калибровка(_арг(golden=str(путь))) == 1


def test_write_build_note_без_дубля(харнесс, база, tmp_path, monkeypatch):
    from meetflow.core import pokrytie_audio as па

    class MockСудья:
        устройство_факт = "mock"

        def готовность(self):
            return {"готов": True, "причина": "", "папка": "m", "модель": "m", "бэкенд": "mock"}

        def скорить(self, пары):
            return [0.9 if "Груз" in h else 0.1 for _, h in пары]

    monkeypatch.setattr(па, "СудьяПокрытия", lambda **kw: MockСудья())
    monkeypatch.setattr(харнесс, "ЖУРНАЛ", tmp_path / "pokrytie_audio.jsonl")
    con = sqlite3.connect(база)
    con.execute("INSERT INTO sources VALUES (1, 1, 'transcript', "
                "'[00:01:00] Минеев Анатолий: Груз передан на склад сегодня.', NULL)")
    con.commit()
    con.close()
    харнесс._замер(_арг(meetings="1", write_build_note=True))
    харнесс._замер(_арг(meetings="1", write_build_note=True))  # повтор не дублирует
    con = sqlite3.connect(база)
    note = con.execute("SELECT build_note FROM meetings WHERE id=1").fetchone()[0]
    con.close()
    assert note.count("покрытие аудио:") == 1 and "0.90" in note


def test_дописать_длинный_прежний_note_не_съедает_метрику(харнесс):
    строка = "покрытие аудио: 0.62 (77/123 утверждений); непокрыто 46 — кандидаты в дайджест"
    прежнее = "требует проверки: " + "замечания; " * 30   # длиннее 300
    итог = харнесс._дописать(прежнее, строка)
    assert len(итог) <= 300 and итог.endswith(строка)     # метрика целиком, хвост старого подрезан
    assert харнесс._дописать(None, строка) == строка
    assert харнесс._дописать("шаги прошли", строка) == "шаги прошли; " + строка


def test_apply_report_в_build_note_без_повтора(харнесс, база, tmp_path):
    отчёт = {"встречи": [{"состояние": "ок", "meeting_id": 1, "покрытие": 0.9,
                          "утверждения": [{"текст": "Груз передан на склад сегодня.",
                                           "оценка": 0.9, "покрыто": True}],
                          "непокрытые": []},
                         {"состояние": "нет_модели", "meeting_id": 2}]}
    путь = tmp_path / "report.json"
    путь.write_text(json.dumps(отчёт, ensure_ascii=False), encoding="utf-8")
    assert харнесс._применить_отчёт(_арг(apply_report=str(путь))) == 0
    харнесс._применить_отчёт(_арг(apply_report=str(путь)))  # повтор не дублирует
    con = sqlite3.connect(база)
    note = con.execute("SELECT build_note FROM meetings WHERE id=1").fetchone()[0]
    note2 = con.execute("SELECT build_note FROM meetings WHERE id=2").fetchone()[0]
    con.close()
    assert note.count("покрытие аудио:") == 1 and "0.90" in note
    assert note2 is None  # не-ок состояния не пишутся