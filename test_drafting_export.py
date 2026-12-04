import io
import json

from docx import Document

from patent_app.drafting import build_prompt_bundle
from patent_app.disclosure import find_disallowed_exact_values
from patent_app.docx_export import build_docx, export_readiness
from patent_app.dossier import patent_prompt_dossier
from patent_app.storage import create_demo_project, get_project, load_dossier


def category_only_dossier():
    return {
        "project_id": "TEST",
        "dossier_version": "test-1",
        "approved_scope": {"status": "pending"},
        "disclosure_policy": {
            "activity_representation": "categories",
            "approval_status": "proposed",
            "allow_exact_values_in_patent": False,
        },
        "assay_results": [
            {
                "id": "R001",
                "compound_id": "C001",
                "assay_id": "A1",
                "status": "reported",
                "value": 12.5,
                "qualifier": "=",
                "upper_value": None,
                "unit": "nM",
                "category": "B",
                "raw_value": "12.5",
                "sources": [],
            }
        ],
    }


def test_category_only_prompt_removes_exact_result_fields():
    dossier = category_only_dossier()

    prompt_dossier = patent_prompt_dossier(dossier)

    assert prompt_dossier["assay_results"] == [
        {
            "id": "R001",
            "compound_id": "C001",
            "assay_id": "A1",
            "status": "reported",
            "category": "B",
            "unit": "nM",
            "sources": [],
        }
    ]
    assert dossier["assay_results"][0]["value"] == 12.5


def test_export_scanner_blocks_unapproved_exact_activity_values():
    dossier = category_only_dossier()

    hits = find_disallowed_exact_values(dossier, "The measured activity was 12.5 nM.")

    assert hits == ["R001"]
    assert find_disallowed_exact_values(dossier, "Activity was < 12.50 nM.") == ["R001"]


def test_provisional_docx_is_marked_and_editable():
    dossier = category_only_dossier()
    sections = {"EXAMPLES": "# EXAMPLES\nA reviewed example."}
    readiness = export_readiness(dossier, sections, allow_provisional=True)

    assert readiness["ready"] is True
    assert readiness["provisional"] is True
    document = Document(io.BytesIO(build_docx(dossier, sections, provisional=True)))
    content = "\n".join(paragraph.text for paragraph in document.paragraphs)
    assert "PROVISIONAL" in content
    assert "A reviewed example." in content


def test_docx_embeds_registered_structure_asset(tmp_path):
    project = create_demo_project(tmp_path)
    directory, _ = get_project(project["project_id"], tmp_path)
    dossier = load_dossier(directory)
    sections = {"EXAMPLES": "Prepared compound {{structure:STR_C001}}"}

    readiness = export_readiness(
        dossier,
        sections,
        allow_provisional=True,
        project_dir=directory,
    )
    document = Document(
        io.BytesIO(
            build_docx(
                dossier,
                sections,
                provisional=True,
                project_dir=directory,
            )
        )
    )

    assert readiness["ready"] is True
    assert len(document.inline_shapes) == 1


def test_docx_export_blocks_unregistered_asset_tokens():
    dossier = category_only_dossier()
    readiness = export_readiness(
        dossier,
        {"EXAMPLES": "{{structure:STR_MISSING}}"},
        allow_provisional=True,
    )

    assert readiness["ready"] is False
    assert "asset ID is not in the dossier registry" in readiness["asset_issues"][0]


def test_docx_export_blocks_asset_kind_mismatch():
    dossier = category_only_dossier()
    dossier["structure_assets"] = [
        {"id": "STR_A", "kind": "structure", "path": "assets/structure.svg"}
    ]
    readiness = export_readiness(
        dossier,
        {"EXAMPLES": "{{formula:STR_A}}"},
        allow_provisional=True,
    )

    assert readiness["ready"] is False
    assert "asset kind does not match the token" in readiness["asset_issues"][0]


def test_docx_export_blocks_unsupported_table_asset():
    dossier = category_only_dossier()
    dossier["structure_assets"] = [
        {"id": "TABLE_A", "kind": "table", "path": "assets/table.csv"}
    ]
    readiness = export_readiness(
        dossier,
        {"EXAMPLES": "{{table:TABLE_A}}"},
        allow_provisional=True,
    )

    assert readiness["ready"] is False
    assert "table-asset embedding is not supported" in readiness["asset_issues"][0]


def test_prompt_bundle_does_not_include_unapproved_exact_values():
    bundle = build_prompt_bundle(category_only_dossier(), ["EXAMPLES"])
    decoded = json.loads(bundle)
    serialized = json.dumps(decoded, ensure_ascii=False)

    assert "12.5" not in serialized
    assert decoded["dossier"]["assay_results"][0]["category"] == "B"
    assert decoded["sections"][0]["section"] == "EXAMPLES"
    assert decoded["sections"][0]["system_prompt"].startswith("Role and deliverable")


def test_export_writes_each_section_heading_once():
    sections = {
        "EXAMPLES": "# Experimental\n## Example 1\nExample text.\n\n**Examples**",
        "DETAILED DESCRIPTION": "Detailed Description of the Invention\n===\nDescription text.",
        "CLAIMS": "**Claims**\n1. Claim text.",
        "SUMMARY": "Summary text without a heading.",
    }
    document = Document(io.BytesIO(build_docx(category_only_dossier(), sections, True)))
    headings = [p.text for p in document.paragraphs if p.style.name.startswith("Heading")]
    assert headings == ["SUMMARY", "DETAILED DESCRIPTION", "EXAMPLES", "Example 1", "CLAIMS"]
    text = [p.text for p in document.paragraphs]
    assert "Detailed Description of the Invention" not in text and "**Claims**" not in text
    assert "Summary text without a heading." in text
