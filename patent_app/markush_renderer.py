"""Patent formula drawings and definitions derived from the compiled fragment graph."""

import re
from math import hypot

from rdkit import Chem
from rdkit.Chem import Draw
from rdkit.Chem.Draw import rdMolDraw2D
from rdkit.Geometry import Point2D

from patent_app.markush_compiler import atom_template_molecule, fragment_ports, parse_fragment
from patent_app.markush_depiction import depict
from patent_app.markush_graph import drawing_parts, variable_keys as graph_variable_keys

SUPERSCRIPT = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
KINDS = {
    "substituent": ("Substituent", 0),
    "atom": ("Ring atom", 1),
    "ring": ("Ring system", 2),
    "linker": ("Linker", 3),
    "repeat": ("Linker length", 4),
    "bond": ("Bond type", 5),
    "position": ("Attachment position", 6),
    "nested": ("Nested substituent", 0),
}
_FRAGMENT_NAMES = {
    "*[H]": "hydrogen", "*F": "fluoro", "*Cl": "chloro", "*Br": "bromo",
    "*I": "iodo", "*C": "methyl", "*CC": "ethyl", "*CCC": "propyl",
    "*C(C)C": "isopropyl", "*O": "hydroxy", "*OC": "methoxy", "*OCC": "ethoxy",
    "*C#N": "cyano", "*C(F)(F)F": "trifluoromethyl", "*N": "amino",
    "*c1ccccc1": "phenyl", "*c1ccccn1": "pyridin-2-yl",
    "*c1cccnc1": "pyridin-3-yl", "*c1ccncc1": "pyridin-4-yl",
    "*Cc1ccccc1": "benzyl", "*C1CC1": "cyclopropyl", "*C1CCCCC1": "cyclohexyl",
    "*C*": "methylene", "*CC*": "ethylene", "*O*": "oxygen", "*N*": "NH",
}


def display_symbol(symbol):
    return symbol.translate(SUPERSCRIPT)


def variable_keys(family):
    presentation = family["presentation"]
    return sorted(presentation, key=lambda key: KINDS[presentation[key]["kind"]][1])


def definitions(family, compiled):
    output = []
    nested = {group["fixed"]: group for group in family.get("nested_groups", [])}
    successor = {group["group"]: group["fixed"] for group in nested.values()}
    for key in variable_keys(family):
        descriptor = family["presentation"][key]
        symbol = display_symbol(descriptor["symbol"])
        structures = []
        values = compiled["domains"][key]
        library = family.get("library_alternatives", {}).get(key, {})
        observed = family.get("edited_domains", {}).get(key) or {
            row[key] for row in family["allowed_rows"].values()
        }
        choices = sorted(set(observed) | library.keys())
        names = {}
        for index, value in enumerate(choices, start=1):
            if key in nested:
                group = nested[key]
                child = successor.get(group["child"], group["child"])
                label = f"group {symbol}-{index}"
                if value in values:
                    structures.append({
                        "label": label, "smiles": value,
                        "attachment_labels": {str(group["port"]): family["presentation"][child]["symbol"]},
                    })
                names[value] = label
                continue
            label = descriptor.get("labels", {}).get(value) or library.get(value, {}).get("label")
            if label is None:
                molecule = parse_fragment(value)
                for atom in molecule.GetAtoms():
                    atom.SetAtomMapNum(0)
                label = _FRAGMENT_NAMES.get(Chem.MolToSmiles(molecule))
            if label is None or label in names.values():
                label = f"group {symbol}-{index}"
                if value in values:
                    structures.append({"label": label, "smiles": value})
            names[value] = label
        domain = [names[value] for value in values]
        port_count = len(fragment_ports(parse_fragment(values[0]))) if values and not descriptor.get("graph_site") else 0
        attachment = {
            "atom": "At the labelled atom position",
            "bond": "At the labelled bond position",
            "position": f"The group {descriptor.get('branch', '')} attaches at the labelled positions",
            "nested": "At the labelled bond shown. An asterisk marks the parent attachment",
            "repeat": "Number of consecutive methylene units between the two bonds shown. A value of 0 specifies a direct bond",
        }.get(descriptor["kind"], "At the labelled bond shown" if port_count == 1 else
              "At the matching numbered bonds shown in the formula and group structures")
        notes = []
        if library and values:
            from patent_app.rgroup_library import finite_class, finite_class_sentence

            if classification := finite_class(values):
                notes.append(finite_class_sentence(classification))
        if any(key == entry["child"] or key.startswith(entry["child"] + "_")
               for entry in family.get("nested_groups", [])):
            notes.append("This variable is defined at the labelled position in a nested group drawing.")
        output.append({"symbol": symbol, "kind": descriptor["kind"], "attachment": attachment,
                       "domain": domain, "constraints": notes, "structures": structures})
    return output


def combination_table(family, compiled, dictionary):
    if len(compiled["allowed"]) == compiled["nominal"] or not dictionary:
        return None
    keys = variable_keys(family)
    indices = [compiled["keys"].index(key) for key in keys]
    labels = [dict(zip(compiled["domains"][key], entry["domain"], strict=True))
              for key, entry in zip(keys, dictionary, strict=True)]
    combinations = sorted({tuple(label[row[index]] for index, label in zip(indices, labels, strict=True))
                           for row in compiled["allowed"]})
    return {"symbols": [item["symbol"] for item in dictionary],
            "rows": [list(row) for row in combinations]}


def wherein(item):
    values = item["domain"]
    if item["kind"] == "repeat":
        values = sorted(values, key=int)
    alternatives = (", ".join(values[:-1]) + (" or " if len(values) == 2 else ", or ") + values[-1]
                    if len(values) > 1 else values[0] if values else "undefined")
    prefix = "Ring " if item["kind"] == "ring" else ""
    line = f"{prefix}{item['symbol']} is {alternatives}."
    if item["kind"] in {"position", "nested"}:
        line += f" {item['attachment']}."
    if item["kind"] == "repeat" and "0" in values:
        line += " A value of 0 specifies a direct bond."
    if item["attachment"].startswith("At the matching numbered"):
        line += " The numbered attachment bonds correspond to the numbered bonds shown in Formula (I)."
    return " ".join([line, *item["constraints"]])


def _draw_label(symbol):
    letters = symbol.rstrip("0123456789")
    return letters if letters == symbol else f"{letters}<sup>{symbol[len(letters):]}</sup>"


def _mark_variable_aromatic_rings(molecule):
    # The Kekulé form of one source row can be misleading at a variable ring
    # atom. Show the shared aromatic bonds as delocalized across that ring.
    pending = [atom.GetIdx() for atom in molecule.GetAtoms() if atom.HasProp("markushVariableAtom")]
    visited = set(pending)
    marked = False
    while pending:
        index = pending.pop()
        for bond in molecule.GetAtomWithIdx(index).GetBonds():
            if not bond.GetIsAromatic() or not bond.IsInRing():
                continue
            bond.SetBoolProp("markushAromaticBond", True)
            marked = True
            neighbor = bond.GetOtherAtomIdx(index)
            if neighbor not in visited:
                visited.add(neighbor)
                pending.append(neighbor)
    return marked


def _explicit_svg_dashes(svg):
    # The SVG importer used by Word export ignores stroke-dasharray. Emit
    # the same dashes as segments for RDKit's straight aromatic bond strokes.
    pattern = (
        r"( d=')M ([-\d.]+),([-\d.]+) L ([-\d.]+),([-\d.]+)"
        r"(' style='[^']*);stroke-dasharray:([\d.]+),([\d.]+)'"
    )

    def replace(match):
        x, y, end_x, end_y = map(float, match.group(2, 3, 4, 5))
        dash, gap = map(float, match.group(7, 8))
        length = hypot(end_x - x, end_y - y)
        if not length or not dash or not gap:
            return match.group()
        dx, dy = (end_x - x) / length, (end_y - y) / length
        segments = []
        start = 0.0
        while start < length:
            stop = min(start + dash, length)
            segments.append(f"M {x + start * dx:.3f},{y + start * dy:.3f} "
                            f"L {x + stop * dx:.3f},{y + stop * dy:.3f}")
            start += dash + gap
        return match[1] + " ".join(segments) + match[6] + "'"

    return re.sub(pattern, replace, svg)


def formula_molecule(family, compiled):
    """A drawing graph with one labelled placeholder per chemical variable."""
    molecule = parse_fragment(compiled["core"])
    virtual = graph_variable_keys(family)
    nested = {group["group"]: group["fixed"] for group in family.get("nested_groups", [])}
    hidden = {nested.get(group["child"], group["child"]) for group in family.get("nested_groups", [])}
    parts = [molecule]
    for part, indices, template in drawing_parts(family):
        for key, spec in template["sites"].items():
            symbol = family["presentation"][key]["symbol"]
            if spec["kind"] == "atom":
                site = part.GetAtomWithIdx(indices[spec["at"]])
                site.SetProp("atomLabel", _draw_label(symbol))
                site.SetBoolProp("markushVariableAtom", True)
            elif spec["kind"] == "bond":
                first, second = spec["at"].split(":")
                bond = part.GetBondBetweenAtoms(indices[first], indices[second])
                bond.SetProp("bondNote", display_symbol(symbol))
                bond.SetBoolProp("markushVariableBond", True)
            else:
                for site, number in spec["numbers"].items():
                    part.GetAtomWithIdx(indices[site]).SetProp("atomNote", f"{display_symbol(symbol)}:{number}")
        parts.append(part)
    for key in compiled["keys"]:
        if key in virtual or key in hidden:
            continue
        descriptor = family["presentation"].get(key)
        if not descriptor:
            parts.append(parse_fragment(compiled["domains"][key][0]))
            continue
        symbol, kind = descriptor["symbol"], descriptor["kind"]
        if kind == "atom":
            template = descriptor["template"]
            reference = next(iter(template["rows"].values()))
            part, indices = atom_template_molecule(template, reference)
            site = part.GetAtomWithIdx(indices[int(descriptor["position"])])
            site.SetProp("atomLabel", _draw_label(symbol))
            site.SetBoolProp("markushVariableAtom", True)
        else:
            first_row = next(iter(family["allowed_rows"].values()))
            fragment = parse_fragment((family.get("edited_domains", {}).get(key) or [first_row.get(key)])[0])
            ports = [port for port in fragment_ports(fragment) if kind != "nested" or port != descriptor["port"]]
            editable = Chem.RWMol()
            center = editable.AddAtom(Chem.Atom(0))
            bonds = {atom.GetAtomMapNum(): atom.GetBonds()[0].GetBondType()
                     for atom in fragment.GetAtoms() if not atom.GetAtomicNum()}
            for port in ports:
                dummy = Chem.Atom(0)
                dummy.SetAtomMapNum(port)
                editable.AddBond(center, editable.AddAtom(dummy), bonds[port])
            part = editable.GetMol()
            site = part.GetAtomWithIdx(center)
            label = _draw_label(symbol)
            if kind == "repeat":
                label = f"(CH<sub>2</sub>)<sub>{symbol}</sub>"
            if kind == "ring":
                label = " "
                site.SetProp("markushRing", _draw_label(symbol))
            site.SetProp("atomLabel", label)
            if len(ports) > 1 and kind != "repeat":
                site.SetProp("markushPorts", ",".join(map(str, ports)))
        parts.append(part)
    for part in parts:
        for atom in part.GetAtoms():
            port = atom.GetAtomMapNum()
            if not port:
                continue
            anchor = atom.GetNeighbors()[0]
            anchor.SetBoolProp(f"markushPort{port}", True)
        if part is not molecule:
            molecule = Chem.CombineMols(molecule, part)
    molecule = Chem.molzip(molecule)
    Chem.SanitizeMol(molecule)
    for atom in molecule.GetAtoms():
        if not atom.HasProp("markushPorts"):
            continue
        for port in atom.GetProp("markushPorts").split(","):
            for neighbor in atom.GetNeighbors():
                if neighbor.HasProp(f"markushPort{port}"):
                    bond = molecule.GetBondBetweenAtoms(atom.GetIdx(), neighbor.GetIdx())
                    existing = bond.GetProp("bondNote") if bond.HasProp("bondNote") else ""
                    if port not in existing.split("/"):
                        bond.SetProp("bondNote", f"{existing}/{port}" if existing else port)
    depict(molecule)
    # Assign drawable bond orders on the real graph, before hiding a branch
    # or changing the style of a variable bond in an aromatic ring.
    omitted = [atom.GetIdx() for atom in molecule.GetAtoms() if atom.HasProp("markushVariableBranch")]
    variable_aromatic_rings = _mark_variable_aromatic_rings(molecule)
    if omitted or variable_aromatic_rings or any(bond.HasProp("markushVariableBond") for bond in molecule.GetBonds()):
        Chem.Kekulize(molecule, clearAromaticFlags=False)
        molecule.SetBoolProp("markushBondOrdersPrepared", True)
    if omitted:
        editable = Chem.RWMol(molecule)
        for index in reversed(omitted):
            editable.RemoveAtom(index)
        molecule = editable.GetMol()
        molecule.UpdatePropertyCache(strict=False)
        Chem.GetSymmSSSR(molecule)
    for bond in molecule.GetBonds():
        if bond.HasProp("markushVariableBond"):
            bond.SetBondType(Chem.BondType.UNSPECIFIED)
            bond.SetIsAromatic(False)
        elif bond.HasProp("markushAromaticBond"):
            bond.SetBondType(Chem.BondType.AROMATIC)
    return molecule


def render_formula(family, compiled, *, svg=True):
    molecule = formula_molecule(family, compiled)
    width, height = (760, 330) if svg else (1520, 660)
    drawer_type = rdMolDraw2D.MolDraw2DSVG if svg else rdMolDraw2D.MolDraw2DCairo
    drawer = drawer_type(width, height)
    options = drawer.drawOptions()
    options.useBWAtomPalette()
    options.setAnnotationColour((0, 0, 0))
    options.padding = 0.12
    options.fixedBondLength = 44 if svg else 88
    options.minFontSize = 16 if svg else 32
    options.maxFontSize = 29 if svg else 58
    options.bondLineWidth = 2 if svg else 4
    if molecule.HasProp("markushBondOrdersPrepared"):
        molecule = rdMolDraw2D.PrepareMolForDrawing(molecule, kekulize=False)
        options.prepareMolsBeforeDrawing = False
    drawer.DrawMolecule(molecule)
    for atom in molecule.GetAtoms():
        if atom.HasProp("markushRing"):
            center = drawer.GetDrawCoords(atom.GetIdx())
            radius = drawer.FontSize() * 0.72
            corners = (Point2D(center.x - radius, center.y - radius),
                       Point2D(center.x + radius, center.y + radius))
            drawer.SetColour((1, 1, 1))
            drawer.SetFillPolys(True)
            drawer.DrawEllipse(*corners, rawCoords=True)
            drawer.SetColour((0, 0, 0))
            drawer.SetFillPolys(False)
            drawer.DrawEllipse(*corners, rawCoords=True)
            drawer.DrawString(atom.GetProp("markushRing"), center, 0, True)
    drawer.FinishDrawing()
    image = drawer.GetDrawingText()
    return _explicit_svg_dashes(image) if svg else image


def render_alternatives(structures, *, svg=True, source_drawings=None):
    fragments = []
    for structure in structures:
        source = (source_drawings or {}).get(structure["smiles"])
        if source is None:
            molecule = parse_fragment(structure["smiles"])
            depict(molecule, orient_ports=True)
        else:
            molecule = Chem.Mol(source)
        single_port = len(fragment_ports(molecule)) == 1
        for atom in molecule.GetAtoms():
            if not atom.GetAtomicNum():
                mapped = structure.get("attachment_labels", {})
                variable = mapped.get(str(atom.GetAtomMapNum()))
                if variable:
                    label = _draw_label(variable)
                elif single_port or mapped:
                    label = "*"
                else:
                    label = f"*<sup>{atom.GetAtomMapNum()}</sup>"
                atom.SetProp("atomLabel", label)
                atom.SetAtomMapNum(0)
        fragments.append(molecule)
    # RDKit's grid legends take plain strings. Use ordinary digits there.
    legends = [structure["label"].translate(str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789"))
               for structure in structures]
    options = rdMolDraw2D.MolDrawOptions()
    options.useBWAtomPalette()
    options.legendFontSize = 19
    return Draw.MolsToGridImage(fragments, legends=legends, useSVG=svg, returnPNG=not svg,
                                molsPerRow=3, subImgSize=(240, 145), drawOptions=options)



def verify_formula_display(family, compiled):
    """Check that every operative variable has a unique definition and a drawing site."""
    molecule = formula_molecule(family, compiled)
    labels = set()
    for atom in molecule.GetAtoms():
        if atom.GetAtomMapNum():
            raise ValueError("The formula drawing contains an unresolved attachment port")
        for prop in ("atomLabel", "markushRing", "atomNote"):
            if atom.HasProp(prop):
                labels.add(atom.GetProp(prop).split(":")[0])
    labels.update(bond.GetProp("bondNote") for bond in molecule.GetBonds() if bond.HasProp("bondNote"))
    dictionary = definitions(family, compiled)
    for item in dictionary:
        for structure in item["structures"]:
            mapped = structure.get("attachment_labels", {})
            if mapped and not set(mapped) <= {str(port) for port in fragment_ports(parse_fragment(structure["smiles"]))}:
                raise ValueError("A nested variable has no attachment port in its drawing")
            labels.update(mapped.values())
    for key, definition in zip(variable_keys(family), dictionary, strict=True):
        symbol = family["presentation"][key]["symbol"]
        drawn = labels.intersection({symbol, _draw_label(symbol), definition["symbol"],
                                     f"(CH<sub>2</sub>)<sub>{symbol}</sub>"})
        domain = definition["domain"]
        if not drawn or not domain or len(set(domain)) != len(compiled["domains"][key]):
            raise ValueError(f"The drawing and definition of {definition['symbol']} disagree")
