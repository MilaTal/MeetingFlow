# -*- coding: utf-8 -*-
"""A-3/X4 (30.11): хэш файла потоком кусками даёт тот же sha256, что read_bytes целиком, но без пика памяти в размер
записи (видео GB-размера больше не читается в RAM одним куском)."""
import hashlib

from meetflow.connectors.watch_folder import хэш_файла


def test_хэш_потоком_совпадает_с_целым(tmp_path):
    p = tmp_path / "rec.bin"
    data = bytes(range(256)) * 40          # 10240 байт
    p.write_bytes(data)
    assert хэш_файла(p, кусок=1024) == hashlib.sha256(data).hexdigest(), "несколько кусков — тот же sha256"


def test_хэш_пустого_файла(tmp_path):
    p = tmp_path / "empty.bin"
    p.write_bytes(b"")
    assert хэш_файла(p) == hashlib.sha256(b"").hexdigest()


def test_хэш_один_кусок(tmp_path):
    p = tmp_path / "small.bin"
    p.write_bytes(b"abc")
    assert хэш_файла(p, кусок=8 * 1024 * 1024) == hashlib.sha256(b"abc").hexdigest()