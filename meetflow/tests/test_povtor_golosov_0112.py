# -*- coding: utf-8 -*-
"""Повтор голосов MF (01.12.2026, слово владелицы): 3 попытки с интервалом 30 минут, затем ручной повтор.

Протокол без диаризации не остаётся навсегда: фоновая очередь поднимает источник со сбоем, если запись
ещё на диске и попыток меньше трёх; после успеха сама ставит пересборку протокола.
"""
import json
from datetime import datetime, timedelta

from meetflow.core.golosa_ochered import GolosaOchered, ПАУЗА_ПОВТОРА_МИНУТ, ПОВТОРОВ_ГОЛОСОВ, _запланировать_повтор
from meetflow.core.store import Store


def test_три_попытки_и_пауза_30_минут():
    meta = {}
    _запланировать_повтор(meta)
    assert meta["voice_retry_count"] == 1 and meta.get("voice_retry_next_at")
    first = datetime.fromisoformat(meta["voice_retry_next_at"])
    assert abs((first - (datetime.now() + timedelta(minutes=ПАУЗА_ПОВТОРА_МИНУТ))).total_seconds()) < 5
    meta["voice_retry_count"] = 2
    _запланировать_повтор(meta)
    assert meta["voice_retry_count"] == 2 and meta.get("voice_retry_next_at")
    meta["voice_retry_count"] = 3
    _запланировать_повтор(meta)
    assert meta["voice_retry_count"] == 3 and not meta.get("voice_retry_next_at")


def test_очередь_берёт_сбой_с_записью_и_считает_попытку(tmp_path):
    store = Store(":memory:")
    media = tmp_path / "a.m4a"
    media.write_bytes(b"x")
    sid = store.insert("sources", meeting_id=1, name="a.m4a", kind="transcript", text="[00:00:00] тест",
                       created_at="2026-12-01T10:00:00", voice_state="сбой: память",
                       meta=json.dumps({"media_path": str(media)}, ensure_ascii=False))
    q = GolosaOchered.__new__(GolosaOchered)
    q.s = store
    q._лог = lambda текст: None
    row = q._взять_должный_повтор()
    assert row and row[0]["id"] == sid
    assert row[0]["voice_state"] == "ждут голоса (потом)"
    meta = json.loads(row[0]["meta"])
    assert meta["voice_retry_count"] == 1 and not meta.get("voice_retry_next_at")
    _запланировать_повтор(meta)
    assert meta["voice_retry_count"] == 1 and meta.get("voice_retry_next_at")
    store.close()
