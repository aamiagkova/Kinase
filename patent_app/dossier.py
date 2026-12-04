import copy
import hashlib
import json
import math
import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from rdkit import Chem

from patent_app.config import SCHEMA_PATH


def validate_dossier_file(
    dossier_path: Path,
    validator_path: Path,
    schema_path: Path = SCHEMA_PATH,
) -> dict[str, Any]:
    if not dossier_path.is_file():
        return {"status": "blocked", "details": "Dossier file is missing."}
    if not validator_path.is_file():
        return {"status": "blocked", "details": "Dossier validator is missing."}
    try:
        result = subprocess.run(
            [
                sys.executable,
                str(validator_path),
                str(dossier_path),
                "--schema",
                str(schema_path),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {"status": "error", "details": "Dossier validation timed out."}
    if result.returncode == 0:
        return {"status": "pass", "details": result.stdout.strip()}
    return {
        "status": "fail",
        "details": (result.stdout + result.stderr).strip() or "Validator failed without details.",
    }


def dossier_overview(dossier: dict[str, Any]) -> dict[str, Any]:
    results = dossier.get("assay_results", [])
    result_statuses = Counter(item.get("status", "unknown") for item in results)
    report = dossier.get("validation_report", {})
    checks = [
        {
            "name": item.get("name", "Unnamed check"),
            "status": item.get("status", "unknown"),
        }
        for item in report.get("checks", [])
    ]
    issues = [
        {
            "id": issue.get("id", "unidentified"),
            "severity": issue.get("severity", "unknown"),
            "affected_sections": issue.get("affected_sections", []),
        }
        for issue in report.get("issues", [])
    ]
    scope = dossier.get("approved_scope", {})
    return {
        "project_id": dossier.get("project_id"),
        "dossier_version": dossier.get("dossier_version"),
        "schema_version": dossier.get("schema_version"),
        "compound_count": len(dossier.get("compound_registry", [])),
        "source_count": len(dossier.get("source_registry", [])),
        "assay_record_count": len(results),
        "assay_status_counts": dict(result_statuses),
        "formula_candidate_count": len(dossier.get("markush_candidates", [])),
        "scope_status": scope.get("status", "unknown"),
        "selected_formula_id": scope.get("selected_formula_id"),
        "disclosure_policy": {
            "activity_representation": dossier.get("disclosure_policy", {}).get(
                "activity_representation", "unknown"
            ),
            "approval_status": dossier.get("disclosure_policy", {}).get(
                "approval_status", "unknown"
            ),
            "allow_exact_values_in_patent": dossier.get("disclosure_policy", {}).get(
                "allow_exact_values_in_patent", False
            ),
        },
        "checks": checks,
        "issues": issues,
    }


def candidate_overview(dossier: dict[str, Any]) -> list[dict[str, Any]]:
    summaries = []
    for candidate in dossier.get("markush_candidates", []):
        memberships = Counter(
            item.get("membership", "unknown") for item in candidate.get("coverage", [])
        )
        summaries.append(
            {
                "id": candidate.get("id", "unidentified"),
                "status": candidate.get("status", "unknown"),
                "asset_id": candidate.get("asset_id"),
                "covered_compounds": len(candidate.get("coverage", [])),
                "verified_in": memberships.get("verified_in", 0),
                "verified_out": memberships.get("verified_out", 0),
                "unresolved": memberships.get("unresolved", 0),
                "combination_count": len(candidate.get("additional_combinations", [])),
            }
        )
    return summaries


def patent_prompt_dossier(dossier: dict[str, Any]) -> dict[str, Any]:
    """Return a copy suitable for a category-only patent drafting prompt."""
    result = copy.deepcopy(dossier)
    policy = result.get("disclosure_policy", {})
    exact_values_allowed = (
        policy.get("approval_status") == "approved"
        and policy.get("allow_exact_values_in_patent") is True
        and policy.get("activity_representation") in {"numeric", "both"}
    )
    if exact_values_allowed:
        return result

    safe_results = []
    for item in result.get("assay_results", []):
        safe_results.append(
            {
                key: item[key]
                for key in (
                    "id",
                    "compound_id",
                    "assay_id",
                    "status",
                    "category",
                    "evidence_origin",
                    "unit",
                    "batch_id",
                    "replicates",
                    "measurement_context",
                    "sources",
                )
                if key in item
            }
        )
    result["assay_results"] = safe_results
    result["patent_drafting_notice"] = (
        "Exact assay values and qualifiers are omitted because current disclosure "
        "approval does not permit their inclusion in patent-facing output."
    )
    return result


def load_dossier(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Dossier JSON must be an object.")
    return value


def structure_registry_id(identifier: str) -> str:
    import hashlib
    import re

    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*", identifier):
        return identifier
    return "CMP_" + hashlib.sha256(identifier.encode("utf-8")).hexdigest()[:24]


def dossier_from_structures(project_id, source, records, sheet=None):
    """Build a dossier with only the evidence supplied by a structure upload."""
    source_id = source["id"]
    compounds = []
    for index, record in enumerate(records, start=1):
        identifier = structure_registry_id(record["id"])
        locator = f"Structure record {index}" if not sheet else f"Worksheet {sheet}, structure record {index}"
        compounds.append({
            "id": identifier, "compound_no": index,
            "aliases": [record["id"]] if identifier != record["id"] else [],
            "smiles": record["smiles"], "inchikey": None, "molecular_formula": None,
            "structure_asset_id": None, "role": "candidate", "form": None,
            "synthesis_status": "unresolved", "characterisation_status": "unresolved",
            "sources": [{"source_id": source_id, "locator": locator}],
        })
    if len({record["id"] for record in compounds}) != len(records):
        raise ValueError("Source IDs do not map to distinct dossier compound IDs")
    return {
        "schema_version": "2.0", "dossier_version": "structures", "project_id": f"PROJECT_{project_id}",
        "source_registry": [{
            "id": source_id, "filename": source["filename"], "sha256": source["sha256"],
            "role": "primary", "notes": None,
        }],
        "compound_registry": compounds, "structure_assets": [], "synthetic_routes": [],
        "intermediates": [], "characterisation": [], "assay_protocols": [], "assay_results": [],
        "scaffold_analysis": {"status": "not_run", "method": None, "output": None, "sources": []},
        "markush_candidates": [], "proposed_uses": [],
        "approved_scope": {
            "status": "pending", "selected_formula_id": None, "approved_species_ids": [],
            "claim_categories": [], "jurisdiction_profile": None, "sources": [],
        },
        "disclosure_policy": {
            "activity_representation": "pending", "approval_status": "proposed",
            "allow_exact_values_in_patent": None, "category_rules": [], "notes": None,
        },
        "validation_report": {"checks": [], "issues": []},
    }


def molecular_identity(smiles):
    """Exact isomeric identity with source atom labels removed."""
    params = Chem.SmilesParserParams()
    params.parseName = False
    params.allowCXSMILES = False
    molecule = Chem.MolFromSmiles(smiles, params) if isinstance(smiles, str) and smiles else None
    if molecule is None:
        raise ValueError("Invalid molecular structure")
    for atom in molecule.GetAtoms():
        atom.SetAtomMapNum(0)
    return Chem.MolToSmiles(Chem.RemoveHs(molecule), isomericSmiles=True)


def _alias_key(value):
    return re.sub(r"(?i)^(?:compound|соединение|molecule)\s+(?:no\.?\s*|[№#]\s*)?",
                  "", value.strip(), count=1).casefold()


def match_structure_records(dossier, records):
    by_structure = defaultdict(list)
    for compound in dossier["compound_registry"]:
        if compound.get("smiles"):
            by_structure[molecular_identity(compound["smiles"])].append(compound)
    resolved = []
    for row in records:
        label = _alias_key(row["id"])
        candidates = by_structure[molecular_identity(row["smiles"])]
        exact_label = [item for item in candidates if label in
                       {_alias_key(name) for name in [item["id"], *item.get("aliases", [])]}]
        if len(exact_label or candidates) != 1:
            raise ValueError("A source structure has no unambiguous match in the compound registry.")
        match = (exact_label or candidates)[0]
        resolved.append({"id": match["id"], "smiles": match["smiles"]})
    return resolved


def carry_registry_aliases(dossier, previous):
    """Keep historical labels when a replacement registry explicitly keeps the same molecule."""
    if not previous:
        return dossier

    def identities(records):
        entries = defaultdict(list)
        for row in records:
            if row.get("smiles"):
                try:
                    entries[molecular_identity(row["smiles"]), row.get("form")].append(row)
                except ValueError:
                    continue
        return entries

    revised = copy.deepcopy(dossier)
    old = identities(previous["compound_registry"])
    for identity, rows in identities(revised["compound_registry"]).items():
        prior = old.get(identity, [])
        if len(rows) == len(prior) == 1:
            compound, record = rows[0], prior[0]
            compound["aliases"] = list(dict.fromkeys([
                *compound["aliases"], *[name for name in [record["id"], *record["aliases"]]
                                        if name != compound["id"]]
            ]))
    return revised


def _import_id(kind, *values):
    digest = hashlib.sha256(json.dumps(values, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:24]
    return f"INGEST_{kind}_{digest}"


_RESULT_NUMBER = r"[-+]?(?:\d+(?:[.,]\d*)?|[.,]\d+)(?:[eE][-+]?\d+)?"
_RESULT_STATUSES = {"reported", "not_reported", "not_tested", "not_determined", "below_quantification", "conflicting"}
_MISSING_ACTIVITY = {
    "nt": "not_tested", "not tested": "not_tested", "не тестировалось": "not_tested",
    "nd": "not_determined", "not determined": "not_determined", "не определено": "not_determined",
    "nr": "not_reported", "not reported": "not_reported", "не указано": "not_reported",
}


def _result_fields(fields, unit):
    value = fields.get("value", fields.get("raw_value"))
    category = fields.get("category")
    status = fields.get("status", "").casefold().replace(" ", "_")
    if status and status not in _RESULT_STATUSES:
        raise ValueError("Unknown assay result status")
    raw = fields.get("raw_value", value)
    first = upper = qualifier = None
    missing_status = _MISSING_ACTIVITY.get(value.strip().casefold()) if value else None
    if value and value.strip().casefold().startswith("not reported in "):
        missing_status = "not_reported"
    if missing_status:
        status = status or missing_status
    elif value and (value.strip() not in {"-", "—", "–"}):
        stripped = value.strip().replace("≤", "<=").replace("≥", ">=")
        stripped = re.sub(rf"\s*{re.escape(unit)}$", "", stripped, flags=re.IGNORECASE) if unit != "1" else stripped
        interval = re.fullmatch(rf"({_RESULT_NUMBER})\s*(?:–|—|\s-\s|\.\.)\s*({_RESULT_NUMBER})", stripped)
        numeric = re.fullmatch(rf"(<=|>=|[<>=])?\s*({_RESULT_NUMBER})", stripped)
        if interval:
            first, upper = (float(part.replace(",", ".")) for part in interval.groups())
            qualifier = "interval"
        elif numeric:
            qualifier = numeric[1] or fields.get("qualifier") or "="
            first = float(numeric[2].replace(",", "."))
            if qualifier == "interval" and fields.get("upper_value"):
                upper = float(fields["upper_value"].replace(",", "."))
    if qualifier not in {None, "=", "<", "<=", ">", ">=", "interval"} or (
        qualifier == "interval" and (upper is None or upper < first)
    ) or any(not math.isfinite(number) for number in (first, upper) if number is not None):
        raise ValueError("Invalid assay measurement or interval")
    status = status or ("reported" if category or (raw and raw.strip() not in {"-", "—", "–"})
                        else "not_reported")
    if status in {"not_reported", "not_tested", "not_determined"} and (first is not None or category):
        raise ValueError("Missing assay result status conflicts with the supplied measurement")
    replicates = int(fields["replicates"]) if fields.get("replicates") else None
    if replicates is not None and replicates < 1:
        raise ValueError("Replicate count must be positive")
    return {"status": status, "value": first, "upper_value": upper, "qualifier": qualifier,
            "category": category, "raw_value": raw, "replicates": replicates,
            "batch_id": fields.get("batch_id"), "uncertainty": fields.get("uncertainty")}


def merge_source_evidence(project_id, original, sources):
    """Merge supplied rows in two passes, retaining origins and ambiguous rows for review."""
    from patent_app.intake import activity_fields

    if original is None and not any(fields.get("smiles") for _, rows in sources for _, fields in rows):
        return None, ["Register a structure set before matching compound evidence."] if sources else []
    dossier = copy.deepcopy(original) if original else dossier_from_structures(project_id, sources[0][0], [])
    managed_sources = {source["id"] for source, _ in sources}
    managed_subjects = {
        collection: {row[subject] for row in dossier[collection] if row["id"].startswith("INGEST_")}
        for collection, subject in (("synthetic_routes", "compound_id"), ("characterisation", "subject_id"))
    }
    for collection in ("synthetic_routes", "intermediates", "characterisation", "assay_protocols", "assay_results"):
        dossier[collection] = [record for record in dossier[collection] if not record["id"].startswith("INGEST_")]
    for record in dossier["assay_protocols"]:
        record["raw_paragraphs"] = [paragraph for paragraph in record["raw_paragraphs"]
                                    if paragraph["locator"]["source_id"] not in managed_sources]
        record["sources"] = [source for source in record["sources"] if source["source_id"] not in managed_sources]
    for compound in dossier["compound_registry"]:
        compound["sources"] = [source for source in compound["sources"] if source["source_id"] not in managed_sources]
    registry = {item["id"]: item for item in dossier["compound_registry"]}
    identities, aliases = defaultdict(set), defaultdict(set)
    for key, item in registry.items():
        if item.get("smiles"):
            try:
                identities[molecular_identity(item["smiles"])].add(key)
            except ValueError:
                continue
        for alias in [key, *item["aliases"]]:
            aliases[_alias_key(alias)].add(key)
    next_number = max((item["compound_no"] for item in registry.values()), default=0) + 1
    known_sources = {source["id"] for source in dossier["source_registry"]}
    entries, issues = [], []
    for source, rows in sources:
        if source["id"] not in known_sources:
            dossier["source_registry"].append({**{key: source[key] for key in ("id", "filename", "sha256")},
                                                "role": "primary", "notes": None})
        for locator, fields in rows:
            if fields.get("project_memo"):
                next(item for item in dossier["source_registry"] if item["id"] == source["id"])["notes"] = fields["project_memo"]
                continue
            origin = {"source_id": source["id"], "locator": locator}
            context = f"{source['filename']}, {locator}"
            if fields.get("error"):
                issues.append(f"{context}: {fields['error']}")
                continue
            labels = list(dict.fromkeys([*fields.get("aliases", []), *([fields["compound_id"]]
                                                                     if fields.get("compound_id") else [])]))
            key = None
            if fields.get("smiles"):
                try:
                    structure = molecular_identity(fields["smiles"])
                except ValueError as error:
                    issues.append(f"{context}: {error}")
                    continue
                possible = identities[structure]
                named = set().union(*(aliases[_alias_key(label)] for label in labels))
                candidates = possible.intersection(named) or possible
                if len(candidates) > 1:
                    issues.append(f"{context}: structure matches multiple registered compounds.")
                    continue
                if candidates:
                    key = next(iter(candidates))
                else:
                    key = _import_id("COMPOUND", structure)
                    compound = dossier_from_structures(project_id, source, [{"id": key, "smiles": structure}])[
                        "compound_registry"
                    ][0]
                    compound.update(compound_no=next_number, sources=[])
                    registry[key] = compound
                    dossier["compound_registry"].append(compound)
                    possible.add(key)
                    next_number += 1
                compound = registry[key]
                if origin not in compound["sources"]:
                    compound["sources"].append(origin)
                for label in labels:
                    if label != key and label not in compound["aliases"]:
                        compound["aliases"].append(label)
                    aliases[_alias_key(label)].add(key)
                    if len(aliases[_alias_key(label)]) > 1:
                        issues.append(f"{context}: source ID {label!r} is used for different compounds.")
            entries.append((key, labels, origin, context, fields))

    assays = {item["id"]: item for item in dossier["assay_protocols"]}
    observations, result_groups = {}, defaultdict(list)
    methods = []
    shared_methods = []
    for key, labels, origin, context, fields in entries:
        if fields.get("shared_assay_name"):
            shared_methods.append((fields, origin, context))
            continue
        activity = list(activity_fields(fields))
        if key is None and labels:
            matched = set().union(*(aliases[_alias_key(label)] for label in labels))
            if not matched and fields.get("reference_sample") and activity:
                label = labels[0]
                identifier = _import_id("REFERENCE", _alias_key(label))
                reference = next((row for row in dossier["compound_registry"] if row["id"] == identifier), None)
                if reference is None:
                    reference = {
                        "id": identifier, "compound_no": next_number, "aliases": [label], "role": "comparator",
                        "smiles": None, "inchikey": None, "molecular_formula": None, "structure_asset_id": None,
                        "form": None, "synthesis_status": "unresolved", "characterisation_status": "unresolved",
                        "sources": [],
                    }
                    dossier["compound_registry"].append(reference)
                    registry[identifier] = reference
                    next_number += 1
                aliases[_alias_key(label)].add(identifier)
                matched.add(identifier)
            if len(matched) != 1:
                if activity or fields.get("synthesis") or fields.get("characterisation") or fields.get("absence_note"):
                    issues.append(f"{context}: no unique structure for source compound {labels[0]!r}.")
                continue
            key = next(iter(matched))
            if fields.get("reference_sample") and origin not in registry[key]["sources"]:
                registry[key]["sources"].append(origin)
        if key and fields.get("absence_note"):
            compound = registry[key]
            if compound["synthesis_status"] == "unresolved":
                compound["synthesis_status"] = "not_documented"
            if compound["characterisation_status"] == "unresolved":
                compound["characterisation_status"] = "not_reported"
            if origin not in compound["sources"]:
                compound["sources"].append(origin)
            next(item for item in dossier["source_registry"] if item["id"] == origin["source_id"])["notes"] = fields["absence_note"]
        for field, group, kind in (("synthesis", "synthetic_routes", "ROUTE"),
                                   ("characterisation", "characterisation", "CHAR")):
            if not fields.get(field) or key is None:
                continue
            paragraphs = _paragraphs(fields[field], origin)
            identifier = _import_id(kind, key, origin)
            if field == "synthesis":
                record = {"id": identifier, "compound_id": key, "status": fields.get("route_status", "documented_raw") if isinstance(fields.get("synthesis"), list) else "documented_raw",
                          "raw_paragraphs": paragraphs, "scheme_asset_ids": [], "steps": [], "sources": [origin]}
                if record["status"] == "documented_raw":
                    registry[key]["synthesis_status"] = "documented"
            else:
                text = "\n".join(item["text"] for item in paragraphs)
                record = {"id": identifier, "subject_id": key, "method": "other", "raw_text": text,
                          "parsed_fields": None, "status": "reported_raw", "sources": [origin]}
                registry[key]["characterisation_status"] = "reported"
            dossier[group].append(record)
            if field == "synthesis":
                intermediates = {}
                for entry in fields.get("stage_analytics", []):
                    subject = key
                    stage = entry["stage"]
                    location = {**origin, "locator": entry["location"]}
                    if not entry["final"]:
                        subject = _import_id("INTERMEDIATE", identifier, stage)
                        if stage not in intermediates:
                            intermediates[stage] = subject
                            dossier["intermediates"].append({
                                "id": subject, "name": entry["product"], "smiles": None, "asset_id": None,
                                "route_ids": [identifier], "steps": [], "sources": [location], "status": "proposed",
                            })
                    else:
                        registry[key]["characterisation_status"] = "reported"
                    dossier["characterisation"].append({
                        "id": _import_id("CHAR", subject, location), "subject_id": subject,
                        "method": "other", "raw_text": entry["text"], "parsed_fields": {"stage": stage},
                        "status": "reported_raw", "sources": [location],
                    })
        if fields.get("planned_protocol") is True and isinstance(fields.get("assay_protocol"), list):
            identifier = _import_id("PLANNED_ASSAY", origin)
            assays[identifier] = {"id": identifier, "name": fields["assay_id"], "system": "Unspecified",
                                  "endpoint": "Unspecified", "unit": "Unspecified",
                                  "parameters": {"execution_status": "planned"},
                                  "raw_paragraphs": _paragraphs(fields["assay_protocol"], origin),
                                  "sources": [origin]}
            continue
        for observation in activity:
            if observation.get("implicit_assay"):
                location = origin["locator"].rsplit(", row", 1)[0] if ", row" in origin["locator"] else "source data"
                observation = {**observation, "assay_id": _import_id(
                    "ASSAY_LABEL", origin["source_id"], location, observation["endpoint"],
                )}
            methods.append((key, observation, origin, context))

    def assay_matches(label, endpoint, unit):
        return [item for item in assays.values()
                if label.casefold() in {item["id"].casefold(), item["name"].casefold()}
                and (not endpoint or item["endpoint"].casefold() == endpoint.casefold())
                and (not unit or item["unit"] == unit)]

    # Index explicit assay definitions first so category-only and prose records
    # can resolve independently of upload order.
    for key, fields, origin, context in methods:
        label, endpoint, unit = (fields.get(name) for name in ("assay_id", "endpoint", "unit"))
        if not unit or not endpoint or assay_matches(label, endpoint, unit):
            continue
        identifier = _import_id("ASSAY", label.casefold(), endpoint.casefold(), unit)
        assays[identifier] = {"id": identifier, "name": label, "system": fields.get("system") or "Unspecified",
                              "endpoint": endpoint, "unit": unit, "raw_paragraphs": [], "parameters": {}, "sources": []}
    for key, fields, origin, context in methods:
        label, endpoint, unit = (fields.get(name) for name in ("assay_id", "endpoint", "unit"))
        if unit and not endpoint and not assay_matches(label, None, unit):
            identifier = _import_id("ASSAY", label.casefold(), "unspecified", unit)
            assays[identifier] = {"id": identifier, "name": label, "system": fields.get("system") or "Unspecified",
                                  "endpoint": "Unspecified", "unit": unit, "raw_paragraphs": [],
                                  "parameters": {}, "sources": []}
    for note, origin, context in shared_methods:
        related = assay_matches(note["assay_id"], None, None)
        if not related:
            issues.append(f"{context}: no matching result table for this method.")
        for assay in related:
            methods.append((None, {**note, "endpoint": assay["endpoint"], "unit": assay["unit"]}, origin, context))
    for key, fields, origin, context in methods:
        label, endpoint, unit = (fields.get(name) for name in ("assay_id", "endpoint", "unit"))
        matched = assay_matches(label, endpoint, unit)
        if len(matched) != 1:
            issues.append(f"{context}: assay {label!r} needs an unambiguous endpoint and unit.")
            continue
        assay = matched[0]
        if origin not in assay["sources"]:
            assay["sources"].append(origin)
        if fields.get("assay_protocol"):
            assay["raw_paragraphs"].extend(_paragraphs(fields["assay_protocol"], origin))
        if not any(fields.get(field) for field in ("value", "raw_value", "category", "status")):
            continue
        if key is None:
            issues.append(f"{context}: assay result has no matched compound.")
            continue
        try:
            measurement = _result_fields(fields, assay["unit"])
        except ValueError as error:
            issues.append(f"{context}: {error}")
            continue
        if fields.get("measurement_context"):
            measurement["measurement_context"] = fields["measurement_context"]
        if fields.get("evidence_origin") == "literature":
            measurement["evidence_origin"] = "literature"
        raw_id = fields.get("result_id")
        identity = (key, assay["id"], measurement["batch_id"], raw_id)
        identifier = _import_id("RESULT", identity, measurement)
        record = observations.setdefault(identifier, {"id": identifier, "compound_id": key, "assay_id": assay["id"],
                                                     **measurement, "unit": assay["unit"], "sources": []})
        if origin not in record["sources"]:
            record["sources"].append(origin)
        if raw_id and identifier not in result_groups[identity]:
            result_groups[identity].append(identifier)
    for (_, _, _, raw_id), ids in result_groups.items():
        if len(ids) > 1:
            rows = [observations[identifier] for identifier in ids]
            fields = ("status", "value", "upper_value", "qualifier", "category", "replicates", "uncertainty")
            combined = {field: {row[field] for row in rows if row[field] is not None} for field in fields}
            if any(len(values) > 1 for values in combined.values()):
                issues.append(f"Conflicting values for source result {raw_id!r} were kept as separate records.")
                for row in rows:
                    row["status"] = "conflicting"
            else:
                first, *duplicates = rows
                first.update({field: next(iter(values)) for field, values in combined.items() if values})
                first["raw_value"] = next((row["raw_value"] for row in rows if row["raw_value"]), None)
                for duplicate in duplicates:
                    first["sources"].extend(origin for origin in duplicate["sources"] if origin not in first["sources"])
                    observations.pop(duplicate["id"])
    dossier["assay_protocols"] = list(assays.values())
    dossier["assay_results"].extend(observations.values())
    for collection, subject, status in (
        ("synthetic_routes", "compound_id", "synthesis_status"),
        ("characterisation", "subject_id", "characterisation_status"),
    ):
        remaining = {record[subject] for record in dossier[collection]}
        for key in (managed_subjects[collection] - remaining) & registry.keys():
            registry[key][status] = "unresolved"
    if not original and not dossier["compound_registry"]:
        return None, list(dict.fromkeys(issues))
    previous_version = dossier.pop("dossier_version")
    if original and {key: value for key, value in original.items() if key != "dossier_version"} == dossier:
        dossier["dossier_version"] = previous_version
    else:
        dossier["dossier_version"] = _import_id("DOSSIER", dossier)
    return dossier, list(dict.fromkeys(issues))


def _paragraphs(values, origin):
    rows = values if isinstance(values, list) else [(origin["locator"], values)]
    return [{"locator": {**origin, "locator": locator}, "text": text} for locator, text in rows]
