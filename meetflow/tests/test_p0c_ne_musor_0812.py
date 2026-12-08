# -*- coding: utf-8 -*-
"""P0-11 «нет в справочнике» ≠ «мусор» (08.12.2026) — зеркало MF Планёрки.

Модуль-близнец `core/klassifikator_tokenov.py` байт-в-байт с ПЛ. Покрывает три класса, entity-linking,
whitelist-only, карточку «Разбора», обратную связь и внешних контрагентов. Замер: 0 ложных «мусор»
на реальных внешних/терминах; unknown не переписывается молча.
"""
import json

import pytest
from fastapi.testclient import TestClient

from meetflow.core import klassifikator_tokenov as kt
from meetflow.core import chistka_protokola as чп
from meetflow.core import identity as ид
from meetflow.core import registry as reg
from meetflow.core import pipeline as mp
from meetflow.core.registry import CardQueue
from meetflow.web.app import create_app

ВНЕШНИЕ = ["Лупанов", "Лобовиков", "Солопова", "Осипенко", "Подрезенко", "Ивженко", "Арамян",
           "Ван Бельсон", "Момот"]
ТЕРМИНЫ = ["фобаза", "титратор", "СканЛаб"]
СПИСОК_ЗАМЕРА = ВНЕШНИЕ + ТЕРМИНЫ

ЛЮДИ = ["Попков Евгений Сергеевич", "Громыш Екатерина Михайловна", "Пискунов Андрей Владимирович"]
ПРОЕКТЫ = [{"name": "Кинеф", "aliases": "Кинеф251, КИНЕФ", "id": 9},
           {"name": "Эль-Дабаа", "aliases": "Эль-Дабуа", "id": 12}]
VOCAB = {"титан", "руппур", "ангара", "кинаф", "попков", "громыш", "пискунов"}


# --- шаг 1: три класса ---------------------------------------------------------
def test_класс_ok_известное():
    assert kt.классифицировать_токен("титан", vocab=VOCAB)["класс"] == kt.OK


def test_класс_unknown_не_мусор():
    r = kt.классифицировать_токен("фобаза")
    assert r["класс"] == kt.UNKNOWN and "не мусор" in r["причина"]


def test_класс_known_garbage_whitelist():
    r = kt.классифицировать_токен("ТНВД")
    assert r["класс"] == kt.KNOWN_GARBAGE and r["канон"] == "ТН ВЭД" and r["авто_правка"]


def test_класс_known_garbage_память():
    r = kt.классифицировать_токен("пособо", мусор_слова={"пособо"})
    assert r["класс"] == kt.KNOWN_GARBAGE and not r["авто_правка"]


def test_unknown_не_сливается_с_garbage():
    for t in СПИСОК_ЗАМЕРА:
        assert kt.классифицировать_токен(t)["класс"] != kt.KNOWN_GARBAGE, t


# --- шаг 2: entity-linking -----------------------------------------------------
def test_linking_уверенный_кандидат():
    r = kt.классифицировать_токен("Кенеф", проекты=ПРОЕКТЫ)
    assert r["класс"] == kt.OK and r["нормализация"] == "Кинеф" and not r["авто_правка"]


def test_linking_падеж_по_основе():
    assert kt.классифицировать_токен("Лупанова", vocab={"лупанов"})["класс"] == kt.OK


def test_linking_фонетика_шинглы_расстояние():
    assert kt.фонетический_ключ("козлов") == kt.фонетический_ключ("кослов")
    assert kt.сходство_шинглов("лупанов", "лупанов") == 1.0
    assert kt.расстояние("кенеф", "кинеф") == 1


def test_linking_уверенный_требует_отрыва():
    assert kt.уверенный_кандидат([{"канон": "А", "оценка": 0.9}, {"канон": "Б", "оценка": 0.88}]) is None
    assert kt.уверенный_кандидат([{"канон": "А", "оценка": 0.95}, {"канон": "Б", "оценка": 0.8}])["канон"] == "А"


# --- шаг 3: авто-правка только whitelist ---------------------------------------
def test_авто_правка_только_whitelist():
    assert kt.классифицировать_токен("пинеф")["авто_правка"]
    r = kt.классифицировать_токен("Кенеф", проекты=ПРОЕКТЫ)
    assert r["нормализация"] == "Кинеф" and not r["авто_правка"]


def test_whitelist_не_переписывает_неизвестные():
    md = "Обсудили СканЛаб и фобаза, ТНВД заменили, аббревиатура ХЮЗ."
    текст, замены, неизвестные = чп.whitelist_аббревиатур(md)
    assert "СканЛаб" in текст and "фобаза" in текст and "ХЮЗ" in текст
    assert any("ТНВД" in z for z in замены)
    assert "ХЮЗ" in неизвестные


# --- шаг 4: карточка разбора ---------------------------------------------------
def test_карточка_разбора_unknown():
    card = kt.карточка_разбора(kt.классифицировать_токен("Лупанов"))
    assert card["вид"] == "unknown_token" and card["предложение"] == "добавить в справочник/алиасы"
    assert "не мусор" in card["текст"]


def test_карточка_с_кандидатами():
    card = kt.карточка_разбора(kt.классифицировать_токен("Песковнов", люди=ЛЮДИ))
    assert card and "Кандидаты" in card["текст"]


def test_карточка_не_для_ok_и_garbage():
    assert kt.карточка_разбора(kt.классифицировать_токен("титан", vocab=VOCAB)) is None
    assert kt.карточка_разбора(kt.классифицировать_токен("ТНВД")) is None


# --- шаг 5: обратная связь (чистая функция) ------------------------------------
def test_подтверждения_слово():
    assert kt.подтверждения_в_словари("фобаза", вид="слово")["слова"] == ["фобаза"]


def test_подтверждения_название_алиасы_asr():
    доп = kt.подтверждения_в_словари("Лупанов", вид="название", проект="Кинеф")
    assert доп["алиасы"] == {"Кинеф": ["Лупанов"]} and "Лупанов" in доп["asr"]


def test_подтверждения_канон_пара():
    доп = kt.подтверждения_в_словари("Песковнов", канон="Пискунов Андрей")
    assert доп["замены"] == {"Песковнов": "Пискунов Андрей"}


# --- шаг 6: внешние контрагенты ------------------------------------------------
def test_внешний_через_признак():
    r = kt.классифицировать_токен("Лупанов", контекст="подрядчик Лупанов должен поставить")
    assert r["класс"] == kt.OK and "внешний" in r["причина"]


def test_внешний_через_алиас_проекта():
    assert kt.классифицировать_токен("Лупанов", проекты=[{"name": "Кинеф", "aliases": "Лупанов"}])["класс"] == kt.OK


def test_внешний_без_справочника_unknown_не_мусор():
    r = kt.классифицировать_токен("Лупанов")
    assert r["класс"] == kt.UNKNOWN and not r["авто_правка"]


# --- ЗАМЕР: 0 ложных «мусор», unknown не переписывается ------------------------
def test_замер_ноль_ложных_мусор():
    ложных = 0
    for t in СПИСОК_ЗАМЕРА:
        for токен in (t.split() if " " in t else [t]):
            r = kt.классифицировать_токен(токен)
            ложных += r["класс"] == kt.KNOWN_GARBAGE
            assert not r["авто_правка"], токен
    assert ложных == 0


def test_замер_unknown_не_переписан_в_тексте():
    md = "Встреча с Лупанов и Лобовиков, обсудили фобаза и титратор, СканЛаб."
    текст, замены, _ = чп.whitelist_аббревиатур(md)
    for t in ["Лупанов", "Лобовиков", "фобаза", "титратор", "СканЛаб"]:
        assert t in текст
    assert not any(t in z for z in замены for t in СПИСОК_ЗАМЕРА)


def test_замер_после_подтверждения_не_флагится():
    for t in СПИСОК_ЗАМЕРА:
        for токен in (t.split() if " " in t else [t]):
            r = kt.классифицировать_токен(токен, известные_слова={токен.lower()},
                                          известные_названия={токен.lower()})
            assert r["класс"] == kt.OK, токен


# --- интеграция: identity — внешние не флагуются (шаг 6) -----------------------
def test_identity_внешний_в_алиасе_не_флаг():
    текст = "Обсудили с Лупанов поставку."
    # без справочника — флаг (карточка, не мусор)
    assert "Лупанов" in ид.подозрительные_фамилии(текст, ЛЮДИ)
    # через алиас проекта — не флаг
    проекты = [{"name": "Кинеф", "aliases": "Лупанов", "id": 9}]
    assert "Лупанов" not in ид.подозрительные_фамилии(текст, ЛЮДИ, проекты=проекты)


def test_identity_внешний_через_признак_не_флаг():
    текст = "Подрядчик Лупанов должен поставить оборудование."
    assert "Лупанов" not in ид.подозрительные_фамилии(текст, ЛЮДИ)


def test_identity_искажение_известной_фамилии_ловится():
    текст = "Обсудили с Песковнов вопрос."  # Пискунов в команде
    найдено = ид.подозрительные_фамилии(текст, ЛЮДИ)
    assert any("Песковнов" in x for x in найдено)


# --- интеграция: обратная связь через store (шаг 5) ----------------------------
def test_подтвердить_unknown_слово(store, project):
    reg.подтвердить_unknown(store, project, "фобаза", вид="слово")
    спр = reg.справочники_p0c(store, project)
    assert "фобаза" in спр["известные_слова"]
    r = kt.классифицировать_токен("фобаза", **спр)
    assert r["класс"] == kt.OK


def test_подтвердить_unknown_название_алиас(store, project):
    store.insert("projects", name="Кинеф", theme="erp_rollout", aliases="[]")
    доп = reg.подтвердить_unknown(store, project, "Лупанов", вид="название", проект="Кинеф")
    p = store.q("SELECT aliases FROM projects WHERE name='Кинеф'")[0]
    assert "Лупанов" in json.loads(p["aliases"])
    assert доп["алиасы"] == {"Кинеф": ["Лупанов"]}
    assert "лупанов" in {x.lower() for x in reg.справочники_p0c(store, project)["известные_названия"]}


def test_подтвердить_unknown_канон_пара(store, project):
    reg.подтвердить_unknown(store, project, "Песковнов", вид="название", канон="Пискунов Андрей")
    fixes = store.get_setting("p0c_name_fixes", project_id=project, default={})
    assert fixes.get("Песковнов") == "Пискунов Андрей"


def test_отклонить_unknown_known_garbage(store, project):
    reg.отклонить_unknown(store, project, "пособо", вид="слово")
    спр = reg.справочники_p0c(store, project)
    assert "пособо" in спр["мусор_слова"]
    assert kt.классифицировать_токен("пособо", **спр)["класс"] == kt.KNOWN_GARBAGE


def test_алиас_без_дублей(store, project):
    store.insert("projects", name="Кинеф", theme="erp_rollout", aliases=json.dumps(["Лупанов"]))
    n = reg._добавить_алиас_проекта(store, "Кинеф", ["Лупанов", "Момот"])
    assert n == 1
    p = store.q("SELECT aliases FROM projects WHERE name='Кинеф'")[0]
    assert json.loads(p["aliases"]).count("Лупанов") == 1


# --- интеграция: карточки unknown_token в конвейере ----------------------------
def test_конвейер_карточки_unknown(store, project, meeting):
    cards = CardQueue(store)
    n = mp._unknown_карточки(cards, store, project, meeting, "Обсудили СканЛаб и фобаза.",
                             ["СКАНЛАБ"], ПРОЕКТЫ, ЛЮДИ)
    assert n >= 1
    rows = store.q("SELECT * FROM cards WHERE kind='unknown_token'")
    assert rows
    assert any("не мусор" in json.loads(r["payload"])["текст"] for r in rows)


def test_конвейер_не_карточка_для_известного(store, project, meeting):
    cards = CardQueue(store)
    n = mp._unknown_карточки(cards, store, project, meeting, "Обсудили Кинеф.", [], ПРОЕКТЫ, ЛЮДИ)
    assert n == 0


def test_конвейер_подтверждённый_не_флагится(store, project, meeting):
    cards = CardQueue(store)
    reg.подтвердить_unknown(store, project, "СканЛаб", вид="название")
    n = mp._unknown_карточки(cards, store, project, meeting, "Обсудили СканЛаб.", ["СКАНЛАБ"], ПРОЕКТЫ, ЛЮДИ)
    assert n == 0


# --- интеграция: ответ на карточку через web (шаг 5) ---------------------------
def _app(tmp_path):
    app = create_app("erp_rollout", str(tmp_path / "t.db"), str(tmp_path / "j.jsonl"), watch=False)
    return app, TestClient(app, raise_server_exceptions=False), {"X-User-Role": "project_admin"}


def test_web_accept_добавляет_в_справочник(tmp_path):
    app, c, H = _app(tmp_path)
    pid = c.post("/api/projects", json={"name": "П"}, headers=H).json()["id"]
    cid = app.state.store.insert("cards", project_id=pid, kind="unknown_token",
                                 title="Нет в справочнике: Лупанов",
                                 payload=json.dumps({"токен": "Лупанов", "кандидаты": [],
                                                     "текст": "«Лупанов» нет в справочнике — это не мусор."}),
                                 status="open")
    r = c.post(f"/api/cards/{cid}/resolve", json={"status": "accepted"}, headers=H)
    assert r.status_code == 200, r.text
    assert "лупанов" in {x.lower() for x in reg.справочники_p0c(app.state.store, pid)["известные_названия"]}


def test_web_reject_помечает_мусором(tmp_path):
    app, c, H = _app(tmp_path)
    pid = c.post("/api/projects", json={"name": "П"}, headers=H).json()["id"]
    cid = app.state.store.insert("cards", project_id=pid, kind="unknown_token",
                                 title="Нет в справочнике: пособо",
                                 payload=json.dumps({"токен": "пособо", "кандидаты": [], "текст": "нет в справочнике"}),
                                 status="open")
    r = c.post(f"/api/cards/{cid}/resolve", json={"status": "rejected"}, headers=H)
    assert r.status_code == 200, r.text
    assert "пособо" in reg.справочники_p0c(app.state.store, pid)["мусор_слова"]


def test_web_custom_подтверждённая_пара(tmp_path):
    app, c, H = _app(tmp_path)
    pid = c.post("/api/projects", json={"name": "П"}, headers=H).json()["id"]
    cid = app.state.store.insert("cards", project_id=pid, kind="unknown_token",
                                 title="Нет в справочнике: Песковнов",
                                 payload=json.dumps({"токен": "Песковнов", "кандидаты": [], "текст": "нет в справочнике"}),
                                 status="open")
    r = c.post(f"/api/cards/{cid}/resolve",
               json={"status": "accepted", "action": "custom", "resolution": "Пискунов Андрей"}, headers=H)
    assert r.status_code == 200, r.text
    fixes = app.state.store.get_setting("p0c_name_fixes", project_id=pid, default={})
    assert fixes.get("Песковнов") == "Пискунов Андрей"

# --- Хотфикс 08.12 (шум разбора): обычные русские слова — не unknown -------------------------

ОБЫЧНЫЕ_СЛОВА = ["Отопление", "Общие", "Разметка", "Сломанную", "Изготовление", "Поступления"]


def test_обычные_слова_не_unknown_и_без_карточки():
    """«Отопление»/«Общие» с заглавной в середине предложения — слово языка, не сущность (замер 08.12: 60 карточек, часть — шум)."""
    for w in ОБЫЧНЫЕ_СЛОВА:
        r = kt.классифицировать_токен(w)
        assert r["класс"] == kt.OK, f"{w}: {r['класс']} / {r['причина']}"
        assert kt.карточка_разбора(r) is None


def test_аббревиатуры_остаются_unknown():
    for w in ["СВХ", "ХДИ", "ТПП"]:
        r = kt.классифицировать_токен(w)
        assert r["класс"] == kt.UNKNOWN, f"{w}: {r['класс']}"
        assert kt.карточка_разбора(r) is not None


def test_внешние_фамилии_не_фильтруются_как_обычные_слова():
    for w in ВНЕШНИЕ:
        assert not kt._обычное_слово(w), f"{w} посчитано обычным словом"
