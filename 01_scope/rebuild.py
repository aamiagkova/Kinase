"""Enumerate the proposed scopes and check identities against source SMILES."""
import csv,json
from pathlib import Path
from itertools import product
from rdkit import Chem
ROOT=Path(__file__).resolve().parent

def join(*parts):
    p=Chem.MolzipParams()
    p.label=Chem.MolzipLabel.Isotope
    m=Chem.molzip(Chem.MolFromSmiles('.'.join(parts)),p)
    Chem.SanitizeMol(m)
    return Chem.MolToSmiles(m)

def enumerate_scopes(spec):
    chains={s:join(spec['B'][b],spec['T'][t]) for s,(b,t) in spec['S'].items()}
    registry={Chem.MolToSmiles(Chem.MolFromSmiles(s)):i for i,s in spec['source_smiles'].items()}
    rows=[]
    for h,s in product(spec['H'],chains):
        structure=join(spec['A'],spec['H'][h],spec['linker'],chains[s])
        i=registry.get(structure,'')
        expected=spec['restricted'].get(h+'/'+s,'')
        if expected!=i: raise ValueError((h,s,i,expected))
        rows.append(dict(H=h,S=s,smiles=structure,source_id=i,claim_1=True,claim_2=bool(expected)))
    assert len({r['smiles'] for r in rows})==len(rows)==66
    assert {r['source_id'] for r in rows if r['claim_2']}==set(registry.values())
    assert len(spec['restricted'])==sum(r['claim_2'] for r in rows)==15
    return rows

if __name__=='__main__':
    rows=enumerate_scopes(json.loads((ROOT/'scope.json').read_text()))
    with (ROOT/'coverage.csv').open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=rows[0]);w.writeheader();w.writerows(rows)
