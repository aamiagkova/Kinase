import io
import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.shared import Inches, Pt
import pymupdf

from patent_app.config import SECTION_ORDER
from patent_app.activity import activity_disclosures, activity_range_table, activity_text_issues, render_activity
from patent_app.disclosure import find_disallowed_exact_values
from patent_app.publication import publication_text_issue

ASSET_TOKEN = re.compile(r"\{\{(structure|scheme|formula|table):([A-Za-z][A-Za-z0-9_.-]*)\}\}")
WORD_SECTION_ORDER = ("SUMMARY", "DETAILED DESCRIPTION", "EXAMPLES", "CLAIMS")
_TECHNICAL_GROUP_DEFINITION = re.compile(
    r"(?im)^(?P<prefix>[ \t]*(?:(?:[-*]|\d+[.)])[ \t]+)?)"
    r"(?P<label>group[ \t]+[a-z][\w]*-\d+)\s+is the group represented by\s+"
    r"`(?P<fragment>[^\s`]+)`\s*,\s*attached through the atom adjacent to the mapped dummy atom\.[ \t]*$"
)
_GROUP_DIGITS = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def _asset_path(
    asset: dict[str, Any],
    project_dir: Path | None,
) -> Path:
    if project_dir is None:
        raise ValueError("A project directory is required to resolve asset tokens.")
    relative = Path(asset["path"])
    if relative.is_absolute():
        raise ValueError("Asset paths must be relative to the project.")
    resolved = (project_dir / relative).resolve()
    if not resolved.is_relative_to(project_dir.resolve()) or not resolved.is_file():
        raise ValueError("Asset file is missing or outside the project.")
    return resolved


def _asset_image_bytes(asset: dict[str, Any], project_dir: Path | None) -> bytes:
    path = _asset_path(asset, project_dir)
    if path.suffix.lower() == ".svg":
        image = pymupdf.open(stream=path.read_bytes(), filetype="svg")
        try:
            pixmap = image[0].get_pixmap(matrix=pymupdf.Matrix(2, 2), alpha=False)
            return pixmap.tobytes("png")
        finally:
            image.close()
    if path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
        return path.read_bytes()
    raise ValueError("Only SVG, PNG, and JPEG structure assets can be embedded.")


def approved_formula_block(dossier: dict[str, Any]) -> dict[str, Any] | None:
    return next(iter(_formula_blocks(dossier, include_proposals=False)), None)


def _formula_blocks(dossier, *, include_proposals=True):
    scope = dossier.get("approved_scope", {})
    ids = (scope.get("selected_formula_ids") or [scope.get("selected_formula_id")]) if scope.get("status") == "approved" else []
    if include_proposals:
        ids = [*dict.fromkeys([*ids, *dossier.get("generated_formula_set", {}).get("formula_ids", [])])]
    candidates = {entry["id"]: entry for entry in dossier.get("markush_candidates", []) if "embodiments" in entry}
    return [candidates[identifier] for identifier in ids if identifier in candidates]


def _formula_set_statement(formulas, dossier):
    generated = dossier.get("generated_formula_set", {})
    status = "selected" if all(formula.get("status") == "approved" for formula in formulas) else "proposed"
    names = ", ".join(formula["designation"] for formula in formulas[:-1]) + f" and {formulas[-1]['designation']}"
    return (f"The {status} formulae {names} jointly cover "
            f"{generated['covered_count']} of {generated['input_count']} input structures by exact graph reconstruction.")


def _use_group_drawings(sections, formulas):
    from patent_app.markush_compiler import canonical

    if not any(_TECHNICAL_GROUP_DEFINITION.search(body) for body in sections.values()):
        return sections

    def group_key(label):
        return " ".join(label.translate(_GROUP_DIGITS).casefold().split())

    drawings = {}
    for formula in formulas:
        for variable in formula["variable_dictionary"]:
            for drawing in variable["structures"]:
                try:
                    key = group_key(drawing["label"]), canonical(drawing["smiles"])
                except ValueError:
                    continue
                drawings.setdefault(key, {})[formula["designation"]] = drawing["label"]

    def replace(match):
        attachment_count = len(re.findall(r"\[\*:\d+\]", match["fragment"]))
        if not attachment_count:
            return match[0]
        try:
            key = group_key(match["label"]), canonical(match["fragment"])
        except ValueError:
            return match[0]
        matches = drawings.get(key, {})
        if len(matches) != 1:
            return match[0]
        designation, label = next(iter(matches.items()))
        attachment = ("The marked bond indicates its point of attachment." if attachment_count == 1
                      else "The marked bonds indicate its points of attachment.")
        return (f"{match['prefix']}{label[0].upper() + label[1:]} is shown in the group drawings for {designation}. "
                f"{attachment}")

    return {name: _TECHNICAL_GROUP_DEFINITION.sub(replace, body) for name, body in sections.items()}


def _append_formula_block(document, formula, dossier, project_dir):
    from patent_app.markush_approval import approved_alternative_drawings
    from patent_app.markush_renderer import render_alternatives, wherein

    source_drawings = approved_alternative_drawings(project_dir, formula)
    asset = next(item for item in dossier["structure_assets"] if item["id"] == formula["asset_id"])
    illustration = document.add_paragraph()
    illustration.alignment = WD_ALIGN_PARAGRAPH.CENTER
    illustration.paragraph_format.keep_with_next = True
    illustration.add_run().add_picture(io.BytesIO(_asset_image_bytes(asset, project_dir)), width=Inches(5.8))
    caption = document.add_paragraph(formula["designation"])
    caption.alignment = WD_ALIGN_PARAGRAPH.CENTER
    caption.paragraph_format.keep_with_next = True

    def add_definitions(record, restricted_symbol=None):
        variables = [item for item in record["variable_dictionary"]
                     if restricted_symbol is None or item["symbol"] == restricted_symbol]
        if variables and restricted_symbol is None:
            document.add_paragraph("wherein,").paragraph_format.keep_with_next = True
        for variable in variables:
            document.add_paragraph(wherein(variable))
            if variable["structures"] and restricted_symbol is None:
                for offset in range(0, len(variable["structures"]), 6):
                    batch = variable["structures"][offset:offset + 6]
                    image = render_alternatives(batch, svg=False, source_drawings=source_drawings)
                    document.add_picture(io.BytesIO(image), width=Inches(5.8))
        if table := record.get("combination_table"):
            intro = document.add_paragraph(record["joint_constraints"][0])
            intro.paragraph_format.keep_with_next = True
            word_table = document.add_table(rows=1, cols=len(table["symbols"]))
            word_table.style = "Table Grid"
            header = word_table.rows[0]
            header._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
            for cell, symbol in zip(header.cells, table["symbols"], strict=True):
                cell.text = symbol
                cell.paragraphs[0].paragraph_format.keep_with_next = True
            for row in table["rows"]:
                for cell, value in zip(word_table.add_row().cells, row, strict=True):
                    cell.text = value

    add_definitions(formula)
    for embodiment in formula["embodiments"]:
        document.add_heading(embodiment["designation"], level=3)
        inheritance = document.add_paragraph(f"The drawing and other definitions of {formula['designation']} apply.")
        inheritance.paragraph_format.keep_with_next = True
        add_definitions(embodiment, restricted_symbol=embodiment["restricted_symbol"])


def build_formula_docx(dossier, project_dir):
    formulas = _formula_blocks(dossier, include_proposals=False)
    if not formulas:
        raise ValueError("No approved formula block is available")
    document = Document()
    section = document.sections[0]
    section.top_margin = section.bottom_margin = Inches(0.75)
    document.styles["Normal"].font.size = Pt(10)
    document.styles["Normal"].paragraph_format.space_after = Pt(5)
    if len(formulas) > 1:
        document.add_paragraph(_formula_set_statement(formulas, dossier))
    for formula in formulas:
        _append_formula_block(document, formula, dossier, project_dir)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _asset_issues(
    dossier: dict[str, Any],
    sections: dict[str, str],
    project_dir: Path | None,
) -> list[str]:
    assets = {asset["id"]: asset for asset in dossier.get("structure_assets", [])}
    issues = []
    seen = set()
    for formula in _formula_blocks(dossier):
        asset = assets.get(formula["asset_id"])
        try:
            if not asset or asset.get("kind") != "formula":
                raise ValueError("The formula image is missing")
            _asset_image_bytes(asset, project_dir)
        except (OSError, RuntimeError, ValueError, pymupdf.FileDataError) as error:
            issues.append(f"{formula['designation']}: {error}")
    for section in SECTION_ORDER:
        for token in ASSET_TOKEN.finditer(sections.get(section, "")):
            kind, asset_id = token.groups()
            key = (kind, asset_id)
            if key in seen:
                continue
            seen.add(key)
            asset = assets.get(asset_id)
            if asset is None:
                issues.append(f"{token.group()}: asset ID is not in the dossier registry.")
                continue
            if asset.get("kind") != kind:
                issues.append(f"{token.group()}: asset kind does not match the token.")
                continue
            if kind == "table":
                issues.append(
                    f"{token.group()}: use an inline Markdown table; table-asset embedding is not supported."
                )
                continue
            try:
                _asset_image_bytes(asset, project_dir)
            except (OSError, RuntimeError, ValueError, pymupdf.FileDataError) as error:
                issues.append(f"{token.group()}: asset cannot be embedded ({error}).")
    return issues


def export_readiness(
    dossier: dict[str, Any],
    sections: dict[str, str],
    allow_provisional: bool,
    project_dir: Path | None = None,
    activity_settings: list | None = None,
) -> dict[str, Any]:
    combined = "\n\n".join(sections.get(section, "") for section in SECTION_ORDER)
    blocked_ids = find_disallowed_exact_values(dossier, combined)
    asset_issues = _asset_issues(dossier, sections, project_dir)
    if issue := publication_text_issue(combined, dossier):
        asset_issues.append(issue)
    if activity_settings:
        disclosures, _ = activity_disclosures(dossier, activity_settings)
        configured_assays = {rule["assay_id"] for rule in activity_settings}
        units = {rule["unit"] for rule in activity_settings}
        units.update(item["unit"] for item in dossier.get("assay_results", [])
                     if item.get("unit") and item["assay_id"] in configured_assays)
        for section in SECTION_ORDER:
            asset_issues.extend(activity_text_issues(
                sections.get(section, ""), disclosures, units, section=section,
                protocols=dossier.get("assay_protocols", ()),
            ))
    elif "{{activity:" in combined or "{{activity_table}}" in combined:
        asset_issues.append("Configure activity disclosure before using activity references.")
    scope_status = dossier.get("approved_scope", {}).get("status", "pending")
    disclosure_status = dossier.get("disclosure_policy", {}).get("approval_status", "proposed")
    is_approved = (
        scope_status in {"approved", "species_only_approved"}
        and disclosure_status == "approved"
        and not activity_settings
    )
    if not combined.strip():
        return {
            "ready": False,
            "provisional": True,
            "blocked_result_ids": blocked_ids,
            "asset_issues": asset_issues,
            "message": "Add at least one section draft before exporting.",
        }
    if blocked_ids or asset_issues:
        return {
            "ready": False,
            "provisional": not is_approved,
            "blocked_result_ids": blocked_ids,
            "asset_issues": asset_issues,
            "message": (
                "Exact assay values are present but are not approved for patent-facing output."
                if blocked_ids
                else "One or more asset or activity checks failed for DOCX export."
            ),
        }
    if not is_approved and not allow_provisional:
        return {
            "ready": False,
            "provisional": True,
            "blocked_result_ids": [],
            "asset_issues": [],
            "message": "Scope or disclosure approval is pending; choose provisional export to continue.",
        }
    return {
        "ready": True,
        "provisional": not is_approved,
        "blocked_result_ids": [],
        "asset_issues": [],
        "message": "Ready for provisional export." if not is_approved else "Ready for export.",
    }


def _add_tokens_to_paragraph(
    paragraph: Any,
    text: str,
    dossier: dict[str, Any],
    project_dir: Path | None,
) -> None:
    assets = {asset["id"]: asset for asset in dossier.get("structure_assets", [])}
    cursor = 0
    for token in ASSET_TOKEN.finditer(text):
        if token.start() > cursor:
            paragraph.add_run(text[cursor : token.start()])
        _, asset_id = token.groups()
        asset = assets[asset_id]
        paragraph.add_run().add_picture(
            io.BytesIO(_asset_image_bytes(asset, project_dir)),
            width=Inches(4.5),
        )
        cursor = token.end()
    if cursor < len(text):
        paragraph.add_run(text[cursor:])


def _add_markdown_table(
    document: Document,
    lines: list[str],
    dossier: dict[str, Any],
    project_dir: Path | None,
) -> None:
    rows = []
    for line in lines:
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if cells and all(re.fullmatch(r":?-{3,}:?", cell.replace(" ", "")) for cell in cells):
            continue
        rows.append(cells)
    if not rows:
        return
    columns = max(len(row) for row in rows)
    table = document.add_table(rows=1, cols=columns)
    table.style = "Table Grid"
    for index in range(columns):
        cell = table.rows[0].cells[index]
        _add_tokens_to_paragraph(
            cell.paragraphs[0],
            rows[0][index] if index < len(rows[0]) else "",
            dossier,
            project_dir,
        )
    for row in rows[1:]:
        cells = table.add_row().cells
        for index in range(columns):
            _add_tokens_to_paragraph(
                cells[index].paragraphs[0],
                row[index] if index < len(row) else "",
                dossier,
                project_dir,
            )


def _add_markdown_body(
    document: Document,
    text: str,
    dossier: dict[str, Any],
    project_dir: Path | None,
) -> None:
    lines = text.splitlines()
    formulas = {formula["asset_id"]: formula for formula in _formula_blocks(dossier)}
    index = 0
    while index < len(lines):
        line = lines[index]
        if not line.strip():
            index += 1
            continue
        if line.lstrip().startswith("|"):
            table_lines = []
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                table_lines.append(lines[index])
                index += 1
            _add_markdown_table(document, table_lines, dossier, project_dir)
            continue
        token = ASSET_TOKEN.fullmatch(line.strip())
        if token and token[1] == "formula" and (formula := formulas.get(token[2])):
            _append_formula_block(document, formula, dossier, project_dir)
            index += 1
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if heading:
            paragraph = document.add_heading("", level=min(len(heading.group(1)), 4))
            _add_tokens_to_paragraph(paragraph, heading.group(2), dossier, project_dir)
        elif re.match(r"^\s*[-*]\s+", line):
            paragraph = document.add_paragraph(style="List Bullet")
            _add_tokens_to_paragraph(
                paragraph,
                re.sub(r"^\s*[-*]\s+", "", line),
                dossier,
                project_dir,
            )
        elif re.match(r"^\s*\d+[.)]\s+", line):
            paragraph = document.add_paragraph(style="List Number")
            _add_tokens_to_paragraph(
                paragraph,
                re.sub(r"^\s*\d+[.)]\s+", "", line),
                dossier,
                project_dir,
            )
        else:
            paragraph = document.add_paragraph()
            _add_tokens_to_paragraph(paragraph, line, dossier, project_dir)
            paragraph.paragraph_format.space_after = Pt(6)
        index += 1


_SECTION_TITLES = {
    "EXAMPLES": {"examples", "experimental", "experimental section", "experimental examples", "примеры"},
    "DETAILED DESCRIPTION": {"detailed description", "detailed description of the invention", "подробное описание"},
    "CLAIMS": {"claims", "patent claims", "формула изобретения"},
    "SUMMARY": {"summary", "summary of the invention", "краткое описание", "реферат"},
}


def _section_body(section_name, body):
    lines = body.splitlines()
    output = []
    index = 0
    while index < len(lines):
        line = lines[index]
        title = re.sub(r"^#{1,6}\s+", "", line.strip()).strip("#*_ :").casefold()
        index += 1
        if title in _SECTION_TITLES[section_name]:
            if index < len(lines) and re.fullmatch(r"(?:=+|-+)", lines[index].strip()):
                index += 1
        else:
            output.append(line)
    return "\n".join(output)


def build_docx(
    dossier: dict[str, Any],
    sections: dict[str, str],
    provisional: bool,
    project_dir: Path | None = None,
    activity_settings: list | None = None,
) -> bytes:
    if activity_settings or dossier.get("publication_numbering"):
        readiness = export_readiness(dossier, sections, provisional, project_dir, activity_settings)
        if not readiness["ready"]:
            raise ValueError(readiness["message"])
        if activity_settings:
            disclosures, _ = activity_disclosures(dossier, activity_settings)
            labels = {}
            for item in dossier.get("assay_protocols", []):
                name = " · ".join(dict.fromkeys(filter(None, (item.get("name"), item.get("endpoint")))))
                if name:
                    labels[item["id"]] = name
            example = sections.get("EXAMPLES", "")
            if disclosures and not any("{{activity_table}}" in body for body in sections.values()):
                example = "\n\n".join([example, "{{activity_table}}"])
            legend = activity_range_table(activity_settings, labels)
            if legend:
                example = "\n\n".join([example, legend])
            if example:
                sections = {**sections, "EXAMPLES": example}
            sections = {name: render_activity(body, disclosures, labels) for name, body in sections.items()}
    document = Document()
    section = document.sections[0]
    section.top_margin = Inches(0.75)
    section.bottom_margin = Inches(0.75)
    document.styles["Normal"].font.name = "Arial"
    document.styles["Normal"].font.size = Pt(10)

    document.add_heading("Patent Application Draft", level=0)
    if provisional:
        warning = document.add_paragraph()
        run = warning.add_run(
            "PROVISIONAL — scope and/or disclosure approvals remain unresolved. "
            "This document is not a filing-ready application."
        )
        run.bold = True
    version = dossier.get("dossier_version") or "unversioned"
    document.add_paragraph(f"Dossier version: {version}")
    document.add_paragraph(f"Project: {dossier.get('project_id', 'unspecified')}")
    document.add_page_break()

    formulas = _formula_blocks(dossier)
    if formulas:
        sections = _use_group_drawings(sections, formulas)
        included = {line.strip() for body in sections.values() for line in body.splitlines()}
        missing = ["{{formula:" + formula["asset_id"] + "}}" for formula in formulas
                   if "{{formula:" + formula["asset_id"] + "}}" not in included]
        covering = set(dossier.get("generated_formula_set", {}).get("formula_ids", []))
        members = [formula for formula in formulas if formula["id"] in covering]
        addition = ([_formula_set_statement(members, dossier)] if len(members) > 1 else []) + missing
        if addition:
            description = sections.get("DETAILED DESCRIPTION", "")
            sections = {**sections, "DETAILED DESCRIPTION": "\n\n".join([description, *addition])}

    for section_index, section_name in enumerate(WORD_SECTION_ORDER):
        body = sections.get(section_name, "").strip()
        if not body:
            continue
        if section_index and document.paragraphs:
            document.add_page_break()
        document.add_heading(section_name, level=1)
        _add_markdown_body(document, _section_body(section_name, body), dossier, project_dir)

    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()
