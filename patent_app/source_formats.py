"""Import labelled source bundles, notebook series and measurement spreadsheets."""
import io
import re
import zipfile
from pathlib import PurePosixPath, Path

from patent_app.config import MAX_UPLOAD_BYTES

SOURCE_SUFFIXES = {".sdf", ".smi", ".smiles", ".csv", ".xlsx", ".xlsm", ".docx", ".pdf",
                   ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".svg"}


def source_uploads(name, content):
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("Source file exceeds the upload limit.")
    if Path(name).suffix.lower() != ".zip":
        return [(name, content)]
    try:
        archive = zipfile.ZipFile(io.BytesIO(content), metadata_encoding="utf-8")
    except UnicodeDecodeError:
        archive = zipfile.ZipFile(io.BytesIO(content))
    with archive:
        members = []
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in entry.filename:
                raise ValueError("Source archive contains an invalid member path.")
            if (entry.is_dir() or "__MACOSX" in path.parts or any(part.startswith(".") for part in path.parts)
                    or path.suffix.lower() not in SOURCE_SUFFIXES):
                continue
            members.append((entry, str(path)))
        if not members or sum(entry.file_size for entry, _ in members) > MAX_UPLOAD_BYTES:
            raise ValueError("Source archive is empty or exceeds the unpacked upload limit.")
        return [(path, archive.read(entry)) for entry, path in members]


def _assay_name(filename):
    return re.sub(r"[ _-]+(?:results?|результаты|методика|protocol)$", "", Path(filename).stem, flags=re.I)


_UNIT = {
    "нм": "nM", "nm": "nM", "мкм": "µM", "µm": "µM", "μm": "µM", "um": "µM",
    "нг/мл": "ng/mL", "нг·ч/мл": "ng·h/mL", "ч": "h", "мл/г": "mL/g", "мг/кг": "mg/kg",
}
_SAMPLE = {"образец", "код образца", "sample", "sample id", "compound_id", "compound", "соединение"}
_ENDPOINTS = {
    "ic50": "IC50", "ec50": "EC50", "cmax": "Cmax", "t1/2": "T1/2",
    "auc0–24": "AUC0–24", "мозг/плазма, 4 ч": "Brain/plasma at 4 h",
}


def workbook_observations(filename, workbook):
    assay = _assay_name(filename)
    definitions = set()
    observations = []
    methods = []
    handled = set()
    for sheet in workbook:
        data = list(sheet.values)
        if not data:
            continue
        headers = [str(value or "").strip() for value in data[0]]
        if [part.casefold() for part in headers[:2]] in (["что", "запись"], ["topic", "note"]):
            methods.extend((f"{sheet.title}, row {index}", f"{row[0]}: {row[1]}")
                           for index, row in enumerate(data[1:], 2) if len(row) > 1 and row[0] and row[1])
            handled.add(sheet.title)
            continue
        sample = next((i for i, header in enumerate(headers) if header.casefold() in _SAMPLE), None)
        if sample is None:
            continue
        measurements = {}
        context = {}
        for i, header in enumerate(headers):
            normalized = header.strip().casefold()
            match = re.fullmatch(r"(.+),\s*(.+)", normalized)
            if "(" in normalized and normalized.endswith(")"):
                endpoint, unit = normalized.removesuffix(")").rsplit("(", 1)
            elif match:
                endpoint, unit = match.groups()
            else:
                endpoint = unit = ""
            if endpoint.strip() in _ENDPOINTS and unit.strip() in _UNIT:
                normalized_endpoint, normalized_unit = _ENDPOINTS[endpoint.strip()], _UNIT[unit.strip()]
                measurements[i] = (normalized_endpoint, normalized_unit)
            elif normalized in {"введение", "route"}:
                context[i] = "route"
            elif normalized in {"доза, мг/кг", "dose, mg/kg"}:
                context[i] = "dose (mg/kg)"
        if not measurements or any(header and i not in {sample, *measurements, *context}
                                   for i, header in enumerate(headers)):
            continue
        handled.add(sheet.title)
        definitions.update(measurements.values())
        for index, row in enumerate(data[1:], 2):
            if not row[sample]:
                continue
            identifier = str(row[sample]).strip()
            conditions = {label: row[i] for i, label in context.items() if row[i] is not None}
            for i, (endpoint, unit) in measurements.items():
                value = row[i]
                fields = {"compound_id": identifier, "assay_id": assay, "endpoint": endpoint, "unit": unit,
                          "result_id": f"{sheet.title}:{index}:{i + 1}"}
                if conditions:
                    fields["measurement_context"] = conditions
                if re.fullmatch(r"(?i)ref[-_][A-Z0-9]+", identifier):
                    fields["reference_sample"] = True
                fields.update({"status": "not_reported"} if value is None or value in {"—", "–", "-"}
                              else {"value": str(value)})
                observations.append((f"{sheet.title}, row {index}, column {i + 1}", fields))
    if definitions:
        for endpoint, unit in sorted(definitions):
            if methods:
                observations.append((methods[0][0], {"assay_id": assay, "endpoint": endpoint, "unit": unit,
                                                         "assay_protocol": methods}))
    return observations, handled if observations else set()


_STAGE = re.compile(r"(?i)^(?:стадия|stage|step)\s+(\d+)[.:\s]")


def notebook_evidence(filename, paragraphs):
    content = [(location, text) for location, text, _ in paragraphs if text]
    if not content:
        return []
    title = content[0][1]
    stages = [index for index, (_, text) in enumerate(content) if _STAGE.match(text)]
    match = re.fullmatch(r"[A-Za-z][A-Za-z0-9_.-]*\d[A-Za-z0-9_.-]*", title)
    if match and title.casefold() == Path(filename).stem.casefold() and stages:
        measurements = []
        for start, end in zip(stages, [*stages[1:], len(content)], strict=True):
            heading = content[start][1]
            final = bool(re.search(r"(?<!\w)" + re.escape(title) + r"(?!\w)", heading, re.I))
            measurements.extend({"stage": _STAGE.match(heading)[1], "product": heading, "final": final,
                                 "location": location, "text": text}
                                for location, text in content[start + 1:end]
                                if re.search(r"(?i)\b(?:аналитика|LC[–-]?MS|NMR|ЯМР|HPLC)\b", text))
        return [(content[0][0], {"compound_id": title, "synthesis": content,
                                  "stage_analytics": measurements})]
    if match and title.casefold() == Path(filename).stem.casefold():
        note = "\n".join(text for _, text in content[1:])
        if re.search(r"(?i)запис\w* о синтезе.*не наш", note):
            return [(content[0][0], {"compound_id": title, "absence_note": note})]
    if re.search(r"(?i)(?:методика|protocol)$", Path(filename).stem):
        return [(content[0][0], {"assay_id": _assay_name(filename), "assay_protocol": content,
                                 "shared_assay_name": True})]
    if re.match(r"(?i)^LC[–-]?MS\b", title):
        return [(content[0][0], {"assay_id": "LC-MS", "endpoint": "Instrument settings", "unit": "1",
                                 "assay_protocol": content})]
    if re.match(r"(?i)^(?:по заявке|patent project)\b", title):
        return [(content[0][0], {"project_memo": "\n".join(text for _, text in content)})]
    return []
