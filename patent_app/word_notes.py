"""Local, source-cited reading layer for narrative notes."""
import re
from collections import defaultdict

from docx.table import Table
from docx.text.paragraph import Paragraph
from docx.oxml.ns import qn


# Conservative spelling key for single-word names. Unknown letters/forms have
# no inferred match. Keep every registry hit so homographs remain reviewable.
_LATIN_LETTERS = str.maketrans({
    "a": "а", "b": "б", "d": "д", "e": "е", "f": "ф", "g": "г", "i": "и",
    "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п", "r": "р",
    "s": "с", "t": "т", "u": "у", "v": "в", "x": "кс", "z": "з",
})
_NAME_LABEL = re.compile(r"(?:соединение\s+(?:№\s*)?\d+[.)]?\s+|\d+[.)]\s*)?([а-яё]{5,})", re.I)


def _russian_spelling(name):
    if not re.fullmatch(r"[a-z]{5,}", name):
        return None
    spelling = name.replace("ph", "ф").replace("th", "т").translate(_LATIN_LETTERS)
    return spelling if re.fullmatch(r"[а-яё]+", spelling) else None


def _normalized(text):
    return re.sub("[‐‑–—]", "-", text.casefold())


def note_context(document):
    introduction = " ".join(p.text for p in document.paragraphs[:8]).casefold()
    model = "не лабораторный отчёт" in introduction or "не лабораторный отчет" in introduction
    literature = any(label in _normalized(introduction) for label in
                     ("литературная компиляция", "литературно-патентный обзор"))
    planned = "предлагается двухэтапная схема" in introduction or bool(re.search(r"предусмотрены.{0,60}тест|планируется.{0,60}(?:тест|анализ)", introduction))
    return model, literature, planned


def read_note(document, registry):
    model, literature, planned = note_context(document)
    origin = "literature" if literature else "model" if model else "source_note"
    aliases = defaultdict(set)
    spellings = defaultdict(set)
    for compound in registry:
        for name in [compound["id"], *compound.get("aliases", [])]:
            normalized = _normalized(name)
            aliases[normalized].add(compound["id"])
            if spelling := _russian_spelling(normalized):
                spellings[spelling].add(compound["id"])
            # Codes separated by underscores are common in SDF titles. A salt
            # form must still match in full before a compound can be assigned.
            if name in compound.get("aliases", []) and not re.search(r"mesylate|salt|chloride|tosylate|hydrate", name, re.I):
                for part in name.split("_"):
                    if len(part) >= 3 and not part.isdigit():
                        aliases[_normalized(part)].add(compound["id"])

    def label_ids(text):
        found = set(ids(text))
        label = _NAME_LABEL.fullmatch(text.strip())
        if label:
            found.update(spellings.get(_normalized(label[1]), ()))
        return sorted(found)

    def ids(text):
        return sorted({key for term, keys in aliases.items()
                       if re.search(r"(?<![\w-])" + re.escape(term) + r"(?![\w-])", _normalized(text))
                       for key in keys})

    # Resolve translated titles before reading tables that may precede them.
    translated = defaultdict(set)
    for p in document.paragraphs:
        if p.style and p.style.name.startswith("Heading"):
            match = re.fullmatch(r"(?:[\d.]+\s*)?([А-Яа-яЁё-]+)\s*\(([^()]+)\)", p.text.strip())
            if match:
                translated[_normalized(match[1])].update(ids(match[2]))
    for term, candidates in translated.items():
        aliases[term].update(candidates)
    table_fields = {cell.text.strip().casefold() for t in document.tables if t.rows
                    for cell in t.rows[0].cells}
    for table_obj in document.tables:
        if table_obj.rows and table_obj.cell(0, 0).text.strip().casefold() in {"критерий", "criterion"}:
            table_fields.update(row.cells[0].text.strip().casefold() for row in table_obj.rows[1:])
    records = []
    sections = {}
    paragraph = table = 0
    last_text = ""
    for element in document.element.body:
        if element.tag == qn("w:p"):
            p = Paragraph(element, document)
            paragraph += 1
            text = p.text.strip()
            if not text:
                continue
            last_text = text
            heading = re.fullmatch(r"Heading (\d+)", p.style.name if p.style else "")
            if heading:
                level = int(heading[1])
                sections = {n: item for n, item in sections.items() if n < level}
                candidates = label_ids(text)
                sections[level] = (text, candidates)
                continue
            titles = [item[0] for item in sections.values()]
            owners = sorted({key for _, group in sections.values() for key in group})
            mentions = ids(text)
            if owners:
                named = {key for word in re.findall(r"(?<![\w-])[а-яё]{5,}(?![\w-])", _normalized(text))
                         for key in spellings.get(word, ())}
                owners = sorted(set(owners + mentions) | named)
            kind = origin
            if planned and titles and re.match(r"(?:[0-9. ]+)?(?:ферментативн|клеточн|биохимическ|тест|анализ|assay|испытани)", titles[-1], re.I):
                kind = "planned_method"
            if planned and titles and re.match(r"обработка результатов", titles[-1], re.I):
                kind = "planned_analysis"
            heading_text = re.sub(r"^[\d.]+\s*", "", titles[-1]).casefold() if titles else ""
            if planned and re.match(r"этап\s+(?:[ivx]+|\d+)\s*[-—–:]", heading_text):
                kind = "planned_method"
            if planned and heading_text.startswith("обработка данных"):
                kind = "planned_analysis"
            if not owners and re.match(r"общая методика\b", heading_text):
                kind = "general_procedure"
            if not owners and kind not in {"planned_method", "planned_analysis", "general_procedure"}:
                continue
            field, delimiter, value = text.partition(":")
            labelled = delimiter and field.strip().casefold() in table_fields
            records.append(dict(locator=f"Word paragraph {paragraph}", section=" / ".join(titles),
                                kind=kind, compound_ids=owners, review=len(owners) > 1,
                                field=field.strip() if labelled else "", text=value.strip() if labelled else text))
        elif element.tag == qn("w:tbl"):
            table += 1
            rows = Table(element, document).rows
            if not rows:
                continue
            headers = [c.text.strip() for c in rows[0].cells]
            identity = next((i for i, h in enumerate(headers) if h.casefold() in
                             {"соединение", "молекула", "compound", "compound_id", "id", "name"}), None)
            caption = last_text if re.match(r"^(таблица|table)\b", last_text, re.I) else ""
            for r, row in enumerate(rows[1:], 2):
                cells = [c.text.strip() for c in row.cells]
                for i, value in enumerate(cells):
                    if value in {"", "-", "–", "—"} or i == identity or i >= len(headers):
                        continue
                    label = cells[identity] if identity is not None and identity < len(cells) else headers[i]
                    owners = label_ids(label) or (ids(caption) if identity is None else [])
                    if identity is None and not owners:
                        continue
                    records.append(dict(locator=f"Word table {table}, row {r}, column {i+1}",
                                        section=caption, kind=origin, compound_ids=owners,
                                        review=len(owners) != 1, field=headers[i] if identity is not None else cells[0],
                                        text=value))
            last_text = ""
    return records



def structured_note_sections(document, planned):
    """Preserve Word section boundaries and provenance for proposals in narrative notes."""
    headings = {}
    current = None
    blocks = []
    for index, p in enumerate(document.paragraphs, 1):
        text = p.text.strip()
        if not text:
            continue
        locator = f"Word paragraph {index}"
        style = re.fullmatch(r"Heading (\d+)", p.style.name if p.style else "")
        if style:
            level = int(style[1])
            headings = {depth: title for depth, title in headings.items() if depth < level}
            if current and level <= current[0]:
                current = None
            title = re.sub(r"^\d+(?:\.\d+)*[.)]?\s+", "", text)
            compound = re.fullmatch(r"(?:соединение|compound)\s+([\w.-]+)", title, re.I)
            patent = re.search(r"\(([A-Z]{2}\d+[A-Z]\d?)\s*,\s*Example\s+(\d+)\)$", title, re.I)
            route_context = any(re.search(r"маршрут|synthe(?:tic|sis) route", h, re.I) for h in headings.values())
            fields = None
            if not planned and compound and route_context:
                fields = {"compound_id": compound[1], "route_status": "structured_pending_review", "synthesis": []}
            elif not planned and patent and re.search(r"маршрут|route", title, re.I):
                fields = {"compound_id": f"{patent[1]}_Example{patent[2]}", "route_status": "structured_pending_review", "synthesis": []}
            elif planned and re.match(r"(?:этап|stage)\s+(?:[ivx]+|\d+)\s*[-—–:]", title, re.I):
                fields = {"assay_id": title, "planned_protocol": True, "assay_protocol": []}
            headings[level] = title
            if fields:
                current = (level, fields.get("synthesis", fields.get("assay_protocol")))
                blocks.append((locator, fields))
                continue
        if current:
            current[1].append((locator, text))
    for _, fields in blocks:
        if any(re.search(r"планов\w* последовательност|ретросинтез|proposed route", line, re.I)
               for _, line in fields.get("synthesis", [])):
            fields["route_status"] = "planned"
    return [(loc, fields) for loc, fields in blocks if fields.get("synthesis") or fields.get("assay_protocol")]
