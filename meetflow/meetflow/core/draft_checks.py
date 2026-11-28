"""Кодовые проверки черновика протокола — то, что проверяющая модель почти не
ловит (письмо 18 ветки meeting-registry, запись 71 вехи 4): оценочное слово,
которого нет в источнике, — 0 из 8 прогонов; факт, перенесённый в чужой
эпизод, — 1 из 8. Вопрос механический — есть ли слово в источнике и где лежит
опорная строка, — поэтому решает код.

Перенесено из Планёрки (services/draft_checks.py, check_added_judgement и
check_facts_from_other_project; код Планёрки только прочитан). Находки — справка
рядом с замечаниями проверки, не шлюз: протокол сохраняется сразу.
"""
from __future__ import annotations

import re

from . import document_marks
from .text import stems

# Слова оценки и обвинения: протокол фиксирует сказанное, а не выносит суждение. Список намеренно
# короткий — обвинительные слова, а не любая эмоция (как в Планёрке).
JUDGEMENT = ("нарушени", "нарушил", "срыв", "сорван", "вина", "виноват", "претензи", "халатн",
             "недопустим", "безответствен", "провал", "саботаж", "обман")
RARE = 3                       # «редкое» слово факта: звучало не больше чем в 3 строках записи
_HEADER_SPLIT = re.compile(r"\s+[–—-]\s+")
_TOKEN = re.compile(r"[a-zа-я0-9]+")


def _norm(text: str) -> str:
    return (text or "").lower().replace("ё", "е")


def added_judgement(draft_md: str, source_text: str) -> list[dict]:
    """Оценочное слово есть в черновике и отсутствует в источнике (сверка по основе слова)."""
    src = _norm(source_text)
    out = []
    for line in (draft_md or "").splitlines():
        s = line.strip()
        if not s or s.startswith("|"):
            continue
        low = _norm(s)
        for base in JUDGEMENT:
            if base in low and base not in src:
                out.append({"kind": "оценка", "quote": s[:200], "source_line": "",
                            "note": f"оценка «{base}…» есть в протоколе и отсутствует в записи — протокол "
                                    "фиксирует сказанное, а не выносит суждение"})
                break
    return out


def _episodes(text: str, bold_only: bool) -> list[tuple[str, str]]:
    """(заголовок, содержание) для строк «Заголовок – содержание»; в черновике — «**Заголовок** – …»."""
    out = []
    for ln in (text or "").splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("|"):
            continue
        if bold_only:
            m = re.match(r"^\*\*(.+?)\*\*\s*[–—-]\s*(.+)$", ln)
            if m:
                out.append((m.group(1).strip(), m.group(2).strip()))
            continue
        parts = _HEADER_SPLIT.split(ln.replace("*", ""), maxsplit=1)
        if len(parts) == 2 and 2 <= len(parts[0]) <= 60:
            out.append((re.sub(r"^\[[^\]]*\]\s*", "", parts[0]).strip(), parts[1].strip()))
    return out


def _header_similarity(a: str, b: str) -> float:
    """Доля слов заголовка черновика, чьё трёхбуквенное начало есть в заголовке источника."""
    toks = [t for t in _TOKEN.findall(_norm(a)) if len(t) >= 3 or t.isdigit()]
    if not toks:
        return 0.0
    src = _norm(b)
    return sum(1 for t in toks if t[:3] in src) / len(toks)


_DRAFT_EPISODE = [re.compile(r"^\*\*(.+?)\*\*\s*[–—-]\s*(.+)$"),
                  re.compile(r"^[—–-]?\s*(?:по\s+проекту|проект)\s*[«\"]?([^»\":–—]+?)[»\"]?\s*[:–—-]\s*(.+)$", re.I)]
LOOKBACK = 3                   # реплик назад: где в расшифровке последний раз назван проект


def _draft_episodes(draft_md: str) -> list[tuple[str, str]]:
    """Абзацы черновика под проектом: «**Курск** – …» (Планёрка) и «По проекту «Курск»: …» (ERP)."""
    out = []
    for ln in (draft_md or "").splitlines():
        s = ln.strip()
        for rx in _DRAFT_EPISODE:
            m = rx.match(s)
            if m:
                out.append((m.group(1).strip(), m.group(2).strip()))
                break
    return out


def _names_project(line: str, project: str) -> bool:
    """Назван ли проект в строке — с допуском на искажение распознавания («Альдаба» ~ «Эльдаба»)."""
    from difflib import SequenceMatcher

    from .text import same_lexeme
    lw = _TOKEN.findall(_norm(line))
    for pw in _TOKEN.findall(_norm(project)):
        if len(pw) < 4:
            continue
        if any(same_lexeme(w, pw) or (len(w) >= 5 and SequenceMatcher(None, w, pw).ratio() >= 0.7) for w in lw):
            return True
    return False


def facts_from_other_episode(draft_md: str, source_text: str) -> list[dict]:
    """Предложение под заголовком одного проекта, а опорная строка — в эпизоде другого.

    Обобщено против Планёрки для расшифровки: опорная строка ищется с весом по редкости основ
    («холост» решает, «производство» — нет), её эпизод — последний проект, названный в самой строке
    или до LOOKBACK реплик назад. Если опора есть и в своём эпизоде (не хуже на 0,2), молчим —
    ничего не утверждаем. Проектов в черновике меньше двух — проверять нечего."""
    drafts = _draft_episodes(draft_md)
    lines = [ln for ln in (source_text or "").splitlines() if ln.strip()]
    projects = list(dict.fromkeys(h for h, _ in drafts))
    if len(projects) < 2:          # черновик назвал один проект — остальные берём из эпизодов источника
        projects += [h for h, _ in _episodes(source_text, bold_only=False)
                     if h not in projects and len(h.split()) <= 3 and not re.search(r"[\d:]", h)]
    if len(projects) < 2 or not lines:
        return []
    line_stems = [set(stems(ln)) for ln in lines]
    project_stems = {w for p in projects for w in stems(p)}
    where: dict[str, list[int]] = {}
    for i, st in enumerate(line_stems):
        for w in st:
            where.setdefault(w, []).append(i)
    cache: dict[int, str | None] = {}

    def episode(i: int) -> str | None:
        if i not in cache:
            cache[i] = None
            for k in range(i, max(-1, i - LOOKBACK - 1), -1):
                named = [p for p in projects if _names_project(lines[k], p)]
                if named:
                    cache[i] = named[0] if len(named) == 1 else None   # названы два — неоднозначно
                    break
        return cache[i]

    out = []
    for header, body in drafts:
        for sent in re.split(r"(?<=[.;])\s+", body or ""):
            # редкое слово факта (не больше RARE строк записи, не название проекта): где оно звучало?
            for w in sorted(set(stems(sent))):
                hits = where.get(w, [])
                if not hits or len(hits) > RARE or len(w) < 5 or w in project_stems:
                    continue
                eps = {episode(i) for i in hits}
                if None in eps or header in eps:
                    continue                  # звучало и в своём эпизоде или эпизод не ясен — молчим
                ep = sorted(eps)[0]
                out.append({"kind": "факт не из того эпизода", "quote": sent.strip()[:200],
                            "source_line": lines[hits[0]].strip()[:300],
                            "note": f"факт под заголовком «{header}» («{w}…») звучал в эпизоде «{ep}» записи, "
                                    f"а не в своём"})
                break
    return out


def mixed_alphabet(draft_md: str) -> list[dict]:
    """Смешанные алфавиты в названиях: «Quadrosоft» — латиница с кириллической «о» (записка 11.11.2026).

    Модель берёт название из речи и переносит посимвольно; глазом такая подмена не видна, а поиск и сверка
    со справочником по ней ломаются. Ловим слова, где есть и кириллица, и латиница одновременно.
    """
    out = []
    for ln in (draft_md or "").splitlines():
        for word in re.findall(r"[A-Za-zА-Яа-яЁё0-9]{3,}", ln):
            if re.search(r"[А-Яа-яЁё]", word) and re.search(r"[A-Za-z]", word):
                out.append({"kind": "смешанный алфавит", "quote": ln.strip()[:200],
                            "source_line": "", "note": f"в названии «{word}» смешаны кириллица и латиница"})
                break
    return out


def run_code_checks(draft_md: str, source_text: str) -> list[dict]:
    return (added_judgement(draft_md, source_text) + facts_from_other_episode(draft_md, source_text)
            + mixed_alphabet(draft_md))


# ---------------------------------------------------------------- документ чистый для читателя
# Правило владельца 13.10.26 для всех систем: в протоколе и выгрузках нет системных сообщений, пометок
# о прогоне и проверке. Формы — общий файл ERP и Планёрки (core/document_marks.md) плюс шапка MeetFlow
# до 15.10.26. Ловятся ФОРМЫ, а не слова: «принял с замечаниями» — деловой текст. Строка с пометкой убирается.
def clean_document(md: str) -> tuple[str, list[dict]]:
    """Убирает строки с системными пометками. Возвращает (чистый текст, находки) — находки идут в карточку."""
    keep, hits = [], []
    for ln in md.splitlines():
        found = [rx.pattern for rx in document_marks.marks() if rx.search(ln)]
        if found:
            hits.append({"mark": found[0], "line": ln.strip()[:200]})
            continue
        keep.append(ln)
    out = "\n".join(keep)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out + ("\n" if md.endswith("\n") else ""), hits


def перенести_реестр_вниз(protocol_md: str) -> str:
    """Зеркало Планёрки (29.11.2026, п8 владелицы): реестр задач — сразу после повествования, служебный
    контроль-блок («Контроль качества»/«Правки по замечаниям») — в САМЫЙ КОНЕЦ, после реестра. Только позиция;
    строки/колонки не трогаются. Идемпотентно. Заголовки MeetFlow: «Поставленные на встрече»/«Оперативные задачи»."""
    nl = "\n"

    def _заголовок_задач(ln: str) -> bool:
        t = re.sub(r"^#+\s*", "", ln.strip()).strip().strip("*").rstrip(":").strip().lower().replace("ё", "е")
        return (t in ("задачи", "реестр поставленных задач", "открытые задачи", "поставленные на встрече",
                      "оперативные задачи") or t.startswith("поставленные на"))

    lines = (protocol_md or "").split(nl)
    start = next((i for i, ln in enumerate(lines) if _заголовок_задач(ln)), None)
    if start is None:
        return protocol_md
    end = len(lines)
    for j in range(start + 1, len(lines)):
        s = lines[j].strip()
        if s.startswith("#") and not _заголовок_задач(lines[j]):
            end = j
            break
    task_block = lines[start:end]
    rest = lines[:start] + lines[end:]
    # Служебные блоки вынимаются целиком (оба), хвостовые пустые строки обрезаются у всех частей —
    # потому идемпотентно (эталон Планёрки): повторный вызов не накапливает пустые строки перед реестром.
    service, out = [], []
    i = 0
    while i < len(rest):
        s = rest[i].strip()
        if s.startswith("## Контроль качества") or s.startswith("## Правки по замечаниям"):
            j = i + 1
            while j < len(rest) and not rest[j].strip().startswith("## "):
                j += 1
            service += rest[i:j]
            i = j
        else:
            out.append(rest[i])
            i += 1
    rest = out
    while rest and not rest[-1].strip():
        rest.pop()
    while task_block and not task_block[-1].strip():
        task_block.pop()
    while service and not service[-1].strip():
        service.pop()
    parts = rest + [""] + task_block
    if service:
        parts += [""] + service
    return nl.join(parts).rstrip() + nl
