"""Rank only chemically verified formula candidates and cover every valid input."""

from collections import defaultdict

from rdkit import Chem

from patent_app.activity import markush_activity_summary

from patent_app.markush_compiler import compile_family, parse_fragment, prepare_family


def terminal_methylene_ports(core):
    molecule = parse_fragment(core)
    count = 0
    for port in molecule.GetAtoms():
        if port.GetAtomicNum() or port.GetDegree() != 1:
            continue
        anchor = port.GetNeighbors()[0]
        if (anchor.GetAtomicNum() == 6 and anchor.GetTotalNumHs() == 2 and anchor.GetDegree() == 2
                and any(atom.GetAtomicNum() in {7, 8, 16} for atom in anchor.GetNeighbors())):
            count += 1
    return count


def fused_ring_candidates(identities, uncovered, fraction):
    """Keep one ring of an edge-fused bicyclic system and vary the other arc as one unit."""
    groups = defaultdict(dict)
    for smiles, identifiers in identities.items():
        if not uncovered.intersection(identifiers):
            continue
        mol = Chem.MolFromSmiles(smiles)
        rings = [set(ring) for ring in mol.GetRingInfo().AtomRings()]
        if len(rings) != 2 or len(rings[0] & rings[1]) != 2:
            continue
        junction = sorted(rings[0] & rings[1])
        if mol.GetBondBetweenAtoms(*junction) is None:
            continue
        Chem.Kekulize(mol, clearAromaticFlags=True)
        for ring in rings:
            cuts = [bond.GetIdx() for atom in junction for bond in mol.GetAtomWithIdx(atom).GetBonds()
                    if bond.GetOtherAtomIdx(atom) in set.union(*rings) - ring]
            if len(cuts) != 2:
                continue
            for ports in ((1, 2), (2, 1)):
                cut = Chem.FragmentOnBonds(mol, cuts, dummyLabels=[(n, n) for n in ports])
                for atom in list(cut.GetAtoms())[mol.GetNumAtoms():]:
                    atom.SetAtomMapNum(atom.GetIsotope())
                    atom.SetIsotope(0)
                mapping = []
                pieces = Chem.GetMolFrags(cut, asMols=True, sanitizeFrags=False, fragsMolAtomMapping=mapping)
                if len(pieces) != 2:
                    continue
                idx = next(i for i, atoms in enumerate(mapping) if junction[0] in atoms)
                fixed = sum(a.GetAtomicNum() > 1 for a in pieces[idx].GetAtoms())
                ratio = fixed / mol.GetNumHeavyAtoms()
                if ratio < fraction:
                    continue
                core = Chem.MolToSmiles(pieces[idx])
                arc = Chem.MolToSmiles(pieces[1 - idx])
                groups[core][smiles] = (identifiers[0], arc, fixed, ratio)
    seen = set()
    for core, rows in groups.items():
        if len(rows) < 2 or frozenset(rows) in seen:
            continue
        yield {"method": "Fused ring alternatives", "core": core,
               "fixed_heavy_atoms": next(iter(rows.values()))[2],
               "mean_fixed_fraction": sum(row[3] for row in rows.values()) / len(rows),
               "allowed_rows": {identifier: {"R": arc} for identifier, arc, _, _ in rows.values()}}
        seen.add(frozenset(rows))


def rank_and_cover(discovery, records, dossier=None):
    valid = {identifier for identifiers in discovery["identities"].values() for identifier in identifiers}
    records = [record for record in records if record["id"] in valid]
    families = discovery["families"]
    scores = {}
    for index, family in enumerate(families):
        try:
            prepared = prepare_family(family, records, decompose=False)
            exact = compile_family(prepared, records, observed_only=True, studio=True)
            potential = exact["nominal"] - len(exact["allowed"])
            if 0 < potential and exact["nominal"] <= 128:
                opened = compile_family(prepared, records, studio=True)
                potential = len(opened["hypothetical"])
            variables = sum(len(domain) > 1 for domain in exact["domains"].values())
            alternatives = sum(len(domain) for domain in exact["domains"].values() if len(domain) > 1)
            uncovered = len(records) - len(exact["covered"])
            activity = markush_activity_summary(dossier or {}, exact["covered"], records)
            scores[index] = {
                "score": 3 * variables + 2 * alternatives + 2 * potential + 10 * uncovered,
                "covered_ids": exact["covered"], "variables": variables,
                "alternatives": alternatives, "additional": potential,
                "terminal_methylene_sites": terminal_methylene_ports(family["core"]),
                "assay_supported": sum(row["With reported data"] for row in activity),
            }
        except (ValueError, RuntimeError, KeyError):
            continue
    ranked = sorted(scores, key=lambda index: (
        scores[index]["score"], scores[index]["terminal_methylene_sites"],
        -scores[index]["assay_supported"], -len(scores[index]["covered_ids"]), -families[index]["mean_fixed_fraction"], index,
    ))
    uncovered = set(valid)
    selected = []
    while uncovered and ranked:
        index = max(ranked, key=lambda index: len(uncovered.intersection(scores[index]["covered_ids"])))
        covered = set(scores[index]["covered_ids"])
        if not covered & uncovered:
            break
        selected.append(index)
        uncovered.difference_update(covered)
        ranked.remove(index)

    candidates = fused_ring_candidates(discovery["identities"], uncovered, discovery.get("min_fixed_fraction", 0))
    for family in sorted(candidates, key=lambda f: (-len(f["allowed_rows"]), -f["mean_fixed_fraction"])):
        if len(uncovered.intersection(family["allowed_rows"])) < 2:
            continue
        try:
            prepared = prepare_family(family, records)
            exact = compile_family(prepared, records, observed_only=True, studio=True)
        except (ValueError, RuntimeError, KeyError):
            continue
        index = len(families)
        families.append(family)
        selected.append(index)
        scores[index] = {"score": 10 * (len(records) - len(exact["covered"])),
                         "covered_ids": exact["covered"]}
        uncovered.difference_update(exact["covered"])

    singletons = []
    for smiles, identifiers in discovery["identities"].items():
        if not uncovered.intersection(identifiers):
            continue
        index = len(families)
        families.append({
            "method": "Fixed species", "core": smiles,
            "fixed_heavy_atoms": Chem.MolFromSmiles(smiles).GetNumHeavyAtoms(),
            "mean_fixed_fraction": 1, "allowed_rows": {identifiers[0]: {}},
        })
        selected.append(index)
        singletons.extend(identifiers)
        scores[index] = {"covered_ids": identifiers, "score": 10 * (len(records) - len(identifiers))}
    discovery["original_family_indices"] = discovery["selected_family_indices"]
    discovery["selected_family_indices"] = selected
    discovery["candidate_scores"] = {str(index): score for index, score in scores.items()}
    discovery["fixed_species_ids"] = sorted(singletons)
    return discovery
