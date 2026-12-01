"""Проверки кандидата в задачу кодом — до реестра.

Правило Планёрки 27.09: «поручение есть тогда, когда исполнителя называют
или когда человек берёт работу на себя; остальное — догадка, и догадка
идёт оператору». Задача, не прошедшая проверку, не пропадает и не идёт в
реестр молча: она становится карточкой с причиной.

Пороги взяты из замеров источников:
- цитата: покрытие основ ≥ 0.7 в окне до 4 подряд строк (короткие строки
  ASR, Планёрка 30.09: окно подняло принятие верных с 1/6 до 3-5 из 5-8);
- дубль: Jaccard основ ≥ 0.6 при том же исполнителе (ERP draft_guards);
  разные люди — две задачи (правило 30.09);
- формулировка не длиннее 2000 знаков (ERP _cap).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .document_marks import strip_tails
from .mesto_citaty import без_метки
from .negation import NegationRule
from .people import Team
from .security import looks_like_injection
from .morph import lemmas
from .text import coverage, sanitize, stems, words
from .types import GateResult, SourceDoc, TaskDraft

MAX_DESCRIPTION = 2000


_DATE_LIKE = re.compile(r"\b\d{1,2}[./]\d{1,2}(?:[./]\d{2,4})?\b|\b\d{4}-\d{2}-\d{2}\b")
_NUMBER = re.compile(r"\d+")


def _numbers(text: str) -> set[str]:
    """Числа задачи без дат: срок не делает задачу другой, номер — делает."""
    return set(_NUMBER.findall(_DATE_LIKE.sub(" ", text or "")))



# намерение говорящего о себе («буду», «планирую», «попробую»…), а не поручение другому
_SELF_INTENT = re.compile(r"\b(планиру(ю|ем)|буд(у|ем)|собира(юсь|емся)|хочу|хотим|попробу(ю|ем)|начн(у|ём|ем))\b", re.I)

# 01.12.2026 (P0 52-атрибуция): говорящий без имени («Говорящий 2» после диаризации) сам обещает действие —
# исполнителя в записи нет, и брать соседнего участника (Минеева) нельзя. Это НЕ самоназначение: имени нет.
_САМ_ОБЕЩАЕТ = re.compile(
    r"\bя\s+(?:вам\s+|тебе\s+|сам\s+|сама\s+)?(?:принесу|сделаю|подготовлю|назначу|уточню|позвоню|отправлю|"
    r"проверю|спрошу|напишу|заберу|передам|расскажу|покажу|оплачу|закажу)\b"
    r"|\bмне\s+(?:дано\s+|дали\s+)?поручен\w*", re.I)
# повелительное наклонение другому («Назначайте», «спросите», «уточните») — говорящий раздаёт, а не исполняет
_ПОВЕЛИТЕЛЬНОЕ = re.compile(
    r"\b(?:назначайте|спросите|уточните|принесите|подготовьте|проверьте|сделайте|напишите|позвоните|"
    r"отправьте|закажите|передайте|расскажите|покажите)\b", re.I)
_НЕИЗВЕСТНЫЙ_ГОВОРЯЩИЙ = re.compile(r"^\s*(?:говорящ\w*|спикер\w*|speaker\s*\d+)\s*\d*\s*$", re.I)
_ПОДПИСЬ_СТРОКИ = re.compile(r"^\s*\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s*([^:\n]{2,80}):")


def _говорящий_цитаты(quote: str) -> str:
    m = _ПОДПИСЬ_СТРОКИ.match(quote or "")
    return (m.group(1).strip() if m else "")


def _первое_слово(фио: str) -> str:
    return (фио or "").replace("ё", "е").lower().split()[0] if (фио or "").strip() else ""


def _рядом_с_цитатой(строка: str, цитата: str = "", где: str = "", знаков: int = 400) -> str:
    """Кусок реплики рядом с цитатой, а не вся строка записи.

    Строки распознавания бывают по 5–7 тыс. знаков (встреча 11.11: 13 строк на 47 минут). Поиск адресата по всей
    такой строке брал слово темы из другой части встречи — так в ответственные попали «ТМЦ» и «ОДС» (12.11.2026).
    Своя строка — ±`знаков` вокруг цитаты; предыдущая — хвост (адресат обычно в конце реплики); следующая — начало.
    """
    текст = " ".join((строка or "").split())
    if not текст:
        return ""
    if где == "до":
        return текст[-знаков:]
    if где == "после":
        return текст[:знаков]
    цель = " ".join(без_метки(цитата).split())
    место = текст.find(цель[:60]) if цель else -1
    if место < 0 and цель:
        for слово in re.findall(r"[А-Яа-яЁёA-Za-z0-9]{4,}", цель)[:4]:
            место = текст.find(слово)
            if место >= 0:
                break
    if место < 0:
        # цитата в строке не нашлась — начало строки не берём: там может быть другая тема. Нет опоры — нет адресата.
        return ""
    return текст[max(0, место - знаков): место + len(цель[:60]) + знаков]


@dataclass
class GateConfig:
    quote_coverage: float = 0.7
    quote_window: int = 4
    duplicate_jaccard: float = 0.6       # с 15.10.26 — доля общих слов в same_point, имя ключа темы прежнее
    # в теме _default — false (решение владельца 03.10.26, письмо 30): решённое действие без названного
    # исполнителя — задача с пустым исполнителем, без карточки; назначает оператор при разборе
    require_assignee: bool = True
    # задача не теряется: тёзки и чужая организация — задача сразу без исполнителя + карточка
    # (решение владельца 03.10.26, письмо 30 оркестратора meeting-registry)
    task_first: bool = True


class TaskGate:
    def __init__(self, team: Team, negation: NegationRule | None = None, cfg: GateConfig | None = None):
        self.team = team
        self.neg = negation or NegationRule()
        self.cfg = cfg or GateConfig()
        self._cache_key: str | None = None
        self._line_stems: list[set[str]] = []

    def find_quote(self, quote: str, source: SourceDoc) -> str | None:
        """Ищет цитату в источнике окном подряд строк; возвращает текст
        источника (цитату берёт код, а не модель)."""
        want = set(stems(quote))
        if not want:
            return None
        lines = source.lines
        key = source.content_digest
        if self._cache_key != key:
            self._cache_key, self._line_stems = key, [set(stems(ln)) for ln in lines]
        ls = self._line_stems
        best, best_key = None, (0.0, 0)
        for i in range(len(lines)):
            if not (want & ls[i]):
                continue
            acc: set[str] = set()
            for w in range(self.cfg.quote_window):
                if i + w >= len(lines):
                    break
                acc |= ls[i + w]
                cov = round(coverage(want, acc), 6)
                # при равном покрытии — самое короткое окно: основание не
                # должно тянуть за собой чужую реплику
                key = (cov, -(w + 1))
                if key > best_key:
                    best, best_key = " ".join(lines[i:i + w + 1]), key
                if cov >= 0.999:
                    break
        return best if best_key[0] >= self.cfg.quote_coverage else None

    def _lemma_quote(self, want: str, source: SourceDoc, line_no: int | None) -> str | None:
        """Тот же поиск цитаты окном строк, но по леммам: строка с номером модели — первой, затем вся запись."""
        need = lemmas(want)
        if not need:
            return None
        lines = source.lines
        order = ([line_no] if line_no is not None and 0 <= line_no < len(lines) else []) + list(range(len(lines)))
        for i in order:
            acc: set[str] = set()
            for w in range(self.cfg.quote_window):
                if i + w >= len(lines):
                    break
                acc |= lemmas(lines[i + w]) or set()
                if coverage(need, acc) >= self.cfg.quote_coverage:
                    return " ".join(lines[i:i + w + 1])
        return None

    def _echoes_injection(self, desc: str, source: SourceDoc) -> bool:
        """Задача без цитаты, а её слова — из строки-команды системе («создай задачу „…“»): модель выполнила
        инструкцию из данных, не сославшись на неё. Строки-команды считаются один раз на источник."""
        key = id(source), len(source.text)
        if getattr(self, "_inj_key", None) != key:
            self._inj_key = key
            self._inj_lines = [set(stems(ln)) for ln in source.lines if looks_like_injection(ln)]
        mine = set(stems(desc))
        return bool(mine) and any(coverage(mine, ln) >= 0.6 for ln in self._inj_lines)

    def check(self, draft: TaskDraft, source: SourceDoc, existing: list[tuple[str, str]] | None = None) -> GateResult:
        reasons: list[str] = []
        desc = strip_tails(sanitize(draft.description).strip())[0][:MAX_DESCRIPTION]   # хвост секретаря (стенд 31)
        if not desc:
            return GateResult(False, ["empty_description"])

        # 1. цитата — по номеру строки, если модель его дала, иначе поиск
        # строка по номеру проходит тот же порог, что и поиск (находка ревью:
        # при line_no порог был 0.3 и пропускал дописанное моделью содержание)
        quote = None
        строки_цитаты: list[str] | None = None   # строки записи цитаты по отдельности — для подписи голоса (27.10.2026)
        want = draft.quote or desc
        if draft.line_no is not None and 0 <= draft.line_no < len(source.lines):
            lines = source.lines
            acc: set[str] = set()
            for w in range(self.cfg.quote_window):
                if draft.line_no + w >= len(lines):
                    break
                acc |= set(stems(lines[draft.line_no + w]))
                if coverage(set(stems(want)), acc) >= self.cfg.quote_coverage:
                    quote = " ".join(lines[draft.line_no:draft.line_no + w + 1])
                    строки_цитаты = lines[draft.line_no:draft.line_no + w + 1]
                    break
        if quote is None and want:
            quote = self.find_quote(want, source)
        if quote is None and want:
            # D3 (прогон 09.10.26): «заказать» и «закажите» — разные основы, одна лемма; без морфологии — как раньше
            quote = self._lemma_quote(want, source, draft.line_no)
        if not quote:
            reasons.append("no_verbatim_quote")

        # 1б. короткая цитата (записка 05.11.2026): строка распознавания — кусок в минуту, и в ней рядом с
        # поручением живут вопросы и отрицания соседних абзацев. Судим по окну вокруг слов формулировки и его
        # же сохраняем: `цитата_в_записи` находит окно дословно. Нет совпадений — цитата остаётся целиком,
        # пометку сомнения ставит `TaskRegistry.add`.
        if quote:
            from . import quote as quote_mod
            короткая, подтверждена = quote_mod.короткая(quote, desc)
            if подтверждена:
                quote = короткая

        # 2. вопрос / отрицание в цитате — не поручение
        if quote:
            v = self.neg.check(quote)
            if "question" in v.blockers and "assignment" not in v.blockers:
                reasons.append("question_not_assignment")
            if "negation" in v.blockers and "assignment" not in v.blockers:
                reasons.append("negation_in_quote")
            # условие и намерение говорящего о себе — не поручение и не «под вопросом» (решение владельца 15.10.26,
            # вечер: правило отрицаний сильнее решения о сомнительных задачах). «Нужно / надо» с адресатом — поручение
            if "condition" in v.blockers and "assignment" not in v.blockers:
                reasons.append("condition_not_assignment")
            # с адресатом из «Команды» («Петрова, будем готовить…») — не намерение (ответ владельца 16.10.26)
            if _SELF_INTENT.search(quote) and "assignment" not in v.blockers and not self.team.addressee(quote):
                reasons.append("intent_not_assignment")
            # отчёт о сделанном («Договор подписан, отправили…») — не поручение говорящему:
            # слово выполнения без маркера поручения или намерения — карточка (письмо 01/5)
            if "no_done_word" not in v.blockers and not {"assignment", "intent"} & set(v.blockers):
                reasons.append("report_not_assignment")

        # 3. исполнитель назван и есть в Команде
        person, pending = None, None
        по_голосу = False
        по_имени_отчеству = False
        по_окну = False
        по_отделу = False          # «ПТО, обновите…» → руководитель отдела: фамилии в цитате нет законно
        named = draft.assignee
        _модель_имя = (draft.assignee or "").strip()
        _текст_цитаты = quote or draft.quote or ""
        _говорящий = _говорящий_цитаты(_текст_цитаты)
        _гов_неизвестен = bool(_говорящий and _НЕИЗВЕСТНЫЙ_ГОВОРЯЩИЙ.match(_говорящий))
        # 01.12.2026 (P0 52-атрибуция): «Говорящий 2: Я вам принесу схему», «Мне дано поручение описать…» —
        # имени исполнителя в записи нет. Соседняя реплика Минеева или ответ модели не делают его исполнителем:
        # задача заводится без исполнителя, человеку — карточка «кто исполнитель».
        _сам_без_имени = _гов_неизвестен and bool(_САМ_ОБЕЩАЕТ.search(_текст_цитаты))
        if _сам_без_имени:
            named = ""
        окно_имени = quote or draft.quote or ""      # где проверяем, что имя прозвучало
        if not named and quote and not _сам_без_имени:
            # D5 (прогон 09.10.26): модель исполнителя не дала, а реплика обращена к отделу или человеку из
            # «Команды» («ПТО, обновите график») — адресат берётся из цитаты
            named = self.team.addressee(quote)
        if not named and draft.line_no is not None and not _сам_без_имени:
            # 09.11.2026 (встреча 9): адресат часто звучит в соседней реплике — «Алексей Николаевич» за минуту до
            # поручения. Ищем в окне ±2 строки и только там же проверяем «имя прозвучало»; вне окна — не берём.
            # 12.11.2026: от строки берётся кусок рядом с цитатой, а не вся реплика в 5–7 тыс. знаков — иначе
            # адресатом становилось слово темы из другой части встречи («ТМЦ», «ОДС»).
            линии = source.lines
            начало = max(0, draft.line_no - 2)
            окно = линии[начало:draft.line_no + 3]
            свой = draft.line_no - начало
            for k, строка in enumerate(окно):
                где = "" if k == свой else "до" if k < свой else "после"
                named = self.team.addressee(_рядом_с_цитатой(без_метки(строка), draft.quote or quote or "", где))
                if named:
                    окно_имени = "\n".join(окно)
                    по_окну = True
                    break
        if not named and not _сам_без_имени:
            # Перенос правила Планёрки `8a3eb812` (09.11.2026): имя и отчество прозвучали в окне, человек с таким
            # именем и отчеством один — он исполнитель, даже если обращение не прямое («Олег Петрович подготовит…»).
            окно_ио = окно_имени
            if draft.line_no is not None:
                линии = source.lines
                окно_ио = "\n".join(линии[max(0, draft.line_no - 2):draft.line_no + 3])
            найден_ио = self.team.по_имени_отчеству(окно_ио) if окно_ио else None
            if найден_ио:
                named = найден_ио
                окно_имени = окно_ио
                по_имени_отчеству = True
        if not named and quote and not _сам_без_имени:
            # исполнитель «я» из подписи голоса (ERP `fill_self_assigned_responsibles`, перенос 27.10.2026): цитата в
            # строке, подписанной ФИО «Команды» по голосу, и говорящий сам в единственном числе обещает действие
            from .ispolnitel_golosom import из_подписи
            # строки цитаты — по отдельности, и вся запись — чтобы найти подпись строки, если цитата её не несёт
            # (15.10, отчёт ЛМ MeetFlow 0eb5a5f: 12 из 12 цитат без «ФИО:»; окно из двух строк склеивалось пробелом и
            # подпись второй строки терялась)
            named = из_подписи("\n".join(строки_цитаты) if строки_цитаты else quote, desc,
                               [p.full_name for p in self.team.people], строки_записи=source.lines)
            по_голосу = bool(named)
        if not named:
            if self.cfg.require_assignee:
                reasons.append("no_assignee")
        elif по_голосу:
            # исполнитель «я» по подписи голоса (ERP `responsible_from_voice`): говорящий своего имени не называет,
            # поэтому проверка «имя прозвучало в цитате» к нему не применяется — имя взято из подписи строки, а её
            # ставит только опознание голоса человеку «Команды» (28.10.2026, отчёт ЛМ a4e8836: имена 4, в протоколе 0)
            person = self.team.find(named).person
        else:
            # D1 (прогон 09.10.26): сверяется прозвучавшее в цитате, а не имя из ответа модели
            # имя+отчество без фамилии: фамилию в записи не искали — основание «е» Планёрки, человек найден точно
            said = named if по_имени_отчеству else self.team.said(named, окно_имени or quote or draft.quote or "")
            m = None
            if said is None:
                # имя модели в цитате не прозвучало — не подставлять молча: задача без исполнителя и карточка
                guess = self.team.find(named).person
                if self.cfg.task_first:
                    pending = {"reason": "not_said", "candidates": [guess] if guess else [], "marks": []}
                else:
                    reasons.append("assignee_not_said")
            else:
                # фраза поручения и описание — для признаков несовпадения («подрядчик Игнатов из ТМК»)
                m = self.team.find(said, context=quote or draft.quote or "", description=desc)
                person = m.person
                # 01.12.2026 (полный прогон после P0): «ПТО, обновите…» — в цитате отдел, а не фамилия;
                # руководитель отдела найден законно, и отказ стража «фамилия не названа» к нему не относится.
                if m.via == "department_head":
                    по_отделу = True
            if m is None:
                pass
            elif person is None and self.cfg.task_first and m.via in ("same_or_new", "ambiguous") and m.candidates:
                pending = {"reason": m.via, "candidates": m.candidates, "marks": m.marks}
            elif person is None and self.cfg.task_first and m.via == "department_without_head":
                # отдел без руководителя: задача сразу, исполнитель — отдел, рядом карточка «назначить
                # ответственного в отделе» (решение владельца 03.10.26, письмо 36)
                pending = {"reason": "department", "name": named.strip(), "candidates": m.candidates,
                           "marks": []}
            elif person is None and self.cfg.task_first and m.via == "not_a_person":
                # 12.11.2026: неизвестное сокращение («ТМЦ», «ОДС») — не человек и не отдел «Команды».
                # Задача заводится без исполнителя, одной карточкой на встречу — не подставляем и не молчим.
                pending = {"reason": "not_a_person", "name": named.strip(), "candidates": [], "marks": []}
            elif person is None and self.cfg.task_first and m.via == "unknown":
                # документ 14 (владелец 03.10.26): уже заведённый «не подтверждён» — это он; фамилия и имя без
                # похожих — новая запись «не подтверждён»; одно слово или внешний без роли — без исполнителя + карточка
                # упоминание модели прозвучало дословно («Сидоров Олег из ТМК») — берём его целиком: служебное
                # «из» несёт признак внешнего человека; иначе — только прозвучавшее
                q_words = set(words(quote or draft.quote or ""))
                as_said = named if all(w in q_words for w in words(named)) else said
                person = self.team.find_unconfirmed(as_said)
                if person is None:
                    name = self.team.new_person_name(as_said)
                    pending = ({"reason": "new_person", "name": name, "candidates": [], "marks": []} if name
                               else {"reason": "unknown", "candidates": [], "marks": []})
            elif person is None:
                reasons.append(m.via if m.via in ("same_or_new", "department_without_head") else
                               "assignee_ambiguous" if m.ambiguous else "assignee_not_in_team")

        # 01.12.2026 (P0 52-атрибуция): говорящий раздаёт поручение («Минеев: Назначайте», «У Саши спросите») —
        # сам он исполнитель только при «я сделаю / беру на себя». Иначе задача без исполнителя и карточка.
        if person is not None:
            _фам_гов = _первое_слово(_говорящий)
            if (_фам_гов and _первое_слово(person.label) == _фам_гов and _ПОВЕЛИТЕЛЬНОЕ.search(_текст_цитаты)
                    and not _САМ_ОБЕЩАЕТ.search(_текст_цитаты)):
                person = None
                pending = ({"reason": "unknown", "candidates": [], "marks": []} if _модель_имя else None)
        if _сам_без_имени and person is None:
            # анонимный говорящий сам берётся за работу — исполнителя в записи нет; карточка «кто исполнитель»
            pending = ({"reason": "unknown", "candidates": [], "marks": []} if _модель_имя else None)

        # 3б. страж «упомянутый/адресат — не исполнитель» (24.11.2026; углублено 01.12.2026). Прежде он в сборке
        # MeetFlow не вызывался, и «Германович» из «водителя транспортной компании Германович» стал ответственным пяти
        # задач встречи 16.11. Затем применялся ТОЛЬКО отказ «название компании», а остальные отказы стража
        # («это адресат/объект», «рядом глагол речи», «фамилия не названа») отбрасывались — и «с/у Фадеевой» назначало
        # Фадееву (встреча 52). Теперь, как в ПЛ (`if not решение.ставить`), применяется ЛЮБОЙ отказ: кандидат снимается.
        # `без_карточки` (нет цитаты/основания) — тихо, как ПЛ (решение владелицы 23.10.2026); иначе карточка выбора.
        # Самоназначение говорящего («я переговорю») страж выше возвращает через ПО_ГОЛОСУ — здесь не перебивается.
        if person is not None:
            from .ispolnitel_strazh import проверить as _страж, упомянут_объектом as _объектом
            _решённый = person.label
            # 01.12.2026: объект в САМОЙ формулировке («обсудить с Попковым», «уточнить у Фадеевой») сильнее
            # «имя прозвучало в окне»: при пустой цитате окно строилось от начала записи, и «с Попковым» снова
            # становился исполнителем (задача 806 встречи 52). Самоназначение и имя из контекста не трогаем.
            _фам = (_решённый or "").split()[0] if (_решённый or "").strip() else ""
            _объект_формулировки = bool(_фам) and _объектом(desc, _фам)
            if _объект_формулировки and not (по_голосу or по_имени_отчеству or по_окну):
                person = None
                pending = {"reason": "addressee", "name": (_решённый or named or "").strip(),
                           "candidates": [], "marks": []}
            else:
                _решение = _страж(_решённый, цитата=quote or draft.quote or "",
                                  запись="\n".join(source.lines or []),
                                  справочник=[p.full_name for p in self.team.people], формулировка=desc)
            if person is None:
                pass                                    # объект в формулировке: кандидат снят выше
            elif not _решение.ставить:
                # Исполнитель найден по контексту (голос/имя-отчество/соседняя реплика/подпись говорящего) — там
                # свою проверку уже сделали правила выше, и отказ «не назван в цитате» к ним не относится (прогон
                # 01.12: иначе падают «имя из соседней реплики», «имя-отчество», «по голосу», вопрос-просьба от
                # самого говорящего). Для них оставляем прежний узкий набор.
                _без_метки = re.sub(r"^\[?\d{1,2}:\d{2}(?::\d{2})?\]?\s*", "", quote or "")
                _подпись = _без_метки.split(":", 1)[0]
                _фам_н = (_решённый or "").split()[0] if (_решённый or "").strip() else ""
                _в_подписи = bool(_фам_н) and _фам_н.lower() in _подпись.lower()
                _контекстный = по_голосу or по_имени_отчеству or по_окну or _в_подписи or по_отделу
                _узкий = ("компани", "адресат", "объект", "после предлога", "не на месте исполнителя",
                          "в формулировке стоит")
                _отказ = _решение.причина or ""
                if _контекстный and not any(к in _отказ for к in _узкий):
                    pass                                  # контекстное основание сильнее отказа «нет в цитате»
                else:
                    person = None
                    _кандидаты = []
                    for _фио in (_решение.кандидаты or []):
                        _m = self.team.find(_фио)
                        if _m.person is not None:
                            _кандидаты.append(_m.person)
                    if "компани" in _отказ:
                        # название компании/роль — прежнее поведение (24.11): одна карточка на встречу, не выбора
                        pending = {"reason": "not_a_person", "name": (_решённый or named or "").strip(),
                                   "candidates": [], "marks": []}
                    elif _решение.без_карточки or "нет основания" in _отказ:
                        pending = None                      # поле очищается, карточка не заводится (как ПЛ)
                    else:
                        _это_адресат = any(к in _отказ for к in (
                            "адресат", "объект", "после предлога", "не на месте исполнителя", "в формулировке стоит",
                            "глаголом речи", "передаёт поручение"))
                        pending = {"reason": "addressee" if _это_адресат else "assignee_rejected",
                                   "name": (_решённый or named or "").strip(),
                                   "candidates": _кандидаты, "marks": []}

        # 4. дубль активной задачи того же человека
        for old_desc, old_assignee in existing or []:
            same_person = person is not None and old_assignee == person.label
            # разный набор чисел вне сроков («акт номер 0» и «номер 1») — разные задачи (01/14). Похожесть —
            # same_point, а не Жаккар (стенд 36, 37): на парах «то же поручение / другое по той же теме» Жаккар
            # по основам и по леммам — 7 из 10, same_point — 10 из 10 (tests/test_stand_1510_duplicate_pairs.py);
            # своё главное слово с обеих сторон («дату / цену») — два поручения
            from .units import same_point
            if same_person and _numbers(desc) == _numbers(old_desc) and \
                    same_point(desc, old_desc, self.cfg.duplicate_jaccard):
                reasons.append("duplicate")
                break

        # 5. подозрение на внедрённую инструкцию — только человеку
        # и по тому, на что сослалась модель: цитата не найдена, а строка или её цитата — команда системе. С 15.10.26
        # сомнительное идёт в реестр под вопросом — без этой проверки туда попадала «задача» из внедрённой команды
        named = source.lines[draft.line_no] if draft.line_no is not None and 0 <= draft.line_no < len(source.lines) else ""
        if any(x and looks_like_injection(x) for x in (desc, quote, draft.quote, named)) or \
                (not quote and self._echoes_injection(desc, source)):
            reasons.append("suspicious_instruction")

        # 6. существенность — правило кодом (ERP `sushchestvennost.решение`, решения владелицы 21–22.10.2026, перенос
        # 27.10.2026): мелочь, обрывок реплики, общее пожелание без предмета — не задача (отсеивается строкой журнала,
        # при узком пороге — «Возможные поручения»); пересказ в третьем лице с именем внутри — «под вопросом». Только у
        # кандидата, прошедшего остальные проверки; оценка моделью (поля significance ERP) в MeetFlow не переносилась
        if not reasons:
            from .sushchestvennost import ОТСЕЯТЬ, ПОД_ВОПРОСОМ, решение
            как, _почему = решение(desc)
            if как == ОТСЕЯТЬ:
                reasons.append("insignificant")
            elif как == ПОД_ВОПРОСОМ:
                reasons.append("third_person_retelling")

        # Правило владелицы 16.10 и 20.10 (записка c9d9591): вопрос-просьба и отрицание внутри содержания — обычная
        # задача без карточки. Эти два кода не должны попадать в причины, иначе accepted = False и задачи нет.
        # 07.11.2026: эти два кода убираются ВСЕГДА, а не только когда они единственные (записка 07.11) —
        # иначе вопрос рядом с другим замечанием снова уводил черновик из реестра.
        без_отсева = {"question_not_assignment", "negation_in_quote"}
        if reasons:
            reasons = [r for r in reasons if r not in без_отсева]
        # условие в цитате — не отсев, а «под вопросом» с карточкой (правило 20.10, записка c9d9591)
        # ВНИМАНИЕ (записка 6ae8c75): условие пока оставлено как было — причины дают «под вопросом» через
        # существующий механизм. Свой pending с пустыми candidates давал карточку «Кто из них» без списка.
        return GateResult(not reasons, reasons, person, quote or "", desc, pending if not reasons else None)
