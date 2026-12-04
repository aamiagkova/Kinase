"""Lossless atom, bond and attachment-position variables on anchored fragments."""

import itertools
import json
from collections import defaultdict

import networkx as nx
from rdkit import Chem


def variable_keys(family):
    return {key for template in family.get("graph_templates", []) for key in template["options"]}


def _describe(molecule, ring_only):
    if molecule.GetNumAtoms() < 3 or len(Chem.GetMolFrags(molecule)) != 1:
        return None
    if any(not atom.GetAtomicNum() and (not atom.GetAtomMapNum() or atom.GetDegree() != 1)
           for atom in molecule.GetAtoms()):
        return None
    indices = {atom.GetIdx() for atom in molecule.GetAtoms()}
    fixed = indices.copy()
    if ring_only:
        rings = {atom.GetIdx() for atom in molecule.GetAtoms() if atom.IsInRing()}
        if not rings:
            return None
        protected = rings | {atom.GetIdx() for atom in molecule.GetAtoms() if atom.GetAtomMapNum()}
        neighbours = {
            atom.GetIdx(): {other.GetIdx() for other in atom.GetNeighbors()}
            for atom in molecule.GetAtoms()
        }
        leaves = [index for index in fixed - protected if len(neighbours[index]) == 1]
        while leaves:
            leaf = leaves.pop()
            fixed.remove(leaf)
            for neighbour in neighbours[leaf]:
                neighbours[neighbour].remove(leaf)
                if neighbour not in protected and len(neighbours[neighbour]) == 1:
                    leaves.append(neighbour)
    if any(molecule.GetAtomWithIdx(index).GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED
           for index in fixed) or any(
        bond.GetStereo() != Chem.BondStereo.STEREONONE
        and {bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()} & fixed
        for bond in molecule.GetBonds()
    ):
        return None
    graph = nx.Graph()
    states = {}
    for index in sorted(fixed):
        atom = molecule.GetAtomWithIdx(index)
        graph.add_node(index, port=atom.GetAtomMapNum(), ring=atom.IsInRing())
        states[index] = [atom.GetAtomicNum(), atom.GetFormalCharge(), atom.GetIsotope(),
                         atom.GetIsAromatic(), atom.GetTotalNumHs(), atom.GetNumRadicalElectrons(), []]
    side = nx.Graph()
    side.add_nodes_from(indices - fixed)
    for bond in molecule.GetBonds():
        first, second = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if first in fixed and second in fixed:
            graph.add_edge(first, second, state=bond.GetBondType().name)
        elif first not in fixed and second not in fixed:
            side.add_edge(first, second)
    for component in nx.connected_components(side):
        links = [(first, atom.GetIdx()) for first in component
                 for atom in molecule.GetAtomWithIdx(first).GetNeighbors() if atom.GetIdx() in fixed]
        if len(links) != 1:
            return None
        first, anchor = links[0]
        bond = molecule.GetBondBetweenAtoms(first, anchor)
        if bond.GetBondType() not in (Chem.BondType.SINGLE, Chem.BondType.DOUBLE, Chem.BondType.TRIPLE):
            return None
        value = Chem.MolFragmentToSmiles(molecule, atomsToUse=sorted(component), rootedAtAtom=first)
        states[anchor][6].append([bond.GetBondType().name, value])
    for state in states.values():
        state[6].sort()
    return graph, states


def _options(values):
    serialized = sorted({json.dumps(value, sort_keys=True) for value in values})
    return {f"S{index}": json.loads(value) for index, value in enumerate(serialized, 1)}


def _label_for_atom(state):
    element, charge, isotope, aromatic, hydrogens, radical, branches = state
    symbol = Chem.GetPeriodicTable().GetElementSymbol(element)
    label = (str(isotope) if isotope else "") + symbol
    if hydrogens:
        label += "H" + (str(hydrogens) if hydrogens > 1 else "")
    if branches:
        prefix = {"SINGLE": "", "DOUBLE": "=", "TRIPLE": "#"}
        label += "(" + ",".join(prefix[order] + branch for order, branch in branches) + ")"
    if charge:
        label += (str(abs(charge)) if abs(charge) > 1 else "") + ("+" if charge > 0 else "−")
    if radical:
        label += "•" * radical
    return label


def _mobile_branch(aligned, positions):
    """Recognize a single invariant substituent at alternative anchored positions."""
    if len(positions) < 2:
        return None
    base, sites, fragments = {}, {}, set()
    for value, states in aligned.items():
        attached = []
        for site in positions:
            state = states[site]
            if state[6] and (len(state[6]) > 1 or state[6][0][0] != "SINGLE"):
                return None
            normalized = list(state[:6]) + [[]]
            normalized[4] += len(state[6])
            if site in base and base[site] != normalized:
                return None
            base[site] = normalized
            if state[6]:
                attached.append(site)
                fragments.add(tuple(state[6][0]))
        if len(attached) != 1:
            return None
        sites[value] = attached[0]
    if len(fragments) != 1:
        return None
    return base, sites, list(fragments.pop())


def _build(template, choices, *, drawing=False):
    states = {key: list(value) for key, value in template["atoms"].items()}
    bonds = {key: value for key, value in template["bonds"].items()}
    hidden = set()
    for key, spec in template["sites"].items():
        value = template["options"][key][choices[key]]
        kind = spec["kind"]
        if kind == "atom":
            states[spec["at"]] = list(value)
            hidden.add(spec["at"])
        elif kind == "bond":
            bonds[spec["at"]] = value
        else:
            states[value] = list(states[value])
            states[value][4] -= 1
            states[value][6] = [spec["branch"]]
            hidden.add(value)

    editable = Chem.RWMol()
    indices = {}
    for key in states:
        element, charge, isotope, aromatic, hydrogens, radical, _ = states[key]
        atom = Chem.Atom(element)
        atom.SetFormalCharge(charge)
        atom.SetIsotope(isotope)
        atom.SetIsAromatic(aromatic)
        atom.SetNoImplicit(True)
        atom.SetNumExplicitHs(hydrogens)
        atom.SetNumRadicalElectrons(radical)
        atom.SetAtomMapNum(template["ports"][key])
        indices[key] = editable.AddAtom(atom)
    for key, order in bonds.items():
        left, right = key.split(":")
        editable.AddBond(indices[left], indices[right], getattr(Chem.BondType, order))
    for key, state in states.items():
        for order, branch in state[6]:
            molecule = Chem.MolFromSmiles(branch)
            if drawing and key in hidden:
                for atom in molecule.GetAtoms():
                    atom.SetBoolProp("markushVariableBranch", True)
            start = editable.GetNumAtoms()
            editable.InsertMol(molecule)
            editable.AddBond(indices[key], start, getattr(Chem.BondType, order))
    result = editable.GetMol()
    Chem.SanitizeMol(result)
    return result, indices


def materialize(family, row):
    omitted = variable_keys(family)
    parts = [value for key, value in row.items() if key not in omitted]
    for template in family.get("graph_templates", []):
        molecule, _ = _build(template, row)
        parts.append(Chem.MolToSmiles(molecule, isomericSmiles=True))
    return parts


def drawing_parts(family):
    for template in family.get("graph_templates", []):
        molecule, indices = _build(template, template["reference"], drawing=True)
        yield molecule, indices, template


def _template(key, molecules, ring_only):
    described = {value: _describe(molecule, ring_only) for value, molecule in molecules.items()}
    if any(entry is None for entry in described.values()):
        return None
    reference = next(iter(described))
    base, reference_state = described[reference]
    if base.number_of_nodes() < 3 or not nx.is_connected(base):
        return None
    edges = list(base.edges)
    mapped_atoms, mapped_bonds = {}, {}
    for value, (graph, states) in described.items():
        matcher = nx.isomorphism.GraphMatcher(base, graph, node_match=lambda first, second: first == second)
        matches = list(itertools.islice(matcher.isomorphisms_iter(), 129))
        if not matches or len(matches) > 128:
            return None

        def score(mapping):
            changes = sum(reference_state[i] != states[mapping[i]] for i in base)
            changes += sum(base.edges[i, j]["state"] != graph.edges[mapping[i], mapping[j]]["state"]
                           for i, j in edges)
            return changes, tuple(mapping[i] for i in base)

        mapping = min(matches, key=score)
        mapped_atoms[value] = {str(i): states[mapping[i]] for i in base}
        mapped_bonds[value] = {f"{i}:{j}": graph.edges[mapping[i], mapping[j]]["state"] for i, j in edges}

    atom_sites = [str(i) for i in base if base.nodes[i]["port"] == 0
                  and len({json.dumps(states[str(i)]) for states in mapped_atoms.values()}) > 1]
    bond_sites = [f"{i}:{j}" for i, j in edges if not base.nodes[i]["port"] and not base.nodes[j]["port"]
                  and len({bonds[f"{i}:{j}"] for bonds in mapped_bonds.values()}) > 1]
    if any(len({bonds[f"{i}:{j}"] for bonds in mapped_bonds.values()}) > 1
           for i, j in edges if base.nodes[i]["port"] or base.nodes[j]["port"]):
        return None
    if not atom_sites and not bond_sites:
        return None
    if not bond_sites and all(not base.nodes[int(site)]["ring"] and base.degree[int(site)] < 2 for site in atom_sites):
        return None

    template = {"atoms": dict(mapped_atoms[reference]), "bonds": mapped_bonds[reference],
                "ports": {str(i): int(base.nodes[i]["port"]) for i in base},
                "sites": {}, "options": {}, "reference": {}}
    projection = defaultdict(dict)
    descriptors = {}

    def add(kind, at, values, display, **metadata):
        slot = f"{key}_{kind}_{len(descriptors) + 1}"
        options = _options(values.values())
        labels = {code: display(value) for code, value in options.items()}
        if len(set(labels.values())) != len(labels):
            labels = {code: f"{label} (state {index})"
                      for index, (code, label) in enumerate(labels.items(), 1)}
        template["sites"][slot] = {"kind": kind, "at": at, **metadata}
        template["options"][slot] = options
        descriptors[slot] = {"kind": kind, "labels": labels, "graph_site": True}
        for fragment, value in values.items():
            projection[fragment][slot] = next(code for code, option in options.items() if option == value)
        template["reference"][slot] = projection[reference][slot]

    mobile = _mobile_branch(mapped_atoms, atom_sites) if not bond_sites else None
    if mobile:
        bare, positions, branch = mobile
        template["atoms"].update(bare)
        numbers = {site: index for index, site in enumerate(atom_sites, 1)}
        add("position", atom_sites, positions, lambda site: f"position {numbers[site]}",
            numbers=numbers, branch=branch)
        descriptors[next(iter(descriptors))]["branch"] = branch[1]
    else:
        for site in atom_sites:
            add("atom", site, {value: rows[site] for value, rows in mapped_atoms.items()}, _label_for_atom)
        for edge in bond_sites:
            add("bond", edge, {value: rows[edge] for value, rows in mapped_bonds.items()}, str.lower)
    try:
        for value, choices in projection.items():
            recovered, _ = _build(template, choices)
            if Chem.MolToSmiles(recovered) != Chem.MolToSmiles(molecules[value]):
                return None
        _build(template, template["reference"], drawing=True)
    except (ValueError, RuntimeError):
        return None
    return template, dict(projection), descriptors


def propose_graph_variables(key, molecules):
    """Return only templates that reproduce every observed fragment exactly."""
    return _template(key, molecules, False) or _template(key, molecules, True)


def has_ring_carbon_nitrogen_site(template):
    molecule, indices = _build(template, template["reference"])
    return any(
        site["kind"] == "atom"
        and molecule.GetAtomWithIdx(indices[site["at"]]).IsInRing()
        and {6, 7} <= {state[0] for state in template["options"][key].values()}
        for key, site in template["sites"].items()
    )
