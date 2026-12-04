"""Coordinates for Markush structures without changing their chemistry."""

from collections import defaultdict
from itertools import combinations
from math import atan2, cos, sin
from statistics import median

from rdkit import Chem
from rdkit.Chem import rdCoordGen, rdDepictor
from rdkit.Geometry import Point3D


def _crowding(molecule):
    conformer = molecule.GetConformer()
    positions = [conformer.GetAtomPosition(index) for index in range(molecule.GetNumAtoms())]
    lengths = [(positions[bond.GetBeginAtomIdx()] - positions[bond.GetEndAtomIdx()]).Length()
               for bond in molecule.GetBonds()]
    typical = median(lengths)
    short_bonds = sum(length < 0.65 * typical for length in lengths)
    overlapping_atoms = sum((first - second).Length() < 0.45 * typical
                            for first, second in combinations(positions, 2))
    return short_bonds + overlapping_atoms


def depict(molecule, *, orient_ports=False):
    rdDepictor.Compute2DCoords(molecule, useRingTemplates=True)
    # A cage template can place an outgoing bond inside the projected cage.
    # Try the other RDKit layout only when the ring drawing is crowded.
    if molecule.GetRingInfo().NumRings():
        crowding = _crowding(molecule)
        if crowding:
            alternative = Chem.Mol(molecule)
            rdCoordGen.AddCoords(alternative)
            if _crowding(alternative) < crowding:
                molecule.RemoveAllConformers()
                molecule.AddConformer(Chem.Conformer(alternative.GetConformer()))
    if not orient_ports:
        return

    ports = sorted((atom.GetAtomMapNum(), atom.GetIdx()) for atom in molecule.GetAtoms()
                   if not atom.GetAtomicNum() and atom.GetAtomMapNum() and atom.GetDegree() == 1)
    if not ports:
        return
    first = ports[0][1]
    last = ports[-1][1] if len(ports) > 1 else molecule.GetAtomWithIdx(first).GetNeighbors()[0].GetIdx()
    conformer = molecule.GetConformer()
    direction = conformer.GetAtomPosition(last) - conformer.GetAtomPosition(first)
    angle = atan2(direction.y, direction.x)
    cosine, sine = cos(angle), sin(angle)
    # A proper rotation keeps all relative positions and any stereo geometry.
    for index in range(molecule.GetNumAtoms()):
        x, y, z = conformer.GetAtomPosition(index)
        conformer.SetAtomPosition(index, Point3D(x * cosine + y * sine, -x * sine + y * cosine, z))


def _crossed_bonds(molecule):
    conformer = molecule.GetConformer()
    positions = [conformer.GetAtomPosition(index) for index in range(molecule.GetNumAtoms())]
    bonds = [(bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()) for bond in molecule.GetBonds()]

    def side(first, second, point):
        return (second.x - first.x) * (point.y - first.y) - (second.y - first.y) * (point.x - first.x)

    count = 0
    for (left, right), (start, end) in combinations(bonds, 2):
        if len({left, right, start, end}) != 4:
            continue
        a, b, c, d = (positions[index] for index in (left, right, start, end))
        if side(a, b, c) * side(a, b, d) < -1e-8 and side(c, d, a) * side(c, d, b) < -1e-8:
            count += 1
    return count


def depict_whole_molecule(molecule):
    """Use the clearest whole-molecule layout while preserving cage templates."""
    rdDepictor.Compute2DCoords(molecule, useRingTemplates=True)
    if not molecule.GetRingInfo().NumRings():
        return
    original_score = (_crossed_bonds(molecule), _crowding(molecule))
    if not any(original_score):
        return
    alternative = Chem.Mol(molecule)
    rdCoordGen.AddCoords(alternative)
    candidate_score = (_crossed_bonds(alternative), _crowding(alternative))
    if candidate_score < original_score:
        molecule.RemoveAllConformers()
        molecule.AddConformer(Chem.Conformer(alternative.GetConformer()))


def source_fragment(parts, column, source):
    """Copy matched heavy-atom coordinates, retaining each fragment atom's origin."""
    parser = Chem.SmilesParserParams()
    parser.removeHs = False
    molecules = [Chem.MolFromSmiles(value, parser) for value in parts]
    if any(molecule is None for molecule in molecules):
        raise ValueError("Could not parse a fragment for drawing")
    if not source.GetNumConformers() or source.GetConformer().Is3D():
        raise ValueError("A 2D source conformer is unavailable")
    combined = Chem.Mol(molecules[0])
    for molecule in molecules[1:]:
        combined = Chem.CombineMols(combined, molecule)
    for atom in combined.GetAtoms():
        atom.SetIntProp("origin", atom.GetIdx())
    zipped = Chem.molzip(combined)
    Chem.SanitizeMol(zipped)
    if Chem.MolToSmiles(Chem.RemoveHs(zipped), isomericSmiles=True) != Chem.MolToSmiles(
        Chem.RemoveHs(source), isomericSmiles=True
    ):
        raise ValueError("Source identity or stereochemistry mismatch")

    normalized = Chem.RemoveHs(zipped)
    reference = Chem.RemoveHs(Chem.Mol(source))
    match = reference.GetSubstructMatch(normalized, useChirality=True)
    if len(match) != normalized.GetNumAtoms() or len(match) != reference.GetNumAtoms():
        raise ValueError("No exact stereochemical heavy-atom mapping")
    source_coordinates = reference.GetConformer()
    coords = {atom.GetIntProp("origin"): source_coordinates.GetAtomPosition(match[atom.GetIdx()])
              for atom in normalized.GetAtoms()}
    port_neighbours = defaultdict(list)
    for atom in combined.GetAtoms():
        if not atom.GetAtomicNum():
            port_neighbours[atom.GetAtomMapNum()].append(
                (atom.GetIdx(), atom.GetNeighbors()[0].GetIdx())
            )
    offset = sum(molecule.GetNumAtoms() for molecule in molecules[:column])
    fragment = Chem.Mol(molecules[column])
    conformer = Chem.Conformer(fragment.GetNumAtoms())
    conformer.Set3D(False)
    for atom in fragment.GetAtoms():
        origin = offset + atom.GetIdx()
        if not atom.GetAtomicNum():
            neighbours = [neighbour for port, neighbour in port_neighbours[atom.GetAtomMapNum()]
                          if port != origin]
            if len(neighbours) != 1:
                raise ValueError("No unique source attachment coordinate")
            origin = neighbours[0]
        if origin not in coords:
            raise ValueError("Ordinary hydrogen has no matched source coordinate")
        conformer.SetAtomPosition(atom.GetIdx(), coords[origin])
    fragment.RemoveAllConformers()
    fragment.AddConformer(conformer)
    return fragment


def alternative_source_drawings(directory, family, records, wanted, preferred_source=None):
    """Recover coordinates only from an exact source molecule and an observed fragment."""
    import json

    from patent_app.markush_compiler import canonical
    from patent_app.markush_graph import materialize
    from patent_app.storage import resolve_source_path

    if not wanted:
        return {}
    manifest = directory / "project.json"
    if not manifest.is_file():
        return {}
    sources = json.loads(manifest.read_text(encoding="utf-8"))["sources"]
    sources = sorted(sources, key=lambda source: source["id"] != preferred_source)
    registry = {item["id"]: canonical(item["smiles"]) for item in records
                if item["id"] in family["allowed_rows"]}
    wanted_identities = set(registry.values())
    references = {}
    for source in sources:
        if not source["filename"].lower().endswith(".sdf"):
            continue
        try:
            path = resolve_source_path(directory, source)
            molecules = Chem.SDMolSupplier(str(path), removeHs=False, strictParsing=False)
            for molecule in molecules:
                if molecule is None or not molecule.GetNumConformers() or molecule.GetConformer().Is3D():
                    continue
                key = Chem.MolToSmiles(Chem.RemoveHs(molecule), isomericSmiles=True)
                if key in wanted_identities:
                    references.setdefault(key, molecule)
        except (OSError, ValueError, RuntimeError):
            continue
        if wanted_identities <= references.keys():
            break

    drawings = {}
    for identifier, row in family["allowed_rows"].items():
        source = references.get(registry.get(identifier))
        if source is None:
            continue
        try:
            parts = [family["core"], *materialize(family, row)]
        except (KeyError, ValueError, RuntimeError):
            continue
        for index, value in enumerate(parts[1:], start=1):
            if value not in wanted or value in drawings:
                continue
            try:
                drawings[value] = source_fragment(parts, index, source)
            except (KeyError, ValueError, RuntimeError):
                continue
        if wanted <= drawings.keys():
            break
    return drawings
