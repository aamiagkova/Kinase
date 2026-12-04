"""Finite patent scope compilation; does not modify discovery or source records."""
import hashlib
import itertools
import json
import math
import re

from rdkit import Chem
from rdkit.Chem import Draw

from patent_app.markush_decomposition import common_prefix
from patent_app.markush_graph import has_ring_carbon_nitrogen_site, materialize, propose_graph_variables

LIMIT = 20000

def parse_fragment(text):
    params = Chem.SmilesParserParams()
    params.removeHs = False
    params.parseName = False
    params.allowCXSMILES = False
    return Chem.MolFromSmiles(text, params)


def canonical(smiles):
    if "|" in smiles or any(ch.isspace() for ch in smiles):
        raise ValueError("Unsupported extended SMILES; cannot certify stereo")
    molecule = parse_fragment(smiles)
    if molecule is None:
        raise ValueError("Invalid SMILES")
    return Chem.MolToSmiles(Chem.RemoveHs(molecule), isomericSmiles=True)


def fragment_ports(molecule):
    return tuple(sorted(
        atom.GetAtomMapNum() for atom in molecule.GetAtoms() if not atom.GetAtomicNum()
    ))


def zip_fragments(core, values):
    # A pair of mapped dummies denotes a direct single bond. Collapse the
    # corresponding ports before molzip, which cannot zip this linker reliably.
    parts = [core]
    direct_bonds = []
    for value in values:
        match = re.fullmatch(r"\[\*:(\d+)\]-?\[\*:(\d+)\]", value)
        if match:
            direct_bonds.append(tuple(map(int, match.groups())))
        else:
            parts.append(value)
    molecule = parse_fragment(".".join(parts))
    if molecule is None:
        raise ValueError("Invalid fragments")
    for first, second in direct_bonds:
        atoms = [atom for atom in molecule.GetAtoms() if atom.GetAtomMapNum() in {first, second}]
        if (len(atoms) != 2 or {atom.GetAtomMapNum() for atom in atoms} != {first, second}
                or any(atom.GetAtomicNum() or atom.GetDegree() != 1
                       or atom.GetBonds()[0].GetBondType() != Chem.BondType.SINGLE for atom in atoms)):
            raise ValueError("A direct linker requires two distinct single-bond attachments")
        atoms[1].SetAtomMapNum(atoms[0].GetAtomMapNum())
    molecule = Chem.molzip(molecule)
    Chem.SanitizeMol(molecule)
    return molecule


def join(core, values):
    molecule = zip_fragments(core, values)
    if (any(not atom.GetAtomicNum() or atom.GetAtomMapNum() for atom in molecule.GetAtoms())
            or len(Chem.GetMolFrags(molecule)) != 1):
        raise ValueError("Unresolved attachment")
    return Chem.MolToSmiles(Chem.RemoveHs(molecule), isomericSmiles=True)


def compile_family(family, records, options=None, observed_only=False, *, studio=False):
    core, rows = family["core"], family["allowed_rows"]
    if not rows:
        raise ValueError("The selected family has no source rows")
    keys = sorted(next(iter(rows.values())))
    edited_domains = family.get("edited_domains", {}) if studio else {}
    library_domains = family.get("library_alternatives", {}) if studio else {}
    texts = [core, *(v for row in rows.values() for v in row.values()),
             *(v for values in edited_domains.values() for v in values),
             *(v for alternatives in library_domains.values() for v in alternatives)]
    if any(not re.fullmatch(r"[A-Za-z0-9@+*()=.#\[\]:/\\%-]+", value) for value in texts):
        raise ValueError("Unsupported fragment notation")
    registry = {record["id"]: canonical(record["smiles"]) for record in records}
    if len(registry) != len(records):
        raise ValueError("Duplicate IDs")
    domains = {key: sorted({row[key] for row in rows.values()}) for key in keys}
    domains.update({key: sorted(set(values)) for key, values in edited_domains.items()})
    for key, alternatives in library_domains.items():
        domains[key] = sorted(set(domains[key]) | alternatives.keys())
    rules = family.get("forbidden_combinations", []) if studio else []
    if any(not rule or any(key not in domains or value not in domains[key] for key, value in rule.items())
           for rule in rules):
        raise ValueError("A joint constraint references an undefined alternative")
    if studio:
        keys = sorted(domains)
    selected = domains if options is None else options
    if set(selected) != set(keys) or any(not set(selected[key]) <= set(domains[key]) for key in keys):
        raise ValueError("Select alternatives from the defined fragment domains")
    if not studio and any(not selected[key] for key in keys):
        raise ValueError("Select nonempty observed fragment domains")
    selected = {key: sorted(set(selected[key])) for key in keys}
    count = math.prod(len(selected[key]) for key in keys)
    if count > LIMIT and not (studio and observed_only):
        raise ValueError(f"Enumeration exceeds {LIMIT:,}; narrow the domains or restrict to observed combinations")

    graphs_model = family.get("graph_templates") if studio else None

    def reconstruct(values):
        fragments = materialize(family, dict(zip(keys, values, strict=True))) if graphs_model else values
        return join(core, fragments)

    observed = set()
    source_graphs = set(registry.values())
    for identifier, row in rows.items():
        if identifier not in registry or set(row) != set(keys) - set(edited_domains):
            raise ValueError("Source identity or stereochemistry mismatch")
        if studio and family.get("edited"):
            continue
        values = tuple(row[key] for key in keys)
        if reconstruct(values) != registry[identifier]:
            raise ValueError("Source identity or stereochemistry mismatch")
        observed.add(values)

    # Edited models require graph matching against the source registry with
    # the newly supplied domains, including when an R group was added.
    if studio and family.get("edited") and count > LIMIT:
        raise ValueError(f"Enumeration exceeds {LIMIT:,}; narrow the edited domains")

    combinations = (
        sorted(values for values in observed
               if all(value in selected[key] for key, value in zip(keys, values, strict=True)))
        if observed_only and not (studio and family.get("edited"))
        else itertools.product(*(selected[key] for key in keys))
    )
    graphs, allowed, invalid = set(), [], 0
    unobserved = 0
    slots = {key: index for index, key in enumerate(keys)}
    excluded = 0
    for values in combinations:
        if any(all(values[slots[key]] == value for key, value in rule.items()) for rule in rules):
            excluded += 1
            continue
        try:
            graph = reconstruct(values)
        except (ValueError, RuntimeError):
            invalid += 1
            continue
        if studio and family.get("edited") and graph in source_graphs:
            observed.add(values)
        if observed_only and values not in observed:
            continue
        graphs.add(graph)
        allowed.append(list(values))
        unobserved += values not in observed
    covered = [record["id"] for record in records if registry[record["id"]] in graphs]
    if not covered and not studio:
        raise ValueError("No source compounds covered")
    compiled = dict(
        core=core, keys=keys, domains=selected, observed_only=observed_only, allowed=allowed,
        covered=covered, hypothetical=sorted(graphs - source_graphs), graphs=sorted(graphs),
        nominal=count, invalid=invalid, observed_rows=len(observed),
        source_fingerprint=hashlib.sha256(json.dumps(records, sort_keys=True).encode()).hexdigest(),
    )
    if studio:
        compiled["unobserved_combinations"] = unobserved
        if rules:
            compiled["constraint_exclusions"] = excluded
    return compiled

def symbols(c):
    result={}; ring=0; other=0
    for k in c['keys']:
        if all(any(a.IsInRing() for a in Chem.MolFromSmiles(v).GetAtoms()) for v in c['domains'][k]):
            ring+=1; result[k]=f'A{ring}'
        else:
            other+=1; result[k]=f'R{other}'
    return result

def formula_molecule(c):
    # Drawing-only graph: fixed fragments are real atoms; variable blocks are
    # labelled pseudoatoms. The exact chemical model remains the port graph.
    parts=[c['core']]; labels=symbols(c)
    for i,k in enumerate(c['keys'],1):
        values=c['domains'][k]
        if len(values)==1:
            parts.append(values[0]); continue
        ports=sorted({a.GetAtomMapNum() for a in Chem.MolFromSmiles(values[0]).GetAtoms() if a.GetAtomicNum()==0})
        if not ports: raise ValueError('Missing attachment')
        parts.append(f'[{100+i}*]'+''.join(f'([*:{p}])' for p in ports))
    parser=Chem.SmilesParserParams(); parser.removeHs=False
    m=Chem.molzip(Chem.MolFromSmiles('.'.join(parts),parser))
    Chem.SanitizeMol(m)
    for a in m.GetAtoms():
        if a.GetAtomicNum()==0 and a.GetIsotope()>=101:
            k=c['keys'][a.GetIsotope()-101]; a.SetIsotope(0); a.SetProp('atomLabel',labels[k])
    return m

def definitions(c):
    labels=symbols(c)
    return [{'symbol':labels[k], 'attachment':'Join matching numbered attachment ports in the scaffold and fragments',
             'domain':c['domains'][k], 'constraints':['Fixed fragment drawn explicitly.'] if len(c['domains'][k])==1 else []} for k in c['keys']]

def readable(fragment):
    import re
    names={'F':'fluoro','Cl':'chloro','Br':'bromo','I':'iodo','C':'methyl','CC':'ethyl','CO':'methoxy','O':'hydroxy','[H]':'hydrogen'}
    m=Chem.MolFromSmiles(fragment)
    if m is None: return fragment
    ports=[a for a in m.GetAtoms() if a.GetAtomicNum()==0]
    if len(ports)==1:
        plain=re.sub(r'\[\*:\d+\]','',fragment)
        if plain in names: return names[plain]+' ('+fragment+')'
    return fragment

def constraints(c):
    if not c['observed_only'] and not c['invalid']: return []
    return ['Allowed ordered fragment tuples ('+', '.join(symbols(c)[k] for k in c['keys'])+'): '+json.dumps(c['allowed'],separators=(',',':'))]

def candidate(c, identifier, asset, records, sources):
    return dict(id=identifier, asset_id=asset, scaffold_smarts=c['core'], variable_dictionary=definitions(c),
                joint_constraints=constraints(c), coverage=[dict(compound_id=r['id'],membership='verified_in' if r['id'] in c['covered'] else 'verified_out',basis='Exact finite isomeric graph enumeration') for r in records],
                additional_combinations=['Hypothetical only; not reported synthesised or tested: '+v for v in c['hypothetical']],status='approved',sources=sources)

def approve(directory, family, compiled):
    from patent_app.markush import records_from_dossier
    from patent_app.storage import _write_json
    from patent_app.config import SCHEMA_PATH
    from jsonschema import Draft202012Validator
    d=json.loads((directory/'dossier.json').read_text()); records=records_from_dossier(d)
    fresh=compile_family(family,records,compiled['domains'],compiled['observed_only'])
    if fresh!=compiled: raise ValueError('Dossier or formula changed; regenerate')
    token=hashlib.sha256(json.dumps(fresh,sort_keys=True).encode()).hexdigest()[:24]
    ident='F_COMPILED_'+token; asset='IMG_COMPILED_'+token
    folder=directory/'analysis'/'markush'/'approved'; folder.mkdir(parents=True,exist_ok=True)
    path=folder/(asset+'.png'); Draw.MolToFile(formula_molecule(fresh),str(path),size=(900,500))
    sources=[s for r in d['compound_registry'] if r['id'] in fresh['covered'] for s in r['sources']]
    entry=candidate(fresh,ident,asset,records,sources)
    d['markush_candidates']=[r for r in d['markush_candidates'] if r['id']!=ident]+[entry]
    d['structure_assets']=[r for r in d['structure_assets'] if r['id']!=asset]+[dict(id=asset,kind='formula',path=str(path.relative_to(directory)),format='png',subject_ids=fresh['covered'],verification='machine_generated',sources=sources)]
    d['approved_scope'].update(selected_formula_id=ident,status='approved',approved_species_ids=[],claim_categories=['compound'],sources=sources)
    d['dossier_version']='markush-'+hashlib.sha256(json.dumps(d,sort_keys=True).encode()).hexdigest()[:24]
    Draft202012Validator(json.loads(SCHEMA_PATH.read_text())).validate(d)
    _write_json(folder/(ident+'.json'),{'family':family,'compiled':fresh})
    _write_json(directory/'dossier.json',d)
    return ident

def factor_family(family, records, *, studio=False):
    """Split a two-port bridge into ordered ring/linker blocks when every row
    has the same topology of blocks. Accept only exact round-trip reconstruction.
    No discovery search is changed; failure returns the original family.
    """
    rows=family['allowed_rows']; core=family['core']; keys=list(next(iter(rows.values())))
    next_port=1+max((a.GetAtomMapNum() for a in Chem.MolFromSmiles(core).GetAtoms()),default=0)
    new_rows={i:dict(r) for i,r in rows.items()}
    for key in keys:
        split={}
        for ident,row in rows.items():
            m=Chem.MolFromSmiles(row[key]); ports=sorted((a.GetAtomMapNum(),a.GetIdx()) for a in m.GetAtoms() if a.GetAtomicNum()==0)
            if len(ports)!=2 or len(Chem.GetMolFrags(m))!=1: break
            path=Chem.GetShortestPath(m,ports[0][1],ports[1][1]); cuts=[]
            for a,b in zip(path,path[1:]):
                bond=m.GetBondBetweenAtoms(a,b); aa=m.GetAtomWithIdx(a); bb=m.GetAtomWithIdx(b)
                if aa.GetAtomicNum() and bb.GetAtomicNum() and not bond.IsInRing() and bond.GetBondType()==Chem.BondType.SINGLE and (aa.IsInRing() or bb.IsInRing()):
                    cuts.append(bond.GetIdx())
            if not cuts: break
            labels=[(next_port+j,next_port+j) for j in range(len(cuts))]
            frag=Chem.FragmentOnBonds(m,cuts,dummyLabels=labels)
            for a in frag.GetAtoms():
                if a.GetAtomicNum()==0 and a.GetIsotope(): a.SetAtomMapNum(a.GetIsotope()); a.SetIsotope(0)
            parts=Chem.GetMolFrags(frag,asMols=True)
            by_port={}
            for part in parts:
                signature=tuple(sorted(a.GetAtomMapNum() for a in part.GetAtoms() if a.GetAtomicNum()==0))
                by_port[signature]=Chem.MolToSmiles(part,isomericSmiles=True)
            split[ident]=by_port
        if len(split)!=len(rows): continue
        signatures=sorted(next(iter(split.values())))
        if any(sorted(x)!=signatures for x in split.values()): continue
        for ident,parts in split.items():
            del new_rows[ident][key]
            for j,sig in enumerate(signatures): new_rows[ident][f'{key}_block{j+1}']=parts[sig]
        next_port+=len(signatures)-1
    proposed={**family,'allowed_rows':new_rows}
    try:
        compile_family(proposed, records, observed_only=studio, studio=studio)
        return proposed
    except (ValueError,RuntimeError): return family

def formula_docx(c):
    """Standalone formula block, independent of prompts and draft sections."""
    import io
    from docx import Document
    from docx.shared import Inches
    doc=Document(); doc.add_heading('Formula (I)',0)
    image=io.BytesIO(); Draw.MolToImage(formula_molecule(c),size=(1000,500)).save(image,format='PNG'); image.seek(0)
    doc.add_picture(image,width=Inches(6))
    doc.add_paragraph('wherein, matching numbered ports in the scaffold and fragment definitions are joined;')
    doc.add_paragraph('Exact scaffold: '+c['core'])
    for item in definitions(c):
        doc.add_paragraph(item['symbol']+' is selected from:')
        for v in item['domain']:
            doc.add_paragraph(readable(v))
        for text in item['constraints']: doc.add_paragraph(text)
        for offset in range(0,len(item['domain']),6):
            batch=item['domain'][offset:offset+6]
            pic=Draw.MolsToGridImage([Chem.MolFromSmiles(v) for v in batch],molsPerRow=3,subImgSize=(240,180))
            stream=io.BytesIO(); pic.save(stream,format='PNG'); stream.seek(0); doc.add_picture(stream,width=Inches(6))
    for text in constraints(c): doc.add_paragraph(text)
    doc.add_paragraph(f"Computed distinct structures: {len(c['graphs'])}; additional hypothetical structures: {len(c['hypothetical'])}. Enumeration does not establish synthesis or activity.")
    output=io.BytesIO(); doc.save(output); return output.getvalue()


def terminal_ring_parts(value, ring_port):
    """Separate a ring system from a single, unbranched methylene connection."""
    molecule = parse_fragment(value)
    if molecule is None or len(Chem.GetMolFrags(molecule)) != 1:
        return None
    ports = fragment_ports(molecule)
    if len(ports) != 1 or not ports[0]:
        return None
    dummy = next(atom for atom in molecule.GetAtoms() if not atom.GetAtomicNum())
    if dummy.GetDegree() != 1:
        return None
    ring_indices = {atom.GetIdx() for atom in molecule.GetAtoms() if atom.IsInRing()}
    if not ring_indices:
        return None
    previous, current = dummy, dummy.GetNeighbors()[0]
    length = 0
    while not current.IsInRing():
        bond = molecule.GetBondBetweenAtoms(previous.GetIdx(), current.GetIdx())
        if (current.GetAtomicNum() != 6 or current.GetDegree() != 2
                or current.GetTotalNumHs() != 2 or current.GetIsotope()
                or current.GetFormalCharge() or current.GetNumRadicalElectrons()
                or bond.GetBondType() != Chem.BondType.SINGLE):
            return None
        length += 1
        previous, current = current, next(atom for atom in current.GetNeighbors() if atom.GetIdx() != previous.GetIdx())
    bond = molecule.GetBondBetweenAtoms(previous.GetIdx(), current.GetIdx())
    if (bond.GetBondType() != Chem.BondType.SINGLE
            or len(ring_indices) + length + 1 != molecule.GetNumAtoms()
            or any(b.GetBeginAtomIdx() in ring_indices and b.GetEndAtomIdx() in ring_indices
                   and not b.IsInRing() for b in molecule.GetBonds())):
        return None
    editable = Chem.RWMol(molecule)
    attachment = editable.AddAtom(Chem.Atom(0))
    editable.GetAtomWithIdx(attachment).SetAtomMapNum(ring_port)
    editable.AddBond(current.GetIdx(), attachment, Chem.BondType.SINGLE)
    for atom in sorted(set(range(molecule.GetNumAtoms())) - ring_indices, reverse=True):
        editable.RemoveAtom(atom)
    ring = editable.GetMol()
    Chem.SanitizeMol(ring)
    return length, ports[0], Chem.MolToSmiles(ring, isomericSmiles=True)


def atom_template_molecule(template, state):
    editable = Chem.RWMol()
    indices = {}
    for position, port in template["ports"].items():
        element, charge, isotope, aromatic, hydrogens, radicals = state[position]
        atom = Chem.Atom(element)
        atom.SetFormalCharge(charge)
        atom.SetIsotope(isotope)
        atom.SetIsAromatic(aromatic)
        atom.SetNoImplicit(True)
        atom.SetNumExplicitHs(hydrogens)
        atom.SetNumRadicalElectrons(radicals)
        atom.SetAtomMapNum(port)
        indices[int(position)] = editable.AddAtom(atom)
    for first, second, bond in template["edges"]:
        editable.AddBond(indices[first], indices[second], getattr(Chem.BondType, bond))
    molecule = editable.GetMol()
    Chem.SanitizeMol(molecule)
    return molecule, indices


def aligned_atom_site(values, alignment):
    if not alignment or alignment.get("status") != "verified":
        return None
    for fragment_template in alignment.get("fragment_templates", []):
        for column in fragment_template.get("atom_columns", []):
            for template in column.get("templates", []):
                positions = template["variable_positions"]
                if len(positions) != 1 or set(values) != set(template["rows"]):
                    continue
                position = str(positions[0])
                alternatives = {}
                for value, state in template["rows"].items():
                    atom = tuple(state[position])
                    if atom not in {(6, 0, 0, True, 1, 0), (7, 0, 0, True, 0, 0)}:
                        break
                    molecule, _ = atom_template_molecule(template, state)
                    if Chem.MolToSmiles(molecule) != Chem.MolToSmiles(parse_fragment(value)):
                        break
                    alternatives[value] = "CH" if atom[0] == 6 else "N"
                else:
                    if set(alternatives.values()) == {"CH", "N"}:
                        return {"kind": "atom", "position": position, "labels": alternatives,
                                "template": {key: template[key] for key in ("ports", "edges", "rows")}}
    return None


def fragment_kind(molecule):
    heavy = [atom for atom in molecule.GetAtoms() if atom.GetAtomicNum() > 1]
    if (heavy and all(atom.IsInRing() for atom in heavy)
            and all(bond.IsInRing() for bond in molecule.GetBonds()
                    if min(bond.GetBeginAtom().GetAtomicNum(), bond.GetEndAtom().GetAtomicNum()) > 1)):
        return "ring"
    if (len(fragment_ports(molecule)) == 2 and len(Chem.GetMolFrags(molecule)) == 1
            and all(not atom.IsInRing() for atom in heavy)):
        return "linker"
    return "substituent"


def prepare_family(family, records, alignment=None, *, decompose=True):
    """Compile an exact presentation model from the existing aligned family."""
    if not family.get("allowed_rows"):
        raise ValueError("The selected family has no source rows")
    base = factor_family(family, records, studio=True)
    rows = base["allowed_rows"]
    labels = {}
    separated_rings = set()
    next_port = max(
        fragment_ports(parse_fragment(base["core"]))
        + tuple(port for row in rows.values() for value in row.values()
                for port in fragment_ports(parse_fragment(value))), default=0
    ) + 1
    for key in next(iter(rows.values())):
        values = {row[key] for row in rows.values()}
        try:
            parts = {value: terminal_ring_parts(value, next_port) for value in values}
        except (ValueError, RuntimeError):
            continue
        if not all(parts.values()) or len({part[0] for part in parts.values()}) < 2:
            continue
        if len({part[1] for part in parts.values()}) != 1:
            continue
        ring_key, length_key = f"{key}_ring", f"{key}_repeat"
        updated = {}
        lengths = {}
        for identifier, row in rows.items():
            count, port, ring = parts[row[key]]
            linker = f"[*:{port}]" + "C" * count + f"[*:{next_port}]"
            updated[identifier] = {k: v for k, v in row.items() if k != key}
            updated[identifier].update({ring_key: ring, length_key: linker})
            lengths[linker] = str(count)
        proposed = {**base, "allowed_rows": updated}
        try:
            compile_family(proposed, records, observed_only=True, studio=True)
        except (ValueError, RuntimeError):
            continue
        base, rows = proposed, updated
        labels[length_key] = {"kind": "repeat", "labels": lengths}
        separated_rings.add(ring_key)
        next_port += 1

    nested_groups = []
    ring_proposals = {}
    if decompose:
        frontier = [key for key in sorted(next(iter(rows.values())))
                    if key not in labels and key not in separated_rings]
        for _ in range(3):
            children = []
            for key in frontier:
                values = sorted({row[key] for row in rows.values()})
                if len(values) < 2:
                    continue
                molecules = {value: parse_fragment(value) for value in values}
                try:
                    split = common_prefix(molecules, next_port, zip_fragments)
                except (ValueError, RuntimeError):
                    split = None
                if split is None:
                    continue
                proposal = propose_graph_variables(key, molecules)
                if proposal and has_ring_carbon_nitrogen_site(proposal[0]):
                    ring_proposals[key] = proposal
                    continue
                head, tails = split
                fixed_key, child_key = f"{key}_prefix", f"{key}_child"
                updated = {identifier: {**{name: value for name, value in row.items() if name != key},
                                        fixed_key: head, child_key: tails[row[key]]}
                           for identifier, row in rows.items()}
                proposed = {**base, "allowed_rows": updated}
                try:
                    compile_family(proposed, records, observed_only=True, studio=True)
                except (ValueError, RuntimeError):
                    continue
                children.append(child_key)
                nested_groups.append({"group": key, "fixed": fixed_key, "child": child_key,
                                      "prefix": head, "port": next_port})
                next_port += 1
                base, rows = proposed, updated
            if not children:
                break
            frontier = children
    if nested_groups:
        base["nested_groups"] = nested_groups
    nested_fixed = {group["fixed"]: group for group in nested_groups}
    nested_children = {group["child"] for group in nested_groups}

    graph_templates = []
    graph_descriptors = {}
    for key in sorted(next(iter(rows.values()))):
        values = sorted({row[key] for row in rows.values()})
        if key in labels or key in separated_rings or key in nested_children or len(values) < 2:
            continue
        molecules = {value: parse_fragment(value) for value in values}
        proposal = (ring_proposals.get(key) or propose_graph_variables(key, molecules)) if decompose else None
        if proposal is None:
            continue
        template, projection, descriptors = proposal
        updated = {identifier: {**{name: value for name, value in row.items() if name != key},
                                **projection[row[key]]} for identifier, row in rows.items()}
        proposed = {**base, "allowed_rows": updated, "graph_templates": [*graph_templates, template]}
        try:
            compile_family(proposed, records, observed_only=True, studio=True)
        except (ValueError, RuntimeError):
            continue
        base, rows = proposed, updated
        graph_templates.append(template)
        graph_descriptors.update(descriptors)

    counters = dict(substituent=0, ring=0, linker=0, repeat=0, atom=0, bond=0, position=0)
    presentation = {}
    key_order = sorted(next(iter(rows.values())), key=lambda key: (key.count("_child"), key))
    for key in key_order:
        values = {row[key] for row in rows.values()}
        group = nested_fixed.get(key)
        if len(values) == 1 and group is None:
            continue
        descriptor = {"kind": "nested", "port": group["port"]} if group else (
            graph_descriptors.get(key) or labels.get(key)
        )
        if descriptor is None:
            molecules = [parse_fragment(value) for value in values]
            kinds = {fragment_kind(molecule) for molecule in molecules}
            if not (kinds == {"ring"} and all(len(fragment_ports(m)) == 1 for m in molecules)):
                descriptor = aligned_atom_site(values, alignment)
            descriptor = descriptor or {"kind": next(iter(kinds)) if len(kinds) == 1 else "substituent"}
        kind = descriptor["kind"]
        counter = "substituent" if kind == "nested" else kind
        counters[counter] += 1
        number = counters[counter]
        if kind == "ring":
            symbol = chr(ord("A") + number - 1) if number <= 6 else f"A{number}"
        elif kind == "repeat":
            symbol = ("p", "q", "r")[number - 1] if number <= 3 else f"p{number}"
        else:
            symbol = f"{dict(substituent='R', nested='R', linker='L', atom='X', bond='B', position='P')[kind]}{number}"
        presentation[key] = {**descriptor, "symbol": symbol}
    return {**base, "presentation": presentation}


def nested_formulas(family, records, parent):
    variables = family["presentation"]
    eligible = [key for key in variables if len(parent["domains"][key]) > 1]
    eligible.sort(key=lambda key: (variables[key]["kind"] != "repeat", len(parent["domains"][key])))
    parent_graphs = set(parent["graphs"])
    for key in eligible:
        slot = parent["keys"].index(key)
        values = parent["domains"][key]
        if variables[key]["kind"] == "repeat":
            first = min(values, key=lambda value: int(variables[key]["labels"][value]))
        else:
            counts = {value: sum(row[slot] == value for row in parent["allowed"]) for value in values}
            first = max(values, key=counts.__getitem__)
        children = []
        for subset in ([first], [value for value in values if value != first]):
            options = {**parent["domains"], key: subset}
            child = compile_family(family, records, options, parent["observed_only"], studio=True)
            if child["covered"] and set(child["graphs"]) < parent_graphs:
                designation = f"Formula (I{chr(ord('a') + len(children))})"
                children.append((designation, key, child))
        if children:
            return children
    return []



def resolve_joint_constraints(text, family, compiled, dictionary):
    """Resolve a partial assignment by its displayed variable and alternative names."""
    from patent_app.markush_renderer import variable_keys

    by_symbol = {
        entry["symbol"]: (key, dict(zip(entry["domain"], compiled["domains"][key], strict=True)))
        for key, entry in zip(variable_keys(family), dictionary, strict=True)
    }
    try:
        rules = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError("Enter a JSON list of forbidden partial combinations.") from error
    if not isinstance(rules, list) or len(rules) > 100:
        raise ValueError("Enter a JSON list with at most 100 forbidden combinations.")
    resolved = []
    for rule in rules:
        if not isinstance(rule, dict) or not rule:
            raise ValueError("Each forbidden combination must assign at least one variable.")
        assignment = {}
        for symbol, label in rule.items():
            if symbol not in by_symbol or not isinstance(label, str):
                raise ValueError(f"Unknown variable or alternative in the constraint for {symbol}.")
            key, labels = by_symbol[symbol]
            if label not in labels:
                raise ValueError(f"Unknown alternative for {symbol}: {label}")
            assignment[key] = labels[label]
        if assignment not in resolved:
            resolved.append(assignment)
    return resolved
