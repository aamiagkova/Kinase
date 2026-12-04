import importlib
import json
import sys
from pathlib import Path

import pytest
from rdkit import Chem

from patent_app.config import GENERATOR_DIR
from patent_app.markush import run_discovery, run_markush_comparison
from patent_app.markush_compiler import canonical, compile_family, join, prepare_family, resolve_joint_constraints
from patent_app.markush_renderer import definitions, render_formula, verify_formula_display
from patent_app.rgroup_library import build_library, recommend

AUDIT_SETS = json.loads((Path(__file__).parent / "fixtures" / "markush_audit.json").read_text())


def records_for(name):
    return [{"id": identifier, "smiles": smiles} for identifier, smiles in AUDIT_SETS[name].items()]


@pytest.mark.parametrize("dataset", ["A", "B", "C"])
def test_standard_search_alignment_and_exact_formula_set(dataset, tmp_path):
    records = records_for(dataset)
    expected = {canonical(record["smiles"]) for record in records}
    comparison = run_markush_comparison(records, tmp_path)

    for variant, state in comparison["variants"].items():
        assert state["set_covered_records"] == len(records)
        assert state["aligned_families"] == len(state["selected_family_indices"])
        folder = tmp_path / "analysis" / "markush" / variant
        discovery = json.loads((folder / "discovery_result.json").read_text())
        alignment = json.loads((folder / "aligned" / "aligned.json").read_text())
        assets = json.loads((folder / "aligned" / "assets" / "markush" / "index.json").read_text())
        union = set()
        for index in state["selected_family_indices"]:
            assert alignment[str(index)]["status"] == "verified"
            family = prepare_family(discovery["families"][index], records, alignment[str(index)])
            compiled = compile_family(family, records, observed_only=True, studio=True)
            assert not compiled["hypothetical"]
            assert compiled["unobserved_combinations"] == 0
            verify_formula_display(family, compiled)
            union.update(compiled["graphs"])
        assert union == expected
        assert assets
        assert all(origin in {"generated_full_molecule", "generated_fragment"}
                   for asset in assets for origin in asset["coordinate_origin"])

        if variant == "wide" and dataset == "A":
            preferred = discovery["families"][state["default_family_index"]]
            core = Chem.MolFromSmiles(preferred["core"])
            assert any(atom.GetAtomicNum() == 0 and atom.GetNeighbors()[0].GetAtomicNum() == 8
                       for atom in core.GetAtoms())
            assert any(item["method"] == "Local MCS" for item in discovery["audit"])
        if variant == "wide" and dataset == "B":
            assert sum(entry["kind"] == "atom" for entry in definitions(family, compiled)) >= 2
        if variant == "wide" and dataset == "C":
            assert len(state["selected_family_indices"]) >= 2
            assert len(expected) == len(records)
            assert sum("@" in graph for graph in union) == 4


def test_formula_data_is_written_before_a_drawing_failure(tmp_path, monkeypatch):
    run_discovery(records_for("A"), tmp_path)
    folder = tmp_path / "analysis" / "markush"
    monkeypatch.syspath_prepend(str(GENERATOR_DIR))
    alignment = importlib.import_module("align")
    output = folder / "aligned.json"
    calls = []

    def fail_drawing(*args, **kwargs):
        calls.append(output.is_file() and (folder / "architecture.json").is_file())
        raise RuntimeError("drawing unavailable")

    monkeypatch.setattr(alignment, "render", fail_drawing)
    monkeypatch.setattr(sys, "argv", ["align.py", str(folder / "discovery_result.json"), str(output)])
    alignment.main()
    assert calls == [True]
    assert any(item["status"] == "verified" for item in json.loads(output.read_text()).values())
    assert "drawing unavailable" in (folder / "visualization.json").read_text()


def family_from_values(core, values):
    rows = {f"T{i}": {"R": value} for i, value in enumerate(values, 1)}
    records = [{"id": identifier, "smiles": join(core, [row["R"]])} for identifier, row in rows.items()]
    return prepare_family({"core": core, "allowed_rows": rows}, records), records


@pytest.mark.parametrize("kind,alternatives", [
    ("bond", ("CCC[*:1]", "CC=C[*:1]")),
    ("position", ("Cc1ccc([*:1])cc1", "Cc1cc([*:1])ccc1")),
])
def test_variable_bonds_or_attachment_positions(kind, alternatives):
    family, records = family_from_values("c1ccc([*:1])cc1", alternatives)
    exact = compile_family(family, records, observed_only=True, studio=True)
    assert kind in {item["kind"] for item in definitions(family, exact)}
    assert exact["covered"] == [record["id"] for record in records]
    verify_formula_display(family, exact)
    assert "<svg" in render_formula(family, exact)


def test_nested_substitution_and_bounded_library_scope():
    family, records = family_from_values(
        "c1ccc([*:1])cc1", ("CNC(=O)CC[*:1]", "CCNC(=O)CC[*:1]", "FCNC(=O)CC[*:1]")
    )
    assert family.get("nested_groups")
    exact = compile_family(family, records, observed_only=True, studio=True)
    assert len(exact["graphs"]) == 3
    verify_formula_display(family, exact)

    family, records = family_from_values("c1ccc(O[*:1])cc1", ("C[*:1]", "CC[*:1]"))
    key = next(iter(family["presentation"]))
    exact = compile_family(family, records, observed_only=True, studio=True)
    suggestions = recommend(exact["domains"][key], build_library())
    propyl = next(smiles for smiles, entry in suggestions.items() if entry["label"] == "propyl")
    expanded = {**family, "library_alternatives": {key: {propyl: suggestions[propyl]}}}
    broadened = compile_family(expanded, records, studio=True)
    assert len(broadened["hypothetical"]) == 1
    dictionary = definitions(expanded, broadened)
    symbol = dictionary[0]["symbol"]
    text = json.dumps([{symbol: "propyl"}], ensure_ascii=False)
    rules = resolve_joint_constraints(text, expanded, broadened, dictionary)
    constrained = compile_family({**expanded, "forbidden_combinations": rules}, records, studio=True)
    assert constrained["constraint_exclusions"] == 1
    assert set(constrained["graphs"]) == set(exact["graphs"])
