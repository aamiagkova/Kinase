import io
import json
import re
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from docx import Document
from docx.opc.exceptions import PackageNotFoundError
from docx.text.paragraph import Paragraph
from lxml.etree import XMLSyntaxError

from patent_app.activity import activity_disclosures
from patent_app.config import MAX_UPLOAD_BYTES, PROMPT_DIR, SECTION_ORDER, SECTION_PROMPTS
from patent_app.dossier import patent_prompt_dossier


def _word_section_text(content: bytes) -> str:
    try:
        document = Document(io.BytesIO(content))
    except (BadZipFile, KeyError, OSError, PackageNotFoundError, ValueError, XMLSyntaxError) as error:
        raise ValueError("Could not read the Word file.") from error

    blocks = []
    list_number = 0
    for block in document.iter_inner_content():
        if isinstance(block, Paragraph):
            text = block.text.strip()
            if not text:
                continue
            style = block.style.name
            if heading := re.fullmatch(r"Heading ([1-6])", style):
                text = f"{'#' * int(heading[1])} {text}"
            elif style.startswith("List Bullet"):
                text = f"- {text}"
            elif style.startswith("List Number"):
                list_number += 1
                blocks.append(f"{list_number}. {text}")
                continue
            blocks.append(text)
        else:
            rows = [[" ".join(cell.text.splitlines()) for cell in row.cells] for row in block.rows]
            if rows and any(any(row) for row in rows):
                if any("|" in cell for row in rows for cell in row):
                    raise ValueError("A Word table contains a pipe character. Use a text file for this section.")
                row_lines = ["| " + " | ".join(row) + " |" for row in rows]
                row_lines.insert(1, "| " + " | ".join(["---"] * len(rows[0])) + " |")
                blocks.append("\n".join(row_lines))
        list_number = 0
    return "\n\n".join(blocks)


def read_section_file(
    filename: str, content: bytes, section: str, dossier_version: str | None
) -> str:
    if len(content) > MAX_UPLOAD_BYTES:
        raise ValueError("The section file exceeds the 50 MiB upload limit.")
    suffix = Path(filename).suffix.lower()
    if suffix == ".docx":
        text = _word_section_text(content)
    elif suffix in {".txt", ".md", ".json"}:
        try:
            text = content.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            raise ValueError("Save the section file with UTF-8 encoding.") from error
        if suffix == ".json":
            try:
                packet = json.loads(text)
            except (json.JSONDecodeError, RecursionError) as error:
                raise ValueError("The section file contains invalid JSON.") from error
            if isinstance(packet, dict) and "packets" in packet:
                packets = packet["packets"]
                packet = packets.get(section) if isinstance(packets, dict) else None
            if not isinstance(packet, dict) or packet.get("section", section) != section:
                raise ValueError(f"The JSON file has no packet for {section}.")
            if "dossier_version" in packet and packet["dossier_version"] != dossier_version:
                raise ValueError("The JSON packet belongs to a different publication dossier version.")
            text = packet.get("body_markdown")
    else:
        raise ValueError("Choose a TXT, MD, DOCX or JSON file.")
    if not isinstance(text, str) or not text.strip() or "\x00" in text:
        raise ValueError("The file contains no usable section text.")
    return text


def build_prompt_bundle(
    dossier: dict[str, Any],
    selected_sections: list[str] | tuple[str, ...],
    activity_settings: list | None = None,
) -> bytes:
    unknown = set(selected_sections) - set(SECTION_ORDER)
    if unknown:
        raise ValueError(f"Unknown section(s): {', '.join(sorted(unknown))}")
    safe_dossier = patent_prompt_dossier(dossier)
    if activity_settings:
        disclosures, rows = activity_disclosures(dossier, activity_settings)
        disclosure_status = {row["result_id"]: row["status"] for row in rows}
        configured_assays = {rule["assay_id"] for rule in activity_settings}
        safe_dossier["assay_results"] = [
            {
                **{key: item[key] for key in ("id", "compound_id", "assay_id", "status", "unit",
                                             "batch_id", "replicates", "sources", "evidence_origin",
                                             "measurement_context")
                   if key in item},
                "display_status": disclosure_status[item["id"]],
            }
            if item["assay_id"] in configured_assays else item
            for item in safe_dossier.get("assay_results", [])
        ]
        safe_dossier["activity_disclosures"] = disclosures
        safe_dossier["activity_configured_assays"] = sorted(configured_assays)
        safe_dossier["activity_display_units"] = sorted({rule["unit"] for rule in activity_settings})
    bundle = {
        "dossier_version": dossier.get("dossier_version"),
        "notice": (
            "This bundle was prepared locally without sending source material to an external service."
        ),
        "dossier": safe_dossier,
        "sections": [],
    }
    for section in SECTION_ORDER:
        if section not in selected_sections:
            continue
        prompt_path = PROMPT_DIR / SECTION_PROMPTS[section]
        if not prompt_path.is_file():
            raise FileNotFoundError(f"Section prompt is missing: {prompt_path}")
        system_prompt = prompt_path.read_text(encoding="utf-8")
        if (any((a.get("parameters") or {}).get("execution_status") == "planned" for a in safe_dossier.get("assay_protocols", []))
                or any(r.get("status") in {"planned", "structured_pending_review"} for r in safe_dossier.get("synthetic_routes", []))):
            system_prompt += "\nDescribe planned protocols and routes only as proposals. Routes pending review are source descriptions awaiting confirmation. Neither status establishes an experiment performed by the applicant, a successful preparation, or an assay result.\n"
        if safe_dossier.get("publication_numbering"):
            system_prompt += (
                "\nPublication-numbering contract: use exactly the assigned compound_no for each "
                "compound in all prose, tables and captions; use id only for internal references. "
                "Keep the assigned numbers even when only a subset of compounds appears in a section. Never create or infer "
                "source names, aliases, source row numbers, or substitute compound numbers. "
                "Publication record locators refer only to the redacted register. Do not claim that "
                "a source file, procedure, or structure image was supplied unless it is in this bundle.\n"
            )
        bundle["sections"].append(
            {
                "section": section,
                "system_prompt": system_prompt,
            }
        )
    if not bundle["sections"]:
        raise ValueError("Select at least one section.")
    return (json.dumps(bundle, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
