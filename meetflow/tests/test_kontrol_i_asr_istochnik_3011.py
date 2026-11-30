# -*- coding: utf-8 -*-
"""Слова владелицы 30.11.2026 (координатор), зеркало ПЛ/ERP: ASR-текст MeetFlow сохраняется источником СРАЗУ после
распознавания (до разбора по голосам) вместе со сводкой `.asr.json` (route/model/device/when) — падение голосов не
лишает встречу расшифровки и подписи; выгрузка «Итоги распознавания» подписывает текстовые источники явно
(«передана текстом (файл X; устройство не применимо)») и разделяет блоки номером.
"""
from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from meetflow.connectors.base import ASRConnector
from meetflow.core import pipeline as pl
from meetflow.core.types import SourceDoc, SourceKind
from meetflow.web.app import create_app

ТЕКСТ = ("00:00:01\tОбсудили сроки поставки профиля\n"
         "00:00:05\tИгнатов Иван, подготовьте регламент склада")
РЕПЛИКИ = ["Обсудили сроки поставки профиля", "Игнатов Иван, подготовьте регламент склада"]
ВРЕМЕНА = [[1, 4], [5, 9]]


class _ASRСПодписью(ASRConnector):
    """Точка распознавания-заглушка с моделью и устройством в сводке (как «Транс»)."""

    name = "пробная"

    def transcribe(self, path: Path) -> SourceDoc:
        return SourceDoc("проба (распознано локально).txt", SourceKind.TRANSCRIPT, ТЕКСТ,
                         {"route": "Транс", "model": "Транс", "device": "сервис в сети", "media_seconds": 120,
                          "segment_lines": РЕПЛИКИ, "segment_times": ВРЕМЕНА,
                          "media_path": str(path), "keep_media": True})


def test_падение_голосов_оставляет_asr_источник_и_сводку(tmp_path, monkeypatch):
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    store = app.state.store
    pid = store.insert("projects", name="Пилот", theme="erp_rollout")
    mid = store.insert("meetings", project_id=pid, date="2026-11-30", label="65-проба")
    monkeypatch.setattr(app.state.pipe.plugins, "resolve_source", lambda name: _ASRСПодписью())

    def падает(*a, **k):
        raise RuntimeError("диаризация упала")

    monkeypatch.setattr(pl.voice_step, "process", падает)
    запись = tmp_path / "запись.wav"
    запись.write_bytes(b"RIFF" + b"\x00" * 4096)
    итог = app.state.pipe.ingest(pid, mid, "запись.wav", path=запись, голоса_потом=False)
    assert итог.get("status") == "ok", итог

    строки = store.q("SELECT * FROM sources WHERE meeting_id=? AND kind='transcript' AND removed_at IS NULL", (mid,))
    assert len(строки) == 1, "должен остаться ОДИН источник расшифровки"
    источник = строки[0]
    assert "Обсудили сроки" in (источник["text"] or ""), "текст распознавания сохранён, несмотря на падение голосов"
    assert str(источник["voice_state"] or "").startswith("сбой"), источник["voice_state"]
    meta = json.loads(источник["meta"] or "{}")
    путь = meta.get("asr_sidecar")
    assert путь and Path(путь).exists(), "сводка .asr.json должна быть записана до разбора по голосам"
    сводка = json.loads(Path(путь).read_text(encoding="utf-8"))
    assert сводка.get("model") == "Транс" and сводка.get("device") == "сервис в сети" and сводка.get("when")


def test_выгрузка_подписывает_текстом_и_разделяет_блоки(tmp_path):
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    store = app.state.store
    pid = store.insert("projects", name="Пилот", theme="erp_rollout")
    mid = store.insert("meetings", project_id=pid, date="2026-11-30", label="65")
    store.insert("sources", meeting_id=mid, name="Выгрузка_ВКС.txt", kind="transcript",
                 text="00:00:00\tпереданный текст", created_at="2026-11-30T11:10:00", voice_state="")
    store.insert("sources", meeting_id=mid, name="Транскрипция 30.11.2026 (распознано локально).txt", kind="transcript",
                 text="00:00:00\tПродолжение следует...", created_at="2026-11-30T11:12:00", local_asr=1,
                 voice_state="готово",
                 meta=json.dumps({"route": "Транс", "model": "Транс", "device": "сервис в сети"}, ensure_ascii=False))
    store.insert("sources", meeting_id=mid, name="Транскрипция 30.11.2026 — контрольная Whisper.txt", kind="transcript",
                 text="00:00:00\tконтроль", created_at="2026-11-30T18:00:00", local_asr=1, voice_state="",
                 meta=json.dumps({"route": "whisper-large-v3", "model": "whisper-large-v3", "device": "сервис в сети",
                                  "control": True}, ensure_ascii=False))

    ответ = TestClient(app).get(f"/meetings/{mid}/recognition/export")
    assert ответ.status_code == 200, ответ.text
    вывод = ответ.text
    assert "передана текстом (файл Выгрузка_ВКС.txt; устройство не применимо)" in вывод
    assert "Модель распознавания: Транс" in вывод and "Устройство: сервис в сети" in вывод
    assert "# Блок 1 из 3" in вывод and "# Блок 3 из 3" in вывод
    assert вывод.index("Модель распознавания: Транс") < вывод.index("передана текстом") < вывод.index("Whisper")


def test_выгрузка_читает_сводку_asr_json_если_в_meta_полей_нет(tmp_path):
    """Запасной путь подписи (30.11.2026): у источника в meta только путь к `.asr.json` — модель/устройство берём из неё."""
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    store = app.state.store
    pid = store.insert("projects", name="Пилот", theme="erp_rollout")
    mid = store.insert("meetings", project_id=pid, date="2026-11-30", label="65-сводка")
    сводка = tmp_path / "asr_sidecars"
    сводка.mkdir()
    файл = сводка / "встреча-1-источник-1.json"
    файл.write_text(json.dumps({"route": "Транс", "model": "Транс", "device": "сервис в сети",
                                "when": "30.11.2026 11:12"}, ensure_ascii=False), encoding="utf-8")
    store.insert("sources", meeting_id=mid, name="Транскрипция 30.11.2026 (распознано локально).txt", kind="transcript",
                 text="00:00:00\tтекст", created_at="2026-11-30T11:12:00", local_asr=1, voice_state="сбой",
                 meta=json.dumps({"asr_sidecar": str(файл)}, ensure_ascii=False))

    вывод = TestClient(app).get(f"/meetings/{mid}/recognition/export").text
    assert "Модель распознавания: Транс" in вывод and "Устройство: сервис в сети" in вывод
