# -*- coding: utf-8 -*-
"""Доступ к закрытому проекту «Переговорка — каб.205» (23.12.2026, слово владелицы).

Решение владелицы 23.12.2026: проект доступен только супер-админу и гендиректору (роль учётки `director`);
ограничение на весь проект — список проектов, встречи, протокол/юниты, выбор проекта, поиск и договорённости.
Механика делегирования права отдельным пользователям — отдельная задача.

Проверяется: закрытый проект не виден в списках чужой роли (учётка `member`), его встречи не попадают в
«Все проекты», выбор закрытого проекта — 403, прямое обращение к встрече — 404; директор и супер-админ видят всё.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

W = {"X-Requested-With": "erp-webapp"}
ROLES = json.dumps(["super_admin", "director"], ensure_ascii=False)


@pytest.fixture
def env(tmp_path):
    from meetflow.web.app import create_app
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    c = TestClient(app)
    st = app.state.store
    otkryty = st.insert("projects", name="Склад", theme="erp_rollout", archived=0)
    pereg = st.insert("projects", name="Переговорка — каб.205", theme="mf_protocol", archived=0,
                      access_roles=ROLES)
    ids = {r: st.insert("accounts", full_name=f, role=r, active=1, confirmed=1)
           for f, r in (("Орлова Анна", "super_admin"), ("Майдуров Антон", "director"), ("Сидорова Вера", "member"))}
    m_otkryt = st.insert("meetings", project_id=otkryty, date="2026-12-23", label="Планёрка склада")
    m_pereg = st.insert("meetings", project_id=pereg, date="2026-12-23", label="Переговорка 205")
    c.h = lambda role, project=0: {**W, "X-User-Id": str(ids[role]), "X-Project-Id": str(project)}
    c.st, c.otkryty, c.pereg = st, otkryty, pereg
    c.m_otkryt, c.m_pereg = m_otkryt, m_pereg
    return c


def test_zakryty_proekt_ne_viden_member(env):
    ids = {p["id"] for p in env.get("/projects-list", headers=env.h("member")).json()}
    assert env.pereg not in ids and env.otkryty in ids


def test_zakryty_proekt_viden_direktoru_i_superadmin(env):
    for rol in ("director", "super_admin"):
        ids = {p["id"] for p in env.get("/projects-list", headers=env.h(rol)).json()}
        assert env.pereg in ids and env.otkryty in ids, rol


def test_vstrecha_zakrytogo_proekta_ne_v_spiske_u_member(env):
    def spiskov(headers):
        body = env.get("/meetings", headers=headers).json()
        return {x["id"] for x in (body if isinstance(body, list) else body.get("items", []))}

    mid = spiskov(env.h("member", 0))
    assert env.m_pereg not in mid and env.m_otkryt in mid
    assert env.m_pereg in spiskov(env.h("director", 0))


def test_vybor_zakrytogo_proekta_403_dlya_member(env):
    assert env.get("/meetings", headers=env.h("member", env.pereg)).status_code == 403
    assert env.get("/meetings", headers=env.h("director", env.pereg)).status_code == 200
    assert env.get("/meetings", headers=env.h("super_admin", env.pereg)).status_code == 200


def test_prямoe_obrashchenie_k_vstreche_404_dlya_member(env):
    assert env.get(f"/meetings/{env.m_pereg}/units", headers=env.h("member")).status_code == 404
    assert env.get(f"/meetings/{env.m_pereg}/units", headers=env.h("director")).status_code == 200
    assert env.get(f"/meetings/{env.m_otkryt}/units", headers=env.h("member")).status_code == 200


def test_spravochnik_proektov_api_skryvaet_zakrytyj(env):
    ids = {p["id"] for p in env.get("/api/projects", headers=env.h("member")).json()}
    assert env.pereg not in ids
    ids2 = {p["id"] for p in env.get("/api/projects", headers=env.h("director")).json()}
    assert env.pereg in ids2
