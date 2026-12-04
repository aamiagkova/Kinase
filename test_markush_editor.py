import json
from pathlib import Path

import pytest
from rdkit import Chem

from patent_app.intake import records_for_source
from patent_app.markush import run_markush_comparison
from patent_app.markush_editor import (
    add_r_group_placeholder,
    editor_fingerprint,
    editor_state_path,
    initial_editor_state,
    load_editor_state,
    markush_variant_counts,
    molfile_atom_options,
    remove_r_group_placeholder,
    save_editor_state,
    validate_single_molecule,
)


def _two_port_family():
    return {
        "method": "MMPA",
        "core": "c1ccccc1[*:1].c1ccccc1[*:2]",
        "allowed_rows": {
            "C001": {"R": "CC[*:1]C[*:2]"},
            "C002": {"R": "CO[*:1]C[*:2]"},
        },
    }


def test_initial_markush_core_labels_multi_attachment_group_consistently():
    state = initial_editor_state(_two_port_family(), 3, "wide", 0.3)

    assert state["variant"] == "wide"
    assert state["covered_ids"] == ["C001", "C002"]
    assert [group["label"] for group in state["r_groups"]] == ["R1"]
    assert state["r_groups"][0]["port_maps"] == [1, 2]
    molecule = Chem.MolFromMolBlock(state["molfile"], removeHs=False)
    assert len(Chem.GetMolFrags(molecule)) == 1
    bridges = [
        atom
        for atom in molecule.GetAtoms()
        if atom.GetAtomicNum() == 0 and atom.GetProp("dummyLabel") == "R1"
    ]
    assert len(bridges) == 1
    assert bridges[0].GetDegree() == 2
    assert molfile_atom_options(state["molfile"])


def test_multi_port_group_connects_core_to_standalone_port():
    family = {
        **_two_port_family(),
        "core": "c1ccccc1[*:1].[*:2]",
    }

    state = initial_editor_state(family, 0, "wide", 0.3)
    molecule = Chem.MolFromMolBlock(state["molfile"], removeHs=False)

    assert len(Chem.GetMolFrags(molecule)) == 1


def test_markush_editor_can_add_and_remove_r_group_placeholders():
    state = initial_editor_state(_two_port_family(), 0, "wide", 0.3)
    anchor_index = molfile_atom_options(state["molfile"])[0][0]

    with_added = add_r_group_placeholder(state["molfile"], "R2", anchor_index)
    assert "R2" in with_added
    without_added = remove_r_group_placeholder(with_added, "R2")
    assert "R2" not in without_added
    validate_single_molecule(without_added)
    with pytest.raises(ValueError, match="one connected molecule"):
        remove_r_group_placeholder(without_added, "R1")


def test_legacy_multi_port_state_is_migrated_to_one_connected_bridge(tmp_path):
    family = _two_port_family()
    initial = initial_editor_state(family, 0, "wide", 0.3)
    legacy = Chem.MolFromSmiles(family["core"])
    for atom in legacy.GetAtoms():
        if atom.GetAtomicNum() == 0:
            atom.SetProp("dummyLabel", "R1")
    legacy_molfile = Chem.MolToMolBlock(legacy, forceV3000=True)
    saved = {**initial, "molfile": legacy_molfile}
    path = tmp_path / "legacy-state.json"
    path.write_text(json.dumps(saved), encoding="utf-8")

    migrated = load_editor_state(path, initial)
    molecule = Chem.MolFromMolBlock(migrated["molfile"], removeHs=False)

    assert len(Chem.GetMolFrags(molecule)) == 1
    assert sum(
        atom.GetAtomicNum() == 0
        and atom.GetProp("dummyLabel") == "R1"
        for atom in molecule.GetAtoms()
    ) == 1


def test_editor_state_rejects_disconnected_molfiles(tmp_path):
    disconnected = Chem.MolFromSmiles("CC.O")
    state = {
        "state_version": 1,
        "molfile": Chem.MolToMolBlock(disconnected),
        "r_groups": [],
    }

    with pytest.raises(ValueError, match="one connected molecule"):
        save_editor_state(tmp_path / "state.json", state, tmp_path)


def test_variant_counts_separate_observed_combinations_from_independent_product():
    groups = [
        {
            "label": "R1",
            "source_names": ["R1"],
            "observed_alternatives": ["C[*:1]", "N[*:1]"],
        },
        {
            "label": "R2",
            "source_names": ["R2"],
            "observed_alternatives": ["F[*:2]", "Cl[*:2]", "Br[*:2]"],
        },
    ]
    members = {
        "C001": {"R1": "C[*:1]", "R2": "F[*:2]"},
        "C002": {"R1": "N[*:1]", "R2": "F[*:2]"},
        "C003": {"R1": "C[*:1]", "R2": "Cl[*:2]"},
        "C004": {"R1": "C[*:1]", "R2": "F[*:2]"},
    }

    counts = markush_variant_counts(groups, members)

    assert counts["option_counts"] == [("R1", 2), ("R2", 3)]
    assert counts["independent_combinations"] == 6
    assert counts["observed_combinations"] == 3


def test_variant_count_is_unavailable_when_a_group_has_no_observed_options():
    counts = markush_variant_counts(
        [
            {
                "label": "R1",
                "source_names": [],
                "observed_alternatives": [],
            }
        ],
        {},
    )

    assert counts["independent_combinations"] is None
    assert counts["missing_groups"] == ["R1"]


def test_editor_state_round_trips_only_within_project(tmp_path):
    fingerprint = "a" * 64
    path = editor_state_path(tmp_path, fingerprint, "narrow", 2)
    state = initial_editor_state(_two_port_family(), 2, "narrow", 0.75)

    save_editor_state(path, state, tmp_path)

    assert load_editor_state(path, {}) == state
    assert json.loads(path.read_text(encoding="utf-8"))["family_index"] == 2


def test_family_changes_receive_separate_editor_state():
    family = _two_port_family()

    original = editor_fingerprint("a" * 64, "wide", 0.3, family)
    changed = editor_fingerprint(
        "a" * 64,
        "wide",
        0.3,
        {**family, "allowed_rows": {"C003": {"R": "CN[*:1]C[*:2]"}}},
    )

    assert original != changed


def test_example_sdf_builds_distinct_wide_and_narrow_proposals(tmp_path):
    source = Path(__file__).resolve().parents[1] / "ISM mols (2).sdf"
    records = records_for_source(source)

    comparison = run_markush_comparison(
        records,
        tmp_path,
        reference_sdf=source,
        wide_fraction=0.3,
        narrow_fraction=0.75,
    )

    wide = comparison["variants"]["wide"]
    narrow = comparison["variants"]["narrow"]
    assert len(records) == 15
    assert wide["covered_records"] == 15
    assert narrow["covered_records"] == 7
    assert wide["family_count"] > narrow["family_count"]
    assert (
        tmp_path / "analysis" / "markush" / "wide" / "aligned" / "assets" / "markush"
    ).is_dir()
    assert (
        tmp_path / "analysis" / "markush" / "narrow" / "aligned" / "assets" / "markush"
    ).is_dir()
