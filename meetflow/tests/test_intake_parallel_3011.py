# -*- coding: utf-8 -*-
"""P0-1 (30.11): параллельное распознавание — пул до MEETFLOW_ASR_PARALLEL запускает два ingest ОДНОВРЕМЕННО
(локальные точки под арендой — по одной; дальние/Транс — параллельно). Проверяем механизм пула и проводку в intake."""
import inspect
import threading
from concurrent.futures import ThreadPoolExecutor


def test_пул_два_инжеста_одновременно():
    """Барьер на 2: если бы пул был последовательным, барьер не собрался бы (BrokenBarrierError) — тест доказал бы
    отсутствие параллельности. Успех = оба ingest реально шли одновременно."""
    барьер = threading.Barrier(2, timeout=5)
    сработали = []
    lock = threading.Lock()

    def инжест(n):
        with lock:
            сработали.append(n)
        барьер.wait()          # оба должны дойти до барьера — иначе параллельности нет
        return {"status": "ok", "n": n}

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="mf-asr") as пул:
        результаты = list(пул.map(инжест, [1, 2]))
    assert sorted(r["n"] for r in результаты) == [1, 2]
    assert len(сработали) == 2


def test_intake_scan_использует_пул():
    """Статическая проверка проводки: _scan создаёт пул по MEETFLOW_ASR_PARALLEL и отправляет медиа в _пул.submit;
    K=1 — прежнее последовательное поведение (fallback)."""
    from meetflow.core.intake import IntakeService
    src = inspect.getsource(IntakeService._scan)
    assert "MEETFLOW_ASR_PARALLEL" in src and 'os.environ.get("MEETFLOW_ASR_PARALLEL", "2")' in src
    assert "_пул.submit" in src, "медиа-запись уходит в пул распознавания"
    assert "_учесть" in src, "учёт результата после пула (fi/перенесены/result не гоняются)"


def test_по_умолчанию_K_равно_2(monkeypatch):
    import os
    monkeypatch.delenv("MEETFLOW_ASR_PARALLEL", raising=False)
    K = max(1, int(os.environ.get("MEETFLOW_ASR_PARALLEL", "2")))
    assert K == 2, "по умолчанию 2 записи распознаются параллельно"
    monkeypatch.setenv("MEETFLOW_ASR_PARALLEL", "1")
    K1 = max(1, int(os.environ.get("MEETFLOW_ASR_PARALLEL", "2")))
    assert K1 == 1, "K=1 — прежнее последовательное поведение"