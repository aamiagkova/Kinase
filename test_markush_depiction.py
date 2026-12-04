from itertools import combinations
from statistics import median

import pytest
from rdkit import Chem

from patent_app.markush_compiler import canonical, compile_family, join, parse_fragment, prepare_family
from patent_app.markush_depiction import _crossed_bonds, depict
from patent_app.markush_grouping import expand_group
from patent_app.markush_renderer import definitions, formula_molecule, render_alternatives, render_formula


@pytest.mark.parametrize("fragments", [
    ("O=c1cc([*:1])cc[nH]1", "S=c1cc([*:1])cn[nH]1", "c1cc([*:1])ncn1"),
    ("CC(=O)c1cc(CC[*:1])ccn1", "CCC(=O)c1nc(CC[*:1])ccn1", "C#Cc1nc(CC[*:1])ccn1"),
])
def test_common_aromatic_ring_survives_variable_branches_and_linkers(fragments):
    core = "c1ccc([*:1])cc1"
    rows = {str(index): {"R": value} for index, value in enumerate(fragments)}
    records = [{"id": key, "smiles": join(core, row.values())} for key, row in rows.items()]
    raw = {"core": core, "allowed_rows": rows}
    grouped = prepare_family(raw, records, decompose=False)
    for expanded in (prepare_family(raw, records), expand_group(grouped, "R")):
        compiled = compile_family(expanded, records, observed_only=True, studio=True)
        assert compiled["graphs"] == sorted(canonical(record["smiles"]) for record in records)
        assert compiled["covered"] == list(rows)
        assert any(entry["kind"] == "atom" and set(entry["domain"]) == {"CH", "N"}
                   for entry in definitions(expanded, compiled))
        shown = formula_molecule(expanded, compiled)
        assert all(atom.GetAtomicNum() not in {8, 16} for atom in shown.GetAtoms())
        assert any(bond.GetBondType() == Chem.BondType.AROMATIC for bond in shown.GetBonds())
        svg = render_formula(expanded, compiled)
        assert "<svg" in svg
        assert any(line.count("M ") > 1 for line in svg.splitlines() if "class='bond-" in line)
        assert render_formula(expanded, compiled, svg=False).startswith(b"\x89PNG")


@pytest.mark.parametrize("smiles", [
    "F[C@H]([*:8])C/C=C/[*:2]",
    "F[C@@H]([*:8])C/C=C\\[*:2]",
    "c1cc([*:8])c(F)c([*:2])c1",
])
def test_attachment_orientation_preserves_regiochemistry_and_stereo(smiles):
    molecule = parse_fragment(smiles)
    expected = Chem.MolToSmiles(molecule, isomericSmiles=True)
    depict(molecule, orient_ports=True)
    conformer = molecule.GetConformer()
    ports = {atom.GetAtomMapNum(): conformer.GetAtomPosition(atom.GetIdx())
             for atom in molecule.GetAtoms() if atom.GetAtomMapNum()}
    assert ports[2].x < ports[8].x
    assert ports[2].y == pytest.approx(ports[8].y)
    roundtrip = Chem.MolFromMolBlock(Chem.MolToMolBlock(molecule))
    assert Chem.MolToSmiles(roundtrip, isomericSmiles=True) == expected


@pytest.mark.parametrize("smiles, cage_size", [
    ("C12C3C4C5C(C1C35[*:5])C24[*:4]", 8),
    ("C1C2CCC1CC2[*:1]", 7),
    ("C1C2CC3CC1CC(C2)C3[*:1]", 10),
])
def test_bridged_ring_depictions_keep_distinct_vertices_and_attachment_bonds(smiles, cage_size):
    molecule = parse_fragment(smiles)
    depiction = Chem.Mol(molecule)
    depict(depiction, orient_ports=True)
    coordinates = depiction.GetConformer()
    ring_vertices = [coordinates.GetAtomPosition(atom.GetIdx()) for atom in depiction.GetAtoms() if atom.IsInRing()]
    assert len(ring_vertices) == cage_size
    lengths = [(coordinates.GetAtomPosition(bond.GetBeginAtomIdx())
                - coordinates.GetAtomPosition(bond.GetEndAtomIdx())).Length()
               for bond in depiction.GetBonds()]
    assert min(lengths) > 0.6 * median(lengths)
    assert min((first - second).Length() for first, second in combinations(ring_vertices, 2)) > 0.4 * median(lengths)
    assert Chem.MolToSmiles(depiction, isomericSmiles=True) == Chem.MolToSmiles(molecule, isomericSmiles=True)
    assert "<svg" in render_alternatives([{"label": "Example", "smiles": smiles}])


@pytest.mark.parametrize("smiles, cycle_size, cage_count", [
    ("COc1ncnc(C2CC2)c1-c1ncc2cnn(CC34C5C6C3C3C4C5C63n3nc(C(F)(F)F)cc3C)c2n1", 4, 8),
    ("COCC1C2CCC1CC2C(=O)O", 5, 7),
    ("COc1ccc(C2C3CC4CC2CC(C3)C4)cc1", 6, 10),
])
def test_complete_structures_in_examples_use_cage_coordinates(tmp_path, monkeypatch, smiles, cycle_size, cage_count):
    from io import BytesIO
    from zipfile import ZipFile

    from patent_app.docx_export import build_docx
    from patent_app.publication import Draw, publication_dossier

    original_draw = Draw.MolToFile
    captured = []

    def inspect(molecule, *args, **kwargs):
        captured.append(Chem.Mol(molecule))
        return original_draw(molecule, *args, **kwargs)

    monkeypatch.setattr(Draw, "MolToFile", inspect)
    dossier = {"compound_registry": [{"id": "Lab_1", "smiles": smiles}]}
    public, _, _ = publication_dossier(tmp_path, dossier, [])
    drawn, = captured
    assert Chem.MolToSmiles(drawn) == canonical(smiles)
    assert _crossed_bonds(drawn) <= 2
    rings = drawn.GetRingInfo().AtomRings()
    rings = [set(ring) for ring in rings if len(ring) == cycle_size
             and not any(drawn.GetAtomWithIdx(index).GetIsAromatic() for index in ring)]
    atoms = set().union(*rings)
    assert len(atoms) == cage_count
    coords = drawn.GetConformer()
    lengths = [(coords.GetAtomPosition(bond.GetBeginAtomIdx())
                - coords.GetAtomPosition(bond.GetEndAtomIdx())).Length()
               for bond in drawn.GetBonds() if bond.GetBeginAtomIdx() in atoms and bond.GetEndAtomIdx() in atoms]
    nearest = min((coords.GetAtomPosition(first) - coords.GetAtomPosition(second)).Length()
                  for first, second in combinations(atoms, 2))
    assert nearest > 0.4 * median(lengths)
    asset = public["structure_assets"][0]
    # The same full-molecule bitmap from the publication registry goes into Examples.
    docx = build_docx(public, {"EXAMPLES": f"Compound 1\n\n{{{{structure:{asset['id']}}}}}"}, True, tmp_path)
    with ZipFile(BytesIO(docx)) as document:
        assert (tmp_path / asset["path"]).read_bytes() in [
            document.read(name) for name in document.namelist() if name.startswith("word/media/")
        ]


def test_reference_sdf_keeps_coordinates_when_discovery_excludes_a_salt(tmp_path, monkeypatch):
    import sys

    from patent_app.config import ROOT_DIR

    monkeypatch.syspath_prepend(str(ROOT_DIR / "03_generator"))
    from align import reference_drawings
    from discover import identity_key

    compound = Chem.MolFromSmiles("F[C@H](Cl)Br")
    depict(compound)
    salt = Chem.MolFromSmiles("CCN.Cl")
    depict(salt)
    path = tmp_path / "source.sdf"
    with Chem.SDWriter(str(path)) as writer:
        writer.write(compound)
        writer.write(salt)
    data = {"identities": {identity_key(compound): ["compound"]},
            "excluded": [{"id": "salt", "smiles": "CCN.Cl"}]}
    references = reference_drawings(data, path)
    assert set(references) == {"compound"}
    assert identity_key(references["compound"]) == identity_key(compound)
    assert references["compound"].GetConformer().GetPositions() == pytest.approx(
        compound.GetConformer().GetPositions(), abs=0.0001
    )
    with pytest.raises(ValueError, match="different set"):
        reference_drawings({**data, "excluded": []}, path)


def test_alternative_grid_retains_verified_source_coordinates(monkeypatch):
    from rdkit.Chem import Draw
    from rdkit.Geometry import Point3D

    smiles = "F[C@H](C)[*:1]"
    source = parse_fragment(smiles)
    depict(source)
    conformer = source.GetConformer()
    for index in range(source.GetNumAtoms()):
        x, y, z = conformer.GetAtomPosition(index)
        conformer.SetAtomPosition(index, Point3D(-y, x, z))
    original = conformer.GetPositions().copy()
    captured = []
    draw = Draw.MolsToGridImage

    def capture(molecules, **kwargs):
        captured.extend(Chem.Mol(molecule) for molecule in molecules)
        return draw(molecules, **kwargs)

    monkeypatch.setattr(Draw, "MolsToGridImage", capture)
    structure = {"label": "Reference", "smiles": smiles}
    render_alternatives([structure], source_drawings={smiles: source})
    render_alternatives([structure])
    assert captured[0].GetConformer().GetPositions() == pytest.approx(original)
    assert captured[1].GetConformer().GetPositions() != pytest.approx(original)
    assert source.GetConformer().GetPositions() == pytest.approx(original)
