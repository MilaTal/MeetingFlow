# -*- coding: utf-8 -*-
"""P1-3 голоса в MeetFlow (04.12.2026): персональный порог, жёсткие негативы, алиасы/team_uid,
active learning в очереди. Глобальные 0,65/0,10 не меняются."""
from __future__ import annotations

import math
import sqlite3
import struct
from pathlib import Path

import pytest

from meetflow.core import voice_review, voice_rule

КОРЕНЬ = Path(__file__).resolve().parents[1]


def вектор(*координаты, n: int = 6) -> list[float]:
    v = list(координаты) + [0.0] * (n - len(координаты))
    норма = math.sqrt(sum(x * x for x in v))
    return [x / норма for x in v]


def под_углом(градусы: float) -> list[float]:
    радианы = math.radians(градусы)
    return [math.cos(радианы), 0.0, math.sin(радианы), 0.0, 0.0, 0.0]


def база(путь, *, люди=(), образцы=()):
    con = sqlite3.connect(путь)
    con.executescript("""
    CREATE TABLE voice_person (id INTEGER PRIMARY KEY, full_name TEXT NOT NULL UNIQUE, aliases TEXT NOT NULL DEFAULT '',
        confirmed BOOLEAN NOT NULL, confirmed_by TEXT NOT NULL DEFAULT '', confirmed_at DATETIME,
        created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, note TEXT NOT NULL DEFAULT '', team_uid INTEGER);
    CREATE TABLE voice_sample (id INTEGER PRIMARY KEY, person_id INTEGER, claimed_name TEXT NOT NULL DEFAULT '',
        speaker_label TEXT NOT NULL DEFAULT '', embedding BLOB NOT NULL, embedding_dim INTEGER NOT NULL DEFAULT 0,
        seconds FLOAT NOT NULL DEFAULT 5, origin_project TEXT NOT NULL, origin_ref TEXT NOT NULL DEFAULT '',
        embedding_model TEXT DEFAULT '', created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, start_sec FLOAT,
        hint_name TEXT DEFAULT '', hint_score FLOAT, meeting_key TEXT DEFAULT '', phrase TEXT DEFAULT '',
        clip_file TEXT DEFAULT '', review TEXT DEFAULT '', review_name TEXT DEFAULT '', review_by TEXT DEFAULT '',
        review_at DATETIME, rule_name TEXT DEFAULT '', rule_cosine FLOAT, rule_gap FLOAT,
        rule_second TEXT DEFAULT '', rule_second_cosine FLOAT, rule_status TEXT DEFAULT '');
    """)
    for i, (имя, подтверждён) in enumerate(люди, 1):
        con.execute("INSERT INTO voice_person (id, full_name, confirmed) VALUES (?, ?, ?)", (i, имя, подтверждён))
    for o in образцы:
        con.execute(
            "INSERT INTO voice_sample (person_id, claimed_name, embedding, embedding_dim, seconds, origin_project, "
            "origin_ref, embedding_model, review, review_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (o.get("person_id"), o.get("claimed_name", ""), struct.pack(f"<{len(o['v'])}f", *o["v"]), len(o["v"]),
             o.get("seconds", 20), o.get("project", "na_sluh"), o.get("ref", "2026-12-01"),
             o.get("model", voice_rule.MODEL), o.get("review", ""), o.get("review_name", "")))
    con.commit()
    con.close()


def test_персональный_порог_и_глобальный_не_меняются(tmp_path):
    путь = tmp_path / "voices.db"
    образцы = [{"person_id": 1, "v": под_углом(a)} for a in (-50, -25, 0, 25, 50)]
    образцы.append({"person_id": 2, "v": вектор(0, 1)})
    база(путь, люди=(("Иванов Пётр", 1), ("Петров Иван", 1)), образцы=образцы)
    центры, сводка = voice_rule.etalony(путь)
    assert сводка["porogi"]["Иванов Пётр"] == pytest.approx(0.62, abs=0.01)
    assert voice_rule.nastroyki()["porog"] == 0.65
    центр = центры["Иванов Пётр"]
    перп = вектор(0, 0, 1)
    перп = [перп[i] - sum(перп[j] * центр[j] for j in range(6)) * центр[i] for i in range(6)]
    норма = math.sqrt(sum(x * x for x in перп)); перп = [x / норма for x in перп]
    speaker = [0.63 * центр[i] + math.sqrt(1 - 0.63 ** 2) * перп[i] for i in range(6)]
    окна = [{"speaker": "Говорящий 1", "embedding": speaker, "start": 0, "end": 20}]
    настройки = {"porog": 0.65, "otryv": 0.10, "podskazka": 0.55, "min_sek": 10}
    assert voice_rule.opoznat(окна, центры, settings=настройки)["Говорящий 1"]["status"] == voice_rule.HINT
    итог = voice_rule.opoznat(окна, центры, settings=настройки, base=сводка)
    assert итог["Говорящий 1"]["status"] == voice_rule.CONFIRMED
    assert итог["Говорящий 1"]["personal_threshold_applied"] is True


def test_жёсткий_негатив_снимает_подстановку(tmp_path):
    путь = tmp_path / "voices.db"
    speaker = вектор(0.8, 0, 0.6)
    база(путь, люди=(("Иванов Пётр", 1),), образцы=[
        {"person_id": 1, "v": вектор(1)},
        {"person_id": None, "v": speaker, "review": "no", "review_name": "Иванов Пётр", "project": "planerka"}])
    центры, сводка = voice_rule.etalony(путь)
    assert сводка["hard_negatives"] == 1
    итог = voice_rule.opoznat([{"speaker": "Говорящий 1", "embedding": speaker, "start": 0, "end": 20}],
                              центры, settings={"porog": 0.65, "otryv": 0.10, "podskazka": 0.55, "min_sek": 10},
                              base=сводка)
    assert итог["Говорящий 1"]["status"] == voice_rule.HINT
    assert "отклонённый" in итог["Говорящий 1"]["reason"]


def test_алиасы_и_team_uid(tmp_path):
    путь = tmp_path / "voices.db"
    база(путь, люди=(("Иванов Пётр", 1),), образцы=[
        {"person_id": None, "v": вектор(1), "claimed_name": "Иванов Пётр Сергеевич", "project": "planerka",
         "review": "", "ref": "2026-12-01"}])
    итог = voice_review.primenit(путь, [1], "yes", "Иванов Пётр", kto="тест", team_uid=88)
    assert итог["razobrano"] == 1
    con = sqlite3.connect(путь); con.row_factory = sqlite3.Row
    строка = con.execute("SELECT aliases, team_uid FROM voice_person WHERE full_name='Иванов Пётр'").fetchone()
    con.close()
    assert "Иванов Пётр Сергеевич" in (строка["aliases"] or "")
    assert строка["team_uid"] == 88


def test_active_learning_в_очереди():
    код = (КОРЕНЬ / "meetflow" / "core" / "voice_review.py").read_text(encoding="utf-8")
    assert 'kl["seraya_zona"]' in код and '"metriki"' in код
    assert 'g["seraya_zona"]' in код and "seraya_zona" in код.split("def ochered", 1)[1]
