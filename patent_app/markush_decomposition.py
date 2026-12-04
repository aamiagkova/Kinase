"""Find exact, port-anchored common prefixes in substituent alternatives."""

from rdkit import Chem


def _smiles(molecule):
    return Chem.MolToSmiles(Chem.RemoveHs(molecule), isomericSmiles=True)


def _cuts(molecule, old_port, new_port):
    choices = {}
    for bond in molecule.GetBonds():
        ends = (bond.GetBeginAtom(), bond.GetEndAtom())
        if bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE or any(
            atom.GetAtomicNum() <= 1 or atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for atom in ends
        ):
            continue
        cut = Chem.FragmentOnBonds(molecule, [bond.GetIdx()], dummyLabels=[(new_port, new_port)])
        for atom in cut.GetAtoms():
            if atom.GetAtomicNum() == 0 and atom.GetIsotope() == new_port and not atom.GetAtomMapNum():
                atom.SetAtomMapNum(new_port)
                atom.SetIsotope(0)
        parts = Chem.GetMolFrags(cut, asMols=True)
        if len(parts) != 2:
            continue
        head, tail = sorted(parts, key=lambda part: not any(
            atom.GetAtomMapNum() == old_port for atom in part.GetAtoms()
        ))
        choices.setdefault(_smiles(head), _smiles(tail))

    # Also account for an observed hydrogen in a position carrying a branch in other rows.
    for atom in molecule.GetAtoms():
        if (atom.GetAtomicNum() <= 1 or atom.IsInRing()
                or atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED or not atom.GetTotalNumHs()):
            continue
        editable = Chem.RWMol(molecule)
        anchor = editable.GetAtomWithIdx(atom.GetIdx())
        if anchor.GetNumExplicitHs():
            anchor.SetNumExplicitHs(anchor.GetNumExplicitHs() - 1)
        port = Chem.Atom(0)
        port.SetAtomMapNum(new_port)
        editable.AddBond(anchor.GetIdx(), editable.AddAtom(port), Chem.BondType.SINGLE)
        try:
            Chem.SanitizeMol(editable)
        except (ValueError, RuntimeError):
            continue
        choices.setdefault(_smiles(editable), f"[H][*:{new_port}]")
    return choices


def common_prefix(molecules, new_port, combine):
    values = list(molecules)
    if not 2 <= len(values) <= 24 or any(
        not 2 <= molecule.GetNumAtoms() <= 36 or len(Chem.GetMolFrags(molecule)) != 1
        for molecule in molecules.values()
    ):
        return None
    ports = {tuple(atom.GetAtomMapNum() for atom in molecule.GetAtoms() if not atom.GetAtomicNum())
             for molecule in molecules.values()}
    if len(ports) != 1 or len(next(iter(ports))) != 1:
        return None
    if all(atom.GetAtomicNum() in {0, 1, 6} and not atom.IsInRing()
           for molecule in molecules.values() for atom in molecule.GetAtoms()):
        return None
    old_port = next(iter(ports))[0]
    alternatives = {value: _cuts(molecule, old_port, new_port) for value, molecule in molecules.items()}
    common = set.intersection(*(set(choices) for choices in alternatives.values()))
    def rank(head):
        molecule = Chem.MolFromSmiles(head)
        port = next(atom for atom in molecule.GetAtoms() if atom.GetAtomMapNum() == new_port)
        anchor = port.GetNeighbors()[0]
        carbonyl_exit = anchor.GetAtomicNum() == 6 and any(
            bond.GetBondType() == Chem.BondType.DOUBLE
            and bond.GetOtherAtom(anchor).GetAtomicNum() == 8 for bond in anchor.GetBonds()
        )
        return not carbonyl_exit, -molecule.GetNumHeavyAtoms(), head

    for head in sorted(common, key=rank):
        tails = {value: alternatives[value][head] for value in values}
        if len(set(tails.values())) < 2:
            continue
        try:
            if all(_smiles(combine(head, [tail])) == _smiles(molecules[value]) for value, tail in tails.items()):
                return head, tails
        except (ValueError, RuntimeError):
            continue
    return None
