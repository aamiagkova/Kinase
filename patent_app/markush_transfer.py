"""Select a verified generated family by its atom partition on a source molecule."""
from collections import Counter

from rdkit import Chem
from rdkit.Chem.Draw import rdMolDraw2D

from patent_app.markush_compiler import canonical, fragment_kind, parse_fragment
from patent_app.markush_depiction import depict_whole_molecule
from patent_app.markush_graph import materialize


def family_records(families, records):
    by_id = {}
    for record in records:
        try:
            by_id[record["id"]] = canonical(record["smiles"])
        except ValueError:
            continue
    memberships = Counter()
    for family in families.values():
        memberships.update({by_id[key] for key in family["allowed_rows"] if key in by_id})
    record = max((record for record in records if memberships[by_id.get(record["id"])]),
                 key=lambda item: memberships[by_id[item["id"]]], default=None)
    if record is None:
        return None, 0, {}
    smiles = by_id[record["id"]]
    ids = [key for key, value in by_id.items() if value == smiles]
    rows = {key: next(row for identifier in ids if (row := family["allowed_rows"].get(identifier)) is not None)
            for key, family in families.items() if any(identifier in family["allowed_rows"] for identifier in ids)}
    return {**record, "smiles": smiles, "aliases": ids}, memberships[smiles], rows


def grouped_presentation(family, group):
    """Keep the selected generated radical together in the review view."""
    rows = family["allowed_rows"].values()
    presentation = {}
    for key in next(iter(rows)):
        values = {row[key] for row in rows}
        if len(values) == 1 and key != group:
            continue
        kinds = {fragment_kind(parse_fragment(value)) for value in values}
        kind = next(iter(kinds)) if len(kinds) == 1 and key != group else "substituent"
        presentation[key] = {"kind": kind}
    counters = Counter()
    for entry in presentation.values():
        kind = entry["kind"]
        counters[kind] += 1
        number = counters[kind]
        entry["symbol"] = (chr(64 + number) if kind == "ring" and number <= 6 else
                           f"{dict(substituent='R', ring='A', linker='L')[kind]}{number}")
    return {**family, "presentation": presentation}


def atom_partition(family, row, representative, *, scaffold=None, radical_atoms=()):
    """Find an exact stereochemical map, allowing equivalent atom numbering."""
    if row is None:
        return None
    values = materialize(family, row)
    names = list(row) if not family.get("graph_templates") else list(range(len(values)))
    combined = parse_fragment(family["core"])
    for atom in combined.GetAtoms():
        atom.SetIntProp("partition", 0)
    direct = []
    for position, value in enumerate(values, 1):
        part = parse_fragment(value)
        if part.GetNumAtoms() == 2 and all(not atom.GetAtomicNum() for atom in part.GetAtoms()):
            direct.append({atom.GetAtomMapNum() for atom in part.GetAtoms()})
        else:
            for atom in part.GetAtoms():
                atom.SetIntProp("partition", position)
            combined = Chem.CombineMols(combined, part)
    for ports in direct:
        anchors = [atom for atom in combined.GetAtoms() if atom.GetAtomMapNum() in ports]
        if len(anchors) != 2:
            return None
        anchors[1].SetAtomMapNum(anchors[0].GetAtomMapNum())
    molecule = Chem.molzip(combined)
    Chem.SanitizeMol(molecule)
    molecule = Chem.RemoveHs(molecule)
    if Chem.MolToSmiles(molecule, isomericSmiles=True) != Chem.MolToSmiles(representative, isomericSmiles=True):
        return None

    core = [atom.GetIdx() for atom in molecule.GetAtoms() if atom.GetIntProp("partition") == 0]
    if scaffold is not None and len(core) != len(scaffold):
        return None
    fragments = {}
    for atom in molecule.GetAtoms():
        if group := atom.GetIntProp("partition"):
            fragments.setdefault(group, []).append(atom.GetIdx())

    def suitable(_mol, match):
        return ((scaffold is None or {match[index] for index in core} == set(scaffold)) and
                (not radical_atoms or any(set(radical_atoms) <= {match[index] for index in group}
                                          for group in fragments.values())))

    params = Chem.SubstructMatchParameters()
    params.useChirality = True
    params.setExtraFinalCheck(suitable)
    match = representative.GetSubstructMatch(molecule, params)
    if not match:
        return None
    return ({match[index] for index in core},
            {names[group - 1]: {match[index] for index in indices} for group, indices in fragments.items()})


def find_family(families, rows, representative, scaffold, radical_atoms, coverage, variant):
    for key in sorted(rows, key=lambda key: (-coverage[key], key[0] != variant, key)):
        try:
            partition = atom_partition(families[key], rows[key], representative,
                                       scaffold=scaffold, radical_atoms=radical_atoms)
        except (ValueError, RuntimeError):
            continue
        if partition:
            group = next((name for name, atoms in partition[1].items()
                          if radical_atoms and radical_atoms <= atoms), None)
            return key, group
    return None


def transfer_drawing(molecule, scaffold):
    molecule = Chem.Mol(molecule)
    depict_whole_molecule(molecule)
    width, height = 720, 370
    drawer = rdMolDraw2D.MolDraw2DSVG(width, height)
    drawer.drawOptions().useBWAtomPalette()
    drawer.drawOptions().padding = 0.12
    indices = list(range(molecule.GetNumAtoms()))
    colors = {index: (0.14, 0.45, 0.63) if index in scaffold else (0.62, 0.80, 0.88) for index in indices}
    drawer.DrawMolecule(molecule, highlightAtoms=indices, highlightBonds=[], highlightAtomColors=colors)
    positions = []
    for atom in molecule.GetAtoms():
        index = atom.GetIdx()
        point = drawer.GetDrawCoords(index)
        positions.append({"index": index, "label": f"{index + 1} · {atom.GetSymbol()}",
                          "x": 100 * point.x / width, "y": 100 * point.y / height})
    drawer.FinishDrawing()
    return drawer.GetDrawingText(), positions
