import copy
import json
from pathlib import Path
import pytest
from patent_app.markush_compiler import compile_family, approve, canonical, factor_family
from patent_app.markush import records_from_dossier
from patent_app.storage import create_demo_project
from patent_app.publication import publication_dossier


def test_stereo_and_expansion():
    core='C[C@H](O)c1cc([*:1])cc([*:2])c1'
    from patent_app.markush_compiler import join
    rows={'S5':{'R1':'F[*:1]','R2':'C[*:2]'},'S2':{'R1':'Cl[*:1]','R2':'CC[*:2]'}}
    family={'core':core,'allowed_rows':rows}
    records=[{'id':i,'smiles':join(core,[r['R1'],r['R2']])} for i,r in rows.items()]
    c=compile_family(family,records); assert c['covered']==['S5','S2']; assert len(c['hypothetical'])==2
    narrow=compile_family(family,records,observed_only=True); assert set(narrow['graphs'])<set(c['graphs'])
    flipped=copy.deepcopy(records); flipped[0]['smiles']=flipped[0]['smiles'].replace('@@','@') if '@@' in flipped[0]['smiles'] else flipped[0]['smiles'].replace('@','@@')
    assert canonical(flipped[0]['smiles'])!=canonical(records[0]['smiles'])
    with pytest.raises(ValueError,match='stereochemistry'): compile_family(family,flipped)


def test_usp1_approval_publication(tmp_path):
    from patent_app.markush import run_discovery
    manifest=create_demo_project(tmp_path); directory=tmp_path/'projects'/manifest['project_id']
    d=json.loads((directory/'dossier.json').read_text()); records=records_from_dossier(d)
    result=run_discovery(records,directory,fraction=.3)
    family=factor_family(result['families'][result['selected_family_indices'][0]],records)
    c=compile_family(family,records); assert len(c['covered'])==15; assert c['hypothetical']
    approve(directory,family,c); updated=json.loads((directory/'dossier.json').read_text())
    for k in d:
        if k not in {'markush_candidates','structure_assets','approved_scope','dossier_version'}: assert updated[k]==d[k]
    public,_,numbers=publication_dossier(directory,updated,[])
    assert public['approved_scope']['status']=='approved'
    assert numbers=={r['id']:i for i,r in enumerate(records,1)}
    assert len(public['markush_candidates'][0]['additional_combinations'])==len(c['hypothetical'])
    assert [canonical(r['smiles']) for r in public['compound_registry']]==[canonical(r['smiles']) for r in records]
    assert all(r['compound_id'] in {x['id'] for x in public['compound_registry']} for r in public['markush_candidates'][0]['coverage'])
