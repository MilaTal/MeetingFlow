# -*- coding: utf-8 -*-
"""Паритет мониторов MF с ПЛ (03.12.2026): сводка служб, «Скорость распознавания» из журнала,
протокол последнего распознавания на полях MeetFlow (без «undefined»)."""
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "meetflow" / "web" / "static"


def _app() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def test_скорость_строки_из_журнала():
    from meetflow.web.erp.sistema import _скорость_строки
    recent = [
        {"meeting_id": 53, "file": "старая.txt", "media_seconds": 100, "asr_seconds": 20,
         "diarization_seconds": 30, "ts": "2026-12-02T10:00:00"},
        {"meeting_id": 54, "file": "новая.txt", "media_seconds": 600, "asr_seconds": None,
         "diarization_seconds": 120, "ts": "2026-12-02T18:02:30"},
    ]
    строки = _скорость_строки(recent, {53: "02.12.2026"})
    assert [x["file"] for x in строки] == ["новая.txt", "старая.txt"], "сначала последняя запись"
    новая, старая = строки
    assert новая["meeting"] == "встреча 54"
    assert новая["media"] == "10 мин 00 с" and новая["asr"] == "" and новая["voices"] == "2 мин 00 с"
    assert новая["total"] == "2 мин 00 с" and новая["share"] == 0.2
    assert новая["finished_msk"] == "02.12.2026 18:02"
    assert старая["meeting"] == "02.12.2026" and старая["total"] == "50 с" and старая["share"] == 0.5


def test_сводка_служб_и_поля_протокола():
    js = _app()
    assert 'id="services-summary"' in js and "живо <b>${живы} из ${списокСлужб.length}</b>" in js
    assert "не отвечает ${молчат}" in js
    # Протокол последнего распознавания: поля журнала MeetFlow, а не Планёрки.
    for поле in ("последнее.file || последнее.filename", "последнее.meeting_id || последнее.meeting",
                 "последнее.signed_lines ?? последнее.lines", "последнее.voice_samples",
                 "последнее.voice_hinted", "последнее.notes"):
        assert поле in js, поле
    assert "`${последнее.lines} строк`" not in js, "поле lines в журнале MeetFlow отсутствует"


def test_заявленные_имена_и_ждут_сверки_честно():
    js = _app()
    assert 'v.claimed == null ? "не ведётся в Производстве"' in js
    assert "v.pending_count ?? pending.length" in js
