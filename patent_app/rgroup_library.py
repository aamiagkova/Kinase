"""Finite, local fragment recommendations with separate provenance."""

from dataclasses import asdict, dataclass

from rdkit import Chem

from patent_app.markush_compiler import fragment_ports, parse_fragment

_CLASSES = {
    "alkyl": "[#0]-[C;!R]",
    "alkoxy": "[#0]-[O;!R]-[C;!R]",
    "halogen": "[#0]-[F,Cl,Br,I]",
    "aryl": "[#0]-[c]",
    "amino": "[#0]-[N;!R]",
}
_BUNDLED = (
    ("methyl", "C[*:1]"), ("ethyl", "CC[*:1]"), ("propyl", "CCC[*:1]"),
    ("isopropyl", "CC(C)[*:1]"), ("butyl", "CCCC[*:1]"), ("tert-butyl", "CC(C)(C)[*:1]"),
    ("methoxy", "CO[*:1]"), ("ethoxy", "CCO[*:1]"), ("propoxy", "CCCO[*:1]"),
    ("isopropoxy", "CC(C)O[*:1]"), ("cyclopropoxy", "C1CC1O[*:1]"),
    ("fluoro", "F[*:1]"), ("chloro", "Cl[*:1]"), ("bromo", "Br[*:1]"),
    ("iodo", "I[*:1]"), ("phenyl", "c1ccc([*:1])cc1"),
    ("3-pyridyl", "c1cncc([*:1])c1"), ("4-pyridyl", "c1cc([*:1])ccn1"),
    ("amino", "N[*:1]"), ("methylamino", "CN[*:1]"), ("dimethylamino", "CN(C)[*:1]"),
)
_QUERIES = {label: Chem.MolFromSmarts(value) for label, value in _CLASSES.items()}


@dataclass(frozen=True)
class Fragment:
    label: str
    smiles: str
    group_class: str
    heavy_atoms: int
    attachment_count: int
    evidence: str
    source_ids: tuple[str, ...] = ()
    environments: tuple[tuple[int, bool, int, str], ...] = ()


def fragment_class(molecule):
    for label, query in _QUERIES.items():
        if not molecule.HasSubstructMatch(query):
            continue
        if label in {"alkyl", "alkoxy"}:
            if any(atom.GetAtomicNum() not in {0, 1, 6, 8} or atom.GetIsAromatic() or atom.IsInRing()
                   for atom in molecule.GetAtoms()) or any(
                bond.GetBondType() != Chem.BondType.SINGLE for bond in molecule.GetBonds()
            ):
                continue
            if sum(atom.GetAtomicNum() == 8 for atom in molecule.GetAtoms()) != int(label == "alkoxy"):
                continue
        elif label == "amino" and any(atom.GetAtomicNum() not in {0, 1, 6, 7}
                                      for atom in molecule.GetAtoms()):
            continue
        if label == "aryl" and any(atom.GetAtomicNum() not in {0, 6} and atom.GetIsAromatic()
                                   for atom in molecule.GetAtoms()):
            return "heteroaryl"
        return label
    return None


def _single_attachment(molecule):
    return next((atom for atom in molecule.GetAtoms() if not atom.GetAtomicNum()), None)


def attachment_environment(core, port):
    if core is None:
        return None
    for atom in core.GetAtoms():
        if not atom.GetAtomicNum() and atom.GetAtomMapNum() == port and atom.GetDegree() == 1:
            neighbour = atom.GetNeighbors()[0]
            return (neighbour.GetAtomicNum(), neighbour.GetIsAromatic(), neighbour.GetFormalCharge(),
                    atom.GetBonds()[0].GetBondType().name)
    return None


def build_library(families=()):
    entries = {}
    for label, smiles in _BUNDLED:
        molecule = parse_fragment(smiles)
        group_class = fragment_class(molecule)
        if group_class:
            canonical = Chem.MolToSmiles(molecule)
            entries[canonical] = Fragment(label, canonical, group_class, molecule.GetNumHeavyAtoms(),
                                          1, "Bundled reference fragment")
    observed, environments = {}, {}
    for family in families:
        core = parse_fragment(family["core"])
        for identifier, row in family["allowed_rows"].items():
            for value in row.values():
                molecule = parse_fragment(value)
                if molecule is None or len(fragment_ports(molecule)) != 1:
                    continue
                dummy = _single_attachment(molecule)
                if dummy.GetDegree() != 1:
                    continue
                group_class = fragment_class(molecule)
                if not group_class:
                    continue
                environment = attachment_environment(core, dummy.GetAtomMapNum())
                dummy.SetAtomMapNum(1)
                smiles = Chem.MolToSmiles(molecule)
                observed.setdefault(smiles, set()).add(identifier)
                if environment is not None:
                    environments.setdefault(smiles, set()).add(environment)
                label = entries[smiles].label if smiles in entries else smiles
                entries[smiles] = Fragment(label, smiles, group_class, molecule.GetNumHeavyAtoms(),
                                           1, "Source fragment in another discovered family",
                                           tuple(sorted(observed[smiles])),
                                           tuple(sorted(environments.get(smiles, set()))))
    return list(entries.values())


def recommend(values, library, core=None):
    molecules = [parse_fragment(value) for value in values]
    if not molecules or any(mol is None or len(fragment_ports(mol)) != 1 for mol in molecules):
        return {}
    ports = {fragment_ports(mol)[0] for mol in molecules}
    shapes = {(fragment_class(mol), _single_attachment(mol).GetDegree(),
               _single_attachment(mol).GetBonds()[0].GetBondType().name)
              for mol in molecules if _single_attachment(mol).GetDegree() == 1}
    if len(ports) != 1 or len(shapes) != 1:
        return {}
    group_class, _, bond_order = next(iter(shapes))
    if not group_class:
        return {}
    port = next(iter(ports))
    environment = attachment_environment(parse_fragment(core), port) if core else None
    existing = {Chem.MolToSmiles(molecule) for molecule in molecules}
    suggestions = {}
    for entry in library:
        if (entry.group_class != group_class
                or (environment and entry.environments and environment not in entry.environments)):
            continue
        molecule = parse_fragment(entry.smiles)
        attachment = _single_attachment(molecule)
        if attachment.GetBonds()[0].GetBondType().name != bond_order:
            continue
        attachment.SetAtomMapNum(port)
        smiles = Chem.MolToSmiles(molecule)
        if smiles not in existing:
            suggestions[smiles] = asdict(entry) | {
                "source_ids": list(entry.source_ids), "environments": [list(item) for item in entry.environments],
            }
    return suggestions


def finite_class(values):
    molecules = [parse_fragment(value) for value in values]
    classified = {fragment_class(molecule) for molecule in molecules}
    if len(molecules) < 2 or len(classified) != 1 or None in classified:
        return None
    group_class = next(iter(classified))
    if group_class in {"alkyl", "alkoxy"}:
        counts = sorted({sum(atom.GetAtomicNum() == 6 for atom in molecule.GetAtoms()) for molecule in molecules})
        carbon_count = f"C{counts[0]}" if len(counts) == 1 else f"C{counts[0]}–C{counts[-1]}"
        group_class = f"{carbon_count} {group_class}"
    return group_class


def finite_class_sentence(classification):
    return f"Closed {classification} class limited to the listed alternatives."
