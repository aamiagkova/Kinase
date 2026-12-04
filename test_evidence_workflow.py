import io
import json

import pytest
from docx import Document
from openpyxl import Workbook
from rdkit import Chem

from patent_app.activity import activity_disclosures
from patent_app.dossier import match_structure_records
from patent_app.docx_export import build_docx
from patent_app.drafting import build_prompt_bundle
from patent_app.publication import local_numbering_aliases, publication_dossier
from patent_app.storage import (
    add_uploaded_source, create_project, get_project, load_dossier, synchronize_source_evidence,
)


def _project(tmp_path):
    manifest = create_project("Evidence join", tmp_path)
    return get_project(manifest["project_id"], tmp_path)


def _add(directory, manifest, filename, content):
    add_uploaded_source(directory, manifest, filename, content)


def test_cross_file_evidence_follows_exact_identity_through_prompt_and_word(tmp_path):
    directory, manifest = _project(tmp_path)
    _add(directory, manifest, "internal-results.csv",
         b"compound_id,assay_id,endpoint,unit,value,category,batch_id,replicates\n"
         b"LAB-91,Binding,IC50,nM,<7.20,LOW,LOT-199,3\n"
         b"LAB-27,Binding,IC50,nM,>8.123,HIGH,LOT-377,2\n")
    assert synchronize_source_evidence(directory, manifest)
    assert load_dossier(directory) is None

    workbook = Workbook()
    workbook.active.append(["Lab inputs"])
    workbook.active.append(["Compound No", "SMILES"])
    workbook.active.append(["LAB-91", "C[C@H](O)CC"])
    workbook.active.append(["LAB-27", "C[C@@H](O)CC"])
    spreadsheet = io.BytesIO()
    workbook.save(spreadsheet)
    _add(directory, manifest, "private-structures.xlsx", spreadsheet.getvalue())

    mol = Chem.MolFromSmiles("CC[C@@H](O)C")
    mol.SetProp("_Name", "SECOND-ALIAS")
    _add(directory, manifest, "other-representation.sdf", (Chem.MolToMolBlock(mol) + "\n$$$$\n").encode())

    doc = Document()
    doc.add_heading("Compound LAB-27")
    doc.add_heading("Synthesis", level=2)
    doc.add_paragraph("Compound LAB-27 was purified with 0.17 g of reagent.")
    doc.add_heading("Characterization", level=2)
    doc.add_paragraph("NMR of LAB-27 showed a coupling of 15 Hz.")
    doc.add_heading("Preparation of Compound LAB-91")
    doc.add_paragraph("Compound LAB-91 was stirred for 21 min.")
    doc.add_heading("Assay: Binding")
    doc.add_paragraph("The substrate concentration was 7.20 nM.")
    doc.add_paragraph("The IC50 for Compound LAB-91 was 7.20 nM.")
    word = io.BytesIO()
    doc.save(word)
    _add(directory, manifest, "notebook.docx", word.getvalue())
    assert synchronize_source_evidence(directory, manifest) == []

    dossier = load_dossier(directory)
    assert len(dossier["compound_registry"]) == 2
    by_alias = {alias: item for item in dossier["compound_registry"] for alias in item["aliases"]}
    assert by_alias["LAB-91"] == by_alias["SECOND-ALIAS"]
    assert by_alias["LAB-91"]["id"] != by_alias["LAB-27"]["id"]
    assert match_structure_records(dossier, [{"id": "SECOND-ALIAS", "smiles": "C[C@H](O)CC"}])[0]["id"] == by_alias["LAB-91"]["id"]
    assert len(dossier["synthetic_routes"]) == 2
    assert dossier["characterisation"][0]["subject_id"] == by_alias["LAB-27"]["id"]
    assert {result["raw_value"] for result in dossier["assay_results"]} == {"<7.20", ">8.123"}

    assay, = dossier["assay_protocols"]
    settings = [{"assay_id": assay["id"], "unit": "nM", "format": "categories", "selected": ["LOW"],
                 "categories": [{"label": "LOW", "lower": None, "upper": 8,
                                 "include_lower": False, "include_upper": True}]}]
    public, projected_settings, numbers = publication_dossier(directory, dossier, settings)
    assert numbers[by_alias["LAB-91"]["id"]] == 1
    bundle = json.loads(build_prompt_bundle(public, ["EXAMPLES", "DETAILED DESCRIPTION"], projected_settings))["dossier"]
    payload = json.dumps(bundle)
    assert all(label not in payload for label in ("LAB-91", "LAB-27", "SECOND-ALIAS", "LOT-199", "notebook.docx"))
    route = next(entry for entry in bundle["synthetic_routes"] if "0.17 g" in str(entry))
    assert route["compound_id"] == bundle["compound_registry"][1]["id"]
    assert "Compound 2 was purified" in route["raw_paragraphs"][0]["text"]
    assert bundle["characterisation"][0]["subject_id"] == route["compound_id"]
    method = bundle["assay_protocols"][0]["raw_paragraphs"]
    assert method[0]["text"] == "The substrate concentration was 7.20 nM."
    assert "[activity measurement withheld]" in method[1]["text"]
    assert "value" not in bundle["assay_results"][0]
    assert bundle["assay_results"][0]["replicates"] == 3

    facts, _ = activity_disclosures(public, projected_settings)
    result_id, = facts
    section = f"Compound 1 was stirred for 21 min.\n\n{{{{activity:{result_id}}}}}\n\n{{{{activity_table}}}}"
    output = Document(io.BytesIO(build_docx(public, {"EXAMPLES": section}, True, directory, projected_settings)))
    assert "Compound 1" in output.tables[0].rows[-1].cells[0].text
    assert any("21 min" in paragraph.text for paragraph in output.paragraphs)


def test_alias_collision_quarantines_unstructured_rows_on_replay(tmp_path):
    directory, manifest = _project(tmp_path)
    _add(directory, manifest, "original.csv", b"compound_id,smiles\nDUP-17,CCO\n")
    _add(directory, manifest, "lab.csv",
         b"compound_id,assay_id,endpoint,unit,value\nDUP-17,Binding,IC50,nM,4.20\n")
    assert synchronize_source_evidence(directory, manifest) == []
    assert len(load_dossier(directory)["assay_results"]) == 1
    _add(directory, manifest, "another.csv", b"compound_id,smiles\nDUP-17,CCN\n")
    issues = synchronize_source_evidence(directory, manifest)
    dossier = load_dossier(directory)
    assert len(dossier["compound_registry"]) == 2
    assert any("no unique structure" in issue for issue in issues)
    assert dossier["assay_results"] == []
    assert (directory / manifest["sources"][1]["path"]).is_file()


def test_permanent_numbers_survive_rename_and_reject_identity_reuse(tmp_path):
    first = {"id": "LAB_381", "smiles": "C[C@H](O)CC", "aliases": ["381-original"]}
    second = {"id": "LAB_482", "smiles": "C[C@@H](O)CC"}
    dossier = {"compound_registry": [first, second]}
    public, _, _ = publication_dossier(tmp_path, dossier, [])
    renamed = {**first, "id": "LAB_REVISED", "aliases": []}
    new = {"id": "LAB_095", "smiles": "c1ccccc1"}
    public_again, _, numbers = publication_dossier(tmp_path, {"compound_registry": [new, second, renamed]}, [])
    assert numbers == {"LAB_095": 3, "LAB_482": 2, "LAB_REVISED": 1}
    assert public_again["compound_registry"][0]["id"] == public["compound_registry"][0]["id"]
    assert local_numbering_aliases(tmp_path)[1] == ["381-original", "LAB_381", "LAB_REVISED"]
    with pytest.raises(ValueError, match="Molecular identity"):
        publication_dossier(tmp_path, {"compound_registry": [{**first, "smiles": "CCO"}]}, [])


def test_complementary_result_fields_join_only_on_explicit_observation_id(tmp_path):
    directory, manifest = _project(tmp_path)
    _add(directory, manifest, "structures.csv", b"compound_id,smiles\nLAB-91,CCO\n")
    _add(directory, manifest, "values.csv",
         b"compound_id,assay_id,endpoint,unit,result_id,value,batch_id\nLAB-91,Binding,IC50,nM,RUN-99,4.20,LOT-1\n")
    _add(directory, manifest, "flags.csv",
         b"compound_id,assay_id,result_id,category,batch_id\nLAB-91,Binding,RUN-99,LOW,LOT-1\n")
    assert synchronize_source_evidence(directory, manifest) == []
    result, = load_dossier(directory)["assay_results"]
    assert (result["value"], result["category"], len(result["sources"])) == (4.2, "LOW", 2)
    _add(directory, manifest, "correctness-conflict.csv",
         b"compound_id,assay_id,endpoint,unit,result_id,value,batch_id\nLAB-91,Binding,IC50,nM,RUN-99,7.20,LOT-1\n")
    assert any("Conflicting values" in issue for issue in synchronize_source_evidence(directory, manifest))
    assert {result["status"] for result in load_dossier(directory)["assay_results"]} == {"conflicting"}


def test_usp1_prompt_keeps_existing_routes_and_assay_methods(tmp_path):
    from patent_app.storage import create_demo_project

    manifest = create_demo_project(tmp_path)
    directory, _ = get_project(manifest["project_id"], tmp_path)
    original = load_dossier(directory)
    public, _, numbers = publication_dossier(directory, original, [])
    payload = json.loads(build_prompt_bundle(public, ["EXAMPLES", "DETAILED DESCRIPTION", "SUMMARY"]))["dossier"]
    assert len(payload["compound_registry"]) == 15
    assert len(payload["synthetic_routes"]) == len(original["synthetic_routes"]) == 12
    assert len(payload["characterisation"]) == len(original["characterisation"]) == 24
    assert len(payload["assay_protocols"]) == 2
    assert len(payload["assay_results"]) == 30
    compound_by_no = {row["compound_no"]: row["id"] for row in payload["compound_registry"]}
    for initial, projected in zip(original["synthetic_routes"], payload["synthetic_routes"], strict=True):
        assert projected["compound_id"] == compound_by_no[numbers[initial["compound_id"]]]
        assert len(projected["raw_paragraphs"]) == len(initial["raw_paragraphs"])
        assert len(projected["steps"]) == len(initial["steps"])
    assert all(item.get("raw_paragraphs") and item.get("parameters") for item in payload["assay_protocols"])
    assert all("value" not in item for item in payload["assay_results"])
