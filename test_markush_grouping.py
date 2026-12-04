import io

import pytest
from docx import Document

from patent_app.docx_export import build_formula_docx
from patent_app.markush_approval import approve_formula, read_studio_scope
from patent_app.markush_compiler import compile_family, join, parse_fragment, prepare_family
from patent_app.markush_grouping import (
    atom_regions, atom_state_options, expand_group, expandable_groups, fix_expanded_atom, group_atoms,
    move_core_atom_to_radical, move_radical_atom_to_core,
)
from patent_app.markush_renderer import definitions, verify_formula_display
from patent_app.publication import publication_dossier
from patent_app.storage import add_uploaded_source, create_project, get_project, load_dossier


def _family(*alternatives):
    core = "CCOc1ccc([*:1])cc1"
    rows = {name: {"R": value} for name, value in zip("abc", alternatives, strict=True)}
    records = [{"id": name, "smiles": join(core, row.values())} for name, row in rows.items()]
    return prepare_family({"core": core, "allowed_rows": rows}, records), records


def _scope(family, records, *, exact=False):
    compiled = compile_family(family, records, observed_only=exact, studio=True)
    verify_formula_display(family, compiled)
    return compiled


def test_grouping_variable_ring_changes_combinatorial_scope_and_can_be_expanded(tmp_path):
    family, records = _family("[*:1]c1ccccc1", "[*:1]c1ccncc1", "[*:1]c1ccnc(F)c1")
    _, (region, _, indices) = atom_regions(family)
    grouped = group_atoms(family, region, list(indices), "ring")
    group, = grouped["presentation"]
    assert grouped["presentation"][group]["symbol"] == "A"

    before = _scope(family, records)
    after = _scope(grouped, records)
    assert len(before["graphs"]) == 4
    assert len(after["graphs"]) == 3
    assert after["covered"] == before["covered"] == ["a", "b", "c"]
    exact = _scope(family, records, exact=True)["graphs"]
    assert _scope(grouped, records, exact=True)["graphs"] == exact

    expanded = expand_group(grouped, group)
    assert {item["kind"] for item in definitions(expanded, _scope(expanded, records))} == {"atom"}
    assert _scope(expanded, records)["graphs"] == before["graphs"]
    assert _scope(expanded, records, exact=True)["graphs"] == exact

    manifest = create_project("Grouped ring", tmp_path)
    directory, _ = get_project(manifest["project_id"], tmp_path)
    structures = "".join(f"{record['smiles']} {record['id']}\n" for record in records).encode()
    source, _ = add_uploaded_source(directory, manifest, "rings.smi", structures)
    identifier = approve_formula(directory, grouped, records, after, source=source)
    dossier = load_dossier(directory)
    candidate = next(entry for entry in dossier["markush_candidates"] if entry["id"] == identifier)
    _, restored, _ = read_studio_scope(directory, dossier, candidate)
    assert restored["graphs"] == after["graphs"]
    public, _, _ = publication_dossier(directory, dossier, [])
    document = Document(io.BytesIO(build_formula_docx(public, directory)))
    assert document.inline_shapes
    assert any("Ring A is" in paragraph.text for paragraph in document.paragraphs)


def test_fixed_ring_preserves_attachments_and_rejects_a_partial_ring_cut():
    family, records = _family("[*:1]c1ccccc1", "[*:1]c1ccncc1", "[*:1]c1ccnc(F)c1")
    _, core, _ = next(atom_regions(family))
    ring, = core.GetRingInfo().AtomRings()
    with pytest.raises(ValueError, match="single bonds outside a ring"):
        group_atoms(family, "core", ring[:2], "substituent")

    grouped = group_atoms(family, "core", ring, "substituent")
    group = next(key for key in grouped["presentation"] if key.startswith("atom_group_"))
    assert grouped["presentation"][group]["symbol"] == "R1"
    assert _scope(grouped, records)["graphs"] == _scope(family, records)["graphs"]
    expanded = expand_group(grouped, group)
    assert group not in expanded["presentation"]
    assert _scope(expanded, records)["graphs"] == _scope(family, records)["graphs"]


def test_grouping_one_ring_keeps_the_other_ring_atom_site():
    family, records = _family(
        "[*:1]c1ccccc1-c1ccccc1", "[*:1]c1cccnc1-c1ccccc1", "[*:1]c1cccnc1-c1ccncc1",
    )
    _, (region, fragment, _) = atom_regions(family)
    ring = fragment.GetRingInfo().AtomRings()[0]
    grouped = group_atoms(family, region, ring, "ring")
    assert {entry["kind"] for entry in grouped["presentation"].values()} == {"atom", "ring"}
    assert _scope(grouped, records, exact=True)["graphs"] == _scope(family, records, exact=True)["graphs"]


def test_expanding_nested_group_keeps_the_child_variable():
    family, records = _family("CNC(=O)CC[*:1]", "CCNC(=O)CC[*:1]", "FCNC(=O)CC[*:1]")
    group, = expandable_groups(family)
    expanded = expand_group(family, group)
    assert group not in expanded["presentation"]
    assert expandable_groups(expanded)
    assert _scope(expanded, records)["graphs"] == _scope(family, records)["graphs"]


def test_move_group_anchor_into_scaffold_and_back_changes_the_scope():
    core = "Cc1ccc([*:1])cc1"
    values = ("CCO[*:1]", "CCN[*:1]", "CCCO[*:1]")
    rows = {key: {"R": value} for key, value in zip("abc", values, strict=True)}
    records = [{"id": key, "smiles": join(core, row.values())} for key, row in rows.items()]
    family = prepare_family({"core": core, "allowed_rows": rows}, records, decompose=False)
    first = parse_fragment(values[0])
    oxygen = next(atom.GetIdx() for atom in first.GetAtoms() if atom.GetAtomicNum() == 8)
    fixed = move_radical_atom_to_core(family, "R", values[0], oxygen)
    assert _scope(family, records, exact=True)["covered"] == list("abc")
    assert _scope(fixed, records, exact=True)["covered"] == list("ac")
    compiled = _scope(fixed, records)
    assert len(compiled["graphs"]) == 2
    molecule = parse_fragment(fixed["core"])
    oxygen = next(atom.GetIdx() for atom in molecule.GetAtoms() if atom.GetAtomicNum() == 8)
    moved = move_core_atom_to_radical(fixed, oxygen, "R")
    assert not any(atom.GetAtomicNum() == 8 for atom in parse_fragment(moved["core"]).GetAtoms())
    assert all("O" in row["R"] for row in moved["allowed_rows"].values())
    assert _scope(moved, records)["graphs"] == compiled["graphs"]


def test_fix_variable_aromatic_atom_without_cutting_the_ring():
    family, records = _family("[*:1]c1ccccc1", "[*:1]c1ccncc1", "[*:1]c1ccnc(F)c1")
    _, (region, _, indices) = atom_regions(family)
    for atom in indices:
        key, states = atom_state_options(family, region, atom)
        if "N" in states.values():
            break
    nitrogen = next(state for state, label in states.items() if label == "N")
    fixed = fix_expanded_atom(family, region, atom, nitrogen)
    assert key not in fixed["presentation"]
    assert _scope(fixed, records, exact=True)["covered"] == ["b", "c"]
    assert len(_scope(fixed, records)["graphs"]) == 2


def test_move_aromatic_scaffold_atom_uses_two_cut_bonds_and_reconstructs_records():
    family, records = _family("C[*:1]", "N[*:1]", "F[*:1]")
    molecule = parse_fragment(family["core"])
    index = next(atom.GetIdx() for atom in molecule.GetAtoms() if atom.GetIsAromatic())
    moved = move_core_atom_to_radical(family, index)
    assert moved["core"] != family["core"]
    assert _scope(moved, records)["graphs"] == _scope(family, records)["graphs"]
