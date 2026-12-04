"""Port-anchored, lossless atom templates for two-ended MMPA alternatives."""
import argparse
import itertools
import json
import math
import sys
from pathlib import Path
import networkx as nx
from rdkit import Chem
from discover import identity_key, joined, smi

sys.path.append(str(Path(__file__).resolve().parents[1]))
from patent_app.markush_depiction import depict_whole_molecule, source_fragment


def describe_legacy(m):
    if any(a.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED for a in m.GetAtoms()) or any(
            b.GetStereo() != Chem.BondStereo.STEREONONE for b in m.GetBonds()):
        raise ValueError('stereo: retain the source fragment')
    g = nx.Graph()
    for a in m.GetAtoms():
        g.add_node(a.GetIdx(), port=a.GetAtomMapNum())
    for b in m.GetBonds():
        g.add_edge(b.GetBeginAtomIdx(), b.GetEndAtomIdx(), bond=str(b.GetBondType()))
    if sorted(v['port'] for _, v in g.nodes(data=True) if v['port']) != [1, 2]:
        raise ValueError('two distinct mapped ports required')
    core = g.copy()
    while leaves := [i for i in core if core.degree(i) == 1 and not core.nodes[i]['port']]:
        core.remove_nodes_from(leaves)
    states = {}
    side = g.subgraph(set(g) - set(core))
    for i in core:
        a = m.GetAtomWithIdx(i)
        branches = []
        for j in set(g[i]) - set(core):
            atoms = sorted(nx.node_connected_component(side, j))
            branch = Chem.MolFragmentToSmiles(m, atomsToUse=atoms, rootedAtAtom=j)
            branches.append((g[i][j]['bond'], branch))
        states[i] = (a.GetAtomicNum(), a.GetFormalCharge(), a.GetIsotope(),
                     a.GetIsAromatic(), a.GetTotalNumHs(), a.GetNumRadicalElectrons(),
                     tuple(sorted(branches)))
    return core, states


def rebuild_legacy(graph, states):
    rw = Chem.RWMol()
    idx = {}
    for i in graph:
        z, q, iso, arom, hs, rad, branches = states[i]
        a = Chem.Atom(z)
        a.SetFormalCharge(q)
        a.SetIsotope(iso)
        a.SetIsAromatic(arom)
        a.SetNoImplicit(True)
        a.SetNumExplicitHs(hs)
        a.SetNumRadicalElectrons(rad)
        a.SetAtomMapNum(graph.nodes[i]['port'])
        idx[i] = rw.AddAtom(a)
        for bond, frag in branches:
            branch = Chem.MolFromSmiles(frag)
            if branch is None:
                raise ValueError('branch parsing failed')
            root = rw.GetNumAtoms()
            rw.InsertMol(branch)
            rw.AddBond(idx[i], root, getattr(Chem.BondType, bond))
    for i, j, data in graph.edges(data=True):
        rw.AddBond(idx[i], idx[j], getattr(Chem.BondType, data['bond']))
    m = rw.GetMol()
    Chem.SanitizeMol(m)
    return smi(m)


def factors(rows, cols):
    """Split an observed finite relation iff its projected product is exact."""
    if len(cols) <= 1 or len(cols) > 14:
        return [cols] if cols else []
    for n in range(1, len(cols)):
        for tail in itertools.combinations(cols[1:], n-1):
            a = (cols[0], *tail)
            b = tuple(i for i in cols if i not in a)
            def count(keys):
                return len({tuple(r[k] for k in keys) for r in rows})
            if count(a) * count(b) == count(cols):
                return factors(rows, a) + factors(rows, b)
    return [cols]


def analyse(f, identities):
    groups, fallback = [], {}
    for key, row in sorted(f['allowed_rows'].items()):
        frag = row['R']
        try:
            m = Chem.MolFromSmiles(frag)
            g, st = describe_legacy(m)
            if rebuild_legacy(g, st) != smi(m) or joined([f['core'], frag]) != identities[key]:
                raise ValueError('source reconstruction')
            for template in groups:
                ref, base = template['graph'], template['base']
                matcher = nx.isomorphism.GraphMatcher(ref, g, node_match=lambda a,b:a==b,
                                                      edge_match=lambda a,b:a==b)
                maps = list(itertools.islice(matcher.isomorphisms_iter(), 1025))
                if len(maps) > 1024:
                    raise ValueError('alignment enumeration limit')
                if maps:
                    break
            else:
                template = dict(graph=g, base=st, rows={}, reference=key, ties={})
                groups.append(template)
                maps = [{i:i for i in g}]
            ref, base = template['graph'], template['base']
            aligned = {tuple(st[mp[i]] for i in ref) for mp in maps}
            def distance(v):
                return sum(x != base[i] for i,x in zip(ref,v))
            best = min(map(distance, aligned))
            tied = sorted(v for v in aligned if distance(v) == best)
            result = dict(zip(ref,tied[0]))
            recovered = rebuild_legacy(ref, result)
            if recovered != smi(m) or joined([f['core'], recovered]) != identities[key]:
                raise ValueError('aligned reconstruction')
            template['rows'][key] = result
            template['ties'][key] = len(tied)
        except (ValueError, RuntimeError) as exc:
            fallback[key] = dict(fragment=frag, reason=str(exc))
    output = []
    for t in groups:
        g, rows = t['graph'], t['rows']
        cols = tuple(i for i in g if len({r[i] for r in rows.values()}) > 1)
        blocks = factors(list(rows.values()), cols)
        output.append(dict(reference=t['reference'], rows=rows, ports=nx.get_node_attributes(g,'port'),
                           edges=[(a,b,d['bond']) for a,b,d in g.edges(data=True)],
                           variable_positions=cols, exact_blocks=blocks,
                           factor_search_complete=len(cols)<=14, tied_state_assignments=t['ties'],
                           unrestricted_tuples=math.prod(len({r[i] for r in rows.values()}) for i in cols)))
    return dict(fixed=f['core'], templates=output, fallback=fallback)


from collections import Counter
import collections
from rdkit.Chem import rdFMCS, Draw, rdDepictor

def ports(s):
    opts = Chem.SmilesParserParams(); opts.removeHs = False
    m = Chem.MolFromSmiles(s, opts)
    if m is None: raise ValueError('invalid fragment: '+s)
    if any(a.GetAtomMapNum() and a.GetAtomicNum() for a in m.GetAtoms()):
        raise ValueError('mapped non-dummy atom')
    if any(not a.GetAtomicNum() and (not a.GetAtomMapNum() or a.GetDegree()!=1) for a in m.GetAtoms()):
        raise ValueError('invalid attachment atom')
    return tuple(sorted(a.GetAtomMapNum() for a in m.GetAtoms() if not a.GetAtomicNum()))


def normalize_family(f, identities):
    core = f['core']; expected = ports(core)
    if len(set(expected)) != len(expected): raise ValueError('invalid core ports')
    rows, errors = {}, {}
    for key, row in sorted(f['allowed_rows'].items()):
        try:
            parts = sorted(set(p for v in row.values() for p in v.split('.')))
            fragments = sorted((ports(p), p) for p in parts)
            if any(not ps for ps,p in fragments) or Counter(x for ps,p in fragments for x in ps)!=Counter(expected):
                raise ValueError('attachment mismatch')
            if joined([core,*parts]) != identities[key]: raise ValueError('source reconstruction mismatch')
            rows[key] = fragments
        except (ValueError, RuntimeError, KeyError) as e:
            errors[key] = str(e)
    # Partition by attachment topology; never split a multi-port fragment.
    groups = {}
    for key, frags in rows.items():
        groups.setdefault(tuple(ps for ps,p in frags), {})[key] = tuple(p for ps,p in frags)
    templates = []
    for signature, relation in sorted(groups.items()):
        values = list(relation.values()); cols = tuple(range(len(signature)))
        blocks = factors(values, cols)
        projections = [sorted({tuple(r[i] for i in b) for r in values}) for b in blocks]
        assert math.prod(map(len,projections)) == len(set(values))
        templates.append(dict(ports=signature, rows=relation, exact_blocks=blocks, block_values=projections,
                              exact_tuple_count=len(set(values)), factor_search_complete=len(cols)<=14))
    return dict(fixed=core, method=f['method'], fragment_templates=templates, errors=errors,
                verified_count=len(rows), expected_count=len(f['allowed_rows']), status='verified' if not errors else 'partial')


def describe(s):
    p=Chem.SmilesParserParams(); p.removeHs=False
    m=Chem.MolFromSmiles(s,p)
    if m is None: raise ValueError('invalid SMILES')
    if any(a.GetChiralTag()!=Chem.ChiralType.CHI_UNSPECIFIED for a in m.GetAtoms()) or any(b.GetStereo()!=Chem.BondStereo.STEREONONE for b in m.GetBonds()):
        raise ValueError('stereo retained verbatim')
    g=nx.Graph(); states={}
    for a in m.GetAtoms():
        i=a.GetIdx(); g.add_node(i,port=a.GetAtomMapNum()); states[i]=(a.GetAtomicNum(),a.GetFormalCharge(),a.GetIsotope(),a.GetIsAromatic(),a.GetTotalNumHs(),a.GetNumRadicalElectrons())
    for b in m.GetBonds(): g.add_edge(b.GetBeginAtomIdx(),b.GetEndAtomIdx(),bond=str(b.GetBondType()))
    return g,states,Chem.MolToSmiles(m)


def rebuild(g,states):
    rw=Chem.RWMol(); idx={}
    for i in g:
        z,q,iso,arom,h,rad=states[i]; a=Chem.Atom(z); a.SetFormalCharge(q); a.SetIsotope(iso); a.SetIsAromatic(arom); a.SetNoImplicit(True); a.SetNumExplicitHs(h); a.SetNumRadicalElectrons(rad); a.SetAtomMapNum(g.nodes[i]['port']); idx[i]=rw.AddAtom(a)
    for i,j,d in g.edges(data=True): rw.AddBond(idx[i],idx[j],getattr(Chem.BondType,d['bond']))
    m=rw.GetMol(); Chem.SanitizeMol(m); return Chem.MolToSmiles(m)


def compress(values):
    groups=[]; fallback={}
    for s in sorted(set(values)):
        try:
            g,st,canonical=describe(s)
            if rebuild(g,st)!=canonical: raise ValueError('roundtrip mismatch')
            for t in groups:
                ref=t['graph']; matcher=nx.isomorphism.GraphMatcher(ref,g,node_match=lambda a,b:a==b,edge_match=lambda a,b:a==b)
                maps=list(itertools.islice(matcher.isomorphisms_iter(),1025))
                if not maps or len(maps)>1024: continue
                candidates=sorted({tuple(st[mp[i]] for i in ref) for mp in maps},key=lambda v:(sum(x!=t['base'][i] for i,x in zip(ref,v)),v))
                row=dict(zip(ref,candidates[0]))
                if rebuild(ref,row)!=canonical: continue
                t['rows'][s]=row; break
            else: groups.append(dict(graph=g,base=st,rows={s:st}))
        except (ValueError,RuntimeError) as e: fallback[s]=str(e)
    out=[]
    for t in groups:
        g=t['graph']; rows=t['rows']; cols=tuple(i for i in g if len({r[i] for r in rows.values()})>1); blocks=factors(list(rows.values()),cols); projections=[sorted({tuple(r[i] for i in b) for r in rows.values()}) for b in blocks]
        assert math.prod(map(len,projections))==len({tuple(r[i] for i in cols) for r in rows.values()})
        out.append(dict(ports=nx.get_node_attributes(g,'port'),edges=[(i,j,d['bond']) for i,j,d in g.edges(data=True)],base=t['base'],rows=rows,variable_positions=cols,exact_blocks=blocks,block_values=projections))
    return dict(templates=out,fallback=fallback)


def common(values):
    mols=[Chem.MolFromSmiles(s) for s in values]
    if len(mols)<2 or any(m is None for m in mols): return None
    # Query only: never treated as an independently combinable chemical structure.
    r=rdFMCS.FindMCS(mols,timeout=2,ringMatchesRingOnly=True,completeRingsOnly=True,matchValences=True)
    if r.canceled or not r.numAtoms: return None
    q=Chem.MolFromSmarts(r.smartsString)
    matches=[]
    for s,m in zip(values,mols):
        hits=m.GetSubstructMatches(q,uniquify=False,maxMatches=1025,useChirality=True)
        if not hits or len(hits)>1024: return None
        hits=[h for h in hits if all(m.GetAtomWithIdx(h[i]).GetAtomicNum()!=0 for i in range(len(h)))]
        if not hits: return None
        matches.append({'smiles':s,'atom_indices':list(min(hits))})
    return dict(query_smarts=r.smartsString,alternatives=matches,scope='visual_alignment_only')

def partitions(sm):
    m=Chem.MolFromSmiles(sm)
    cuts=[b.GetIdx() for b in m.GetBonds() if not b.IsInRing() and b.GetBondType()==Chem.BondType.SINGLE and not any(a.GetChiralTag()!=Chem.ChiralType.CHI_UNSPECIFIED for a in (b.GetBeginAtom(),b.GetEndAtom()))]
    if len(cuts)>40: return
    for bonds in itertools.combinations(cuts,3):
        f=Chem.FragmentOnBonds(m,bonds,dummyLabels=[(i,i) for i in (1,2,3)])
        parts=Chem.GetMolFrags(f,asMols=True)
        if len(parts)!=4: continue
        ports=[{a.GetIsotope() for a in p.GetAtoms() if a.GetAtomicNum()==0} for p in parts]
        ends=[i for i,p in enumerate(ports) if len(p)==1]
        if len(ends)!=2 or sorted(map(len,ports))!=[1,1,2,2]: continue
        for start in ends:
            order=[start]; edges=[]
            while len(order)<4:
                nxt=[i for i,p in enumerate(ports) if i not in order and p & ports[order[-1]]]
                if len(nxt)!=1: break
                edges.append(next(iter(ports[nxt[0]] & ports[order[-1]]))); order.append(nxt[0])
            if len(order)!=4: continue
            ps=[Chem.Mol(parts[i]) for i in order]
            # Require terminal ring-bearing modules, internal intact ring system and acyclic linker.
            if not all(ps[i].GetRingInfo().NumRings() for i in (0,1,3)) or ps[2].GetRingInfo().NumRings(): continue
            if sum(a.GetAtomicNum()!=0 for a in ps[2].GetAtoms())>4: continue
            for p in ps:
                for a in p.GetAtoms():
                    if a.GetAtomicNum()==0: a.SetAtomMapNum(edges.index(a.GetIsotope())+1); a.SetIsotope(0)
            row=tuple(Chem.MolToSmiles(p) for p in ps)
            yield row

def discover_modular(identities):
    groups={}
    for sm,ids in sorted(identities.items()):
        local=collections.defaultdict(set)
        for row in partitions(sm): local[(row[0],row[2])].add(row)
        for key,rows in local.items(): groups.setdefault(key,{})[sm]=rows
    candidates=[]
    for key,group in groups.items():
        if len(group)!=len(identities) or any(len(v)!=1 for v in group.values()): continue
        rows={i:next(iter(group[s])) for s,ids in identities.items() for i in ids}
        if any(joined(list(rows[i]))!=s for s,ids in identities.items() for i in ids): continue
        unique=set(rows.values()); vals=[sorted({r[i] for r in unique}) for i in range(4)]
        if len(vals[1])<2 or len(vals[3])<2: continue
        blocks=factors(list(unique),(1,3))
        score=(sum(Chem.MolFromSmiles(s).GetNumHeavyAtoms() for s in key),-sum(map(len,vals)))
        candidates.append((score,key,dict(status='verified',exact_verified=True,architecture='linear_modules',rows=rows,alternatives=vals,factors=blocks,verified_count=len(rows),unique_count=len(unique))))
    return max(candidates,key=lambda x:(x[0],x[1]))[2] if candidates else None

def select(data,aligned):
    expected=set(ids[0] for ids in data['identities'].values())
    for k,f in aligned.items():
        covered={i for t in f.get('fragment_templates',[]) if t.get('exact_verified') for i in t['rows']}
        if f.get('status')=='verified' and covered==expected: return {'mode':'classic','family':k}
    modular=discover_modular(data['identities'])
    return {'mode':'modular','family':modular} if modular else {'mode':'classic_cover','families':data['selected_family_indices']}


def run(data):
    identities = {i:s for s,ids in data['identities'].items() for i in ids}
    out = {}
    for k in data['selected_family_indices']:
        f = data['families'][k]
        try:
            result = normalize_family(f, identities)
        except (ValueError, RuntimeError, KeyError) as e:
            out[str(k)] = dict(status="failed", error=str(e)); continue
        if f['method']=='MMPA' and '.' in f['core']:
            result.update(analyse(f, identities))
        for t in result['fragment_templates']:
            rows=t['rows']; expected=set(rows.values()); cols=range(len(t['ports']))
            t['atom_columns']=[compress([r[i] for r in rows.values()]) for i in cols]
            t["structural_alignment"] = []
            for i in cols:
                try:
                    query = common(sorted({r[i] for r in expected}))
                except (ValueError, RuntimeError):
                    query = None
                t["structural_alignment"].append(query)
            actual=set()
            for combination in itertools.product(*t['block_values']):
                row=['']*len(t['ports'])
                for block, values in zip(t['exact_blocks'], combination):
                    for col, value in zip(block, values): row[col]=value
                actual.add(tuple(row))
            t['exact_verified']=actual==expected and all(joined([f['core'],*r])==identities[i] for i,r in rows.items())
            if not t['exact_verified']: raise ValueError('exact relation mismatch')
        out[str(k)]=result
    return out



def render(data, aligned, selection, folder, references=None, warnings=None):
    folder.mkdir(parents=True, exist_ok=True)
    warnings = [] if warnings is None else warnings
    references = references or {}
    sources, source_origins = {}, {}
    for smiles, identifiers in data["identities"].items():
        for identifier in identifiers:
            reference = references.get(identifier)
            if reference is not None and reference.GetNumConformers() and not reference.GetConformer().Is3D():
                sources[identifier] = reference
                source_origins[identifier] = "reference_sdf"
            else:
                molecule = Chem.MolFromSmiles(smiles)
                depict_whole_molecule(molecule)
                sources[identifier] = molecule
                source_origins[identifier] = "generated_full_molecule"
                if reference is not None:
                    warnings.append(f"{identifier}: no 2D source conformer. Generated 2D coordinates.")

    index = []

    def grid(rows, column, filename, legends):
        smiles = sorted({row[column] for row in rows.values()})
        molecules, source_ids, origins = [], [], []
        parser = Chem.SmilesParserParams()
        parser.removeHs = False
        try:
            for value in smiles:
                identifier = next(key for key, row in sorted(rows.items()) if row[column] == value)
                try:
                    molecule = source_fragment(rows[identifier], column, sources[identifier])
                    origin = source_origins[identifier]
                except (ValueError, RuntimeError, KeyError) as error:
                    molecule = Chem.MolFromSmiles(value, parser)
                    if molecule is None:
                        raise ValueError("Could not parse fragment for fallback drawing") from error
                    if any(not atom.GetAtomicNum() for atom in molecule.GetAtoms()):
                        rdDepictor.Compute2DCoords(molecule)
                    else:
                        depict_whole_molecule(molecule)
                    origin = "generated_fragment"
                    if "Ordinary hydrogen" not in str(error):
                        warnings.append(f"{filename}, {identifier}: {error}. Generated fragment coordinates.")
                molecules.append(molecule)
                source_ids.append(identifier)
                origins.append(origin)
            svg = Draw.MolsToGridImage(
                molecules, legends=legends(smiles), molsPerRow=3, subImgSize=(350, 260), useSVG=True
            )
            (folder / filename).write_text(svg, encoding="utf-8")
        except (ValueError, RuntimeError, OSError) as error:
            warnings.append(f"{filename}: {error}")
            return False
        index.append(dict(file=filename, smiles=smiles, source_ids=source_ids, coordinate_origin=origins))
        return True

    for key, family in aligned.items():
        if family["status"] != "verified":
            continue
        for number, template in enumerate(family["fragment_templates"]):
            rows = {identifier: (family["fixed"], *row) for identifier, row in template["rows"].items()}
            for column in range(len(template["ports"]) + 1):
                grid(rows, column, f"family_{key}_{number}_{column}.svg",
                     lambda values: [str(i + 1) for i in range(len(values))])
    if selection["mode"] == "modular":
        family = selection["family"]
        family["images"] = []
        for column in range(4):
            filename = f"module_{column}.svg"
            if grid(family["rows"], column, filename,
                    lambda values: [f'{"AHLS"[column]}{i+1}' for i in range(len(values))]):
                family["images"].append(filename)
    (folder / "index.json").write_text(json.dumps(index, indent=2), encoding="utf-8")


def reference_drawings(data, path):
    by_structure = {}
    for record_no, molecule in enumerate(Chem.SDMolSupplier(str(path), removeHs=False), 1):
        if molecule is None:
            raise ValueError(f"Invalid reference SDF record {record_no}")
        by_structure.setdefault(identity_key(molecule), []).append(molecule)
    excluded = set()
    for row in data.get("excluded", []):
        molecule = Chem.MolFromSmiles(row["smiles"])
        if molecule is not None:
            excluded.add(identity_key(molecule))
    expected = set(data["identities"])
    if expected - by_structure.keys() or by_structure.keys() - expected - excluded:
        raise ValueError("Reference SDF has a different set of structures")
    refs = {}
    for smiles, identifiers in data["identities"].items():
        candidates = by_structure[smiles]
        if len(candidates) == 1:
            refs.update(dict.fromkeys(identifiers, candidates[0]))
        else:
            matched = {}
            for molecule in candidates:
                identifier = (molecule.GetProp("id") if molecule.HasProp("id")
                              else molecule.GetProp("_Name") if molecule.HasProp("_Name") else None)
                if identifier not in identifiers or identifier in matched:
                    raise ValueError(f"Ambiguous reference drawings for {smiles}")
                matched[identifier] = molecule
            if set(matched) != set(identifiers):
                raise ValueError(f"Ambiguous reference drawings for {smiles}")
            refs.update(matched)
    return refs

def main():
    parser = argparse.ArgumentParser(description="Unified family discovery and alignment")
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reference-sdf", type=Path)
    args = parser.parse_args()
    data = json.loads(args.input.read_text(encoding="utf-8"))
    aligned = run(data)
    selection = select(data, aligned)
    folder = args.output.parent
    folder.mkdir(parents=True, exist_ok=True)
    architecture = folder / "architecture.json"
    args.output.write_text(json.dumps(aligned, indent=2), encoding="utf-8")
    architecture.write_text(json.dumps(selection, indent=2), encoding="utf-8")

    warnings = []
    refs = {}
    if args.reference_sdf:
        try:
            refs = reference_drawings(data, args.reference_sdf)
        except (ValueError, RuntimeError, OSError) as error:
            warnings.append(f"{error}. Generated 2D coordinates will be used.")
    assets = folder / "assets" / "markush"
    try:
        (assets / "index.json").unlink(missing_ok=True)
        render(data, aligned, selection, assets, refs, warnings)
    except (ValueError, RuntimeError, OSError) as error:
        warnings.append(f"Formula images could not be generated: {error}")
    else:
        if selection["mode"] == "modular":
            architecture.write_text(json.dumps(selection, indent=2), encoding="utf-8")
    (folder / "visualization.json").write_text(json.dumps({"warnings": warnings}, indent=2), encoding="utf-8")
    print(selection["mode"])


if __name__ == "__main__":
    main()
