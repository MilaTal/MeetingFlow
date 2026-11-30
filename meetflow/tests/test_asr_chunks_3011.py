# -*- coding: utf-8 -*-
"""P0-3 (30.11): длинные записи без «Транса» — нарезка ≤600 с, исходник не меняется; распознавание лимита
распознаётся; удаляются только временные куски."""
import wave

from meetflow.connectors import asr_whisper as aw


def _wav(path, секунд=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * int(16000 * секунд))
    return path


def test_это_предел_длительности():
    assert aw._это_предел_длительности(Exception("duration 2545s > 600s")) is True
    assert aw._это_предел_длительности(Exception("слишком длинная запись")) is True
    assert aw._это_предел_длительности(Exception("нет связи с сервисом")) is False
    assert aw._это_предел_длительности(Exception("HTTP 400: too long")) is True


def test_короткая_запись_без_нарезки(tmp_path):
    """Запись ≤ лимита — нарезка не нужна, исходник возвращается как единственный кусок (не копия)."""
    p = _wav(tmp_path / "rec.wav", 1)
    части = aw._нарезать(p, 600)
    assert части == [(p, 0.0)], "короткая запись не режется, исходник не копируется"


def test_удалить_куски_не_трогает_исходник(tmp_path):
    """_удалить_куски удаляет только ВРЕМЕННЫЕ куски (папка mf-asr-части-*), исходник жив."""
    оригинал = _wav(tmp_path / "orig.wav", 1)
    aw._удалить_куски([(оригинал, 0.0)])
    assert оригинал.exists(), "исходная запись не удаляется"


def test_нарезка_невозможна_даёт_явную_причину(tmp_path):
    """Не аудио (ffmpeg не определит длительность) → ValueError с причиной (→ held «нет точки для длинных»)."""
    плохой = tmp_path / "not_audio.m4a"
    плохой.write_bytes(b"not a media file")
    try:
        aw._нарезать(плохой, 600)
    except ValueError as e:
        assert "длительность" in str(e).lower() or "не удалась" in str(e).lower()
    else:
        raise AssertionError("ожидался ValueError при ненарезаемом файле")