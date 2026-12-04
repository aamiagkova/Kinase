"""Structural and referential validation only; not chemical or legal verification."""
import argparse, json, sys
from pathlib import Path
from collections import Counter
from jsonschema import Draft202012Validator

def validate(path, schema_path):
    d=json.loads(path.read_text(encoding='utf-8')); s=json.loads(schema_path.read_text(encoding='utf-8'))
    Draft202012Validator.check_schema(s)
    errors=[f'Schema {e.json_path}: {e.message}' for e in Draft202012Validator(s).iter_errors(d)]
    if errors: return errors
    groups=['source_registry','compound_registry','structure_assets','synthetic_routes','intermediates','characterisation','assay_protocols','assay_results','markush_candidates','proposed_uses']
    indexes={g:{x['id']:x for x in d[g]} for g in groups}
    for g in groups:
        for k,n in Counter(x['id'] for x in d[g]).items():
            if n>1: errors.append(f'Duplicate ID {g}/{k}')
    for n,c in Counter(x['compound_no'] for x in d['compound_registry']).items():
        if c>1: errors.append(f'Duplicate compound number {n}')
    def check(x,group,where,nullable=False):
        if x is None and nullable:return
        if x not in indexes[group]: errors.append(f'{where}: unknown {group} ID {x}')
    def walk(x):
        if isinstance(x,dict):
            if set(x)=={'source_id','locator'}: check(x['source_id'],'source_registry',x['locator'])
            for v in x.values():walk(v)
        elif isinstance(x,list):
            for v in x:walk(v)
    walk(d)
    for c in d['compound_registry']:
        check(c['structure_asset_id'],'structure_assets',c['id'],True)
        a=indexes['structure_assets'].get(c['structure_asset_id'])
        if a and (a['kind']!='structure' or c['id'] not in a['subject_ids']):errors.append(f'{c["id"]}: wrong structure asset kind or subject')
    for a in d['structure_assets']:
        p=(path.parent/a['path']).resolve()
        if not p.is_relative_to(path.parent.resolve()) or not p.is_file():errors.append(f'{a["id"]}: missing or invalid relative asset path')
    for r in d['synthetic_routes']:
        check(r['compound_id'],'compound_registry',r['id'])
        for a in r['scheme_asset_ids']:
            check(a,'structure_assets',r['id']); ar=indexes['structure_assets'].get(a)
            if ar and (ar['kind']!='scheme' or r['compound_id'] not in ar['subject_ids']):errors.append(f'{r["id"]}: wrong scheme kind or subject')
    for r in d['characterisation']:
        if r['subject_id'] not in indexes['compound_registry'] and r['subject_id'] not in indexes['intermediates']:errors.append(f'{r["id"]}: unknown characterisation subject')
    for r in d['assay_results']:
        check(r['compound_id'],'compound_registry',r['id']);check(r['assay_id'],'assay_protocols',r['id'])
        a=indexes['assay_protocols'].get(r['assay_id'])
        if a and r['unit']!=a['unit']:errors.append(f'{r["id"]}: unit mismatch; explicit conversion needed')
        if r['status'] in ('not_reported','not_tested','not_determined') and (r['value'] is not None or r['category'] is not None):errors.append(f'{r["id"]}: missing-status result has a value/category')
        if r['status']=='reported' and r['value'] is None and r['category'] is None and r['raw_value'] is None:errors.append(f'{r["id"]}: reported result has no representation')
        if r['value'] is not None and r['qualifier'] is None:errors.append(f'{r["id"]}: numeric result has no qualifier')
        if r['qualifier']=='interval' and (r['value'] is None or r['upper_value'] is None or r['value']>r['upper_value']):errors.append(f'{r["id"]}: invalid interval')
    for f in d['markush_candidates']:
        check(f['asset_id'],'structure_assets',f['id'],True)
        for m in f['coverage']:check(m['compound_id'],'compound_registry',f['id'])
    scope=d['approved_scope']; fid=scope['selected_formula_id']
    check(fid,'markush_candidates','approved_scope',True)
    if scope['status']=='approved' and (not fid or indexes['markush_candidates'].get(fid,{}).get('status')!='approved'):errors.append('Approved scope requires an approved formula record')
    if scope['status']=='species_only_approved' and not scope['approved_species_ids']:errors.append('Species-only scope requires species IDs')
    for c in scope['approved_species_ids']:check(c,'compound_registry','approved_scope')
    for r in d['disclosure_policy']['category_rules']:check(r['assay_id'],'assay_protocols','category rule')
    p=d['disclosure_policy']
    if p['approval_status']=='approved' and p['activity_representation'] in ('numeric','both') and p['allow_exact_values_in_patent'] is not True:errors.append('Approved numeric disclosure conflicts with permission flag')
    return errors

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('dossier',type=Path);p.add_argument('--schema',type=Path,default=Path(__file__).with_name('project_dossier.schema.json')); a=p.parse_args(); e=validate(a.dossier,a.schema)
    if e: print('\n'.join(e));sys.exit(1)
    print('PASS: JSON Schema and implemented reference/consistency checks. Chemical identity, experimental truth, Markush coverage, disclosure approval, and patentability are NOT certified.')
