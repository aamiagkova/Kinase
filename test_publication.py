import copy
import io
import json
import os

from docx import Document

from patent_app.activity import activity_disclosures
from patent_app.deepseek import model_dossier
from patent_app.docx_export import build_docx, export_readiness
from patent_app.drafting import build_prompt_bundle
from patent_app.publication import publication_dossier, publication_text_issue


def project_data():
    dossier = {
        "project_id": "PRIVATE_PROJECT",
        "dossier_version": "PRIVATE_RELEASE",
        "compound_registry": [
            {"id": "DEV_031", "compound_no": 31, "aliases": ["Compound 31", "Lot 198765"],
             "smiles": "[CH3:31]OC(C)=O", "sources": [{"locator": "Private notebook row 31"}]},
            {"id": "DEV_045", "compound_no": 45, "aliases": ["Compound 45"], "smiles": "CCOC(C)=O"},
        ],
        "assay_protocols": [
            {"id": "PRIVATE_ASSAY", "name": "DEV_031 assay", "endpoint": "IC50", "unit": "nM",
             "raw_paragraphs": ["Confidential record for DEV_031"]},
        ],
        "assay_results": [
            {"id": "RESULT_DEV_031", "compound_id": "DEV_031", "assay_id": "PRIVATE_ASSAY",
             "unit": "nM", "status": "reported", "qualifier": "=", "value": 7,
             "raw_value": "7 nM (DEV_031)", "batch_id": "SECRET_BATCH", "category": "LOW"},
            {"id": "RESULT_DEV_045", "compound_id": "DEV_045", "assay_id": "PRIVATE_ASSAY",
             "unit": "nM", "status": "reported", "qualifier": "=", "value": 12, "category": "HIGH"},
        ],
        "structure_assets": [
            {"id": "PRIVATE_FIGURE", "kind": "scheme", "path": "missing/private-notebook.png"},
        ],
        "approved_scope": {"status": "approved", "selected_formula_id": "PRIVATE_FORMULA",
                           "claim_categories": ["compound"], "approved_species_ids": ["DEV_031", "DEV_045"]},
        "markush_candidates": [
            {"id": "PRIVATE_FORMULA", "status": "approved", "scaffold_smarts": "CC(=O)O[*:1]",
             "variable_dictionary": [{"symbol": "R", "domain": ["methyl", "ethyl"],
                                      "attachment": "Single bond from ester oxygen to R",
                                      "constraints": ["Closed list of two alternatives."]}],
             "joint_constraints": ["R is limited to methyl or ethyl."],
             "coverage": [{"compound_id": "DEV_031", "membership": "verified_in", "basis": "private"}]},
        ],
        "synthetic_routes": [{"id": "PRIVATE_PROCEDURE", "raw": "Starting material DEV_031"}],
        "disclosure_policy": {"approval_status": "proposed", "activity_representation": "categories",
                              "allow_exact_values_in_patent": False},
    }
    settings = [{
        "assay_id": "PRIVATE_ASSAY", "unit": "nM", "format": "both", "selected": ["LOW", "HIGH"],
        "categories": [
            {"label": "LOW", "lower": None, "upper": 10,
             "include_lower": False, "include_upper": True},
            {"label": "HIGH", "lower": 10, "upper": None,
             "include_lower": False, "include_upper": False},
        ],
    }]
    return dossier, settings


def test_public_numbers_are_permanent_across_reorders_and_subsets(tmp_path):
    source, settings = project_data()
    original = copy.deepcopy(source)
    public, _, numbers = publication_dossier(tmp_path, source, settings)
    assert numbers == {"DEV_031": 1, "DEV_045": 2}
    projected_again, _, _ = publication_dossier(tmp_path, source, settings)
    assert projected_again == public
    assert os.stat(tmp_path / "publication_numbers.sqlite3").st_mode & 0o777 == 0o600
    source["assay_results"] = []
    source["compound_registry"] = [{"id": f"S{number}", "compound_no": number} for number in range(1, 7)]
    _, _, consecutive = publication_dossier(tmp_path, source, [])
    assert consecutive == {f"S{number}": number + 2 for number in range(1, 7)}
    source["compound_registry"] = [
        {"id": "S5", "compound_no": 5},
        {"id": "S4", "compound_no": 4},
        {"id": "S2", "compound_no": 2},
    ]
    _, _, reordered = publication_dossier(tmp_path, source, [])
    assert reordered == {"S5": 7, "S4": 6, "S2": 4}
    source["compound_registry"].pop(1)
    _, _, subset = publication_dossier(tmp_path, source, [])
    assert subset == {"S5": 7, "S2": 4}
    assert original["compound_registry"][0]["smiles"] == "[CH3:31]OC(C)=O"


def test_prompt_and_word_share_public_numbers_and_hide_source_metadata(tmp_path):
    source, settings = project_data()
    public, public_settings, numbers = publication_dossier(tmp_path, source, settings)
    bundle = json.loads(build_prompt_bundle(public, ["EXAMPLES", "CLAIMS"], public_settings))
    safe = json.dumps(bundle["dossier"])
    for private in (
        "DEV_031", "DEV_045", "PRIVATE_", "SECRET_BATCH", "Lot 198765", "private-notebook", "row 31",
        "publication_numbers.sqlite3", "[CH3:31]",
    ):
        assert private not in safe
    outbound = model_dossier(bundle["dossier"])
    assert all("display" not in item for item in outbound["activity_disclosures"].values())
    public_no = numbers["DEV_031"]
    public_id = next(row["id"] for row in public["compound_registry"] if row["compound_no"] == public_no)
    facts, _ = activity_disclosures(public, public_settings)
    result_id = next(key for key, fact in facts.items() if fact["compound_id"] == public_id)
    formula = public["markush_candidates"][0]
    assert public["approved_scope"]["status"] == "approved"
    sections = {"EXAMPLES": f"Compound {public_no}: {{{{activity:{result_id}}}}}\n\n{{{{activity_table}}}}",
                "CLAIMS": f"Formula (I)\n\n{{{{formula:{formula['asset_id']}}}}}"}
    document = Document(io.BytesIO(build_docx(public, sections, True, tmp_path, public_settings)))
    assert len(document.inline_shapes) == 1
    assert any(f"Compound {public_no}: LOW x ≤ 10 nM" == p.text for p in document.paragraphs)
    assert any(f"Compound {public_no}" == row.cells[0].text for row in document.tables[0].rows)
    for old in ("Compound 31", f"Compounds {public_no} and 45", "| Compound |\n| --- |\n| 31 |"):
        assert not export_readiness(public, {"EXAMPLES": old}, True, tmp_path, public_settings)["ready"]
    assert publication_text_issue("DEV_031 in a source note", public, source)
    source["compound_registry"][0]["aliases"].append("Compound 1")
    assert publication_text_issue("Compound 1 in the table", public, source) is None
    source["assay_results"][0]["category"] = "DEV_031"
    projected, projected_settings, _ = publication_dossier(tmp_path, source, settings)
    facts, rows = activity_disclosures(projected, projected_settings)
    assert all(value["compound_id"] != public_id for value in facts.values())
    assert any(row["compound_id"] == public_id and row["status"] == "source_category_conflict"
               for row in rows)


def test_unrepresentable_scope_is_not_exported_as_approved(tmp_path):
    source, settings = project_data()
    source["markush_candidates"][0]["joint_constraints"].append("Additional private constraint")
    projected, _, _ = publication_dossier(tmp_path, source, settings)
    assert projected["approved_scope"]["status"] == "pending"
    assert not projected["markush_candidates"]
    assert source["approved_scope"]["status"] == "approved"
