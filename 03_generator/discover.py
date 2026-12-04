"""Discover and verify finite Markush alternatives from an id,smiles CSV."""
import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path
from statistics import mean

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFingerprintGenerator, rdFMCS, rdMMPA, rdRGroupDecomposition as rg
from rdkit.ML.Cluster import Butina
from rdkit.Chem.Scaffolds.MurckoScaffold import GetScaffoldForMol

CUT = '[#6+0;!$(*=,#[!#6])]!@!=!#[*]'


def smi(m):
    return Chem.MolToSmiles(m, isomericSmiles=True)


def identity_key(molecule):
    """Ignore ordinary explicit hydrogens without discarding stereochemistry or isotopes."""
    return smi(Chem.RemoveHs(Chem.Mol(molecule)))


def joined(parts):
    opts = Chem.SmilesParserParams()
    opts.removeHs = False
    mol = Chem.MolFromSmiles('.'.join(parts), opts)
    if mol is None:
        return None
    result = Chem.molzip(mol)
    Chem.SanitizeMol(result)
    return identity_key(result)


def labels(s, swap):
    m = Chem.MolFromSmiles(s)
    for a in m.GetAtoms():
        if swap and a.GetAtomMapNum() in (1, 2):
            a.SetAtomMapNum(3 - a.GetAtomMapNum())
    return smi(m)


def ring_safe_query(query, molecules):
    """Prune incomplete ring atoms from MCS query, not source molecules."""
    Chem.GetSymmSSSR(query)
    remove = []
    for atom in query.GetAtoms():
        if atom.IsInRing() or atom.GetDegree() != 1:
            continue
        hits = [a for m in molecules for a in m.GetAtoms() if atom.Match(a)]
        if hits and all(a.IsInRing() for a in hits):
            remove.append(atom.GetIdx())
    if not remove:
        return query
    rw = Chem.RWMol(query)
    for idx in reversed(remove):
        rw.RemoveAtom(idx)
    reduced = rw.GetMol()
    if not reduced.GetNumAtoms() or len(Chem.GetMolFrags(reduced)) != 1:
        return query
    Chem.GetSymmSSSR(reduced)
    return reduced


def local_clusters(molecules, frames):
    """Use scaffold families and bounded fingerprint clustering for local MCS."""
    groups = {tuple(sorted(members)) for members in frames.values()
              if 2 <= len(members) < len(molecules)}
    if 3 <= len(molecules) <= 160:
        structures = list(molecules)
        generator = rdFingerprintGenerator.GetMorganGenerator(radius=2, fpSize=1024)
        fingerprints = [generator.GetFingerprint(molecules[value]) for value in structures]
        distances = [1 - similarity for index, fingerprint in enumerate(fingerprints)
                     for similarity in DataStructs.BulkTanimotoSimilarity(fingerprint, fingerprints[:index])]
        clusters = Butina.ClusterData(distances, len(structures), 0.62, isDistData=True)
        groups.update(tuple(sorted(structures[i] for i in cluster)) for cluster in clusters
                      if 2 <= len(cluster) < len(structures))
    return sorted(groups, key=lambda group: (-len(group), group))[:12]


def alternative_boundaries(query):
    """Propose cuts one bond closer to the core at terminal alkoxy/alkylamino sites."""
    for atom in query.GetAtoms():
        if atom.GetAtomicNum() != 6 or atom.GetDegree() != 1 or atom.IsInRing():
            continue
        neighbour = atom.GetNeighbors()[0]
        if neighbour.GetAtomicNum() not in (7, 8, 16) or neighbour.GetDegree() < 2:
            continue
        bond = query.GetBondBetweenAtoms(atom.GetIdx(), neighbour.GetIdx())
        if bond.GetBondType() != Chem.BondType.SINGLE:
            continue
        editable = Chem.RWMol(query)
        editable.RemoveAtom(atom.GetIdx())
        reduced = editable.GetMol()
        Chem.GetSymmSSSR(reduced)
        yield reduced


def discover(records, fraction=0.45, timeout=3):
    if not 0 < fraction <= 1 or timeout < 1:
        raise ValueError('Require 0 < fraction <= 1 and timeout >= 1')
    mols, aliases, excluded = {}, defaultdict(list), []
    identifiers = set()
    for row in records:
        i, raw = row['id'].strip(), row['smiles'].strip()
        if not i or i in identifiers:
            raise ValueError(f'Empty or duplicate id: {i!r}')
        identifiers.add(i)
        m = Chem.MolFromSmiles(raw) if raw else None
        if (not m or len(Chem.GetMolFrags(m)) != 1 or
                any(a.GetAtomMapNum() or not a.GetAtomicNum() for a in m.GetAtoms()) or
                '|' in raw or any(c.isspace() for c in raw)):
            excluded.append(dict(id=i, smiles=raw, reason='Require a single concrete unmapped SMILES'))
            continue
        s = smi(m)
        aliases[s].append(i)
        mols[s] = Chem.MolFromSmiles(s)
    mols = dict(sorted(mols.items()))
    for ids in aliases.values():
        ids.sort()
    sizes = {s: m.GetNumHeavyAtoms() for s, m in mols.items()}
    families, audit = [], []
    seen_family_shapes = set()
    frames, contexts = defaultdict(set), defaultdict(dict)

    def emit(method, core, rows, n):
        if len(rows) < 2:
            return
        shape = (core, tuple((smiles, tuple(sorted(row.items()))) for smiles, row in sorted(rows.items())))
        if shape in seen_family_shapes:
            return
        seen_family_shapes.add(shape)
        score = mean(n / sizes[s] for s in rows)
        families.append(dict(method=method, core=core, fixed_heavy_atoms=n,
                             mean_fixed_fraction=round(score, 5),
                             allowed_rows={aliases[s][0]: r for s, r in sorted(rows.items())}))

    for s, m in mols.items():
        frame = GetScaffoldForMol(m)
        if frame.GetNumAtoms():
            frames[smi(frame)].add(s)
        if len(m.GetSubstructMatches(Chem.MolFromSmarts(CUT))) > 30:
            audit.append(dict(method='MMPA', id=aliases[s][0], status='cut_bond_limit'))
            continue
        for center, ends in rdMMPA.FragmentMol(m, 2, 30, CUT, False):
            if center:
                variants = [min((labels(ends, k), labels(center, k)) for k in (False, True))]
            else:
                a, b = ends.split('.')
                variants = [(a, b), (b, a)]
            for fixed, value in variants:
                if Chem.MolFromSmiles(fixed).GetNumHeavyAtoms() >= fraction * sizes[s]:
                    contexts[fixed][s] = value

    for core, values in sorted(contexts.items()):
        if len(values) < 2:
            continue
        rows = {}
        for s, v in values.items():
            try:
                if joined([core, v]) == s:
                    rows[s] = {'R': v}
            except (ValueError, RuntimeError):
                pass
        emit('MMPA', core, rows, Chem.MolFromSmiles(core).GetNumHeavyAtoms())

    def decompose(query, members, method):
        n = query.GetNumHeavyAtoms()
        members = sorted(s for s in members if n >= fraction * sizes[s])
        if len(members) < 2:
            return
        options = rg.RGroupDecompositionParameters()
        options.substructMatchParams.useChirality = True
        rows, missed = rg.RGroupDecompose([query], [mols[s] for s in members],
                                          asSmiles=True, options=options)
        groups = defaultdict(dict)
        matched = (s for k, s in enumerate(members) if k not in set(missed))
        for s, row in zip(matched, rows, strict=True):
            core = row['Core']
            groups_in_row = {k: v for k, v in row.items() if k != 'Core'}
            # Multi-attachment fragments may appear under several R labels.
            parts = list(dict.fromkeys(p for v in groups_in_row.values() for p in v.split('.')))
            try:
                if joined([core, *parts]) == s:
                    groups[core][s] = groups_in_row
            except (ValueError, RuntimeError):
                pass
        for core, valid in groups.items():
            emit(method, core, valid, n)

    for frame, members in sorted(frames.items()):
        decompose(Chem.MolFromSmiles(frame), members, 'Murcko+RGD')

    def search_mcs(members, method):
        molecules = [mols[value] for value in members]
        result = rdFMCS.FindMCS(molecules, timeout=timeout,
                                ringMatchesRingOnly=True, completeRingsOnly=True,
                                matchChiralTag=True, bondCompare=rdFMCS.BondCompare.CompareOrderExact)
        audit.append(dict(method=method, atoms=result.numAtoms, timeout=result.canceled,
                          smarts=result.smartsString, members=len(members)))
        if not result.numAtoms:
            return
        query = Chem.MolFromSmarts(result.smartsString)
        safe = ring_safe_query(query, molecules)
        if safe.GetNumAtoms() != query.GetNumAtoms():
            audit.append(dict(method=method, status='partial_ring_pruned',
                              original_smarts=result.smartsString, smarts=Chem.MolToSmarts(safe)))
        before = len(families)
        decompose(safe, members, method + '+RGD')
        if safe is not query and len(families) == before:
            decompose(query, members, method + '+RGD')
        for alternative in alternative_boundaries(safe):
            decompose(alternative, members, method + ' boundary+RGD')
        if safe.GetNumAtoms() > 1 and len(molecules[0].GetSubstructMatches(
            safe, uniquify=False, maxMatches=2, useChirality=True
        )) > 1:
            oriented = Chem.RenumberAtoms(safe, list(reversed(range(safe.GetNumAtoms()))))
            decompose(oriented, members, method + ' orientation+RGD')

    if len(mols) >= 2:
        search_mcs(tuple(mols), 'MCS')
        for cluster in local_clusters(mols, frames):
            search_mcs(cluster, 'Local MCS')

    # Stable greedy cover. Overlapping alternatives remain in the catalogue.
    uncovered = {ids[0] for ids in aliases.values()}
    selected = []
    while uncovered:
        eligible = [(len(uncovered.intersection(f['allowed_rows'])), -f['core'].count('.'),
                     f['mean_fixed_fraction'], -k, k) for k, f in enumerate(families)]
        if not eligible or max(eligible)[0] == 0:
            break
        k = max(eligible)[-1]
        selected.append(k)
        uncovered.difference_update(families[k]['allowed_rows'])
    return dict(rdkit=rdBase.rdkitVersion, min_fixed_fraction=fraction, mcs_timeout_seconds=timeout,
                policy='Only complete observed rows are allowed; no independent recombination.',
                identities=dict(sorted(aliases.items())), excluded=excluded, audit=audit,
                families=families, selected_family_indices=selected,
                singletons=sorted(uncovered))


if __name__ == '__main__':
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('input', type=Path)
    p.add_argument('output', type=Path)
    p.add_argument('--fraction', type=float, default=0.45)
    p.add_argument('--timeout', type=int, default=3)
    args = p.parse_args()
    with args.input.open(encoding='utf-8-sig', newline='') as src:
        result = discover(csv.DictReader(src), args.fraction, args.timeout)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
