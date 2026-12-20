# -*- coding: utf-8 -*-
"""17.12.2026 — два фикса по разбору прогона m89 (встреча 89, «Производство»):

1. `build_queue.result` резался срезом `[:20000]` посреди строки → `json.loads` в `_check_pending` падал
   «Unterminated string» (карточка 1490 «Сбой прохода папки-приёмника»). Теперь итог сокращается как JSON.
2. Контрольная расшифровка шла общим `model_routes.asr_callable` с ogg-записью: нарезка `_куски_wav` понимает
   только wav, запись уходила в whisper целиком (33,7 МБ) → HTTP 400 (карточка 1465). Теперь запись точки
   с `chunk_seconds` сперва превращается во временный wav (ffmpeg, 16 кГц моно), как в Планёрке.
"""
import contextlib
import json
from pathlib import Path

from meetflow.connectors.shared import model_routes as mr
from meetflow.core.build_queue import ПРЕДЕЛ_ИТОГА, итог_в_json


def test_итог_очени_длинный_остаётся_читаемым_json():
    result = {"status": "ok", "detail": "", "tasks_added": 5,
              "findings": [{"issue": "цитата", "quote": "а" * 500} for _ in range(200)],
              "text_removed": ["строка"] * 2000, "calls": 3}
    итог = итог_в_json(result)
    assert len(итог) <= ПРЕДЕЛ_ИТОГА
    разобрано = json.loads(итог)              # прежний срез падал здесь «Unterminated string»
    assert разобрано["status"] == "ok" and разобрано["tasks_added"] == 5
    assert разобрано["_сокращено"] is True and разобрано["_полный_размер"] > ПРЕДЕЛ_ИТОГА
    assert "findings" in разобрано and isinstance(разобрано["findings"], str)


def test_итог_короткий_не_трогаем():
    result = {"status": "ok", "detail": "всё хорошо", "tasks_added": 5}
    assert json.loads(итог_в_json(result)) == result


def test_check_pending_обрезанный_итог_не_роняет_проход(store):
    from meetflow.core.intake import IntakeService
    store.insert("build_queue", project_id=1, meeting_id=2, status="done",
                 result='{"status": "ok", "findings": [{"quote": "ааа')   # как row 146: срез посреди строки
    svc = object.__new__(IntakeService)
    svc.s = store
    svc._pending = {1: (1, 2, "файл.wav", None)}
    called = []
    svc._after_build = lambda *a: called.append(a[-1])
    svc._check_pending(1)
    assert called == [{}] and not svc._pending


def _routes(tmp_path, monkeypatch):
    endpoints = {
        "Транс": {"kind": "asr-service", "url": "http://192.168.100.224:8021/transcribe", "form": "multipart"},
        "whisper-large-v3": {"kind": "asr-service", "url": "http://192.168.100.32:8001/v1/audio/transcriptions",
                             "form": "multipart", "chunk_seconds": "30", "max_mb": "25"},
    }
    path = tmp_path / "models.json"
    path.write_text(json.dumps({"endpoints": endpoints, "roles": {"asr": ["Транс", "whisper-large-v3"]}}),
                    encoding="utf-8")
    monkeypatch.setenv("MODEL_ROUTES_PATH", str(path))
    monkeypatch.setattr(mr._state, "down_until", {})
    monkeypatch.setattr(mr._state, "last_error", {})
    return path


def _основной(route="Транс"):
    import types
    return types.SimpleNamespace(last_route=route)


def test_контрольная_расшифровка_на_нарезке_шлёт_wav(make_pipe, store, project, meeting, tmp_path, monkeypatch):
    _routes(tmp_path, monkeypatch)
    from meetflow.connectors import asr_service
    seen = []

    @contextlib.contextmanager
    def fake_wav(путь):
        w = tmp_path / "audio.wav"
        w.write_bytes(b"RIFF....")
        yield w

    monkeypatch.setattr(asr_service, "временный_wav", fake_wav)

    def fake_callable(route):
        def run(p, **params):
            seen.append(Path(p))
            return "00:00:01\tтекст", {"model": route.name}
        return run
    monkeypatch.setattr(mr, "asr_callable", fake_callable)
    pipe = make_pipe()
    sid = pipe._контрольная_расшифровка(project, meeting, tmp_path / "запись.ogg", "запись.ogg", _основной())
    assert sid > 0 and seen and seen[0].name == "audio.wav", "в общий вызов ушёл wav, а не ogg"


def test_контрольная_без_wav_шлёт_как_раньше(make_pipe, store, project, meeting, tmp_path, monkeypatch):
    _routes(tmp_path, monkeypatch)
    from meetflow.connectors import asr_service
    seen = []

    @contextlib.contextmanager
    def broken_wav(путь):
        raise asr_service.НеWav("нет ffmpeg")
        yield  # noqa

    monkeypatch.setattr(asr_service, "временный_wav", broken_wav)

    def fake_callable(route):
        def run(p, **params):
            seen.append(Path(p))
            return "00:00:01\tтекст", {"model": route.name}
        return run
    monkeypatch.setattr(mr, "asr_callable", fake_callable)
    pipe = make_pipe()
    sid = pipe._контрольная_расшифровка(project, meeting, tmp_path / "запись.ogg", "запись.ogg", _основной())
    assert sid > 0 and seen and seen[0].name == "запись.ogg", "без wav — прежний путь, запись как есть"
