from docx import Document

from patent_app.word_notes import read_note


def test_caption_and_ambiguous_names():
    doc = Document()
    doc.add_paragraph("Table 1. Alpha")
    table = doc.add_table(rows=2, cols=2)
    for row, values in zip(table.rows, [("Endpoint", "Value"), ("Purity", "95%")]):
        for cell, value in zip(row.cells, values):
            cell.text = value
    doc.add_heading("Alpha / Beta", 1)
    doc.add_paragraph("Reported comparison.")
    registry = [{"id": name, "aliases": []} for name in ("Alpha", "Beta")]
    records = read_note(doc, registry)
    assert any(r["text"] == "95%" and r["compound_ids"] == ["Alpha"] for r in records)
    assert records[-1]["review"] and records[-1]["compound_ids"] == ["Alpha", "Beta"]


def test_generated_registry_id_parts_do_not_match_prose():
    doc = Document()
    doc.add_heading("Alpha", 1)
    doc.add_paragraph("This compound is described in the literature.")
    registry = [{"id": f"INGEST_COMPOUND_{i}", "aliases": [name]}
                for i, name in enumerate(("Alpha", "Beta"))]
    row, = read_note(doc, registry)
    assert row["compound_ids"] == ["INGEST_COMPOUND_0"]
    assert not row["review"]


def test_russian_compound_name_ignores_number_and_preserves_ambiguity():
    doc = Document()
    doc.add_paragraph("Это литературно-патентный обзор.")
    doc.add_heading("Соединение 99. Ситаглиптин", 1)
    doc.add_paragraph("Описание маршрута.")
    doc.add_heading("Соединение 1. Анаглиптин", 1)
    doc.add_paragraph("Другой маршрут.")
    registry = [{"id": name, "aliases": ["Sitagliptin"]} for name in ("X", "Y")]
    row, = read_note(doc, registry)
    assert row["compound_ids"] == ["X", "Y"] and row["review"]
    assert row["kind"] == "literature"
    assert not read_note(doc, [{"id": "X", "aliases": ["Sitagliptin_phosphate"]}])


def test_unlisted_names_and_transliteration_collision():
    doc = Document()
    doc.add_heading("Соединение 5. Фенамин", 1)
    doc.add_paragraph("Описание.")
    first = {"id": "A", "aliases": ["Phenamin"]}
    second = {"id": "B", "aliases": ["Fenamin"]}
    row, = read_note(doc, [first])
    assert row["compound_ids"] == ["A"] and not row["review"]
    row, = read_note(doc, [first, second])
    assert row["compound_ids"] == ["A", "B"] and row["review"]


def test_numbered_individual_routes_stop_at_next_section():
    from patent_app.word_notes import structured_note_sections
    doc = Document()
    doc.add_heading("4. Индивидуальные маршруты", 1)
    doc.add_heading("4.1. Соединение 7a", 2)
    doc.add_paragraph("Плановая последовательность описана в источнике.")
    doc.add_heading("4.2. Соединение 7b", 2)
    doc.add_paragraph("См. литературный источник.")
    doc.add_heading("5. Источники", 1)
    doc.add_paragraph("Библиография.")
    first, second = [fields for _, fields in structured_note_sections(doc, False)]
    assert (first["compound_id"], first["route_status"]) == ("7a", "planned")
    assert (second["compound_id"], second["route_status"]) == ("7b", "structured_pending_review")
    assert second["synthesis"] == [("Word paragraph 5", "См. литературный источник.")]


def test_planned_stage_does_not_create_observations():
    from patent_app.word_notes import structured_note_sections
    doc = Document()
    doc.add_heading("Этап II — подтверждающий анализ", 1)
    doc.add_paragraph("Измерение планируется.")
    assert not structured_note_sections(doc, False)
    (_, fields), = structured_note_sections(doc, True)
    assert fields["planned_protocol"] is True
    assert fields["assay_protocol"] == [("Word paragraph 2", "Измерение планируется.")]
    assert not {"status", "value", "raw_value", "category"} & fields.keys()
