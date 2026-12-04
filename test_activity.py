import io
import json

import pytest
from docx import Document

from patent_app.activity import activity_disclosures, proposed_activity_settings
from patent_app.deepseek import model_dossier, synthetic_bundle, validate_packet
from patent_app.docx_export import build_docx, export_readiness


def data():
    rows = [
        ("EDGE", 0.01, "=", "reported", "uM", None),
        ("LEFT", 10, "<", "reported", "nM", None),
        ("ABOVE", 10, ">", "reported", "nM", None),
        ("CROSS", 15, "<", "reported", "nM", None),
        ("SPAN", 10, "interval", "reported", "nM", 20),
        ("MISSING", None, None, "not_reported", "nM", None),
        ("WRONG_UNIT", 10, "=", "reported", "mg", None),
        ("BLQ", 10, "<=", "below_quantification", "nM", None),
        ("ZERO", 0, "=", "reported", "nM", None),
    ]
    dossier = {"dossier_version": "1", "assay_results": [
        {"id": rid, "assay_id": "A1", "compound_id": rid, "value": value, "upper_value": upper,
         "qualifier": qualifier, "status": status, "unit": unit}
        for rid, value, qualifier, status, unit, upper in rows
    ]}
    settings = [{"assay_id": "A1", "unit": "nM", "format": "both", "categories": [
        {"label": "A", "lower": None, "upper": 10, "include_lower": False, "include_upper": True},
        {"label": "B", "lower": 10, "upper": 50, "include_lower": False, "include_upper": True},
        {"label": "C", "lower": 50, "upper": None, "include_lower": False, "include_upper": False},
    ]}]
    return dossier, settings


def test_activity_checks_endpoints_units_missing_and_censoring():
    dossier, settings = data()
    original = json.dumps(dossier)
    facts, rows = activity_disclosures(dossier, settings)
    assert {key: fact["display"] for key, fact in facts.items()} == {
        "EDGE": "A x ≤ 10 nM", "LEFT": "A x ≤ 10 nM",
        "BLQ": "A x ≤ 10 nM", "ZERO": "A x ≤ 10 nM",
    }
    states = {row["result_id"]: row["status"] for row in rows}
    assert states["ABOVE"] == states["CROSS"] == states["SPAN"] == "unresolved_interval"
    assert states["MISSING"] == "not_reported"
    assert states["WRONG_UNIT"] == "invalid_measurement"
    assert json.dumps(dossier) == original


def test_disclosure_selection_conflict_and_formats():
    dossier, settings = data()
    dossier["assay_results"][0]["category"] = "B"
    settings[0]["selected"] = ["A"]
    settings[0]["format"] = "ranges"
    facts, rows = activity_disclosures(dossier, settings)
    assert "EDGE" not in facts
    assert rows[0]["status"] == "source_category_conflict"
    assert facts["LEFT"]["display"] == "x ≤ 10 nM"
    settings[0]["format"] = "categories"
    assert activity_disclosures(dossier, settings)[0]["LEFT"]["display"] == "A"
    settings[0]["selected"] = ["B"]
    assert not activity_disclosures(dossier, settings)[0]
    settings[0]["categories"][1]["include_lower"] = True
    with pytest.raises(ValueError, match="overlap"):
        activity_disclosures(dossier, settings)


def test_word_table_and_prose_have_identical_canonical_display():
    dossier, settings = data()
    sections = {"EXAMPLES": "EDGE in A1: {{activity:EDGE}}\n\n{{activity_table}}"}
    assert export_readiness(dossier, sections, True, activity_settings=settings)["ready"]
    doc = Document(io.BytesIO(build_docx(dossier, sections, True, activity_settings=settings)))
    assert any("EDGE in A1: A x ≤ 10 nM" == p.text for p in doc.paragraphs)
    assert [cell.text for cell in doc.tables[0].rows[1].cells] == ["EDGE", "A1", "A x ≤ 10 nM"]
    for bad in ("Off-spec 99 nM", "{{activity:MISSING}}", "{{activity_table}} inline",
                "| CROSS | {{activity:EDGE}} |"):
        assert not export_readiness(
            dossier, {"EXAMPLES": bad}, True, activity_settings=settings
        )["ready"]


def test_suggested_ranges_come_from_assay_data_and_publish_without_a_placeholder():
    dossier, _ = data()
    dossier["assay_protocols"] = [
        {"id": "A1", "name": "Binding", "endpoint": "IC50", "unit": "nM"},
        {"id": "A2", "name": "Clearance", "unit": "µL/min/mg"},
        {"id": "A3", "name": "Half-life", "endpoint": "T1/2", "unit": "h"},
        {"id": "A4", "name": "Categorical result", "unit": "nM"},
    ]
    for assay, unit, values in (("A2", "µL/min/mg", [5, 10, 10, 21]), ("A3", "h", [2.56])):
        for index, value in enumerate(values):
            dossier["assay_results"].append(
                {"id": f"{assay}_{index}", "assay_id": assay, "compound_id": f"C{index}",
                 "unit": unit, "value": value, "qualifier": "=", "status": "reported"}
            )
    dossier["assay_results"].append(
        {"id": "A4_0", "assay_id": "A4", "compound_id": "C0", "unit": "nM", "category": "A", "status": "reported"}
    )
    original = json.dumps(dossier)
    proposed = proposed_activity_settings(dossier)
    assert set(proposed) == {"A1", "A2", "A3"}
    assert [spec["upper"] for spec in proposed["A2"]["categories"]] == ["7.5", "15.5", None]
    approved = [proposed["A2"], proposed["A3"]]
    facts, _ = activity_disclosures(dossier, approved)
    assert [fact["display"][0] for fact in facts.values()] == ["A", "B", "B", "C", "A"]
    word = Document(io.BytesIO(build_docx(dossier, {"EXAMPLES": "The mixture was stirred for 2 h."},
                                          True, activity_settings=approved)))
    assert any("The mixture was stirred for 2 h." == p.text for p in word.paragraphs)
    assert [table.rows[0].cells[-1].text for table in word.tables] == ["Disclosure", "Range"]
    assert [c.text for c in word.tables[1].rows[1].cells] == ["Clearance", "A", "x ≤ 7.5 µL/min/mg"]
    assert all("2.56" not in c.text for table in word.tables for row in table.rows for c in row.cells)
    assert not export_readiness(dossier, {"EXAMPLES": "The half-life was 2.55 h."}, True,
                                activity_settings=approved)["ready"]
    assert json.dumps(dossier) == original


def test_export_preserves_documented_method_numbers_and_locates_manual_results():
    dossier, settings = data()
    dossier["assay_results"].append(
        {"id": "PK1", "assay_id": "PK", "compound_id": "P1", "status": "reported",
         "value": 2.56, "unit": "h", "qualifier": "="}
    )
    settings.append(proposed_activity_settings(dossier)["PK"])
    dossier["assay_protocols"] = [
        {"id": "A1", "endpoint": "IC50", "raw_paragraphs": [
            {"text": "Концентрации рабочие: белок 2 нМ, субстрат 500 нМ."},
            {"text": "Контрольное значение IC50 для субстрата 123 нМ."},
        ]},
        {"id": "PK", "endpoint": "Brain/plasma at 4 h"},
    ]
    concentration = ("Recombinant human enzyme (vendor E-1; 2 nM final) and chromogenic substrate "
                     "(vendor S-1; 500 nM final) were used in buffer.")
    sampling = "Endpoints were Cmax, half-life and the brain-to-plasma concentration ratio at 4 h."
    body = "\n\n".join([concentration, sampling, "{{activity_table}}"])
    document = Document(io.BytesIO(build_docx(dossier, {"EXAMPLES": body}, True, activity_settings=settings)))
    assert concentration in [p.text for p in document.paragraphs]
    assert sampling in [p.text for p in document.paragraphs]
    assert document.tables[0].rows[0].cells[-1].text == "Disclosure"

    for edited, fragment in (
        (concentration.replace("2 nM", "500 nM"), "500 nM"),
        (concentration.replace("500 nM", "123 nM"), "123 nM"),
        (concentration.replace("500 nM final", "IC50 = 500 nM final"), "500 nM"),
        ("The IC50 of the substrate (vendor S-1; 500 nM final) was recorded.", "500 nM"),
        (sampling.replace("4 h", "5 h"), "5 h"),
        ("The IC50 was 2.5 nM.", "2.5 nM"),
        ("The half-life was 4 h.", "4 h"),
    ):
        result = export_readiness(dossier, {"EXAMPLES": f"## Method\n\n{edited}"}, True,
                                  activity_settings=settings)
        assert not result["ready"], edited
        assert f"EXAMPLES, line 3: {fragment!r}" in result["asset_issues"][0]


def test_synthetic_bundle_and_local_output_validation():
    bundle = synthetic_bundle()
    assert [item["section"] for item in bundle["sections"]] == [
        "EXAMPLES", "DETAILED DESCRIPTION", "CLAIMS", "SUMMARY"
    ]
    dossier = bundle["dossier"]
    species = synthetic_bundle(approved_species=True)["dossier"]
    assert species["approved_scope"]["approved_species_ids"] == ["S1", "S2"]
    assert species["compound_registry"][0]["name"] == "methyl acetate"
    with pytest.raises(ValueError, match="unspecified derivative form"):
        validate_packet({
            "section": "CLAIMS", "status": "needs_review", "dossier_version": "synthetic-species-1",
            "body_markdown": "1. Methyl acetate, or a salt thereof.",
            "evidence": [{"subject_id": "S1", "source_locator": "Synthetic fixture row 1"}],
            "handoff": {}, "review_notes": [],
        }, "CLAIMS", species)
    assert set(dossier["activity_disclosures"]) == {"R1", "R2", "R3", "R4"}
    outbound = model_dossier(dossier)
    assert outbound["activity_disclosures"]["R1"] == {"assay_id": "DEMO", "compound_id": "S1"}
    assert dossier["activity_disclosures"]["R1"]["display"] == "A x ≤ 10 nM"
    assert outbound["assay_results"][4]["display_status"] == "unresolved_interval"
    assert outbound["assay_results"][5]["display_status"] == "not_reported"
    assert all("value" not in row and "qualifier" not in row for row in dossier["assay_results"])
    packet = {
        "section": "EXAMPLES", "status": "draft", "dossier_version": "synthetic-1",
        "body_markdown": "In DEMO, S1 was classified as {{activity:R1}}.",
        "evidence": [{"subject_id": "R1", "source_locator": "Synthetic fixture row 1"}],
        "handoff": {}, "review_notes": [],
    }
    validate_packet(packet, "EXAMPLES", dossier)
    with pytest.raises(ValueError, match="unavailable structure asset"):
        validate_packet(dict(packet, body_markdown="{{structure:S1}}"), "EXAMPLES", dossier)
    with pytest.raises(ValueError, match="belongs in EXAMPLES"):
        validate_packet(
            dict(packet, section="DETAILED DESCRIPTION", body_markdown="{{activity_table}}"),
            "DETAILED DESCRIPTION", dossier,
        )
    packet["body_markdown"] += " Measured at 300 nM."
    with pytest.raises(ValueError, match="Invalid activity"):
        validate_packet(packet, "EXAMPLES", dossier)
    packet["evidence"][0]["source_locator"] = "invented result"
    with pytest.raises(ValueError, match="Unsupported evidence"):
        validate_packet(packet, "EXAMPLES", dossier)


def test_markush_fixture_has_closed_scope_and_two_assay_units():
    from rdkit import Chem
    from patent_app.config import ROOT_DIR
    from patent_app.synthetic_markush import markush_bundle

    dossier = json.loads(markush_bundle())["dossier"]
    candidate = dossier["markush_candidates"][0]
    scope = dossier["approved_scope"]
    assert scope["status"] == candidate["status"] == "approved"
    assert scope["selected_formula_id"] == candidate["id"]
    assert (ROOT_DIR / dossier["structure_assets"][0]["path"]).is_file()
    domain = candidate["variable_dictionary"][0]["domain"]
    fragments = {"methyl": "C", "ethyl": "CC"}
    expected = {Chem.MolToSmiles(Chem.MolFromSmiles("CC(=O)O" + fragments[value])) for value in domain}
    compounds = {item["id"]: Chem.MolToSmiles(Chem.MolFromSmiles(item["smiles"]))
                 for item in dossier["compound_registry"]}
    assert {key for key, value in compounds.items() if value in expected} == {"M01", "M02"}
    displays = {key: fact["display"] for key, fact in dossier["activity_disclosures"].items()}
    assert displays == {
        "BIND_A_M01": "LOW x ≤ 10 nM",
        "BIND_A_M02": "HIGH x > 10 nM",
        "BIND_B_M01": "LOW x ≤ 0.25 uM",
        "BIND_B_M02": "HIGH x > 0.25 uM",
        "BIND_B_M03": "HIGH x > 0.25 uM",
        "BIND_B_M04": "LOW x ≤ 0.25 uM",
    }
    assert all("display" not in fact for fact in model_dossier(dossier)["activity_disclosures"].values())
