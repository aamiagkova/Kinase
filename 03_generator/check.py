"""Reconstruct all emitted examples, including on non-USP1 control sets."""
import csv
from discover import discover, joined


def check(rows):
    result = discover(rows)
    identities = {v[0]: s for s, v in result['identities'].items()}
    for f in result['families']:
        for i, row in f['allowed_rows'].items():
            parts = dict.fromkeys(p for v in row.values() for p in v.split('.'))
            assert joined([f['core'], *parts]) == identities[i]
    covered = set(result['singletons'])
    for index in result['selected_family_indices']:
        covered.update(result['families'][index]['allowed_rows'])
    assert covered == identities.keys()
    return result


def series(smiles):
    return [dict(id=str(i), smiles=s) for i, s in enumerate(smiles)]


if __name__ == '__main__':
    with open('usp1.csv') as f:
        usp = check(csv.DictReader(f))
    assert len(usp['identities']) == 15 and not usp['singletons']
    acyclic = check(series(['CCCCCO', 'CCCCCN', 'CCCCCF']))
    assert any(f['method'] == 'MCS+RGD' for f in acyclic['families'])
    mixed = check(series(['CCCCCCl', 'CCCCCF', 'Fc1ccccc1', 'Clc1ccccc1', '[He]']))
    assert mixed['singletons'] == ['4']
    chiral = check(series(['C[C@H](O)c1ccccc1', 'C[C@@H](O)c1ccccc1',
                          'C[C@H](O)c1ccccc1', 'CC.[Na+]', '']))
    assert len(chiral['identities']) == 2 and len(chiral['excluded']) == 2
    print('USP1, acyclic, mixed series, chirality, duplicates and input checks passed.')
