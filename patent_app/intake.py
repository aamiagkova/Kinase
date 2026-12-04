import csv
import hashlib
import io
import re
import zipfile
from pathlib import Path
from typing import Any

import pymupdf
from docx import Document
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
from rdkit import Chem

from patent_app.config import MAX_UPLOAD_BYTES


class IntakeError(ValueError):
    """Raised when an input cannot be safely summarized or structurally parsed."""


def _decode_csv(content: bytes) -> str:
    try:
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise IntakeError("CSV must be UTF-8 encoded.") from error


def _record_identifier(molecule: Chem.Mol, index: int, smiles: str, seen: set[str]) -> str:
    candidates = []
    for prop in ("id", "compound_id", "Compound_No", "_Name"):
        if molecule.HasProp(prop):
            value = molecule.GetProp(prop).strip()
            if value:
                candidates.append(value)
    if candidates:
        identifier = candidates[0]
    else:
        identifier = "MOL_" + hashlib.sha256(smiles.encode("utf-8")).hexdigest()[:12]
    if identifier in seen:
        identifier = f"{identifier}_{index}"
    seen.add(identifier)
    return identifier


def records_from_sdf(content: bytes) -> tuple[list[dict[str, str]], int]:
    supplier = Chem.ForwardSDMolSupplier(
        io.BytesIO(content),
        sanitize=True,
        removeHs=False,
        strictParsing=False,
    )
    records: list[dict[str, str]] = []
    invalid_count = 0
    seen: set[str] = set()
    for index, molecule in enumerate(supplier, start=1):
        if molecule is None:
            invalid_count += 1
            continue
        smiles = Chem.MolToSmiles(molecule, canonical=True, isomericSmiles=True)
        if not smiles:
            invalid_count += 1
            continue
        records.append(
            {
                "id": _record_identifier(molecule, index, smiles, seen),
                "smiles": smiles,
            }
        )
    if not records and invalid_count == 0:
        raise IntakeError("No structure records were found in the SDF.")
    return records, invalid_count


def records_from_csv(content: bytes) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(_decode_csv(content)))
    if not reader.fieldnames:
        raise IntakeError("CSV has no header row.")
    columns = {name.strip().lower(): name for name in reader.fieldnames if name}
    smiles_column = columns.get("smiles")
    if smiles_column is None:
        smiles_column = columns.get("canonical_smiles")
    id_column = next(
        (columns[key] for key in ("id", "compound_id", "compound_no", "name") if key in columns),
        None,
    )
    if not smiles_column:
        raise IntakeError("CSV needs a `smiles` or `canonical_smiles` column.")
    records = []
    for row_number, row in enumerate(reader, start=2):
        smiles = (row.get(smiles_column) or "").strip()
        if not smiles:
            continue
        identifier = (row.get(id_column) or "").strip() if id_column else ""
        if not identifier:
            identifier = f"CSV_ROW_{row_number}"
        records.append({"id": identifier, "smiles": smiles})
    if not records:
        raise IntakeError("No non-empty SMILES rows were found in the CSV.")
    return records


def records_from_xlsx(content: bytes, sheet_name: str | None = None) -> list[dict[str, str]]:
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except (InvalidFileException, OSError, zipfile.BadZipFile) as error:
        raise IntakeError(f"Could not read workbook: {error}") from error
    if sheet_name and sheet_name not in workbook.sheetnames:
        raise IntakeError(f"Workbook has no sheet named {sheet_name!r}.")
    worksheet = workbook[sheet_name] if sheet_name else workbook[workbook.sheetnames[0]]
    rows = worksheet.iter_rows(values_only=True)
    header = next(rows, None)
    if not header:
        raise IntakeError("Selected worksheet is empty.")
    columns = {
        str(value).strip().lower(): index
        for index, value in enumerate(header)
        if value is not None
    }
    smiles_column = columns.get("smiles")
    if smiles_column is None:
        smiles_column = columns.get("canonical_smiles")
    id_column = next(
        (columns[key] for key in ("id", "compound_id", "compound_no", "name") if key in columns),
        None,
    )
    if smiles_column is None:
        raise IntakeError("Selected worksheet needs a `smiles` or `canonical_smiles` column.")
    records = []
    for row_number, row in enumerate(rows, start=2):
        if smiles_column >= len(row) or row[smiles_column] is None:
            continue
        smiles = str(row[smiles_column]).strip()
        if not smiles:
            continue
        identifier = ""
        if id_column is not None and id_column < len(row) and row[id_column] is not None:
            identifier = str(row[id_column]).strip()
        records.append({"id": identifier or f"XLSX_ROW_{row_number}", "smiles": smiles})
    if not records:
        raise IntakeError("No non-empty SMILES rows were found in the selected worksheet.")
    return records


def records_from_smiles(content: bytes) -> list[dict[str, str]]:
    try:
        lines = content.decode("utf-8-sig").splitlines()
    except UnicodeDecodeError as error:
        raise IntakeError("SMILES files must be UTF-8 encoded") from error
    params = Chem.SmilesParserParams()
    params.parseName = False
    params.allowCXSMILES = False
    records = []
    for number, line in enumerate(lines, start=1):
        fields = line.split(maxsplit=1)
        if not fields or fields[0].startswith("#"):
            continue
        if not records and fields[0].casefold() in {"smiles", "canonical_smiles"}:
            continue
        if Chem.MolFromSmiles(fields[0], params) is None:
            raise IntakeError(f"Invalid SMILES on line {number}")
        identifier = fields[1].strip() if len(fields) == 2 else f"SMILES_ROW_{number}"
        records.append({"id": identifier, "smiles": fields[0]})
    if not records:
        raise IntakeError("No structures were found in the SMILES file")
    return records


def records_for_source(path: Path, sheet_name: str | None = None) -> list[dict[str, str]]:
    content = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix == ".sdf":
        records, invalid = records_from_sdf(content)
        if invalid:
            raise IntakeError(
                f"SDF contains {invalid} invalid record(s); resolve them before Markush discovery."
            )
        return records
    if suffix == ".csv":
        return records_from_csv(content)
    if suffix in {".xlsx", ".xlsm"}:
        return records_from_xlsx(content, sheet_name)
    if suffix in {".smi", ".smiles"}:
        return records_from_smiles(content)
    raise IntakeError("Markush discovery accepts SDF, SMILES, CSV, or XLSX structure inputs.")


_COLUMNS = {
    "compound_id": {"id", "compound_no", "compound_number", "compound", "molecule_id", "name",
                    "соединение", "номер_соединения", "молекула", "№_соединения"},
    "smiles": {"canonical_smiles", "structure_smiles"},
    "assay_id": {"assay", "assay_name", "method_id", "анализ", "методика"},
    "value": {"result", "result_value", "activity", "результат", "активность", "значение"},
    "unit": {"units", "единицы", "единица"},
    "endpoint": {"показатель"},
    "category": {"activity_category", "категория"},
    "synthesis": {"synthetic_route", "preparation", "procedure", "синтез", "получение"},
    "characterisation": {"characterization", "analytical_data", "характеризация"},
    "assay_protocol": {"protocol", "assay_method", "протокол"},
}
_COLUMN_NAMES = {alias: target for target, aliases in _COLUMNS.items() for alias in aliases}
_WIDE_ACTIVITY = re.compile(
    r"(?:(.+)_)?(ic50|ec50|ac50|gi50|lc50|ki|kd|mic|auc|viability|inhibition)"
    r"_(nm|um|µm|μm|mm|pm|fm|m|%|category|категория)"
)
_COMPOUND_HEADING = re.compile(
    r"(?i)^\s*(?:(synthesis|preparation|characteri[sz]ation|синтез|получение|характеризация)"
    r"\s+(?:of\s+)?)?(?:compound|соединени[ея]|molecule)\s*(?:no\.?\s*|[№#]\s*)?"
    r"([\w.-]+?)\s*(?:(?:[:–—]| - )\s*[^\n]*|\([^\n]*\)|\.)?\s*$"
)
_ASSAY_HEADING = re.compile(r"(?i)^\s*(?:assay|анализ|методика)\s*:\s*(\S.*?)\s*$")
_PROSE_SUBHEADINGS = {
    "synthesis": "synthesis", "preparation": "synthesis", "синтез": "synthesis", "получение": "synthesis",
    "characterisation": "characterisation", "characterization": "characterisation", "характеризация": "characterisation",
}


def _field_name(value):
    text = re.sub(r"[\s()\[\]/.-]+", "_", str(value or "").strip().casefold()).strip("_")
    return _COLUMN_NAMES.get(text, text)


def _table_evidence(rows, location):
    columns = None
    for index, row in enumerate(rows, 1):
        if not any(value is not None and str(value).strip() for value in row):
            continue
        if columns is None:
            fields = [_field_name(value) for value in row]
            if ({"smiles", "compound_id", "assay_id"}.intersection(fields)
                    and len([field for field in fields if field]) > 0):
                columns = fields
            continue
        values = {}
        for name, value in zip(columns, row):
            if name and value is not None and (value := str(value).strip()):
                if name in values and values[name] != value:
                    values = {"error": f"Conflicting fields for {name!r}"}
                    break
                values[name] = value
        if values and not all(_field_name(value) == key for key, value in values.items()):
            yield f"{location} {index}", values


def _text_evidence(paragraphs):
    kind, identifier, block = None, None, []
    for locator, text, heading in [*paragraphs, ("", "", True)]:
        compound, assay = _COMPOUND_HEADING.fullmatch(text), _ASSAY_HEADING.fullmatch(text)
        subheading = _PROSE_SUBHEADINGS.get(text.rstrip(":").strip().casefold())
        if compound or assay or heading or subheading:
            if block and kind == "assay":
                yield block[0][0], {"assay_id": identifier, "assay_protocol": block}
            elif block and kind:
                raw = " ".join(text for _, text in block)
                data = {"compound_id": identifier}
                if kind == "characterisation" or re.search(r"(?i)\b(?:NMR|LC[\s–-]?MS|ЯМР|HPLC|ВЭЖХ)\b", raw):
                    data["characterisation"] = [(loc, line) for loc, line in block if kind == "characterisation" or
                                                  re.search(r"(?i)\b(?:NMR|LC[\s–-]?MS|ЯМР|HPLC|ВЭЖХ)\b", line)]
                if kind == "synthesis" or (kind == "compound" and re.search(
                    r"(?i)\b(?:synthesi[sz]\w*|prepar\w*|stirr\w*|purifi\w*|синтез\w*|получ\w*|перемеш\w*)\b", raw
                )):
                    data["synthesis"] = block
                if len(data) > 1:
                    yield block[0][0], data
            block = []
            if compound:
                description, identifier = compound.groups()
                kind = ("characterisation" if description and description.casefold().startswith(("char", "характ"))
                        else "synthesis" if description else "compound")
            elif assay:
                kind, identifier = "assay", assay[1]
            elif subheading and kind not in {None, "assay"}:
                kind = subheading
            else:
                kind, identifier = None, None
        elif kind and text:
            block.append((locator, text))


def evidence_rows(filename, content, *, coverage=None):
    """Extract structurally identifiable rows and explicitly labelled prose."""
    suffix = Path(filename).suffix.lower()
    if suffix == ".csv":
        return list(_table_evidence(csv.reader(io.StringIO(_decode_csv(content))), "CSV row"))
    if suffix in {".xlsx", ".xlsm"}:
        try:
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except (InvalidFileException, OSError, zipfile.BadZipFile) as error:
            raise IntakeError(f"Could not read workbook: {error}") from error
        try:
            from patent_app.source_formats import workbook_observations
            observations, handled = workbook_observations(filename, workbook)
            return observations + [row for sheet in workbook if sheet.title not in handled
                                   for row in _table_evidence(sheet.iter_rows(values_only=True), f"{sheet.title}, row")]
        finally:
            workbook.close()
    if suffix == ".sdf":
        supplier = Chem.ForwardSDMolSupplier(io.BytesIO(content), removeHs=False, strictParsing=False)
        output = []
        for index, molecule in enumerate(supplier, 1):
            locator = f"SDF record {index}"
            if molecule is None:
                output.append((locator, {"error": "Invalid structure record"}))
                continue
            props = {_field_name(key): molecule.GetProp(key).strip() for key in molecule.GetPropNames()}
            aliases = [molecule.GetProp(key).strip() for key in ("id", "compound_id", "Compound_No", "IDNUMBER", "_Name")
                       if molecule.HasProp(key) and molecule.GetProp(key).strip()]
            if props.get("compound_id"):
                aliases.append(props["compound_id"])
            if re.match(r"^literature (?:summary|data|value)\b", props.get("activity_data_qualifier", ""), re.I):
                props["evidence_origin"] = "literature"
            props["aliases"] = list(dict.fromkeys(aliases))
            props["smiles"] = Chem.MolToSmiles(molecule, isomericSmiles=True)
            output.append((locator, props))
        return output
    if suffix in {".smi", ".smiles"}:
        return [(f"SMILES record {index}", {"compound_id": row["id"], "smiles": row["smiles"]})
                for index, row in enumerate(records_from_smiles(content), 1)]
    if suffix == ".docx":
        document = Document(io.BytesIO(content))
        paragraphs = [(f"Word paragraph {index}", row.text.strip(),
                       bool(row.style and row.style.name.startswith("Heading")))
                      for index, row in enumerate(document.paragraphs, 1)]
        tables = [row for index, table in enumerate(document.tables, 1) for row in _table_evidence(
            ([cell.text for cell in row.cells] for row in table.rows), f"Word table {index}, row")]
        from patent_app.word_notes import note_context, structured_note_sections

        model, literature, planned = note_context(document)
        if model or literature or (planned and any("результаты не представлены" in text.casefold()
                                                  for _, text, _ in paragraphs)):
            # Qualified notes are retained locally with their context. Their
            # tables and paragraphs are not evidence of performed experiments.
            tables, prose = [], []
        else:
            prose = list(_text_evidence(paragraphs))
        if not model and not literature:
            sections = structured_note_sections(document, planned)
            covered = {loc for _, fields in sections for loc, _ in fields.get("synthesis", [])}
            for _, fields in prose:
                if isinstance(fields.get("synthesis"), list):
                    fields["synthesis"] = [row for row in fields["synthesis"] if row[0] not in covered]
            prose.extend(sections)
        if not (model or literature or planned):
            from patent_app.source_formats import notebook_evidence
            special = notebook_evidence(filename, paragraphs)
            if special:
                prose = special
        if coverage is not None:
            recognized = {locator for _, values in prose
                          for field in ("synthesis", "characterisation", "assay_protocol")
                          for locator, _ in values.get(field, [])}
            coverage["unrecognized_paragraphs"] = [
                locator for locator, text, heading in paragraphs
                if text and not heading and locator not in recognized and not any(
                    values.get("project_memo") or values.get("absence_note") for _, values in prose
                )
            ]
        return [*prose, *tables]
    if suffix == ".pdf":
        with pymupdf.open(stream=content, filetype="pdf") as document:
            paragraphs = [(f"PDF page {page.number + 1}, line {index}", line.strip(), False)
                          for page in document for index, line in enumerate(page.get_text().splitlines(), 1)]
        return list(_text_evidence(paragraphs))
    return []


def activity_fields(fields):
    """Read explicit long rows and compact endpoint/unit columns."""
    if fields.get("assay_id") and (fields.get("assay_protocol") or any(
        key in fields for key in ("value", "category", "status", "endpoint", "raw_value")
    )):
        yield fields
    wide = {}
    for key, value in fields.items():
        match = _WIDE_ACTIVITY.fullmatch(key)
        if not match:
            continue
        assay, endpoint, suffix = match.groups()
        endpoint = endpoint.upper() if endpoint not in {"viability", "inhibition"} else endpoint
        item = wide.setdefault((assay, endpoint), {})
        if suffix in {"category", "категория"}:
            item["category"] = value
        else:
            item.setdefault("measurements", {})[_ACTIVITY_UNITS[suffix]] = value
    for (assay, endpoint), item in wide.items():
        common = {"assay_id": assay or endpoint, "endpoint": endpoint, "category": item.get("category"),
                  "implicit_assay": not assay,
                  **{key: fields[key] for key in ("batch_id", "replicates", "uncertainty", "evidence_origin") if key in fields}}
        if item.get("measurements"):
            for unit, value in item["measurements"].items():
                yield {**common, "unit": unit, "value": value,
                       "category": common["category"] if len(item["measurements"]) == 1 else None}
        else:
            yield common


_ACTIVITY_UNITS = {key.casefold(): key for key in ("nM", "mM", "pM", "fM", "M", "%")}
_ACTIVITY_UNITS.update(dict.fromkeys(("um", "µm", "μm"), "µM"))


def analyze_source(filename: str, content: bytes) -> dict[str, Any]:
    if len(content) > MAX_UPLOAD_BYTES:
        raise IntakeError("File exceeds the configured 50 MiB upload limit.")
    suffix = Path(filename).suffix.lower()
    if suffix == ".sdf":
        records, invalid = records_from_sdf(content)
        unique_smiles = {record["smiles"] for record in records}
        return {
            "kind": "SDF",
            "records": len(records) + invalid,
            "valid_records": len(records),
            "invalid_records": invalid,
            "unique_structures": len(unique_smiles),
            "duplicate_structures": len(records) - len(unique_smiles),
        }
    if suffix in {".smi", ".smiles"}:
        return {"kind": "SMILES", "records": len(records_from_smiles(content))}
    if suffix == ".csv":
        text = _decode_csv(content)
        reader = csv.reader(io.StringIO(text))
        header = next(reader, None)
        if header is None:
            raise IntakeError("CSV has no header row.")
        data_rows = sum(1 for row in reader if any(cell.strip() for cell in row))
        return {
            "kind": "CSV",
            "rows": data_rows,
            "columns": len(header),
            "has_smiles_column": any(
                str(column).strip().lower() in {"smiles", "canonical_smiles"}
                for column in header
            ),
        }
    if suffix in {".xlsx", ".xlsm"}:
        try:
            workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except (InvalidFileException, OSError, zipfile.BadZipFile) as error:
            raise IntakeError(f"Could not read workbook: {error}") from error
        sheets = [
            {
                "name": sheet.title,
                "rows": sheet.max_row or 0,
                "columns": sheet.max_column or 0,
            }
            for sheet in workbook.worksheets
        ]
        return {"kind": "Spreadsheet", "sheets": sheets}
    if suffix == ".docx":
        try:
            document = Document(io.BytesIO(content))
        except (OSError, ValueError, zipfile.BadZipFile) as error:
            raise IntakeError(f"Could not read DOCX: {error}") from error
        return {
            "kind": "DOCX",
            "paragraphs": len(document.paragraphs),
            "tables": len(document.tables),
            "embedded_images": len(document.inline_shapes),
        }
    if suffix == ".pdf":
        try:
            document = pymupdf.open(stream=content, filetype="pdf")
        except (pymupdf.FileDataError, RuntimeError, ValueError) as error:
            raise IntakeError(f"Could not read PDF: {error}") from error
        try:
            return {
                "kind": "PDF",
                "pages": document.page_count,
                "text_pages": sum(bool(page.get_text().strip()) for page in document),
                "note": "Text extraction is summarized only; OCR and chemical interpretation are not performed.",
            }
        finally:
            document.close()
    if suffix in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".svg"}:
        return {
            "kind": "Structure/image asset",
            "bytes": len(content),
            "note": "Image accepted; chemical interpretation requires human review.",
        }
    if suffix == ".json":
        raise IntakeError("Upload dossier JSON using the dedicated dossier control.")
    raise IntakeError(f"Unsupported file type: {suffix or '(no extension)'}")
