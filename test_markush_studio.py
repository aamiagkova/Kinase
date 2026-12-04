import io
import json

import pytest
from docx import Document
from rdkit import Chem

from patent_app.docx_export import build_docx, build_formula_docx
from patent_app.drafting import build_prompt_bundle
from patent_app.intake import records_from_smiles
from patent_app.markush_approval import approve_formula, save_formula_set
from patent_app.markush_compiler import compile_family, join, nested_formulas, prepare_family
from patent_app.markush_editor import studio_core_from_molfile, studio_core_molfile, studio_edit_family
from patent_app.markush_renderer import definitions
from patent_app.publication import publication_dossier
from patent_app.storage import add_uploaded_source, create_project, get_project, load_dossier


@pytest.fixture
def benzamides():
    core = "O=C(N[*:2])c1ccc([*:1])cc1"
    choices = [
        ("F", "c1ccc([*:2])cc1"),
        ("Cl", "c1ccc([*:2])cc1"),
        ("F", "c1cc([*:2])ccn1"),
        ("Cl", "c1cc([*:2])ccn1"),
        ("CO", "c1ccc([*:2])cc1"),
        ("CO", "c1ccc(C[*:2])cc1"),
    ]
    rows = {f"T{index:02}": {"R1": f"{group}[*:1]", "R2": ring}
            for index, (group, ring) in enumerate(choices, start=1)}
    records = [{"id": identifier, "smiles": join(core, row.values())} for identifier, row in rows.items()]
    return prepare_family({"core": core, "allowed_rows": rows}, records), records


def test_scope_domains_and_nested_reconstructions(benzamides):
    family, records = benzamides
    formula = compile_family(family, records, observed_only=True, studio=True)
    assert {item["symbol"]: set(item["domain"]) for item in definitions(family, formula)} == {
        "R¹": {"fluoro", "chloro", "methoxy"}, "A": {"phenyl", "pyridin-4-yl"}, "p": {"0", "1"},
    }
    assert len(formula["allowed"]) == len(formula["covered"]) == 6
    assert formula["unobserved_combinations"] == 0
    broad = compile_family(family, records, studio=True)
    assert len(broad["allowed"]) == 12
    assert broad["unobserved_combinations"] == len(broad["hypothetical"]) == 6
    nested = nested_formulas(family, records, formula)
    assert [(designation, len(child["covered"])) for designation, _, child in nested] == [
        ("Formula (Ia)", 5), ("Formula (Ib)", 1),
    ]
    assert all(set(child["graphs"]) < set(formula["graphs"]) for _, _, child in nested)
    filtered = compile_family(family, records, {**formula["domains"], "R1": ["F[*:1]"]},
                              observed_only=True, studio=True)
    assert filtered["covered"] == ["T01", "T03"]


def test_advanced_scaffold_edit_rechecks_added_group(benzamides):
    family, records = benzamides
    original = family["core"]
    molfile = studio_core_molfile(original)
    assert studio_core_from_molfile(molfile, original) == (original, set())
    # Place R4 on one of the carbons bearing hydrogen in the fixed phenyl ring.
    molecule = Chem.RWMol(Chem.MolFromMolBlock(molfile))
    anchor = next(atom for atom in molecule.GetAtoms() if atom.GetIsAromatic() and atom.GetTotalNumHs())
    group = Chem.Atom(0)
    group.SetIntProp("_MolFileRLabel", 4)
    molecule.AddBond(anchor.GetIdx(), molecule.AddAtom(group), Chem.BondType.SINGLE)
    core, new_ports = studio_core_from_molfile(Chem.MolToMolBlock(molecule, forceV3000=True), original)
    assert new_ports == {4}
    with pytest.raises(ValueError, match="Define at least one"):
        studio_edit_family(family, core, {4: ""})

    changed = studio_edit_family(family, core, {4: "F[*:4]"})
    assert compile_family(changed, records, observed_only=True, studio=True)["covered"] == []
    changed = studio_edit_family(family, core, {4: "[H][*:4]\nF[*:4]"})
    assert len(compile_family(changed, records, observed_only=True, studio=True)["covered"]) == 6
    assert compile_family(changed, records, studio=True)["unobserved_combinations"] == 18


def test_approval_initialises_dossier_and_flows_to_prompt_and_word(benzamides, tmp_path):
    family, records = benzamides
    content = "".join(f"{record['smiles']} {record['id']}\n" for record in records).encode()
    assert records_from_smiles(content) == records
    manifest = create_project("Benzamides", tmp_path)
    directory, _ = get_project(manifest["project_id"], tmp_path)
    source, _ = add_uploaded_source(directory, manifest, "private-structures.smi", content)
    expanded = compile_family(family, records, studio=True)
    with pytest.raises(ValueError, match="Explicit approval"):
        approve_formula(directory, family, records, expanded, source=source)
    assert load_dossier(directory) is None

    closed = compile_family(family, records, observed_only=True, studio=True)
    formula_id = approve_formula(directory, family, records, closed, source=source)
    dossier = load_dossier(directory)
    assert dossier["approved_scope"]["selected_formula_id"] == formula_id
    assert not dossier["assay_results"]
    assert all(row["synthesis_status"] == "unresolved" for row in dossier["compound_registry"])
    public, _, _ = publication_dossier(directory, dossier, [])
    assert public["approved_scope"]["status"] == "approved"
    bundle = build_prompt_bundle(public, ["CLAIMS"])
    assert b"private-structures.smi" not in bundle
    assert b"T01" not in bundle
    formula = json.loads(bundle)["dossier"]["markush_candidates"][0]
    assert len(formula["combination_table"]["rows"]) == 6
    assert len(formula["embodiments"]) == 2

    standalone = Document(io.BytesIO(build_formula_docx(public, directory)))
    assert len(standalone.inline_shapes) == 1
    assert len(standalone.tables[0].rows) == 7
    assembled = Document(io.BytesIO(build_docx(public, {"DETAILED DESCRIPTION": "A benzamide series."},
                                               provisional=True, project_dir=directory)))
    assert len(assembled.inline_shapes) == 1
    paragraphs = [paragraph.text for paragraph in assembled.paragraphs]
    assert "wherein," in paragraphs
    assert "Formula (Ia)" in paragraphs and "Formula (Ib)" in paragraphs


def test_covering_formula_set_reaches_dossier_and_word_without_implicit_approval(tmp_path):
    records = [{"id": "M1", "smiles": "Cc1ccccc1"}, {"id": "M2", "smiles": "CCO"}]
    families = [
        prepare_family({"core": record["smiles"], "allowed_rows": {record["id"]: {}}}, records)
        for record in records
    ]
    manifest = create_project("Two families", tmp_path)
    directory, _ = get_project(manifest["project_id"], tmp_path)
    source, _ = add_uploaded_source(directory, manifest, "input.smi", b"Cc1ccccc1 M1\nCCO M2\n")
    with pytest.raises(ValueError, match="complete structure input"):
        save_formula_set(directory, families[:1], records, source=source)
    ids = save_formula_set(directory, families, records, source=source)
    public, _, _ = publication_dossier(directory, load_dossier(directory), [])
    assert public["approved_scope"]["status"] == "pending"
    assert public["generated_formula_set"]["covered_count"] == 2
    document = Document(io.BytesIO(build_docx(public, {"SUMMARY": "Review draft."}, True, directory)))
    assert [p.text for p in document.paragraphs if p.text.startswith("Formula (")] == ["Formula (I)", "Formula (II)"]
    assert any("jointly cover 2 of 2" in p.text for p in document.paragraphs)
    assert len(document.inline_shapes) == 2
    assert save_formula_set(directory, families, records, approve=True, source=source) == ids
    assert load_dossier(directory)["approved_scope"]["selected_formula_ids"] == ids


def test_word_points_to_verified_group_drawing_instead_of_technical_smiles(tmp_path):
    core = "c1ccc([*:1])cc1"
    fragments = ["CC(C)c1ncccc1[*:1]", "COc1ncnc(C2CC2)c1[*:1]"]
    rows = {f"M{index}": {"R1": fragment} for index, fragment in enumerate(fragments, 1)}
    records = [{"id": key, "smiles": join(core, row.values())} for key, row in rows.items()]
    family = prepare_family({"core": core, "allowed_rows": rows}, records, decompose=False)
    scope = compile_family(family, records, observed_only=True, studio=True)
    manifest = create_project("Group drawings", tmp_path)
    directory, _ = get_project(manifest["project_id"], tmp_path)
    source, _ = add_uploaded_source(directory, manifest, "molecules.smi",
                                    "".join(f"{record['smiles']} {record['id']}\n" for record in records).encode())
    approve_formula(directory, family, records, scope, source=source)
    public, _, _ = publication_dossier(directory, load_dossier(directory), [])
    drawing = public["markush_candidates"][0]["variable_dictionary"][0]["structures"][0]
    tail = "attached through the atom adjacent to the mapped dummy atom."
    matched = f"{drawing['label']} is the group represented by `{drawing['smiles']}`, {tail}"
    unmatched = f"{drawing['label']} is the group represented by `O[*:1]`, {tail}"
    doc = Document(io.BytesIO(build_docx(public, {"DETAILED DESCRIPTION": f"{matched}\n\n{unmatched}"},
                                         True, directory)))
    paragraphs = [paragraph.text for paragraph in doc.paragraphs]
    label = drawing["label"]
    assert (f"{label[0].upper() + label[1:]} is shown in the group drawings for Formula (I). "
            "The marked bond indicates its point of attachment.") in paragraphs
    assert matched not in paragraphs
    assert unmatched in paragraphs
    assert len(doc.inline_shapes) == 2
