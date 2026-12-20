# -*- coding: utf-8 -*-
"""17.12.2026: зеркало Планёрки — у точки с `chunk_seconds`/`max_mb` запись режется на куски (wav 16 кГц моно через
ffmpeg, затем общий `_куски_wav`); времена реплик сдвигаются на начало куска, ответы склеиваются в одну расшифровку.
Без `chunk_seconds` — прежний путь (запись целиком, как у «Транса»). Сети нет."""
import json
import wave

from meetflow.connectors import asr_service


class _Resp:
    def __init__(self, payload):
        self._b = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._b


def _wav(path, секунд):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * секунд))
    return path


def _route(**opts):
    class Route:
        name = "whisper-large-v3"
        url = "http://192.168.100.32:8001/v1/audio/transcriptions"

        def opt(self, key, default=None):
            return {"timeout_sec": 5, "form": "multipart", "chunk_seconds": "30", "max_mb": "25",
                    "extra_fields": {"model": "whisper-large-v3", "response_format": "verbose_json"},
                    **opts}.get(key, default)
    return Route()


def test_куски_по_chunk_seconds_и_сдвиги(tmp_path, monkeypatch):
    sent = []

    def fake(req, timeout=None):
        sent.append(req.data)
        return _Resp(json.dumps({"segments": [{"start": 1.0, "end": 2.5, "text": f"кусок-{len(sent)}"}],
                                 "duration": 30, "language": "ru"}).encode())

    monkeypatch.setattr(asr_service.urllib.request, "urlopen", fake)
    text, meta = asr_service.call(_route(), _wav(tmp_path / "rec.wav", 70), language="ru")
    assert len(sent) == 3, "70 с при куске 30 с — 3 куска"
    assert meta["chunks"] == 3 and meta["chunk_seconds"] == 30
    assert meta["segment_times"] == [[1.0, 2.5], [31.0, 32.5], [61.0, 62.5]], "времена сдвинуты на начало куска"
    assert meta["segment_lines"] == ["кусок-1", "кусок-2", "кусок-3"]
    assert "00:00:31" in text and "00:01:01" in text
    assert meta["audio_sent"].startswith("wav (кусками по 30 с)")


def test_без_chunk_seconds_целиком_как_раньше(tmp_path, monkeypatch):
    sent = []

    def fake(req, timeout=None):
        sent.append(req.data)
        return _Resp(json.dumps({"segments": [{"start": 1.0, "end": 2.0, "text": "целиком"}],
                                 "duration": 70}).encode())

    monkeypatch.setattr(asr_service.urllib.request, "urlopen", fake)
    _, meta = asr_service.call(_route(chunk_seconds=""), _wav(tmp_path / "rec.wav", 3))
    assert len(sent) == 1 and meta["segment_lines"] == ["целиком"]
