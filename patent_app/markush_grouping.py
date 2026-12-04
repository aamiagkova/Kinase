"""Change the representation of verified fragments by selecting existing atoms."""
from rdkit import Chem
from rdkit.Chem.Draw import rdMolDraw2D

from patent_app.markush_compiler import fragment_ports, parse_fragment, zip_fragments
from patent_app.markush_depiction import depict
from patent_app.markush_graph import _build, drawing_parts, propose_graph_variables, variable_keys


def atom_regions(family):
    core = parse_fragment(family["core"])
    yield "core", core, {atom.GetIdx(): atom.GetIdx() for atom in core.GetAtoms()
                         if atom.GetAtomicNum() > 1}
    for number, (molecule, indices, _) in enumerate(drawing_parts(family), start=1):
        yield str(number), molecule, {index: site for site, index in indices.items()
                                      if molecule.GetAtomWithIdx(index).GetAtomicNum() > 1}
    for key, value in next(iter(family["allowed_rows"].values())).items():
        if key not in family.get("explicit_fragments", []):
            continue
        molecule = parse_fragment(value)
        yield key, molecule, {atom.GetIdx(): atom.GetIdx() for atom in molecule.GetAtoms()
                              if atom.GetAtomicNum() > 1}


def draw_atom_region(molecule, indices, selected):
    molecule = Chem.Mol(molecule)
    for index in indices:
        molecule.GetAtomWithIdx(index).SetProp("atomNote", str(index + 1))
    depict(molecule, orient_ports=True)
    drawer = rdMolDraw2D.MolDraw2DSVG(560, 220)
    options = drawer.drawOptions()
    options.useBWAtomPalette()
    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum():
            options.atomLabels[atom.GetIdx()] = f"Port {atom.GetAtomMapNum()}"
    options.bondLineWidth = 1.5
    options.fixedBondLength = 42
    options.padding = 0.16
    drawer.DrawMolecule(molecule, highlightAtoms=list(selected))
    drawer.FinishDrawing()
    return drawer.GetDrawingText()


def expandable_groups(family):
    nested = family.get("nested_groups", [])
    fixed = {group["group"]: group["fixed"] for group in nested}
    hidden = {fixed.get(group["child"], group["child"]) for group in nested}
    return {key: descriptor for key, descriptor in family["presentation"].items()
            if key not in hidden and key not in family.get("edited_domains", {})
            and not descriptor.get("graph_site") and descriptor["kind"] in {"ring", "substituent", "nested"}}


def _symbol(presentation, kind):
    used = {entry["symbol"] for entry in presentation.values()}
    if kind == "ring":
        for letter in "ABCDEF":
            if letter not in used:
                return letter
        prefix, number = "A", 7
    else:
        prefix, number = {"substituent": "R", "atom": "X", "bond": "B", "position": "P"}[kind], 1
    while f"{prefix}{number}" in used:
        number += 1
    return f"{prefix}{number}"


def _separation(molecule, selected, kind, stable, *, transfer=False):
    atoms = set(selected)
    connected = {next(iter(atoms))}
    pending = list(connected)
    while pending:
        for neighbor in molecule.GetAtomWithIdx(pending.pop()).GetNeighbors():
            index = neighbor.GetIdx()
            if index in atoms - connected:
                connected.add(index)
                pending.append(index)
    if connected != atoms:
        raise ValueError("Select atoms that form one connected group.")
    if kind == "ring" and not any(set(ring) <= atoms for ring in molecule.GetRingInfo().AtomRings()):
        raise ValueError("Select a complete ring to use a ring symbol, or choose Substituent (R).")
    for index in selected:
        atoms.update(atom.GetIdx() for atom in molecule.GetAtomWithIdx(index).GetNeighbors()
                     if atom.GetAtomicNum() in {0, 1})
    # Branch atoms in a graph template stay with their attachment atom.
    pending = list(atoms)
    while pending:
        for neighbor in molecule.GetAtomWithIdx(pending.pop()).GetNeighbors():
            index = neighbor.GetIdx()
            if index not in atoms and index not in stable:
                atoms.add(index)
                pending.append(index)
    boundary = [bond for bond in molecule.GetBonds()
                if (bond.GetBeginAtomIdx() in atoms) != (bond.GetEndAtomIdx() in atoms)]
    if transfer:
        allowed = {Chem.BondType.SINGLE, Chem.BondType.DOUBLE, Chem.BondType.TRIPLE}
        if any(bond.GetBondType() not in allowed for bond in boundary):
            raise ValueError("This attachment cannot be expressed as a mapped R-group bond.")
    elif any(bond.IsInRing() or bond.GetBondType() != Chem.BondType.SINGLE for bond in boundary):
        raise ValueError("Select a group attached through single bonds outside a ring.")
    return atoms, boundary


def _fresh_ports(family, count):
    rows = next(iter(family["allowed_rows"].values()))
    virtual = variable_keys(family)
    fragments = [parse_fragment(family["core"]), *(parse_fragment(value)
                 for key, value in rows.items() if key not in virtual)]
    used = [port for fragment in fragments if fragment for port in fragment_ports(fragment)]
    used.extend(port for template in family.get("graph_templates", []) for port in template["ports"].values())
    start = max(used, default=0) + 1
    return range(start, start + count)


def _split_fixed(molecule, atoms, boundary, ports):
    if not boundary:
        return "", Chem.MolToSmiles(molecule, isomericSmiles=True)
    cut = Chem.FragmentOnBonds(molecule, [bond.GetIdx() for bond in boundary],
                              dummyLabels=[(port, port) for port in ports])
    for atom in list(cut.GetAtoms())[molecule.GetNumAtoms():]:
        atom.SetAtomMapNum(atom.GetIsotope())
        atom.SetIsotope(0)
    membership = []
    fragments = Chem.GetMolFrags(cut, asMols=True, fragsMolAtomMapping=membership)
    outside, inside = [], []
    for fragment, indices in zip(fragments, membership, strict=True):
        side = inside if atoms.intersection(indices) else outside
        side.append(fragment)
    if len(inside) != 1:
        raise ValueError("Select atoms that form one connected group.")
    return ".".join(sorted(Chem.MolToSmiles(part, isomericSmiles=True) for part in outside)), Chem.MolToSmiles(
        inside[0], isomericSmiles=True,
    )


def _split_template(template, selected, boundary, ports, indices):
    by_index = {index: site for site, index in indices.items()}
    inside = {by_index[index] for index in selected if index in by_index}
    subsets = [set(template["atoms"]) - inside, inside]
    new_sites = [{}, {}]
    for key, spec in template["sites"].items():
        sites = set(spec["numbers"]) if spec["kind"] == "position" else set(spec["at"].split(":"))
        for subset, new in zip(subsets, new_sites, strict=True):
            if sites <= subset:
                new[key] = spec
                break
        else:
            raise ValueError("Select all atoms involved in a variable bond or attachment position.")
    parts = []
    for subset, sites in zip(subsets, new_sites, strict=True):
        part = {
            "atoms": {site: state for site, state in template["atoms"].items() if site in subset},
            "ports": {site: template["ports"][site] for site in subset},
            "bonds": {edge: order for edge, order in template["bonds"].items()
                      if set(edge.split(":")) <= subset},
            "sites": sites,
            "options": {key: template["options"][key] for key in sites},
            "reference": {key: template["reference"][key] for key in sites},
        }
        for bond, port in zip(boundary, ports, strict=True):
            first = by_index[bond.GetBeginAtomIdx()]
            second = by_index[bond.GetEndAtomIdx()]
            anchor = first if first in subset else second
            dummy = str(int(max(template["atoms"], key=int)) + port + 1)
            part["atoms"][dummy] = [0, 0, 0, False, 0, 0, []]
            part["ports"][dummy] = port
            part["bonds"][f"{anchor}:{dummy}"] = "SINGLE"
        parts.append(part)
    return parts


def _rewrite(family, candidate, replaced, mapping):
    candidate["allowed_rows"] = {
        identifier: {**{key: value for key, value in row.items() if key not in replaced}, **mapping(row)}
        for identifier, row in family["allowed_rows"].items()
    }
    return candidate


def group_atoms(family, region, selection, kind, *, transfer=False):
    regions = {name: (molecule, indices) for name, molecule, indices in atom_regions(family)}
    molecule, indices = regions[region]
    if not selection or not set(selection) <= indices.keys():
        raise ValueError("Select the atoms to group.")
    templates = list(family.get("graph_templates", []))
    explicit = list(family.get("explicit_fragments", []))
    template_index = None if region == "core" or region in explicit else int(region) - 1
    if template_index is None:
        stable = set(range(molecule.GetNumAtoms()))
    else:
        _, template_indices, template = list(drawing_parts(family))[template_index]
        stable = set(template_indices.values())
    if transfer:
        Chem.Kekulize(molecule, clearAromaticFlags=True)
    atoms, boundary = _separation(molecule, selection, kind, stable, transfer=transfer)
    ports = tuple(_fresh_ports(family, len(boundary)))
    presentation = dict(family["presentation"])
    taken = set(next(iter(family["allowed_rows"].values()))) | presentation.keys()
    number = 1
    while f"atom_group_{number}" in taken:
        number += 1
    key = f"atom_group_{number}"
    candidate = {**family, "presentation": presentation}
    if template_index is None:
        outside, inside = _split_fixed(molecule, atoms, boundary, ports)
        if region == "core" and not outside:
            raise ValueError("Leave at least one scaffold atom outside the group.")
        replaced = {region} if region in explicit else set()
        if region == "core":
            candidate["core"] = outside
        elif not outside:
            explicit.remove(region)
            candidate["explicit_fragments"] = explicit

        def mapping(_row):
            return {key: inside, **({region: outside} if region in explicit and outside else {})}

    else:
        outside, inside = _split_template(template, atoms, boundary, ports, template_indices)
        templates[template_index:template_index + 1] = [outside] if outside["atoms"] else []
        candidate["graph_templates"] = templates
        replaced = set(inside["sites"])
        for name in replaced:
            presentation.pop(name)

        def mapping(row):
            part, _ = _build(inside, row)
            return {key: Chem.MolToSmiles(part, isomericSmiles=True)}

    presentation[key] = {"kind": kind, "symbol": _symbol(presentation, kind)}
    return _rewrite(family, candidate, replaced, mapping)


def expand_group(family, key):
    values = {row[key] for row in family["allowed_rows"].values()}
    presentation = {name: spec for name, spec in family["presentation"].items() if name != key}
    candidate = {**family, "presentation": presentation}
    if len(values) == 1:
        if family.get("nested_groups"):
            candidate["nested_groups"] = [group for group in family["nested_groups"] if group["fixed"] != key]
        candidate["explicit_fragments"] = [*family.get("explicit_fragments", []), key]
        return candidate
    fragments = {value: parse_fragment(value) for value in sorted(values)}
    proposal = propose_graph_variables(key, fragments)
    if proposal is None:
        return None
    template, projection, descriptors = proposal
    for name, descriptor in descriptors.items():
        presentation[name] = {**descriptor, "symbol": _symbol(presentation, descriptor["kind"])}
    candidate["graph_templates"] = [*family.get("graph_templates", []), template]
    return _rewrite(family, candidate, {key}, lambda row: projection[row[key]])


def transferable_groups(family):
    return {key: descriptor for key, descriptor in expandable_groups(family).items()
            if descriptor["kind"] in {"substituent", "ring"}}


def move_core_atom_to_radical(family, index, target=None):
    if target is None:
        return group_atoms(family, "core", [index], "substituent", transfer=True)
    if target not in transferable_groups(family):
        raise ValueError("Select an R group or ring attached to the selected scaffold atom.")
    core = parse_fragment(family["core"])
    Chem.Kekulize(core, clearAromaticFlags=True)
    atoms, boundary = _separation(core, [index], "substituent", set(range(core.GetNumAtoms())), transfer=True)
    if not boundary:
        raise ValueError("Leave at least one scaffold atom outside the R group.")
    outside, inside = _split_fixed(core, atoms, boundary, tuple(_fresh_ports(family, len(boundary))))
    selected_ports = set(fragment_ports(parse_fragment(inside)))
    values = {row[target] for row in family["allowed_rows"].values()}
    merged = {}
    for value in values:
        if not selected_ports.intersection(fragment_ports(parse_fragment(value))):
            raise ValueError("The selected atom must directly attach to the destination group.")
        molecule = zip_fragments(inside, [value])
        if len(Chem.GetMolFrags(molecule)) != 1:
            raise ValueError("The selected atom and R group must remain connected.")
        merged[value] = Chem.MolToSmiles(molecule, isomericSmiles=True)
    presentation = dict(family["presentation"])
    previous = presentation.pop(target)
    symbol = previous["symbol"] if previous["kind"] == "substituent" else _symbol(presentation, "substituent")
    presentation[target] = {"kind": "substituent", "symbol": symbol}
    candidate = {**family, "core": outside, "presentation": presentation}
    return _rewrite(family, candidate, {target}, lambda row: {target: merged[row[target]]})


def _attached_ports(molecule, index, ports):
    return {atom.GetAtomMapNum() for atom in molecule.GetAtomWithIdx(index).GetNeighbors()
            if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum() in ports}


def move_radical_atom_to_core(family, key, reference, index):
    values = {row[key] for row in family["allowed_rows"].values()}
    if reference not in values or (
        key not in transferable_groups(family) and key not in family.get("explicit_fragments", [])
    ):
        raise ValueError("Expand this group before moving an atom into the scaffold.")
    original = parse_fragment(reference)
    if original.GetAtomWithIdx(index).IsInRing():
        raise ValueError("Expand the ring first to fix a variable ring atom in place.")
    core_ports = set(fragment_ports(parse_fragment(family["core"])))
    ports = _attached_ports(original, index, core_ports)
    if not ports:
        raise ValueError("Select an atom of the group that directly attaches to the scaffold.")
    new_port, = _fresh_ports(family, 1)

    def split(molecule, selected):
        atoms, boundary = _separation(molecule, [selected], "substituent", set(range(molecule.GetNumAtoms())))
        if len(boundary) > 1:
            raise ValueError("Expand a branched group before fixing this atom.")
        return _split_fixed(molecule, atoms, boundary, (new_port,) if boundary else ())

    _, head = split(original, index)
    selected = {}
    for value in values:
        molecule = parse_fragment(value)
        anchors = [atom.GetIdx() for atom in molecule.GetAtoms() if atom.GetAtomicNum() > 1
                   and _attached_ports(molecule, atom.GetIdx(), core_ports) == ports]
        if len(anchors) != 1:
            continue
        try:
            tail, candidate_head = split(molecule, anchors[0])
        except ValueError:
            continue
        if candidate_head == head:
            selected[value] = tail
    if not selected:
        raise ValueError("No source compounds have the selected atom state.")
    core = Chem.MolToSmiles(zip_fragments(family["core"], [head]), isomericSmiles=True)
    rows = {identifier: row for identifier, row in family["allowed_rows"].items() if row[key] in selected}
    presentation = dict(family["presentation"])
    previous = presentation.pop(key, None)
    tails = set(selected.values())
    if len(tails) > 1:
        symbol = previous["symbol"] if previous and previous["kind"] == "substituent" else _symbol(presentation, "substituent")
        presentation[key] = {"kind": "substituent", "symbol": symbol}
    explicit = [item for item in family.get("explicit_fragments", []) if item != key]
    if tails != {""} and key not in presentation:
        explicit.append(key)
    candidate = {**family, "core": core, "presentation": presentation, "explicit_fragments": explicit}
    return _rewrite({**family, "allowed_rows": rows}, candidate, {key},
                    lambda row: {key: selected[row[key]]} if tails != {""} else {})


def atom_state_options(family, region, index):
    _, indices, template = list(drawing_parts(family))[int(region) - 1]
    site = next((key for key, value in indices.items() if value == index), None)
    for key, spec in template["sites"].items():
        if spec["kind"] == "atom" and spec["at"] == site:
            return key, family["presentation"][key]["labels"]
    return None, {}


def fix_expanded_atom(family, region, index, state):
    key, labels = atom_state_options(family, region, index)
    if state not in labels:
        raise ValueError("Select a variable atom and one of its observed states.")
    templates = list(family["graph_templates"])
    number = int(region) - 1
    template = templates[number]
    rows = {identifier: row for identifier, row in family["allowed_rows"].items() if row[key] == state}
    if not rows:
        raise ValueError("No source compounds have the selected atom state.")
    site = template["sites"][key]["at"]
    sites = {name: spec for name, spec in template["sites"].items() if name != key}
    reference = next(iter(rows.values()))
    fixed = {**template, "sites": sites,
             "atoms": {**template["atoms"], site: template["options"][key][state]},
             "reference": {name: reference[name] for name in sites},
             "options": {name: template["options"][name] for name in sites}}
    core = family["core"]
    if sites:
        templates[number] = fixed
    else:
        molecule, _ = _build(fixed, {})
        core = Chem.MolToSmiles(zip_fragments(core, [Chem.MolToSmiles(molecule)]), isomericSmiles=True)
        templates.pop(number)
    candidate = {**family, "core": core, "graph_templates": templates,
                 "presentation": {name: spec for name, spec in family["presentation"].items() if name != key}}
    return _rewrite({**family, "allowed_rows": rows}, candidate, {key}, lambda _: {})

