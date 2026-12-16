# -*- coding: utf-8 -*-
"""Граница накопления unknown-токенов MeetFlow (16.12.2026, зеркало Планёрки; слово владелицы «по мере
накопления пакетно — предложи границу накопления самостоятельно и поставь её»).

`unknown_token_batch.проверить` (точка прохода — `cards_cap.разбор`): открытых `unknown_token` ≥ порога (умолчание
20, настройка `unknown_token_batch_threshold`) → техническое сообщение «пора разобрать пакетно»; ниже порога —
закрывается. Порог 0 — выключено.
"""
from __future__ import annotations

from meetflow.core import cards_cap, unknown_token_batch
from meetflow.core.store import Store, now


def _карточка(st, pid, mid, i=0):
    return st.insert("cards", project_id=pid, meeting_id=mid, kind="unknown_token",
                     title=f"Нет в справочнике: Токен{i}", payload={"токен": f"Токен{i}"},
                     status="open", created_at=now())


def _напоминания(st):
    return st.q("SELECT id FROM cards WHERE kind='technical' AND title=? AND status='open'",
                (unknown_token_batch.ЗАГОЛОВОК,))


def test_порог_ставит_напоминание_и_закрывает_после_разбора(tmp_path):
    st = Store(str(tmp_path / "m.db"))
    pid = st.insert("projects", name="П", theme="erp_rollout")
    mid = st.insert("meetings", project_id=pid, date="2026-12-01")
    st.set_setting("unknown_token_batch_threshold", 2)
    _карточка(st, pid, mid, 0)
    assert unknown_token_batch.проверить(st)["reminded"] is False
    _карточка(st, pid, mid, 1)
    assert unknown_token_batch.проверить(st)["reminded"] is True
    assert len(_напоминания(st)) == 1
    unknown_token_batch.проверить(st)
    assert len(_напоминания(st)) == 1                       # повтор не плодит сообщения
    # разобрали одну — осталось 1 < порога 2 → напоминание закрыто
    первая = st.q("SELECT id FROM cards WHERE kind='unknown_token' AND status='open' ORDER BY id LIMIT 1")[0]["id"]
    st.update("cards", первая, status="accepted")
    assert unknown_token_batch.проверить(st)["reminded"] is False
    assert _напоминания(st) == []
    st.close()


def test_открытие_разбора_ставит_напоминание(tmp_path, monkeypatch):
    monkeypatch.setenv("MEETFLOW_RAZBOR_BUDGET", "8")
    st = Store(str(tmp_path / "m.db"))
    pid = st.insert("projects", name="П", theme="erp_rollout")
    mid = st.insert("meetings", project_id=pid, date="2026-12-01")
    st.set_setting("unknown_token_batch_threshold", 2)
    for i in range(2):
        _карточка(st, pid, mid, i)
    cards_cap.разбор(st)
    assert len(_напоминания(st)) == 1
    st.close()


def test_порог_ноль_выключает_напоминания(tmp_path):
    st = Store(str(tmp_path / "m.db"))
    pid = st.insert("projects", name="П", theme="erp_rollout")
    mid = st.insert("meetings", project_id=pid, date="2026-12-01")
    st.set_setting("unknown_token_batch_threshold", 0)
    for i in range(3):
        _карточка(st, pid, mid, i)
    assert unknown_token_batch.проверить(st)["reminded"] is False
    assert _напоминания(st) == []
    st.close()
