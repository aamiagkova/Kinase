"""Persistence and publication projection of a reviewed Markush formula."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

from jsonschema import Draft202012Validator

from patent_app.config import SCHEMA_PATH
from patent_app.dossier import dossier_from_structures, match_structure_records
from patent_app.markush_compiler import compile_family, nested_formulas
from patent_app.markush_renderer import combination_table, definitions, display_symbol, render_formula, verify_formula_display
from patent_app.storage import DOSSIER_LOCK, _write_json, load_dossier

APPROVED_FOLDER = Path("analysis/markush/approved")
FORMULA_ID = re.compile(r"F_STUDIO_[0-9a-f]{24}")


def _digest(payload):
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:24]


def scope_records(dossier, records):
    resolved = match_structure_records(dossier, records)
    if len({record["id"] for record in resolved}) != len(records):
        raise ValueError("Source IDs do not map to distinct dossier compound IDs")
    return resolved


def _scope_fields(family, compiled, records, designation):
    dictionary = definitions(family, compiled)
    table = combination_table(family, compiled, dictionary)
    source_coverage = set(compiled["covered"])
    fields = {
        "designation": designation, "variable_dictionary": dictionary, "joint_constraints": [],
        "coverage": [
            {"compound_id": record["id"], "membership": "verified_in" if record["id"] in source_coverage else "verified_out",
             "basis": "Exact isomeric graph reconstruction"}
            for record in records
        ],
    }
    if table:
        symbols = ", ".join(table["symbols"])
        choices = [f"({', '.join(row)})" for row in table["rows"]]
        fields["joint_constraints"] = [
            f"Only the listed combinations of ({symbols}) are included.",
            *choices,
        ]
        fields["combination_table"] = table
    return fields


def studio_candidate(family, compiled, records, identifier, asset, sources, designation="Formula (I)"):
    children = []
    for child_name, key, child in nested_formulas(family, records, compiled):
        child_fields = _scope_fields(family, child, records, designation[:-1] + child_name[-2:])
        child_fields["restricted_symbol"] = display_symbol(family["presentation"][key]["symbol"])
        children.append(child_fields)
    return {
        **_scope_fields(family, compiled, records, designation),
        "id": identifier, "asset_id": asset, "scaffold_smarts": compiled["core"],
        "additional_combinations": [
            f"Hypothetical structure with no source record: {graph}" for graph in compiled["hypothetical"]
        ],
        "embodiments": children, "status": "approved", "sources": sources,
    }


def write_formula_image(directory, relative, svg):
    path = directory / relative
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(dir=path.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(svg)
        os.replace(temporary_path, path)
    finally:
        temporary_path.unlink(missing_ok=True)


def approve_formula(directory, family, records, compiled, *, source=None, sheet=None, expanded=False):
    return _save_formulas(directory, [(family, compiled)], records, "approved", source, sheet, expanded)[0]


def save_formula_set(directory, families, records, *, approve=False, source=None, sheet=None):
    entries = [(family, compile_family(family, records, observed_only=True, studio=True)) for family in families]
    if not entries or set().union(*(set(scope["covered"]) for _, scope in entries)) != {r["id"] for r in records}:
        raise ValueError("The formula set does not cover the complete structure input.")
    return _save_formulas(directory, entries, records, "approved" if approve else "proposed", source, sheet, False)


def _save_formulas(directory, entries, records, status, source, sheet, expanded):
    with DOSSIER_LOCK:
        dossier = load_dossier(directory)
        if dossier is None:
            if source is None:
                raise ValueError("Select an uploaded structure set to create the dossier")
            dossier = dossier_from_structures(directory.name, source, records, sheet)
        resolved = scope_records(dossier, records)
        ids = dict(zip((row["id"] for row in records), (row["id"] for row in resolved), strict=True))
        pending, formula_ids, combined_sources = [], [], []
        for number, (family, compiled) in enumerate(entries, 1):
            designation = "Formula (I)" if number == 1 else f"Formula ({_roman(number)})"
            if not compiled["covered"]:
                raise ValueError("At least one source compound must be covered before approval")
            if (compiled["unobserved_combinations"] or family.get("library_alternatives")) and not expanded:
                raise ValueError("Explicit approval is required for unobserved combinations or library alternatives")
            fresh = compile_family(family, records, compiled["domains"], compiled["observed_only"], studio=True)
            if fresh != compiled:
                raise ValueError("The reviewed formula has changed")
            verify_formula_display(family, fresh)
            family = {**family, "allowed_rows": {ids[key]: row for key, row in family["allowed_rows"].items()}}
            verified = compile_family(family, resolved, fresh["domains"], fresh["observed_only"], studio=True)
            if (verified["graphs"] != fresh["graphs"] or verified["allowed"] != fresh["allowed"]
                    or verified["covered"] != [ids[key] for key in fresh["covered"]]):
                raise ValueError("The dossier structures changed during approval")
            state = {"family": family, "compiled": verified, "input_ids": [record["id"] for record in resolved]}
            if source and source["filename"].lower().endswith(".sdf"):
                state["reference_source_id"] = source["id"]
            if designation != "Formula (I)":
                state["designation"] = designation
            token = _digest(state)
            identifier, asset = "F_STUDIO_" + token, "IMG_STUDIO_" + token
            covered = set(verified["covered"])
            sources = [locator for row in dossier["compound_registry"] if row["id"] in covered
                       for locator in row["sources"]]
            entry = studio_candidate(family, verified, resolved, identifier, asset, sources, designation)
            previous = next((row for row in dossier["markush_candidates"] if row["id"] == identifier), {})
            entry["status"] = "approved" if previous.get("status") == "approved" else status
            relative = APPROVED_FOLDER / f"{asset}.svg"
            asset_record = {
                "id": asset, "kind": "formula", "path": relative.as_posix(), "format": "svg",
                "subject_ids": verified["covered"], "verification": "machine_generated", "sources": sources,
            }
            dossier["markush_candidates"] = [
                row for row in dossier["markush_candidates"] if row["id"] != identifier
            ] + [entry]
            dossier["structure_assets"] = [
                row for row in dossier["structure_assets"] if row["id"] != asset
            ] + [asset_record]
            formula_ids.append(identifier)
            combined_sources.extend(sources)
            pending.append((relative, render_formula(family, verified), identifier, state))
        if len(entries) > 1:
            set_status = "approved" if dossier["approved_scope"].get("selected_formula_ids") == formula_ids else status
            dossier["generated_formula_set"] = {"formula_ids": formula_ids, "covered_count": len(records),
                                                "input_count": len(records), "status": set_status}
        if status == "approved":
            dossier["approved_scope"].pop("selected_formula_ids", None)
            dossier["approved_scope"].update(status="approved", selected_formula_id=formula_ids[0],
                                             approved_species_ids=[], claim_categories=["compound"], sources=combined_sources)
            if len(entries) > 1:
                dossier["approved_scope"]["selected_formula_ids"] = formula_ids
        dossier["dossier_version"] = "markush-" + _digest(
            {key: value for key, value in dossier.items() if key != "dossier_version"}
        )
        Draft202012Validator(json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))).validate(dossier)
        for relative, svg, identifier, state in pending:
            write_formula_image(directory, relative, svg)
            _write_json(directory / APPROVED_FOLDER / (identifier + ".json"), state)
        _write_json(directory / "dossier.json", dossier)
    return formula_ids


def _roman(number):
    result = ""
    for value, symbol in ((1000,"M"), (900,"CM"), (500,"D"), (400,"CD"), (100,"C"), (90,"XC"),
                          (50,"L"), (40,"XL"), (10,"X"), (9,"IX"), (5,"V"), (4,"IV"), (1,"I")):
        count, number = divmod(number, value)
        result += symbol * count
    return result


def read_studio_scope(directory, dossier, candidate):
    identifier = candidate["id"]
    if not FORMULA_ID.fullmatch(identifier):
        raise ValueError("Invalid formula ID")
    state = json.loads((directory / APPROVED_FOLDER / (identifier + ".json")).read_text(encoding="utf-8"))
    if identifier != "F_STUDIO_" + _digest(state):
        raise ValueError("The saved formula was modified")
    registry = {row["id"]: row["smiles"] for row in dossier["compound_registry"]}
    records = [{"id": key, "smiles": registry[key]} for key in state["input_ids"]]
    family, old = state["family"], state["compiled"]
    fresh = compile_family(family, records, old["domains"], old["observed_only"], studio=True)
    if (fresh != old or studio_candidate(family, fresh, records, identifier, candidate["asset_id"],
                                         candidate["sources"], state.get("designation", "Formula (I)"))
                         != {**candidate, "status": "approved"}):
        raise ValueError("The selected formula is stale")
    return family, fresh, records



def approved_alternative_drawings(directory, formula):
    """Resolve local references for an approved or published Studio formula."""
    from patent_app.markush_depiction import alternative_source_drawings
    from patent_app.publication import private_id, publication_secret

    if directory is None:
        return {}
    try:
        dossier = load_dossier(directory)
        if not dossier:
            return {}
        scope = dossier.get("approved_scope", {})
        selected_ids = scope.get("selected_formula_ids") or [scope.get("selected_formula_id")]
        selected_ids += dossier.get("generated_formula_set", {}).get("formula_ids", [])
        secret = publication_secret(directory) if formula["id"].startswith("FORMULA_") else None
        selected = next((identifier for identifier in selected_ids
                         if identifier and FORMULA_ID.fullmatch(identifier)
                         and (formula["id"] == identifier or
                              (secret and formula["id"] == private_id(secret, "FORMULA", identifier)))), None)
        if not selected:
            return {}
        candidate = next(item for item in dossier["markush_candidates"] if item["id"] == selected)
        family, _, records = read_studio_scope(directory, dossier, candidate)
        state = json.loads((directory / APPROVED_FOLDER / (selected + ".json")).read_text(encoding="utf-8"))
        wanted = {item["smiles"] for variable in formula["variable_dictionary"]
                  for item in variable.get("structures", [])}
        return alternative_source_drawings(directory, family, records, wanted, state.get("reference_source_id"))
    except (OSError, ValueError, RuntimeError, KeyError, StopIteration):
        return {}
