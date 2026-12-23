# -*- coding: utf-8 -*-
"""Слой «ERP 1 в 1»: те же адреса и ответы, что у сервера Проекта ERP, поверх ядра и базы MeetFlow (27.10.2026).

Подключается в `web/app.py` до раздачи фронта. Модули — по роутерам ERP:
`komanda` — `/auth`, `/users`; `karkas` — значки, выключатели, справочники каркаса; остальные — по группам экранов.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from .obshchee import COOKIE, Ctx, _TEK_USER

# Адреса ERP: всё, что начинается так, — данные; до входа (когда вход включён) отдаются только открытые ручки входа
ERP_PREFIXES = ("/auth", "/users", "/meetings", "/tasks", "/badges", "/units", "/project-status", "/search",
                "/agreements", "/razbor", "/task-conflicts", "/operator-rules", "/possible-assignments",
                "/recognition-settings", "/review-notes", "/voice", "/meeting-topics", "/projects-list")
OPEN_PATHS = {"/auth/mode", "/auth/login", "/auth/logout", "/auth/first-login", "/auth/first-login/people",
              # портал единого входа (этап 2, 06.11.2026): приём кода — до входа; обратный канал проверяет секрет сам
              "/auth/portal", "/auth/portal/logout", "/auth/portal/accounts",
              "/auth/portal/passwords",
              # файл стрелки «Единый вход» (07.11.2026): без данных, нужен экрану как статика
              "/auth/portal/vozvrat.js"}


def mount(app: FastAPI, **parts) -> Ctx:
    ctx = Ctx(**parts)
    ctx.app = app
    app.state.erp = ctx

    @app.middleware("http")
    async def _tek_user(request: Request, call_next):
        """Текущий пользователь запроса (23.12.2026, закрытые проекты): `meeting_or_404` и списки записей не имеют
        `request` под рукой, а доступ к закрытому проекту зависит от роли. Сбой личности не роняет запрос.

        23.12.2026 (блок теневого контроля): без сессии и X-User-Id личность заведомо None — не читаем базу на
        каждый /health; с ними — в пуле потоков, чтобы долгая сборка (транзакция store) не вешала цикл событий:
        health и портал должны отвечать, пока идёт сборка (найдено: 7 минут без ответа на /health)."""
        try:
            есть_личность = bool((request.headers.get("x-user-id") or "").strip() or request.cookies.get(COOKIE))
            if есть_личность:
                _TEK_USER.set(await run_in_threadpool(ctx.user, request))
            else:
                _TEK_USER.set(None)
        except Exception:  # noqa: BLE001
            _TEK_USER.set(None)
        return await call_next(request)

    r = APIRouter()
    from . import karkas, komanda, portal_vhod
    komanda.mount(r, ctx)
    portal_vhod.mount(r, ctx)   # приём входа от портала единого входа (06.11.2026)
    karkas.mount(r, ctx)
    import importlib
    import importlib.util
    for name in ("vstrechi", "reestr", "protokol", "dogovorennosti", "razbor", "sistema"):
        if importlib.util.find_spec(f"{__name__}.{name}") is None:
            continue
        importlib.import_module(f"{__name__}.{name}").mount(r, ctx)
    app.include_router(r)

    @app.middleware("http")
    async def _erp_gate(request: Request, call_next):
        """Вход включён — данные ERP-адресов только с живой сессией (как `main._auth_gate` ERP)."""
        path = request.url.path
        if path.startswith(ERP_PREFIXES) and path not in OPEN_PATHS and ctx.accounts.auth_required() \
                and not ctx.accounts.by_session(request.cookies.get(COOKIE)):
            return JSONResponse({"detail": "Требуется вход"}, 401)
        # Д2.4 (решение владелицы 05.11.2026): изменяющий запрос по встрече с чужим X-Project-Id — 409.
        # Замок на данных и один раз на все пути встречи: материалы, план, протокол, перенос, задачи, отметки.
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            м = re.match(r"^/meetings/(\d+)(?:/|$)", path)
            чужой = (request.headers.get("x-project-id") or "").strip()
            if м and чужой not in ("", "0"):
                встреча = ctx.store.get("meetings", int(м.group(1)))
                if встреча:
                    проект_встречи = встреча.get("project_id")
                    # Общая встреча — та, что лежит в служебном «Общие встречи» (признак general): пропускаем
                    # из любой вкладки, иначе запираем самый частый рабочий путь (записка 06.11.2026).
                    общая = проект_встречи is None or bool(ctx.store.q(
                        "SELECT id FROM projects WHERE id=? AND COALESCE(general,0)=1", (str(проект_встречи),)))
                    # Подпроект — тот же проект верхнего уровня (08.11.2026): встреча, отнесённая к «Склад – Приёмка»,
                    # открывается и из «Склада». Прежде такой запрос получал 409, и после выбора подпроекта действия
                    # на экране встречи переставали отвечать.
                    своя_семья = чужой.isdigit() and int(чужой) in ctx.family(ctx.root_of(проект_встречи))
                    if not общая and str(проект_встречи) != чужой and not своя_семья:
                        return JSONResponse({"detail": "Встреча принадлежит другому проекту — откройте её из своего проекта"}, 409)
        return await call_next(request)
    return ctx
