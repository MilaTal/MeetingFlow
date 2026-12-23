# -*- coding: utf-8 -*-
"""Дата встречи — по записи файла, не по дате загрузки (правило владелицы 23.12.2026).

Цепочка источников даты в приёмнике: имя файла → папка → метаданные файла (ID3: TDRC, TYER+TDAT) → время
файла (правдоподобное) → иначе карточка no_date. Источник пишется в meetings.date_source.
Проверяется: тег рекордера переживает перенос (mtime — время переноса) и берётся вместо времени файла;
имя файла сильнее тега; без тега и имени берётся время файла; колонка date_source принимает значение.
"""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from meetflow.connectors.watch_folder import FolderIntake, дата_из_метаданных


def id3_s(f: Path, текст: str) -> Path:
    """Файл с заголовком ID3v2.4 и кадром TDRC (день записи по тегу рекордера)."""
    тело = b"\x03" + текст.encode("utf-8")
    кадр = b"TDRC" + len(тело).to_bytes(4, "big") + b"\x00\x00" + тело   # 2 байта флагов кадра — ID3v2.4
    размер = len(кадр)
    заголовок = b"ID3\x04\x00\x00" + bytes([(размер >> 21) & 0x7F, (размер >> 14) & 0x7F,
                                            (размер >> 7) & 0x7F, размер & 0x7F])
    f.write_bytes(заголовок + кадр + b"\xff\xfb\x90\x00" + b"audio" * 100)
    return f


def utime(f: Path, д: date) -> Path:
    момент = datetime.combine(д, datetime.min.time()) + timedelta(hours=9)
    os.utime(f, (момент.timestamp(), момент.timestamp()))
    return f


def scan(папка: Path, today: date):
    """Первый проход только измеряет размеры (файл «ещё пишется»), второй отдаёт ready — как в живом приёмнике."""
    fi = FolderIntake(папка, today=today)
    fi.scan()
    return fi.scan()


def test_teg_rekordera_silnee_vremeni_fayla(tmp_path):
    папка = tmp_path / "приёмник"
    папка.mkdir()
    сег = utime(id3_s(папка / "15K4-Qlg.mp3", "2026-12-21"), date.today())      # mtime — перенос сегодня
    из = дата_из_метаданных(сег, date.today())
    assert из == date(2026, 12, 21)
    res = scan(папка, date.today())
    assert [x.источник_даты for x in res.ready] == ["метаданные файла"]
    assert res.ready[0].meeting_date == date(2026, 12, 21)


def test_imya_fayla_silnee_tega(tmp_path):
    папка = tmp_path / "приёмник"
    папка.mkdir()
    utime(id3_s(папка / "запись 21.12.2026.mp3", "2026-12-19"), date.today())
    res = scan(папка, date.today())
    assert res.ready[0].meeting_date == date(2026, 12, 21)
    assert res.ready[0].источник_даты == "имя файла"


def test_bez_tega_beryotsya_vremya_fayla(tmp_path):
    папка = tmp_path / "приёмник"
    папка.mkdir()
    сег = папка / "тема записи.mp3"
    сег.write_bytes(b"\xff\xfb\x90\x00" + b"audio" * 100)
    utime(сег, date.today() - timedelta(days=2))
    res = scan(папка, date.today())
    assert res.ready[0].meeting_date == date.today() - timedelta(days=2)
    assert res.ready[0].источник_даты == "время файла"


def test_budushchy_teg_otvergaetsya(tmp_path):
    папка = tmp_path / "приёмник"
    папка.mkdir()
    utime(id3_s(папка / "тема.mp3", (date.today() + timedelta(days=1)).isoformat()), date.today())
    res = scan(папка, date.today())
    assert res.ready[0].источник_даты == "время файла"   # тег в будущем — не день записи, идём дальше


def test_kolonka_date_source_prinimaet_znachenie(tmp_path):
    from meetflow.core.store import Store
    st = Store(str(tmp_path / "t.db"))
    st.insert("projects", name="Переговорка — каб.205", theme="mf_protocol", archived=0)
    pid = st.q("SELECT id FROM projects")[0]["id"]
    mid = st.insert("meetings", project_id=pid, date="2026-12-21", label="тема", file_name="x.mp3",
                    date_source="метаданные файла")
    assert st.get("meetings", mid)["date_source"] == "метаданные файла"


def test_predprosmotr_papki_vidit_datu_iz_metadannyh(tmp_path):
    """Предпросмотр папки — та же цепочка, что у прохода: файл с датой только в теге ID3 не «без даты» (23.12.2026)."""
    from meetflow.core.intake import preview_folder
    папка = tmp_path / "приёмник"
    папка.mkdir()
    utime(id3_s(папка / "15K4-Qlg.mp3", "2026-12-21"), date.today())
    p = preview_folder(папка)
    assert p["files"] == 1 and p["first_pass"] == 1 and p["no_date"] == []


def test_odna_tsepochka_dlya_prohoda_i_predprosmotra(tmp_path):
    """дата_файла — единая точка: имя → папка → метаданные → время файла (чтобы точки не расходились)."""
    from meetflow.connectors.watch_folder import дата_файла
    папка = tmp_path / "приёмник"
    папка.mkdir()
    f = utime(id3_s(папка / "запись.mp3", "2026-12-21"), date.today())
    assert дата_файла(f, date.today()) == (date(2026, 12, 21), "метаданные файла")
    g = utime(id3_s(папка / "акт 20.12.2026.mp3", "2026-12-19"), date.today())
    assert дата_файла(g, date.today()) == (date(2026, 12, 20), "имя файла")


def test_vremya_iz_metadannyh_id3(tmp_path):
    """23.12.2026: из метаданных берём не только дату, но и время (TDRC с временем)."""
    from meetflow.connectors.watch_folder import дата_время_из_метаданных
    папка = tmp_path / "приёмник"
    папка.mkdir()
    f = utime(id3_s(папка / "запись.mp3", "2026-12-21T15:24:30"), date.today())
    assert дата_время_из_метаданных(f, date.today()) == (date(2026, 12, 21), "15:24")


def test_vremya_iz_imeni_i_daty(tmp_path):
    """Имя файла с датой и временем («… 24.11.2026 16.34.m4a»): дата и время — из имени."""
    from meetflow.connectors.watch_folder import дата_время_файла
    папка = tmp_path / "приёмник"
    папка.mkdir()
    f = папка / "Освобождение щита ВК 24.11.2026 16.34.m4a"
    f.write_bytes(b"audio" * 50)
    assert дата_время_файла(f, date.today()) == (date(2026, 11, 24), "16:34", "имя файла")


def test_intervale_chasti_s_vedomym_starom():
    """Диапазон в метке части: смещение от начала («15-30–29-30») или время суток, если старт известен."""
    from meetflow.core.intake import _интервал_части
    assert _интервал_части(930, 1770, "") == "15-30–29-30"
    assert _интервал_части(930, 1770, "16:00") == "16:15–16:29"