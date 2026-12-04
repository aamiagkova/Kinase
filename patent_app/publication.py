"""Project-local crosswalk and a publication dossier with controlled provenance."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from rdkit import Chem
from rdkit.Chem import Draw

from patent_app.disclosure import assay_prose_filter
from patent_app.markush_depiction import depict_whole_molecule

PUBLIC_NUMBERING = "stable-project-v1"
NUMBER_LABEL = re.compile(
    r"(?i)\b(?:compounds?|molecules?|соединени\w*|молекул\w*|образ(?:ец|ц\w+))"
    r"\s*(?:nos?\.?\s*|[№#]\s*)?(\d+(?:(?:\s*(?:[,/–—-]|and\b|и\b)\s*)\d+)*)(?!\w)"
)
_UNIT_FACTOR = (
    r"(?:[fpnumkµμ]?(?:mol|IU|M|g|L|s|m|U)|min|h|d|cells?|copies|CFU|PFU|"
    r"AU|RFU|RLU|OD|rpm|bpm)(?:\^?[+−-]?[1-9]|[⁻⁺]?[¹²³])?"
)
UNIT = re.compile(rf"(?:%|1|fold|pH|a\.u\.|(?:{_UNIT_FACTOR}|1)(?:[/·.× ]{_UNIT_FACTOR}){{0,4}})")
WITHHELD_CATEGORY = "WITHHELD_CATEGORY"
CATEGORY = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,15}")
ENDPOINT = re.compile(r"(?:[IE][CD]50|K[di]|MIC|AUC(?:0–24)?|Cmax|T1/2|Brain/plasma at 4 h|viability|inhibition|binding)", re.IGNORECASE)
DOMAINS = {"methyl", "ethyl", "propyl", "isopropyl", "butyl", "hydrogen", "fluoro",
           "chloro", "bromo", "iodo", "hydroxy", "methoxy", "ethoxy"}
SAFE_CONSTRAINTS = {"Closed list of two alternatives.", "R is limited to methyl or ethyl."}


def publication_secret(directory):
    """Retain the project key that protects opaque publication identifiers."""
    path = directory / "publication_numbers.sqlite3"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY, secret BLOB)")
        db.execute("INSERT OR IGNORE INTO settings VALUES (1, ?)", (secrets.token_bytes(32),))
        return db.execute("SELECT secret FROM settings WHERE id = 1").fetchone()[0]


def publication_numbers(directory, compounds):
    """Allocate each number once and retain old IDs when a registry is revised."""
    keys = {item["id"] for item in compounds}
    if len(keys) != len(compounds):
        raise ValueError("Compound registry contains duplicate IDs.")
    publication_secret(directory)
    path = directory / "publication_numbers.sqlite3"
    numbers, public_keys = {}, {}
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS numbers (
                   number INTEGER PRIMARY KEY, public_key TEXT UNIQUE, identity TEXT)""")
        db.execute("""CREATE TABLE IF NOT EXISTS compound_keys (
                   local_id TEXT PRIMARY KEY, number INTEGER NOT NULL REFERENCES numbers(number))""")
        db.execute("""CREATE TABLE IF NOT EXISTS number_aliases (
                   number INTEGER NOT NULL REFERENCES numbers(number), alias TEXT NOT NULL,
                   PRIMARY KEY (number, alias))""")
        by_key = {key: (number, public_key, identity)
                  for key, number, public_key, identity in db.execute(
                      "SELECT local_id, number, public_key, identity FROM compound_keys JOIN numbers USING (number)")}
        reserved = {by_key[key][0] for key in keys & by_key.keys()}
        identities = {}
        for number, key, identity in db.execute("SELECT number, public_key, identity FROM numbers"):
            if identity is not None:
                identities.setdefault(identity, []).append((number, key, identity))
        next_no = db.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM numbers").fetchone()[0]
        used = set()
        for compound in compounds:
            key = compound["id"]
            smiles, _ = public_smiles(compound.get("smiles"))
            identity = json.dumps([smiles, compound.get("form")], ensure_ascii=False) if smiles else None
            if key in by_key:
                number, public_key, previous = by_key[key]
                if identity and previous and previous != identity:
                    raise ValueError(f"Molecular identity for registry ID {key} conflicts with its assigned number.")
                if identity and previous is None:
                    db.execute("UPDATE numbers SET identity = ? WHERE number = ?", (identity, number))
            else:
                matches = [entry for entry in identities.get(identity, ()) if entry[0] not in reserved]
                if len(matches) == 1 and matches[0][0] not in used:
                    number, public_key, _ = matches[0]
                else:
                    number, public_key = next_no, key
                    db.execute("INSERT INTO numbers VALUES (?, ?, ?)", (number, public_key, identity))
                    next_no += 1
                db.execute("INSERT INTO compound_keys VALUES (?, ?)", (key, number))
            if number in used:
                raise ValueError("The dossier contains two historical IDs for the same publication compound.")
            used.add(number)
            numbers[key], public_keys[key] = number, public_key
            db.executemany("INSERT OR IGNORE INTO number_aliases VALUES (?, ?)",
                           [(number, alias) for alias in [key, *compound.get("aliases", [])]])
    return numbers, public_keys


def local_numbering_aliases(directory):
    aliases = {}
    with closing(sqlite3.connect(directory / "publication_numbers.sqlite3")) as db:
        for number, label in db.execute("SELECT number, alias FROM number_aliases ORDER BY alias"):
            aliases.setdefault(number, []).append(label)
    return aliases


def private_id(secret, kind, source_id):
    digest = hmac.new(secret, f"{kind}:{source_id}".encode(), hashlib.sha256).hexdigest()[:20]
    return f"{kind}_{digest}"


def provenance(record_id):
    return [{"source_id": "PUBLIC_REGISTER", "locator": f"Publication record {record_id}"}]


def public_image(directory, asset_id, molecule):
    folder = directory / "publication-assets"
    folder.mkdir(exist_ok=True)
    is_formula = asset_id.startswith("FIMG_")
    path = folder / (f"{asset_id}.png" if is_formula else f"{asset_id}-v2.png")
    if not path.is_file():
        fd, temporary = tempfile.mkstemp(suffix=".png", dir=folder)
        os.close(fd)
        try:
            if not is_formula:
                depict_whole_molecule(molecule)
            Draw.MolToFile(molecule, temporary, size=(500, 330))
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
    return {"id": asset_id, "kind": "formula" if is_formula else "structure",
            "path": str(path.relative_to(directory)), "sources": provenance(asset_id)}


def public_smiles(value):
    if not value:
        return None, None
    try:
        options = Chem.SmilesParserParams()
        options.allowCXSMILES = False
        options.parseName = False
        mol = Chem.MolFromSmiles(value, options)
        if mol is not None:
            for atom in mol.GetAtoms():
                atom.SetAtomMapNum(0)
            return Chem.MolToSmiles(mol), mol
    except (TypeError, ValueError):
        pass
    return None, None


def public_scope(dossier, compounds, directory, secret):
    scope = dossier.get("approved_scope", {})
    selected = scope.get("selected_formula_id")
    generated = dossier.get("generated_formula_set", {})
    identifiers = scope.get("selected_formula_ids") or (
        generated.get("formula_ids", []) if scope.get("status") == "pending" else []
    )
    if len(identifiers) > 1:
        from patent_app.markush_approval import read_studio_scope, studio_candidate, write_formula_image
        from patent_app.markush_renderer import render_formula

        candidates = {item["id"]: item for item in dossier.get("markush_candidates", [])}
        records, assets, covered = [], [], set()
        try:
            for identifier in identifiers:
                candidate = candidates[identifier]
                family, compiled, inputs = read_studio_scope(directory, dossier, candidate)
                covered.update(compiled["covered"])
                public_id = private_id(secret, "FORMULA", identifier)
                asset_id = private_id(secret, "FIMG", identifier)
                relative = Path("publication-assets") / f"{asset_id}.svg"
                write_formula_image(directory, relative, render_formula(family, compiled))
                assets.append({"id": asset_id, "kind": "formula", "path": relative.as_posix(),
                               "sources": provenance(asset_id)})
                record = studio_candidate(family, compiled, inputs, public_id, asset_id, provenance(public_id),
                                          candidate["designation"])
                record["status"] = "approved" if scope.get("selected_formula_ids") else "proposed"
                for formula in [record, *record["embodiments"]]:
                    for row in formula["coverage"]:
                        row["compound_id"] = compounds[row["compound_id"]]
                records.append(record)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            return {"status": "pending"}, [], []
        current = {item["id"] for item in dossier["compound_registry"] if item.get("smiles")}
        if covered != current:
            return {"status": "pending"}, [], []
        if scope.get("selected_formula_ids"):
            ids = [item["id"] for item in records]
            return {"status": "approved", "selected_formula_id": ids[0], "selected_formula_ids": ids,
                    "claim_categories": ["compound"]}, records, assets
        return {"status": "pending"}, records, assets
    if scope.get("status") == "species_only_approved":
        members = [compounds[item] for item in scope.get("approved_species_ids", []) if item in compounds]
        if members and len(members) == len(scope["approved_species_ids"]):
            return {"status": "species_only_approved", "approved_species_ids": sorted(members),
                    "claim_categories": ["compound"]}, [], []
    if scope.get("status") == "approved":
        candidate = next((item for item in dossier.get("markush_candidates", [])
                          if item["id"] == selected and item.get("status") == "approved"), None)
        if candidate and selected.startswith("F_STUDIO_") and scope.get("claim_categories") == ["compound"]:
            from patent_app.markush_approval import read_studio_scope, studio_candidate, write_formula_image
            from patent_app.markush_renderer import render_formula

            try:
                family, compiled, records = read_studio_scope(directory, dossier, candidate)
                identifier = private_id(secret, "FORMULA", selected)
                asset_id = private_id(secret, "FIMG", selected)
                relative = Path("publication-assets") / f"{asset_id}.svg"
                write_formula_image(directory, relative, render_formula(family, compiled))
                asset = {"id": asset_id, "kind": "formula", "path": relative.as_posix(),
                         "sources": provenance(asset_id)}
                record = studio_candidate(family, compiled, records, identifier, asset_id, provenance(identifier))
                for formula in [record, *record["embodiments"]]:
                    for row in formula["coverage"]:
                        row["compound_id"] = compounds[row["compound_id"]]
                return {"status": "approved", "selected_formula_id": identifier,
                        "claim_categories": ["compound"]}, [record], [asset]
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                return {"status": "pending"}, [], []
        if candidate and selected.startswith("F_COMPILED_") and scope.get("claim_categories") == ["compound"]:
            from patent_app.markush_compiler import compile_family, formula_molecule, candidate as make_candidate
            from patent_app.markush import records_from_dossier
            try:
                if not re.fullmatch(r"F_COMPILED_[0-9a-f]{24}", selected):
                    raise ValueError("Invalid compiled ID")
                saved = json.loads((directory / "analysis" / "markush" / "approved" / (selected + ".json")).read_text())
                records = records_from_dossier(dossier)
                old = saved["compiled"]
                fresh = compile_family(saved["family"], records, old["domains"], old["observed_only"])
                if fresh != old or make_candidate(fresh, selected, candidate["asset_id"], records, candidate["sources"]) != candidate:
                    raise ValueError("Stale or changed formula")
                identifier = private_id(secret, "FORMULA", selected)
                asset_id = private_id(secret, "FIMG", selected)
                asset = public_image(directory, asset_id, formula_molecule(fresh))
                record = make_candidate(fresh, identifier, asset_id, records, provenance(identifier))
                for row in record["coverage"]:
                    row["compound_id"] = compounds[row["compound_id"]]
                record["designation"] = "Formula (I)"
                return {"status":"approved", "selected_formula_id":identifier,"claim_categories":["compound"]}, [record], [asset]
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                return {"status":"pending"}, [], []
        if candidate and scope.get("claim_categories") == ["compound"]:
            variables = candidate.get("variable_dictionary", [])
            scaffold = candidate.get("scaffold_smarts")
            if (len(variables) == 1 and variables[0].get("symbol") == "R"
                    and variables[0].get("attachment") in {
                        "Single bond from ester oxygen to R", "At the labelled R position"
                    }
                    and variables[0].get("domain")
                    and set(variables[0]["domain"]) <= DOMAINS
                    and set(variables[0].get("constraints", [])) <= {"Closed list of two alternatives."}
                    and (not variables[0].get("constraints") or len(variables[0]["domain"]) == 2)
                    and set(candidate.get("joint_constraints", [])) <= SAFE_CONSTRAINTS
                    and (not candidate.get("joint_constraints") or set(variables[0]["domain"]) == {"methyl", "ethyl"})
                    and not candidate.get("additional_combinations") and scaffold
                    and re.fullmatch(r"[A-Za-z0-9@+*()=.#\[\]:/-]+", scaffold)):
                mol, image = public_smiles(scaffold)
                variable_atoms = [atom for atom in image.GetAtoms() if atom.GetAtomicNum() == 0] if image else []
                if (len(variable_atoms) == 1 and variable_atoms[0].GetDegree() == 1
                        and not variable_atoms[0].GetIsotope()
                        and (variables[0]["attachment"] != "Single bond from ester oxygen to R"
                             or mol == "*OC(C)=O")):
                    atom = variable_atoms[0]
                    bond = next(iter(atom.GetBonds()))
                    atom.SetProp("atomLabel", "R")
                    identifier = private_id(secret, "FORMULA", candidate["id"])
                    asset_id = private_id(secret, "FIMG", json.dumps([mol, variables[0]["domain"]]))
                    asset = public_image(directory, asset_id, image)
                    record = {
                        "id": identifier, "designation": "Formula (I)", "asset_id": asset_id,
                        "scaffold_smarts": mol, "status": "approved", "sources": provenance(identifier),
                        "variable_dictionary": [{"symbol": "R", "domain": variables[0]["domain"],
                                                 "attachment": f"At the R position shown ({bond.GetBondType().name.lower()} bond)",
                                                 "constraints": ["Closed list of allowed substituents."]}],
                        "joint_constraints": [],
                        "coverage": sorted([
                            {"compound_id": compounds[row["compound_id"]], "membership": row["membership"]}
                            for row in candidate.get("coverage", [])
                            if row["compound_id"] in compounds and row.get("membership") in {"verified_in", "verified_out"}
                        ], key=lambda row: row["compound_id"]),
                    }
                    return {"status": "approved", "selected_formula_id": identifier,
                            "claim_categories": ["compound"]}, [record], [asset]
    return {"status": "pending"}, [], []


def source_identifiers(dossier):
    ids = {item["id"] for collection in (
        "compound_registry", "assay_protocols", "assay_results", "structure_assets", "markush_candidates",
        "source_registry", "synthetic_routes", "intermediates", "characterisation",
    ) for item in dossier.get(collection, [])}
    ids.update(alias for item in dossier.get("compound_registry", [])
               for alias in item.get("aliases") or [] if any(char.isdigit() for char in alias))
    ids.update(item["filename"] for item in dossier.get("source_registry", []) if item.get("filename"))
    ids.update(item["batch_id"] for item in dossier.get("assay_results", []) if item.get("batch_id"))
    return ids


def _project_evidence(dossier, compounds, numbers, secret, settings):
    collections = {
        "synthetic_routes": "ROUTE", "intermediates": "INT", "characterisation": "CHAR",
        "assay_protocols": "ASSAY", "assay_results": "RESULT",
    }
    ids = {}
    steps = {}
    for collection, kind in collections.items():
        ids[collection] = {}
        for item in dossier.get(collection, []):
            ids[collection][item["id"]] = private_id(secret, kind, item["id"])
            for step in item.get("steps", []):
                steps[step["id"]] = private_id(secret, "STEP", step["id"])
    intermediates = ids["intermediates"]
    subjects = {key: value for key, value in {**compounds, **intermediates}.items()
                if key not in compounds or key not in intermediates}
    references_by_field = {"compound_id": compounds, "assay_id": ids["assay_protocols"],
                           "subject_id": subjects, "product_id": subjects,
                           "input_ids": subjects, "route_ids": ids["synthetic_routes"]}

    labels = {}
    for compound in dossier.get("compound_registry", []):
        for label in [compound["id"], *compound.get("aliases", [])]:
            labels.setdefault(label.casefold(), set()).add(compound["id"])
            match = NUMBER_LABEL.fullmatch(label)
            if match and match[1].isdecimal():
                labels.setdefault(match[1], set()).add(compound["id"])

    references = {key: f"Compound {numbers[next(iter(values))]}" if len(values) == 1
                  else "[ambiguous compound reference]" for key, values in labels.items()}
    batches = {}
    for item in dossier.get("assay_results", []):
        if raw := item.get("batch_id"):
            compound = item["compound_id"]
            if compound in compounds:
                batches[compound, raw] = private_id(secret, "BATCH", f"{compounds[compound]}:{raw}")
    batch_labels = {}
    for (_, raw), public in batches.items():
        batch_labels.setdefault(raw.casefold(), set()).add(public)
    source_labels = {key.casefold(): "[source reference]" for key in source_identifiers(dossier)
                     if len(key) > 1 and not key.isdecimal()}
    for collection_ids in (*ids.values(), steps):
        source_labels.update({key.casefold(): value for key, value in collection_ids.items()})
    source_labels.update({key: value for key, value in references.items()
                          if len(key) > 1 and not key.isdecimal()})
    source_labels.update({f"{prefix} {key}": value for key, value in references.items()
                          for prefix in ("compound", "molecule", "соединение", "соединения")
                          if not key.isdecimal() and " " not in key})
    source_labels.update({raw: next(iter(values)) if len(values) == 1 else "[ambiguous batch reference]"
                          for raw, values in batch_labels.items() if len(raw) > 1 and not raw.isdecimal()})
    literal = (r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(source_labels, key=lambda key: (-len(key), key))))
               + r")(?!\w)") if source_labels else None
    numeric = NUMBER_LABEL.pattern.replace("(?i)", "", 1).replace(r"(?!\w)", r"(?!\w|[-.][A-Za-zА-Яа-я])")
    pattern = re.compile(numeric + ("|" + literal if literal else ""), re.IGNORECASE)
    prose_filter = assay_prose_filter(dossier, {rule["assay_id"] for rule in settings})

    def scrub(value):
        def number_label(match):
            interval = re.fullmatch(r"(\d+)\s*[–—-]\s*(\d+)", match[1])
            if interval:
                start, end = map(int, interval.groups())
                known = {int(key): value for key, value in references.items() if key.isdecimal()}
                found = sorted(number for number in known if start <= number <= end)
                if end < start or len(found) != end - start + 1:
                    return "[unresolved compound range]"
                return ", ".join(known[number] for number in found)
            tokens = re.findall(r"\d+", match[1])
            return ", ".join(references.get(token, "[unresolved compound reference]") for token in tokens)

        # Scan the original text once, so a new display number cannot be
        # reinterpreted as another source identifier.
        return pattern.sub(lambda match: number_label(match) if match[1] else
                           source_labels[match[0].casefold()], value)

    def detail(value, owner):
        if isinstance(value, list):
            return [detail(entry, owner) for entry in value]
        if isinstance(value, str):
            return prose_filter(scrub(value))
        if not isinstance(value, dict):
            return value
        projected = {}
        for key, entry in value.items():
            if key == "sources":
                projected[key] = provenance(owner)
            elif key == "locator" and isinstance(entry, dict):
                projected[key] = provenance(owner)[0]
            elif key == "raw_paragraphs":
                projected[key] = [
                    {"text": prose_filter(scrub(paragraph["text"])),
                     "locator": {"source_id": "PUBLIC_REGISTER",
                                 "locator": f"Publication record {owner}, paragraph {index}"}}
                    for index, paragraph in enumerate(entry, 1)
                    if isinstance(paragraph, dict) and isinstance(paragraph.get("text"), str)
                ]
            elif key == "scheme_asset_ids":
                projected[key] = []
            elif key == "id":
                projected[key] = steps.get(entry) if isinstance(entry, str) else None
            elif key in {"route_ids", "input_ids"}:
                refs = references_by_field[key]
                projected[key] = [refs[record] for record in entry if record in refs]
            elif key in references_by_field:
                projected[key] = references_by_field[key].get(entry) if isinstance(entry, str) else None
            elif key == "asset_id":
                projected[key] = None
            else:
                projected[scrub(key)] = detail(entry, owner)
        return projected

    projected = {}
    for group in ("synthetic_routes", "intermediates", "characterisation"):
        records = []
        for item in dossier.get(group, []):
            subject_field = {"synthetic_routes": "compound_id", "characterisation": "subject_id"}.get(group)
            if subject_field and item.get(subject_field) not in references_by_field[subject_field]:
                continue
            identifier = ids[group][item["id"]]
            row = detail(item, identifier)
            row["id"] = identifier
            row["sources"] = provenance(identifier)
            row["sources"].extend(paragraph["locator"] for paragraph in row.get("raw_paragraphs", []))
            records.append(row)
        projected[group] = records
    return projected, scrub, detail, batches


def publication_dossier(directory, dossier, settings):
    compounds = dossier.get("compound_registry", [])
    numbers, public_keys = publication_numbers(directory, compounds)
    secret = publication_secret(directory)
    compound_ids = {key: private_id(secret, "CMP", public_keys[key]) for key in numbers}
    private_labels = {item.casefold() for item in source_identifiers(dossier)}
    assets = []
    registry = []
    for item in sorted(compounds, key=lambda item: numbers[item["id"]]):
        key = item["id"]
        public = compound_ids[key]
        row = {"id": public, "compound_no": numbers[key], "sources": provenance(public)}
        row.update({field: item[field] for field in ("role", "synthesis_status", "characterisation_status")
                    if field in item})
        smiles, mol = public_smiles(item.get("smiles"))
        if mol is not None:
            asset = public_image(directory, private_id(secret, "SIMG", public + smiles), mol)
            assets.append(asset)
            row.update(smiles=smiles, structure_asset_id=asset["id"])
        registry.append(row)
    evidence, scrub, detail, batches = _project_evidence(dossier, compound_ids, numbers, secret, settings)
    forms = {compound_ids[item["id"]]: scrub(item["form"]) for item in compounds if item.get("form")}
    for row in registry:
        if row["id"] in forms:
            row["form"] = forms[row["id"]]
    assay_ids = {}
    protocols = []
    for item in dossier.get("assay_protocols", []):
        identifier = private_id(secret, "ASSAY", item["id"])
        assay_ids[item["id"]] = identifier
        row = {"id": identifier, "name": scrub(item["name"]) if item.get("name") else identifier,
               "sources": provenance(identifier)}
        if item.get("system"):
            row["system"] = scrub(item["system"])
        if item.get("parameters"):
            row["parameters"] = detail(item["parameters"], identifier)
        paragraphs = [paragraph for paragraph in item.get("raw_paragraphs", []) if isinstance(paragraph, dict)]
        if paragraphs:
            row["raw_paragraphs"] = detail({"raw_paragraphs": paragraphs}, identifier)["raw_paragraphs"]
            row["sources"].extend(paragraph["locator"] for paragraph in row["raw_paragraphs"])
        for field, pattern in (("endpoint", ENDPOINT), ("unit", UNIT)):
            if isinstance(item.get(field), str) and pattern.fullmatch(item[field]):
                row[field] = item[field]
        protocols.append(row)
    results = []
    configured_assays = {rule["assay_id"] for rule in settings}
    for item in dossier.get("assay_results", []):
        compound, assay = item["compound_id"], item["assay_id"]
        if compound not in numbers or assay not in assay_ids:
            raise ValueError("An assay result is missing its compound or assay registry record.")
        identifier = private_id(secret, "RESULT", item["id"])
        row = {key: item[key] for key in ("status", "value", "qualifier", "upper_value", "replicates") if key in item}
        if item.get("evidence_origin") == "literature":
            row["evidence_origin"] = "literature"
        if item.get("measurement_context"):
            row["measurement_context"] = detail(item["measurement_context"], identifier)
        for field in ("raw_value", "uncertainty"):
            if isinstance(item.get(field), str):
                row[field] = scrub(item[field])
        if item.get("batch_id"):
            row["batch_id"] = batches[compound, item["batch_id"]]
        if UNIT.fullmatch(item.get("unit") or ""):
            row["unit"] = item["unit"]
        else:
            raise ValueError("An assay result has an unsupported publication unit.")
        if (CATEGORY.fullmatch(item.get("category") or "")
                and item["category"].casefold() not in private_labels):
            row["category"] = item["category"]
        elif item.get("category") and assay in configured_assays:
            row["category"] = WITHHELD_CATEGORY
        row.update(id=identifier, assay_id=assay_ids[assay], compound_id=compound_ids[compound],
                   sources=provenance(identifier))
        results.append(row)
    public_settings = []
    for rule in settings:
        if not UNIT.fullmatch(rule["unit"]) or any(
            not CATEGORY.fullmatch(spec["label"]) or spec["label"].casefold() in private_labels
            or spec["label"].casefold() == WITHHELD_CATEGORY.casefold()
            for spec in rule["categories"]
        ):
            raise ValueError("Publication settings require short category labels and standard unit notation.")
        public_settings.append({**rule, "assay_id": assay_ids[rule["assay_id"]]})
    scope, candidates, formulas = public_scope(dossier, compound_ids, directory, secret)
    covering = candidates if len(candidates) > 1 else []
    if not covering and dossier.get("generated_formula_set") and scope["status"] != "pending":
        from patent_app.markush_approval import _roman

        _, covering, proposed_assets = public_scope({**dossier, "approved_scope": {"status": "pending"}},
                                                    compound_ids, directory, secret)
        existing = {item["id"]: item for item in candidates}
        used = {item["designation"] for item in candidates if "designation" in item}
        for index, item in enumerate(covering):
            if item["id"] in existing:
                covering[index] = existing[item["id"]]
                continue
            if item["designation"] in used:
                previous = item["designation"]
                number = 1
                while f"Formula ({_roman(number)})" in used:
                    number += 1
                item["designation"] = f"Formula ({_roman(number)})"
                for child in item["embodiments"]:
                    child["designation"] = child["designation"].replace(previous[:-1], item["designation"][:-1], 1)
            used.add(item["designation"])
            candidates.append(item)
        available = {item["id"] for item in formulas}
        formulas.extend(item for item in proposed_assets if item["id"] not in available)
    policy = dossier.get("disclosure_policy", {})
    order = {compound_ids[key]: number for key, number in numbers.items()}
    indexed = {row["id"]: {"compound_id": row["id"], "compound_no": row["compound_no"],
                            "synthetic_route_ids": [], "characterisation_ids": [], "assay_result_ids": []}
               for row in registry}
    for entries, reference, column in (
        (evidence["synthetic_routes"], "compound_id", "synthetic_route_ids"),
        (evidence["characterisation"], "subject_id", "characterisation_ids"),
        (results, "compound_id", "assay_result_ids"),
    ):
        for item in entries:
            if item[reference] in indexed:
                indexed[item[reference]][column].append(item["id"])
    public = {
        "publication_numbering": PUBLIC_NUMBERING,
        "project_id": private_id(secret, "PROJECT", "publication"),
        "compound_registry": registry,
        "compound_evidence_matrix": list(indexed.values()),
        **evidence,
        "assay_protocols": sorted(protocols, key=lambda row: row["id"]),
        "assay_results": sorted(results, key=lambda row: (order[row["compound_id"]], row["assay_id"], row["id"])),
        "structure_assets": assets + formulas,
        "approved_scope": scope,
        "markush_candidates": candidates,
        "source_registry": [{"id": "PUBLIC_REGISTER", "name": "Publication record index"}],
        "disclosure_policy": {key: policy[key] for key in (
            "activity_representation", "approval_status", "allow_exact_values_in_patent"
        ) if key in policy},
    }
    if len(covering) > 1:
        covered = {row["compound_id"] for item in covering for row in item["coverage"]
                   if row["membership"] == "verified_in"}
        public["generated_formula_set"] = {
            "formula_ids": [item["id"] for item in covering],
            "status": "approved" if all(item["status"] == "approved" for item in covering) else "proposed",
            "covered_count": len(covered), "input_count": sum(bool(item.get("smiles")) for item in registry),
        }
    public["dossier_version"] = private_id(secret, "REV", json.dumps([public, public_settings], sort_keys=True))
    return public, public_settings, numbers


def publication_text_issue(text, dossier, original=None):
    """Check explicit compound numbers and recognisable internal identifiers in pasted prose."""
    if dossier.get("publication_numbering") not in {PUBLIC_NUMBERING, "dataset-order-v1"}:
        return None
    numbers = {str(item["compound_no"]) for item in dossier.get("compound_registry", [])}
    public_ids = {item["id"] for item in dossier.get("compound_registry", [])}
    for match in NUMBER_LABEL.finditer(text):
        if any(number not in numbers for number in re.findall(r"\d+", match[1])):
            return "Use the publication compound numbers in text and captions."
    if any(identifier not in public_ids for identifier in re.findall(r"\b(?:CMP_[0-9a-f]{20}|P\d{6})\b", text)):
        return "Use only registered publication IDs."
    compound_columns = set()
    for line in text.splitlines():
        if not line.lstrip().startswith("|"):
            compound_columns.clear()
            continue
        cells = [cell.strip().strip("*`") for cell in line.strip().strip("|").split("|")]
        headers = {index for index, value in enumerate(cells)
                   if value.casefold() in {"compound", "compound id", "compound no.", "compound number",
                                           "molecule", "molecule id", "соединение", "молекула"}}
        if headers:
            compound_columns = headers
        elif any(index < len(cells) and cells[index].isdecimal() and cells[index] not in numbers
                 for index in compound_columns):
            return "Use the publication compound numbers in manually entered tables."
    if original:
        private = source_identifiers(original)
        remaining = NUMBER_LABEL.sub("", text)
        if any(len(item) > 1 and not item.isdecimal()
               and re.search(r"(?<!\w)" + re.escape(item) + r"(?!\w)", remaining, re.IGNORECASE)
               for item in private - public_ids):
            return "A source compound ID, alias, or source record ID remains in the draft."
    return None
