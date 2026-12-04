import copy
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any

from rdkit import Chem
from rdkit.Chem import rdDepictor

EDITOR_STATE_VERSION = 1
_VARIANTS = {"wide", "narrow"}


def _label_for_group(name: str, index: int, used: set[str]) -> str:
    match = re.fullmatch(r"R(\d*)", name.strip(), re.IGNORECASE)
    if match and match.group(1):
        candidate = f"R{int(match.group(1))}"
    else:
        candidate = f"R{index}"
    if candidate not in used:
        return candidate
    suffix = index
    while f"R{suffix}" in used:
        suffix += 1
    return f"R{suffix}"


def _ports_in_fragment(value: str) -> set[int]:
    ports = set()
    for fragment_text in value.split("."):
        fragment = Chem.MolFromSmiles(fragment_text)
        if fragment is None:
            raise ValueError(f"Could not parse an observed Markush fragment: {fragment_text}")
        ports.update(
            atom.GetAtomMapNum()
            for atom in fragment.GetAtoms()
            if atom.GetAtomicNum() == 0 and atom.GetAtomMapNum()
        )
    return ports


def _core_molfile(core_smiles: str, labels_by_port: dict[int, str]) -> str:
    molecule = Chem.MolFromSmiles(core_smiles)
    if molecule is None:
        raise ValueError("Selected candidate family has an invalid core structure.")
    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        label = labels_by_port.get(atom.GetAtomMapNum())
        if label is None:
            raise ValueError("A Markush core attachment point has no R-group label.")
        atom.SetProp("dummyLabel", label)
    molecule = _bridge_mapped_ports(molecule, labels_by_port)
    rdDepictor.Compute2DCoords(molecule)
    molfile = Chem.MolToMolBlock(molecule, forceV3000=True)
    validate_single_molecule(molfile)
    return molfile


def _bridge_mapped_ports(
    molecule: Chem.Mol,
    labels_by_port: dict[int, str],
) -> Chem.Mol:
    ports_by_label: dict[str, list[int]] = {}
    for atom in molecule.GetAtoms():
        if atom.GetAtomicNum() != 0:
            continue
        label = labels_by_port.get(atom.GetAtomMapNum())
        if label is not None:
            ports_by_label.setdefault(label, []).append(atom.GetIdx())

    bridges = []
    for label, port_indices in ports_by_label.items():
        if len(port_indices) < 2:
            continue
        attachments = []
        for port_index in port_indices:
            port = molecule.GetAtomWithIdx(port_index)
            if port.GetDegree() > 1:
                raise ValueError(
                    f"Multi-port R group {label} must use terminal core attachment points."
                )
            if port.GetDegree() == 1:
                neighbor_index = port.GetNeighbors()[0].GetIdx()
                bond = molecule.GetBondBetweenAtoms(port_index, neighbor_index)
                attachments.append((neighbor_index, bond.GetBondType()))
        if not attachments:
            raise ValueError(f"Multi-port R group {label} has no fixed-core attachment.")
        bridges.append((label, port_indices, attachments))

    if not bridges:
        return molecule

    removed_indices = {
        port_index
        for _, port_indices, _ in bridges
        for port_index in port_indices
    }
    editable = Chem.RWMol(molecule)
    for port_index in sorted(removed_indices, reverse=True):
        editable.RemoveAtom(port_index)

    for label, _, attachments in bridges:
        bridge = Chem.Atom(0)
        bridge.SetProp("dummyLabel", label)
        bridge_index = editable.AddAtom(bridge)
        for original_index, bond_type in attachments:
            adjusted_index = original_index - sum(
                removed_index < original_index for removed_index in removed_indices
            )
            editable.AddBond(adjusted_index, bridge_index, bond_type)

    result = editable.GetMol()
    Chem.SanitizeMol(result)
    return result


def initial_editor_state(
    family: dict[str, Any],
    family_index: int,
    variant: str,
    fraction: float,
) -> dict[str, Any]:
    if variant not in _VARIANTS:
        raise ValueError(f"Unsupported Markush variant: {variant}")
    allowed_rows = family.get("allowed_rows", {})
    if not allowed_rows:
        raise ValueError("Selected family has no verified observed members.")
    first_row = next(iter(allowed_rows.values()))
    used_labels: set[str] = set()
    labels_by_port: dict[int, str] = {}
    groups_by_port_signature: dict[tuple[int, ...], dict[str, Any]] = {}
    for index, name in enumerate(sorted(first_row), start=1):
        label = _label_for_group(name, index, used_labels)
        group_values = [
            str(row[name])
            for row in allowed_rows.values()
            if row.get(name) is not None
        ]
        port_signature = tuple(
            sorted(
                set().union(
                    *(_ports_in_fragment(value) for value in group_values)
                )
            )
        )
        if port_signature in groups_by_port_signature:
            group = groups_by_port_signature[port_signature]
            group["observed_alternatives"] = sorted(
                set(group["observed_alternatives"]).union(group_values)
            )
            group["source_names"] = sorted(set(group["source_names"]).union({name}))
            label = group["label"]
        else:
            used_labels.add(label)
            group = {
                "label": label,
                "meaning": "\n".join(sorted(set(group_values))),
                "observed_alternatives": sorted(set(group_values)),
                "port_maps": list(port_signature),
                "source_names": [name],
            }
            groups_by_port_signature[port_signature] = group
        for port in port_signature:
            previous = labels_by_port.get(port)
            if previous is not None and previous != label:
                raise ValueError(f"Attachment point {port} maps to multiple R groups.")
            labels_by_port[port] = label

    core_smiles = str(family.get("core", ""))
    core = Chem.MolFromSmiles(core_smiles)
    if core is None:
        raise ValueError("Selected candidate family has an invalid core structure.")
    next_label = 1
    for atom in core.GetAtoms():
        if atom.GetAtomicNum() != 0 or atom.GetAtomMapNum() in labels_by_port:
            continue
        while f"R{next_label}" in used_labels:
            next_label += 1
        label = f"R{next_label}"
        next_label += 1
        labels_by_port[atom.GetAtomMapNum()] = label
        used_labels.add(label)
        groups_by_port_signature[(atom.GetAtomMapNum(),)] = {
            "label": label,
            "meaning": "",
            "observed_alternatives": [],
            "port_maps": [atom.GetAtomMapNum()],
            "source_names": [],
        }

    groups = sorted(
        groups_by_port_signature.values(),
        key=lambda group: int(group["label"][1:]),
    )
    molfile = _core_molfile(core_smiles, labels_by_port)
    return {
        "state_version": EDITOR_STATE_VERSION,
        "variant": variant,
        "fraction": fraction,
        "family_index": family_index,
        "method": family.get("method"),
        "core_smiles": core_smiles,
        "molfile": molfile,
        "covered_ids": sorted(allowed_rows),
        "r_groups": groups,
    }


def markush_variant_counts(
    r_groups: list[dict[str, Any]],
    family_members: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    option_counts = []
    missing_groups = []
    for group in r_groups:
        label = str(group.get("label", ""))
        alternatives = {
            str(alternative)
            for alternative in group.get("observed_alternatives", [])
        }
        option_counts.append((label, len(alternatives)))
        if not alternatives:
            missing_groups.append(label)

    independent_combinations = (
        None
        if missing_groups
        else math.prod(count for _, count in option_counts)
    )
    observed_combinations = set()
    for row in family_members.values():
        if not isinstance(row, dict):
            continue
        combination = []
        for group in r_groups:
            source_names = group.get("source_names") or [group.get("label", "")]
            alternatives = tuple(
                sorted(
                    {
                        str(row[name])
                        for name in source_names
                        if name in row and row[name] is not None
                    }
                )
            )
            if not alternatives:
                break
            combination.append((str(group.get("label", "")), alternatives))
        else:
            observed_combinations.add(tuple(combination))

    return {
        "option_counts": option_counts,
        "missing_groups": missing_groups,
        "independent_combinations": independent_combinations,
        "observed_combinations": len(observed_combinations),
    }


def editor_state_path(
    project_dir: Path,
    input_fingerprint: str,
    variant: str,
    family_index: int,
) -> Path:
    if variant not in _VARIANTS:
        raise ValueError(f"Unsupported Markush variant: {variant}")
    if not re.fullmatch(r"[a-f0-9]{64}", input_fingerprint):
        raise ValueError("Invalid structure-set fingerprint.")
    if family_index < 0:
        raise ValueError("Family index must not be negative.")
    return (
        project_dir
        / "analysis"
        / "markush"
        / "editor"
        / input_fingerprint
        / f"{variant}-{family_index}.json"
    )


def editor_fingerprint(
    input_fingerprint: str,
    variant: str,
    fraction: float,
    family: dict[str, Any],
) -> str:
    if not re.fullmatch(r"[a-f0-9]{64}", input_fingerprint):
        raise ValueError("Invalid structure-set fingerprint.")
    if variant not in _VARIANTS:
        raise ValueError(f"Unsupported Markush variant: {variant}")
    payload = {
        "input_fingerprint": input_fingerprint,
        "variant": variant,
        "fraction": fraction,
        "core": family.get("core"),
        "allowed_rows": family.get("allowed_rows"),
    }
    serialized = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def load_editor_state(path: Path, initial: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return copy.deepcopy(initial)
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not load saved Markush editor state: {error}") from error
    if (
        not isinstance(state, dict)
        or state.get("state_version") != EDITOR_STATE_VERSION
        or not isinstance(state.get("molfile"), str)
        or not isinstance(state.get("r_groups"), list)
    ):
        raise ValueError("Saved Markush editor state has an unsupported format.")
    labels_by_port = {
        port_map: str(group["label"])
        for group in state["r_groups"]
        if isinstance(group, dict)
        and isinstance(group.get("label"), str)
        and isinstance(group.get("port_maps"), list)
        for port_map in group["port_maps"]
        if isinstance(port_map, int)
    }
    if labels_by_port:
        molecule = Chem.MolFromMolBlock(
            state["molfile"],
            sanitize=True,
            removeHs=False,
            strictParsing=True,
        )
        if molecule is None:
            raise ValueError("The edited structure could not be parsed as a molfile.")
        original_atom_count = molecule.GetNumAtoms()
        molecule = _bridge_mapped_ports(molecule, labels_by_port)
        if molecule.GetNumAtoms() != original_atom_count:
            rdDepictor.Compute2DCoords(molecule)
            state["molfile"] = Chem.MolToMolBlock(molecule, forceV3000=True)
    validate_single_molecule(state["molfile"])
    return state


def save_editor_state(path: Path, state: dict[str, Any], project_dir: Path) -> None:
    resolved_project = project_dir.resolve()
    resolved_path = path.resolve()
    if not resolved_path.is_relative_to(resolved_project):
        raise ValueError("Markush editor state must stay inside the project directory.")
    validate_single_molecule(state.get("molfile", ""))
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.chmod(0o600)
    temporary.replace(path)


def molfile_atom_options(molfile: str) -> list[tuple[int, str]]:
    molecule = Chem.MolFromMolBlock(
        molfile,
        sanitize=True,
        removeHs=False,
        strictParsing=True,
    )
    if molecule is None:
        raise ValueError("The edited structure could not be parsed as a molfile.")
    return [
        (atom.GetIdx(), f"{atom.GetIdx() + 1}: {atom.GetSymbol()}")
        for atom in molecule.GetAtoms()
        if atom.GetAtomicNum() > 0
    ]


def validate_single_molecule(molfile: str) -> None:
    molecule = Chem.MolFromMolBlock(
        molfile,
        sanitize=True,
        removeHs=False,
        strictParsing=True,
    )
    if molecule is None:
        raise ValueError("The edited structure could not be parsed as a molfile.")
    if len(Chem.GetMolFrags(molecule)) != 1:
        raise ValueError("The Markush draft must contain one connected molecule.")


def add_r_group_placeholder(molfile: str, label: str, anchor_index: int) -> str:
    if not re.fullmatch(r"R\d+", label):
        raise ValueError("R-group labels must use the form R1, R2, and so on.")
    molecule = Chem.MolFromMolBlock(
        molfile,
        sanitize=True,
        removeHs=False,
        strictParsing=True,
    )
    if molecule is None:
        raise ValueError("The edited structure could not be parsed as a molfile.")
    validate_single_molecule(molfile)
    if not 0 <= anchor_index < molecule.GetNumAtoms():
        raise ValueError("Selected attachment atom is outside the structure.")
    if molecule.GetAtomWithIdx(anchor_index).GetAtomicNum() == 0:
        raise ValueError("An R group must attach to a non-placeholder atom.")
    if any(
        atom.GetAtomicNum() == 0
        and atom.HasProp("dummyLabel")
        and atom.GetProp("dummyLabel") == label
        for atom in molecule.GetAtoms()
    ):
        raise ValueError(f"{label} already exists in the structure.")

    editable = Chem.RWMol(molecule)
    placeholder = Chem.Atom(0)
    placeholder.SetProp("dummyLabel", label)
    placeholder_index = editable.AddAtom(placeholder)
    editable.AddBond(anchor_index, placeholder_index, Chem.BondType.SINGLE)
    result = editable.GetMol()
    Chem.SanitizeMol(result)
    rdDepictor.Compute2DCoords(result)
    updated_molfile = Chem.MolToMolBlock(result, forceV3000=True)
    validate_single_molecule(updated_molfile)
    return updated_molfile


def remove_r_group_placeholder(molfile: str, label: str) -> str:
    molecule = Chem.MolFromMolBlock(
        molfile,
        sanitize=True,
        removeHs=False,
        strictParsing=True,
    )
    if molecule is None:
        raise ValueError("The edited structure could not be parsed as a molfile.")
    validate_single_molecule(molfile)
    matches = [
        atom.GetIdx()
        for atom in molecule.GetAtoms()
        if atom.GetAtomicNum() == 0
        and (
            atom.GetSymbol() == label
            or atom.HasProp("dummyLabel")
            and atom.GetProp("dummyLabel") == label
        )
    ]
    if not matches:
        raise ValueError(f"No {label} placeholder was found in the structure.")
    editable = Chem.RWMol(molecule)
    for index in reversed(matches):
        editable.RemoveAtom(index)
    result = editable.GetMol()
    Chem.SanitizeMol(result)
    rdDepictor.Compute2DCoords(result)
    updated_molfile = Chem.MolToMolBlock(result, forceV3000=True)
    validate_single_molecule(updated_molfile)
    return updated_molfile


def studio_core_molfile(core_smiles: str) -> str:
    """Expose each fixed-core attachment as a numbered Ketcher R-group site."""
    from patent_app.markush_compiler import parse_fragment

    molecule = parse_fragment(core_smiles)
    if molecule is None:
        raise ValueError("The fixed scaffold cannot be drawn")
    for atom in molecule.GetAtoms():
        if not atom.GetAtomicNum():
            atom.SetIntProp("_MolFileRLabel", atom.GetAtomMapNum())
    rdDepictor.Compute2DCoords(molecule)
    return Chem.MolToMolBlock(molecule, forceV3000=True)


def studio_core_from_molfile(molfile: str, original_core: str) -> tuple[str, set[int]]:
    from patent_app.markush_compiler import fragment_ports, parse_fragment

    molecule = Chem.MolFromMolBlock(molfile, removeHs=False)
    if molecule is None or not molecule.GetNumAtoms():
        raise ValueError("Ketcher must return a valid fixed scaffold")
    for atom in molecule.GetAtoms():
        if not atom.GetAtomicNum():
            if atom.HasProp("_MolFileRLabel"):
                port = atom.GetIntProp("_MolFileRLabel")
            elif atom.HasProp("dummyLabel") and re.fullmatch(r"R[1-9]\d*", atom.GetProp("dummyLabel")):
                port = int(atom.GetProp("dummyLabel")[1:])
            else:
                port = atom.GetAtomMapNum()
            if not port or atom.GetDegree() != 1 or atom.GetNeighbors()[0].GetAtomicNum() == 0:
                raise ValueError("Use a unique numbered R-group site attached to the fixed scaffold")
            atom.SetAtomMapNum(port)
            atom.SetIsotope(0)
        elif atom.HasQuery() or atom.GetAtomMapNum():
            raise ValueError("Use ordinary atoms in the fixed scaffold")
    before = set(fragment_ports(parse_fragment(original_core)))
    ports = fragment_ports(molecule)
    if not before <= set(ports) or len(ports) != len(set(ports)):
        raise ValueError("Keep each of the existing numbered attachment sites exactly once")
    if molecule.GetStereoGroups():
        raise ValueError("Enhanced stereochemistry cannot be represented in this formula")
    return Chem.MolToSmiles(molecule, isomericSmiles=True), set(ports) - before


def studio_edit_family(family: dict[str, Any], core: str, alternatives: dict[int, str]) -> dict[str, Any]:
    from patent_app.markush_compiler import fragment_ports, parse_fragment
    from patent_app.markush_graph import variable_keys

    original_ports = set(fragment_ports(parse_fragment(family["core"])))
    virtual = variable_keys(family)
    existing = {port for row in family["allowed_rows"].values() for key, value in row.items()
                if key not in virtual for port in fragment_ports(parse_fragment(value))}
    existing.update(port for template in family.get("graph_templates", []) for port in template["ports"].values())
    new_ports = set(fragment_ports(parse_fragment(core))) - original_ports
    if set(alternatives) != new_ports or new_ports & existing:
        raise ValueError("Use a new R-group number outside the scaffold and internal linker sites")
    if core == family["core"] and not alternatives:
        return family
    presentation = dict(family["presentation"])
    domains = {}
    used = {descriptor["symbol"] for descriptor in presentation.values()}
    for port, text in sorted(alternatives.items()):
        key = f"manual_{port}"
        values = set()
        for fragment in text.splitlines():
            fragment = fragment.strip()
            if not fragment:
                continue
            molecule = parse_fragment(fragment)
            if (molecule is None or len(Chem.GetMolFrags(molecule)) != 1
                    or fragment_ports(molecule) != (port,)
                    or any(atom.GetAtomMapNum() and atom.GetAtomicNum() for atom in molecule.GetAtoms())
                    or any(atom.GetDegree() != 1 or atom.GetNeighbors()[0].GetAtomicNum() == 0
                           for atom in molecule.GetAtoms() if not atom.GetAtomicNum())):
                raise ValueError(f"R{port} needs one fragment per line, each with a single [*:{port}] attachment")
            values.add(Chem.MolToSmiles(molecule, isomericSmiles=True))
        if not values:
            raise ValueError(f"Define at least one chemical alternative for R{port}")
        symbol = f"R{port}"
        number = port
        while symbol in used:
            number += 1
            symbol = f"R{number}"
        used.add(symbol)
        domains[key] = sorted(values)
        presentation[key] = {"kind": "substituent", "symbol": symbol}
    return {**family, "core": core, "edited": True, "edited_domains": domains, "presentation": presentation}
