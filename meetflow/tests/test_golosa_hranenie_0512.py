# -*- coding: utf-8 -*-
"""P2-4 хранение голосов (05.12.2026): кап 30 + дедуп 0.90 с сохранением разнообразия и редких.

Проверяем отбор ХРАНИМОГО эталона: почти-дубли не копятся, кап добирается «ближние к центру + дальние»,
редкие люди (1–2 отпечатка) не обрезаются, выключатель возвращает прежнее поведение, настройки читаются
из окружения, решение детерминировано.
"""
from __future__ import annotations

import math
import sqlite3
import struct

import pytest

from meetflow.core import voice_rule as vr


def вектор(*координаты, n: int = 6) -> list[float]:
    v = list(координаты) + [0.0] * (n - len(координаты))
    норма = math.sqrt(sum(x * x for x in v))
    return [x / норма for x in v]


def базис(i: int, n: int = 50) -> list[float]:
    v = [0.0] * n
    v[i] = 1.0
    return v


def почти_базис(i: int, n: int = 50, eps: float = 0.0001) -> list[float]:
    v = базис(i, n)
    if i + 1 < n:
        v[i + 1] = eps
    норма = math.sqrt(sum(x * x for x in v))
    return [x / норма for x in v]


def база(путь, люди=(), образцы=()):
    con = sqlite3.connect(путь)
    con.executescript("""
    CREATE TABLE voice_person (id INTEGER PRIMARY KEY, full_name TEXT NOT NULL UNIQUE,
        aliases TEXT NOT NULL DEFAULT '', confirmed BOOLEAN NOT NULL, confirmed_by TEXT NOT NULL DEFAULT '',
        confirmed_at DATETIME, created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
        note TEXT NOT NULL DEFAULT '', team_uid INTEGER);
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
        con.execute("INSERT INTO voice_person (id, full_name, confirmed, team_uid) VALUES (?, ?, ?, NULL)",
                    (i, имя, подтверждён))
    for o in образцы:
        con.execute(
            "INSERT INTO voice_sample (person_id, embedding, embedding_dim, seconds, origin_project, origin_ref, "
            "embedding_model, review, review_name) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (o.get("person_id"), struct.pack(f"<{len(o['v'])}f", *o["v"]), len(o["v"]),
             o.get("seconds", 20), o.get("project", "na_sluh"), o.get("ref", "2026-12-01"),
             o.get("model", vr.MODEL), o.get("review", ""), o.get("review_name", "")))
    con.commit()
    con.close()


def test_кап30_гибрид_берёт_ядро_и_дальние():
    # 20 «ядерных» осей и 30 «дальних»: дедуп не срабатывает (cos=0), кап 30 = 20 ближних + 10 дальних.
    vectors = [базис(i) for i in range(20)] + [базис(i) for i in range(20, 50)]
    индексы = vr._отбор_индексов(vectors, cap=30, dup=0.90, far=10)
    assert len(индексы) == 30
    ядро = [i for i in индексы if i < 20]
    дальние = [i for i in индексы if i >= 20]
    assert len(ядро) == 20 and len(дальние) == 10
    assert min(индексы) == 0 and max(индексы) >= 20


def test_дедуп_0_90_убирает_почти_дубль_но_не_разнообразный():
    почти = [math.cos(math.radians(8)), math.sin(math.radians(8)), 0.0, 0.0, 0.0, 0.0]
    vectors = [вектор(1), почти, вектор(0, 1)]
    индексы = vr._отбор_индексов(vectors, cap=30, dup=0.90, far=0)
    assert len(индексы) == 2
    assert len({0, 1} & set(индексы)) == 1          # из почти-дублей остался один представитель
    assert 2 in индексы                              # разнообразный сохранён


def test_редкий_человек_1_2_отпечатка_не_обрезается():
    два = [вектор(1), вектор(1, 0.0001)]
    индексы = vr._отбор_индексов(два, cap=1, dup=0.90, far=0)
    assert индексы == [0, 1]                       # min_keep=2 важнее почти-дубля и капа
    один = [вектор(1)]
    assert vr._отбор_индексов(один, cap=1, dup=0.90, far=0) == [0]


def test_выключение_возвращает_все_отпечатки(monkeypatch):
    vectors = [вектор(1), вектор(1, 0.0001), вектор(0, 1)]
    monkeypatch.setattr(vr, "_ETALON_DIVERSITY", False)
    assert vr._разнообразие(vectors) == vectors
    monkeypatch.setattr(vr, "_ETALON_DIVERSITY", True)
    assert len(vr._разнообразие(vectors)) < len(vectors)


def test_настройки_отбора_из_окружения(monkeypatch):
    monkeypatch.setenv("VOICE_ETALON_CAP", "5")
    monkeypatch.setenv("VOICE_ETALON_FAR", "2")
    настройки = vr.nastroyki_otbora()
    assert настройки["cap"] == 5 and настройки["far"] == 2 and настройки["on"] is True
    monkeypatch.setenv("VOICE_ETALON_CAP", "не число")
    with pytest.raises(vr.NastroykaNeTa):
        vr.nastroyki_otbora()


def test_отбор_детерминирован():
    vectors = [вектор(math.sin(i), math.cos(i * 1.7), math.sin(i * 0.3)) for i in range(40)]
    assert vr._отбор_индексов(vectors, 30, 0.90, 10) == vr._отбор_индексов(vectors, 30, 0.90, 10)


def test_якорь_центра_и_дальний_отпечаток_остаются():
    # 40 похожих, но не дублей (шум 0.3) + 10 дальних: якорь центра обязан остаться, дальний — тоже.
    ядро = [вектор(1, 0.3 * math.sin(i), 0.3 * math.cos(i * 1.7)) for i in range(40)]
    дальние = [вектор(0, 1, 0.2 * math.sin(i)) for i in range(10)]
    vectors = ядро + дальние
    старый = vr.centr(vectors)
    якорь = max(range(len(vectors)), key=lambda i: vr._cos(vectors[i], старый))
    индексы = vr._отбор_индексов(vectors, cap=30, dup=0.90, far=10)
    assert якорь in индексы
    assert any(i >= 40 for i in индексы)             # разнообразие сохранено


def test_etalony_применяет_отбор_и_сохраняет_редких(tmp_path):
    путь = tmp_path / "voices.db"
    # 50 разнообразных (ортонормальных) отпечатков A, 1 у B и 2 почти-дубля у C.
    a = [базис(i, 50) for i in range(50)]
    c = [базис(48, 50), почти_базис(48, 50)]
    образцы = ([{"person_id": 1, "v": v} for v in a]
               + [{"person_id": 2, "v": базис(49, 50)}]
               + [{"person_id": 3, "v": v} for v in c])
    база(путь, люди=(("Иванов Пётр", 1), ("Редкий Один", 1), ("Редкая Пара", 1)), образцы=образцы)
    центры, сводка = vr.etalony(путь)
    assert сводка["otpechatkov"] == 53
    assert сводка["otbor"]["v_centre"] == 30 + 1 + 2      # кап 30; редкие 1 и 2 не тронуты
    assert сводка["otbor"]["otseyan"] == 20
    assert сводка["otbor"]["redkih"] == 2
    assert all(len(c) == 50 for c in центры.values())


def test_etalony_выключенный_отбор_берёт_всё(tmp_path, monkeypatch):
    путь = tmp_path / "voices.db"
    a = [вектор(math.sin(i), math.cos(i * 1.3), math.sin(i * 0.7), 0.1 * math.cos(i)) for i in range(50)]
    база(путь, люди=(("Иванов Пётр", 1),), образцы=[{"person_id": 1, "v": v} for v in a])
    monkeypatch.setattr(vr, "_ETALON_DIVERSITY", False)
    центры, сводка = vr.etalony(путь)
    assert сводка["otbor"]["on"] is False
    assert сводка["otbor"]["v_centre"] == сводка["otpechatkov"] == 50
