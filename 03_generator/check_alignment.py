import json
from align import factors, run

data = json.load(open('usp1.json'))
result = run(data)
assert result == run(data)
family, = [f for f in result.values() if "templates" in f]
large, single = family['templates']
assert not family['fallback']
assert len(large['rows']) == 11 and set(single['rows']) == {'C010'}
assert len(large['variable_positions']) == 8 and large['unrestricted_tuples'] == 1280
assert len(large['exact_blocks']) == 1
assert factors([(0,0,0),(1,0,0),(0,1,1),(1,1,1)], (0,1,2)) == [(0,), (1,2)]
# For C012, the two equally good positional assignments describe the same ring.
assert large['tied_state_assignments']['C012'] == 2
print('All alignment and factorisation checks passed.')
