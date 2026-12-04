import base64
import zipfile
from decimal import Decimal
import uuid
import hashlib
import json
import re
from pathlib import Path
from typing import Any

import streamlit as st
from patent_app.markush_transfer import atom_partition, family_records, find_family, grouped_presentation, transfer_drawing
from patent_app.source_formats import source_uploads

from patent_app.ui_language import tr, localized_rows, guidance_text
from patent_app.activity import (
    activity_disclosures, convert, dossier_category_settings, markush_activity_summary, proposed_activity_settings,
)
from patent_app.config import (
    DATA_ROOT,
    MAX_UPLOAD_BYTES,
    ROOT_DIR,
    SCHEMA_PATH,
    SECTION_ORDER,
)
from patent_app.dossier import (
    dossier_overview,
    match_structure_records,
    validate_dossier_file,
)
from patent_app.docx_export import (
    approved_formula_block,
    build_docx,
    build_formula_docx,
    export_readiness,
)
from patent_app.generation_ui import render_generation
from patent_app.drafting import build_prompt_bundle, read_section_file
from patent_app.intake import (
    IntakeError, analyze_source, records_for_source,
)
from patent_app.markush import (
    records_from_dossier,
    records_fingerprint,
    run_markush_comparison,
    verify_demo_scope,
)
from patent_app.publication import local_numbering_aliases, publication_dossier, publication_text_issue
from patent_app.markush_approval import approve_formula, read_studio_scope, save_formula_set, scope_records
from patent_app.markush_compiler import (
    compile_family, nested_formulas, parse_fragment, prepare_family, resolve_joint_constraints,
)
from patent_app.markush_grouping import (
    atom_regions, atom_state_options, draw_atom_region, expand_group, expandable_groups, fix_expanded_atom,
    group_atoms, move_core_atom_to_radical, move_radical_atom_to_core, transferable_groups,
)
from patent_app.markush_depiction import alternative_source_drawings
from patent_app.markush_renderer import (
    KINDS,
    combination_table,
    definitions as formula_definitions,
    display_symbol,
    render_alternatives,
    render_formula,
    variable_keys,
    verify_formula_display,
    wherein,
)
from patent_app.rgroup_library import build_library, recommend
from patent_app.import_guidance import GUIDANCE, TEMPLATES, issue_guidance
from patent_app.storage import (
    DOSSIER_LOCK,
    activity_overrides,
    update_activity_override,
    add_uploaded_source,
    create_demo_project,
    create_project,
    delete_project,
    get_project,
    list_projects,
    load_dossier,
    load_section_draft_state,
    record_analysis,
    resolve_source_path,
    finish_job,
    save_manifest,
    save_section_drafts,
    start_job,
    synchronize_source_evidence,
)


APP_TITLE = "ХимРар. Подготовка патентной заявки"


_BENZENE_LOADER_STYLE = """
<style>
[data-testid="stStatusWidgetRunningIcon"] > * { display: none !important; }
[data-testid="stStatusWidgetRunningIcon"]::before {
  content: "";
  width: 100%;
  height: 100%;
  background-color: var(--chr-emerald, #155f86);
  mask: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='black' stroke-width='1.8' stroke-linejoin='round'%3E%3Cpolygon points='12,2.5 20.25,7.25 20.25,16.75 12,21.5 3.75,16.75 3.75,7.25'/%3E%3Ccircle cx='12' cy='12' r='4.6'/%3E%3C/svg%3E") center / contain no-repeat;
  animation: chr-benzene-spin 1.4s linear infinite;
}
@keyframes chr-benzene-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  [data-testid="stStatusWidgetRunningIcon"]::before { animation: none; }
}
</style>
"""


_BRAND_CSS = _BENZENE_LOADER_STYLE + """
<style>
.chr-customer { display:flex; flex-wrap:wrap; align-items:center; gap:1rem; margin:0 0 1.5rem; }
@media (max-width:640px) { .chr-customer { align-items:flex-start; flex-direction:column; } }
.chr-customer .chr-subtitle { margin:.35rem 0 0; color:#465b66; font-size:.95rem; line-height:1.4; }
.chr-credit { color:#465b66; font:600 .85rem/1.5 system-ui,sans-serif; }
.chr-customer > div { flex:1 1 23rem; min-width:min(100%, 23rem); container-type:inline-size; }
.chr-customer h1 { margin:0; padding:.15rem 0 0; font-size:min(1.55rem, 4.6cqi) !important; line-height:1.2 !important; }
@media (max-width:640px) { .chr-customer > div { flex:none; width:100%; } }
:root {
  --chr-forest: #092331;
  --chr-emerald: #155f86;
  --chr-emerald-bright: #2379a7;
  --chr-sage: #e8eff3;
  --chr-paper: #FFFFFF;
  --chr-ink: #121c21;
  --chr-muted: #596971;
  --chr-line: #dde4e8;
  --chr-shadow: 0 18px 40px -30px rgba(10, 48, 76, 0.55);
}

html, body, .stApp, [data-testid="stAppViewContainer"] {
  font-family: "Instrument Sans", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  color: var(--chr-ink);
  -webkit-font-smoothing: antialiased;
  text-rendering: optimizeLegibility;
}

.stApp {
  background:
    radial-gradient(1100px 520px at 88% -12%, rgba(8, 121, 178, 0.11), transparent 62%),
    radial-gradient(900px 480px at -8% 108%, rgba(104, 187, 233, 0.10), transparent 58%),
    var(--chr-paper);
}

.block-container {
  max-width: 1240px;
  padding-top: 2rem !important;
  padding-bottom: 4rem !important;
}

h1, h2, h3 {
  font-family: "Instrument Serif", Georgia, "Times New Roman", serif !important;
  font-weight: 400 !important;
  color: var(--chr-forest) !important;
  letter-spacing: -0.01em;
}
h1 {
  font-size: clamp(2.3rem, 3.6vw, 3.15rem) !important;
  line-height: 1.05 !important;
  margin-bottom: 0.35rem !important;
}
h1::before {
  content: "";
  display: block;
  width: 54px;
  height: 3px;
  margin-bottom: 1rem;
  border-radius: 99px;
  background: linear-gradient(90deg, var(--chr-emerald), #97bdd2);
}
h2 { font-size: 1.9rem !important; margin-top: 0.4rem !important; }
h3 { font-size: 1.5rem !important; }
h4, h5, h6 {
  font-family: "Instrument Sans", sans-serif !important;
  font-weight: 600 !important;
  letter-spacing: 0.01em;
  color: var(--chr-forest) !important;
}

p, li, .stMarkdown { line-height: 1.62; }
a { color: var(--chr-emerald) !important; text-underline-offset: 2px; }
code {
  background: var(--chr-sage) !important;
  color: var(--chr-forest) !important;
  border-radius: 6px;
  padding: 0.08rem 0.38rem;
  font-size: 0.86em;
}
::selection { background: #cbdce5; color: var(--chr-forest); }

[data-testid="stHeader"] { background: transparent !important; }

/* Toolbar controls */
[data-testid="stAppDeployButton"] button,
[data-testid="stMainMenu"] button,
[data-testid="stToolbar"] button {
  border: 1px solid var(--chr-line) !important;
  border-radius: 99px !important;
  background: rgba(255, 255, 255, 0.7) !important;
  color: var(--chr-muted) !important;
  padding: 0.1rem 0.8rem !important;
  transition: color 0.18s ease, border-color 0.18s ease, background 0.18s ease;
}
[data-testid="stAppDeployButton"] button:hover,
[data-testid="stMainMenu"] button:hover,
[data-testid="stToolbar"] button:hover {
  color: var(--chr-forest) !important;
  border-color: var(--chr-emerald) !important;
  background: #fff !important;
}

/* Sidebar */
[data-testid="stSidebar"] {
  background: linear-gradient(180deg, #0b2c3e 0%, #08212f 52%, #061924 100%) !important;
  border-right: 1px solid rgba(255, 255, 255, 0.07);
}
[data-testid="stSidebar"] > div,
[data-testid="stSidebarContent"] { background: transparent !important; }
[data-testid="stSidebar"] h1,
[data-testid="stSidebar"] h2,
[data-testid="stSidebar"] h3 {
  font-family: "Instrument Sans", sans-serif !important;
  font-size: 0.74rem !important;
  font-weight: 600 !important;
  letter-spacing: 0.2em;
  text-transform: uppercase;
  color: #a6bdc9 !important;
}
[data-testid="stSidebar"] h1::before { display: none; }
[data-testid="stSidebar"] p,
[data-testid="stSidebar"] label { color: #c6d6de; }
[data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {
  color: #859daa !important;
  font-size: 0.78rem;
  line-height: 1.5;
}
[data-testid="stSidebar"] code {
  background: rgba(255, 255, 255, 0.10) !important;
  color: #dae9f1 !important;
}
[data-testid="stSidebar"] [data-testid="stForm"] {
  background: rgba(255, 255, 255, 0.045);
  border: 1px solid rgba(255, 255, 255, 0.10);
  border-radius: 16px;
  padding: 1.05rem 1rem 0.6rem;
}
[data-testid="stSidebar"] input {
  color: #f2f8fb !important;
  background: transparent !important;
  caret-color: #8ab0c4;
}
[data-testid="stSidebar"] [data-testid="stTextInputRootElement"],
[data-testid="stSidebar"] [data-testid="stNumberInputRootElement"],
[data-testid="stSidebar"] [data-testid="stSelectbox"] [role="group"] {
  background: rgba(255, 255, 255, 0.07) !important;
  border: 1px solid rgba(255, 255, 255, 0.16) !important;
  border-radius: 10px !important;
  color: #edf4f8 !important;
  box-shadow: none !important;
}
[data-testid="stSidebar"] [data-testid="stTextInputRootElement"]:focus-within,
[data-testid="stSidebar"] [data-testid="stSelectbox"] [role="group"]:focus-within {
  border-color: #79abc5 !important;
  box-shadow: 0 0 0 1px #79abc5 !important;
}
[data-testid="stSidebar"] input::placeholder { color: #9aafbb !important; }
[data-testid="stSidebar"] [data-testid="stSelectbox"] svg {
  fill: #c6d6de !important;
  color: #c6d6de !important;
}
[data-testid="stSidebar"] .stButton button,
[data-testid="stSidebar"] .stFormSubmitButton button {
  width: 100%;
  background: rgba(255, 255, 255, 0.09) !important;
  color: #f2f8fb !important;
  border: 1px solid rgba(255, 255, 255, 0.24) !important;
}
[data-testid="stSidebar"] .stButton button:hover,
[data-testid="stSidebar"] .stFormSubmitButton button:hover {
  background: rgba(255, 255, 255, 0.18) !important;
  border-color: #97bdd2 !important;
  transform: translateY(-1px);
}
[data-testid="stSidebarCollapseButton"] button,
[data-testid="stSidebarCollapsedControl"] button { color: #c6d6de !important; }
[data-testid="stSidebarCollapseButton"] svg,
[data-testid="stSidebarCollapsedControl"] svg {
  color: #c6d6de !important;
  fill: #c6d6de !important;
}

/* Buttons */
.stButton button,
.stDownloadButton button,
.stFormSubmitButton button {
  border-radius: 999px;
  padding: 0.48rem 1.2rem;
  font-weight: 600;
  font-size: 0.9rem;
  border: 1px solid var(--chr-line);
  background: #FFFFFF;
  color: var(--chr-forest);
  box-shadow: 0 1px 2px rgba(10, 48, 76, 0.06);
  transition: transform 0.16s ease, box-shadow 0.16s ease,
    border-color 0.16s ease, background 0.16s ease, color 0.16s ease;
}
.stButton button:hover,
.stDownloadButton button:hover,
.stFormSubmitButton button:hover {
  border-color: #8ab0c4;
  color: var(--chr-emerald);
  background: #f6f9fb;
  transform: translateY(-1px);
  box-shadow: 0 12px 24px -18px rgba(10, 48, 76, 0.75);
}
.stButton button[kind="primary"],
.stDownloadButton button[kind="primary"],
.stFormSubmitButton button[kind="primary"],
button[data-testid="stBaseButton-primary"] {
  background: linear-gradient(135deg, #155f86, #093852) !important;
  border-color: transparent !important;
  color: #f3f9fc !important;
  box-shadow: 0 12px 26px -16px rgba(8, 77, 116, 0.9);
}

/* Tabs */
.stTabs [role="tablist"] {
  gap: 2.2rem;
  background: transparent;
  border-bottom: 1px solid var(--chr-line);
  padding-bottom: 0.15rem;
}
.stTabs [role="tab"] {
  padding: 0.55rem 0.1rem;
  background: transparent;
}
.stTabs [role="tab"] p {
  font-size: 0.76rem;
  font-weight: 600;
  letter-spacing: 0.16em;
  text-transform: uppercase;
  color: var(--chr-muted);
  transition: color 0.15s ease;
}
.stTabs [role="tab"]:hover p { color: var(--chr-emerald); }
.stTabs [role="tab"][aria-selected="true"] p { color: var(--chr-forest); }
.stTabs .react-aria-SelectionIndicator {
  height: 2px;
  border-radius: 99px;
  background: linear-gradient(90deg, var(--chr-emerald), #97bdd2) !important;
}

/* Cards */
[data-testid="stMetric"] {
  background: #FFFFFF;
  border: 1px solid var(--chr-line);
  border-radius: 18px;
  padding: 1.05rem 1.2rem;
  box-shadow: var(--chr-shadow);
  transition: transform 0.18s ease, border-color 0.18s ease, box-shadow 0.18s ease;
}
[data-testid="stMetric"]:hover {
  transform: translateY(-2px);
  border-color: #b8cfdb;
  box-shadow: 0 22px 46px -32px rgba(10, 48, 76, 0.65);
}
[data-testid="stMetricLabel"] p {
  font-size: 0.68rem !important;
  font-weight: 600;
  letter-spacing: 0.14em;
  text-transform: uppercase;
  color: var(--chr-muted) !important;
}
[data-testid="stMetricValue"] {
  font-family: "Instrument Serif", Georgia, serif;
  font-size: 2.15rem;
  line-height: 1.1;
  color: var(--chr-forest);
}

[data-testid="stExpander"] {
  background: #FFFFFF;
  border: 1px solid var(--chr-line) !important;
  border-radius: 18px !important;
  box-shadow: var(--chr-shadow);
  overflow: hidden;
}
[data-testid="stExpander"] summary {
  padding: 0.35rem 0.2rem;
  font-weight: 600;
  color: var(--chr-forest);
}
[data-testid="stExpander"] summary:hover { color: var(--chr-emerald); }
[data-testid="stExpander"] summary svg { color: var(--chr-emerald); }
[data-testid="stExpanderDetails"] { padding-top: 0.4rem; }

[data-testid="stDataFrame"] {
  border: 1px solid var(--chr-line);
  border-radius: 16px;
  overflow: hidden;
  box-shadow: var(--chr-shadow);
}
[data-testid="stFileUploaderDropzone"] {
  background: #f5f8fa !important;
  border: 1px dashed #b6cbd7 !important;
  border-radius: 16px !important;
}
[data-testid="stFileUploaderDropzone"]:hover { background: #eef4f7 !important; }

[data-testid="stJson"] {
  background: #FFFFFF;
  border: 1px solid var(--chr-line) !important;
  border-radius: 16px !important;
  padding: 0.5rem 0.75rem;
  box-shadow: var(--chr-shadow);
}
[data-testid="stJson"] > div { background: transparent !important; }
[data-testid="stJson"] .object-key { color: #093852 !important; }
[data-testid="stJson"] .string-value { color: #155f86 !important; }
[data-testid="stJson"] .number-value { color: #266282 !important; }
[data-testid="stJson"] .boolean-value { color: #0c5379 !important; }
[data-testid="stJson"] .null-value { color: var(--chr-muted) !important; }
[data-testid="stJson"] svg { color: #6b828e !important; }
[data-testid="stJson"] .react-json-view { color: var(--chr-forest) !important; }
[data-testid="stJson"] [style*="203, 75, 22"] { color: #155f86 !important; }

[data-testid="stAlert"],
[data-testid="stAlertContainer"] {
  border-radius: 14px;
  border: 1px solid rgba(10, 48, 76, 0.08);
}
[data-testid="stSelectboxVirtualDropdown"] {
  background: #FFFFFF !important;
  border: 1px solid var(--chr-line) !important;
  border-radius: 14px !important;
  box-shadow: 0 24px 48px -32px rgba(10, 48, 76, 0.55),
    0 2px 6px rgba(10, 48, 76, 0.06) !important;
}
hr { border-color: var(--chr-line) !important; }

::-webkit-scrollbar { width: 10px; height: 10px; }
::-webkit-scrollbar-thumb {
  background: #c7d6de;
  border: 2px solid var(--chr-paper);
  border-radius: 99px;
}
::-webkit-scrollbar-thumb:hover { background: #a4c0ce; }
</style>
"""


def _inject_brand_theme() -> None:
    st.markdown(_BRAND_CSS, unsafe_allow_html=True)


def _safe_download_name(name: str) -> str:
    value = re.sub(r"[^A-Za-z0-9._-]+", "-", name.strip()).strip("-")
    return value or "patent-project"


def _dossier_schema(directory: Path, dossier: dict[str, Any]) -> Path:
    project_schema = directory / "project_dossier.schema.json"
    candidates = dossier.get("markush_candidates")
    studio_records = isinstance(candidates, list) and any(
        isinstance(record, dict) and "embodiments" in record for record in candidates
    )
    return project_schema if project_schema.is_file() and not studio_records else SCHEMA_PATH


def _render_dossier_import(directory: Path, location: str = "sources") -> None:
    st.subheader(tr('Load an existing Project Dossier'))
    st.caption(
        tr('Imports only schema-valid dossiers. Any referenced structure or formula assets must already exist at their relative paths in this project.')
    )
    uploaded = st.file_uploader(
        tr('Dossier JSON'),
        type=["json"],
        key=f"dossier-upload-{location}-{directory.name}",
    )
    if uploaded is None or not st.button(
        tr('Validate and load dossier'),
        key=f"load-dossier-{location}-{directory.name}",
        type="primary",
        disabled=uploaded.size > MAX_UPLOAD_BYTES,
    ):
        return
    candidate_path = directory / "dossier.candidate.json"
    try:
        candidate = json.loads(uploaded.getvalue().decode("utf-8"))
        if not isinstance(candidate, dict):
            raise ValueError("Dossier JSON must contain an object.")
        candidate_path.write_text(
            json.dumps(candidate, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        candidate_path.chmod(0o600)
        result = validate_dossier_file(
            candidate_path,
            ROOT_DIR / "02_pipeline" / "validate_dossier.py",
            _dossier_schema(directory, candidate),
        )
        if result["status"] != "pass":
            st.error(tr('Dossier was not loaded: {0}', result['details']))
            candidate_path.unlink(missing_ok=True)
            return
        with DOSSIER_LOCK:
            synchronize_source_evidence(directory, get_project(directory.name)[1], replacement=candidate)
            candidate_path.unlink(missing_ok=True)
        st.success(tr('Dossier validated and loaded as the current project version.'))
        st.rerun()
    except (UnicodeDecodeError, json.JSONDecodeError, OSError, ValueError) as error:
        candidate_path.unlink(missing_ok=True)
        st.error(tr('Could not load dossier: {0}', error))


def _render_overview(directory: Path, manifest: dict[str, Any]) -> None:
    st.subheader(tr('Project overview'))
    st.caption(tr('Local project ID: `{0}`', manifest['project_id']))
    if manifest.get("demo_note"):
        st.info(tr(manifest["demo_note"]))
    if manifest.get("jobs"):
        with st.expander(tr('Recent local processing jobs')):
            localized_rows(
                [
                    {
                        "Type": job["type"],
                        "Status": job["status"],
                        "Dossier version": job.get("dossier_version"),
                        "Started": job["started_at"],
                        "Finished": job.get("finished_at"),
                        "Message": job["message"],
                    }
                    for job in reversed(manifest["jobs"][-20:])
                ],
                hide_index=True,
                width="stretch",
            )
    dossier = load_dossier(directory)
    if dossier is None:
        st.info(tr('Load a validated Project Dossier or start with the USP1 demonstration.'))
        return

    overview = dossier_overview(dossier)
    columns = st.columns(4)
    columns[0].metric(tr('Compounds'), overview["compound_count"])
    columns[1].metric(tr('Sources in dossier'), overview["source_count"])
    columns[2].metric(tr('Assay records'), overview["assay_record_count"])
    columns[3].metric(tr('Markush proposals'), overview["formula_candidate_count"])
    st.write(
        {
            tr("Dossier version"): overview["dossier_version"],
            tr("Schema version"): overview["schema_version"],
            tr("Scope status"): overview["scope_status"],
            tr("Disclosure representation"): overview["disclosure_policy"][
                "activity_representation"
            ],
            tr("Disclosure approval"): overview["disclosure_policy"]["approval_status"],
            tr("Exact values permitted in patent output"): overview["disclosure_policy"][
                "allow_exact_values_in_patent"
            ],
        }
    )

    with st.expander(tr('Dossier checks and review issues'), expanded=True):
        if overview["checks"]:
            localized_rows(overview["checks"], hide_index=True, width="stretch")
        else:
            st.info(tr('No validation checks are recorded in the dossier.'))
        if overview["issues"]:
            localized_rows(overview["issues"], hide_index=True, width="stretch")
        else:
            st.success(tr('No dossier review issues are recorded.'))
        st.caption(
            tr('Counts and statuses are shown here; assay values are intentionally not displayed.')
        )

    if st.button(
        tr('Run dossier schema and reference validation'),
        key=f"validate-{manifest['project_id']}",
        type="primary",
    ):
        result = validate_dossier_file(
            directory / "dossier.json",
            ROOT_DIR / "02_pipeline" / "validate_dossier.py",
            _dossier_schema(directory, dossier),
        )
        st.session_state[f"validation-{manifest['project_id']}"] = result
    result = st.session_state.get(f"validation-{manifest['project_id']}")
    if result:
        if result["status"] == "pass":
            st.success(result["details"])
        else:
            st.error(tr('Validation {0}: {1}', result['status'], result['details']))

    if not manifest.get("demo"):
        _render_dossier_import(directory, "overview")


def _render_sources(directory: Path, manifest: dict[str, Any]) -> None:
    st.subheader(tr('Source files'))
    st.caption(
        tr("Files stay in this computer's private app-data folder. Structures and explicitly labelled evidence are matched to the local dossier.")
    )
    uploads = st.file_uploader(
        tr('Add source files'),
        type=["sdf", "smi", "smiles", "csv", "xlsx", "xlsm", "docx", "pdf", "png", "jpg", "jpeg", "tif", "tiff", "svg", "zip"],
        accept_multiple_files=True,
        key=f"source-upload-{directory.name}",
    )
    if uploads and st.button(
        tr('Save and analyze uploads'),
        key=f"save-sources-{directory.name}",
        type="primary",
    ):
        items = []
        for upload in uploads:
            try:
                items.extend(source_uploads(upload.name, upload.getvalue()))
            except (ValueError, OSError, zipfile.BadZipFile) as error:
                st.error(f"{upload.name}: {error}")
        for filename, content in items:
            if len(content) > MAX_UPLOAD_BYTES:
                st.error(tr('{0}: file exceeds the 50 MiB upload limit.', filename))
                continue
            try:
                record, created = add_uploaded_source(
                    directory, manifest, filename, content
                )
                if not created:
                    st.info(tr('{0}: identical file is already registered.', filename))
                    continue
                try:
                    summary = analyze_source(filename, content)
                    record_analysis(directory, manifest, record["id"], result=summary)
                    st.success(tr('{0}: received and summarized.', filename))
                except IntakeError as error:
                    record_analysis(
                        directory,
                        manifest,
                        record["id"],
                        error=str(error),
                    )
                    st.warning(tr('{0}: saved for review. {1}', filename, error))
            except (OSError, ValueError) as error:
                st.error(tr('{0}: could not be saved. {1}', filename, error))
        st.rerun()

    if manifest["sources"]:
        rows = []
        for source in manifest["sources"]:
            analysis = manifest.get("analyses", {}).get(source["id"], {})
            rows.append(
                {
                    "ID": source["id"],
                    "Filename": source["filename"],
                    "Size (bytes)": source["size_bytes"],
                    "SHA-256": source["sha256"],
                    "Analysis": source["analysis_status"],
                    "Summary": analysis.get("summary", analysis.get("error", "")),
                }
            )
        localized_rows(rows, hide_index=True, width="stretch")
    else:
        st.info(tr('No source files have been uploaded to this project.'))

    notes = manifest.get("source_evidence", {}).get("notes", {})
    if notes:
        st.markdown(tr('#### Word evidence coverage'))
        localized_rows([
            {"Filename": source["filename"], "Coverage": note["status"],
             "Routes": note.get("linked", {}).get("synthetic_routes", 0),
             "Characterisation": note.get("linked", {}).get("characterisation", 0),
             "Assays": note.get("linked", {}).get("assay_protocols", 0),
             "Results": note.get("linked", {}).get("assay_results", 0),
             "Source passages": len(note.get("passages", [])),
             "Unlinked entries": len(note.get("unlinked_locations", [])),
             "Unrecognized body paragraphs": len(note.get("unrecognized_paragraphs", []))}
            for source in manifest["sources"] if (note := notes.get(source["id"]))
        ], hide_index=True)
        st.caption(tr('Unrecognized paragraphs may include background prose. Counts show what the import could link.'))
        with st.expander(tr('Extracted passages and source context')):
            for source in manifest["sources"]:
                passages = notes.get(source["id"], {}).get("passages", [])
                if passages:
                    st.text(source["filename"])
                    localized_rows(passages, hide_index=True)
        review_rows = []
        other_rows = []
        for source in manifest["sources"]:
            note = notes.get(source["id"], {})
            filename = source["filename"]
            text = note.get("review_text", {})
            flagged = {row["locator"]: row for row in note.get("passages", []) if row.get("review")}
            pending = dict.fromkeys([*flagged, *note.get("unlinked_locations", [])])
            for location in pending:
                row = flagged.get(location, {})
                names = row.get("compound_names", [])
                reason = ("Неоднозначная идентификация соединения" if names else "Соединение отсутствует в реестре") if row else "Сведения не извлечены или не привязаны"
                review_rows.append({"File": filename, "Location": location, "Основание проверки": reason, "Порядок проверки": GUIDANCE[reason],
                                    "Candidates": ", ".join(names), "Source text": row.get("text") or text.get(location, "")})
            for location in note.get("unrecognized_paragraphs", []):
                if location not in pending:
                    other_rows.append({"File": filename, "Location": location, "Source text": text.get(location, "")})
        if review_rows:
            with st.expander(tr('Evidence links requiring review ({0})', len(review_rows))):
                localized_rows(review_rows, hide_index=True, width="stretch")
        if other_rows:
            with st.expander(tr('Other paragraphs outside structured extraction ({0})', len(other_rows))):
                st.caption(tr('Includes introductions, references and text the importer may have missed.'))
                localized_rows(other_rows, hide_index=True, width="stretch")
    with st.expander(tr('Guidance for reviewing import discrepancies')):
        topic = st.selectbox(tr('Issue or evidence type'), list(GUIDANCE), format_func={k: guidance_text(k) for k in GUIDANCE}.__getitem__, key=f"guidance-{directory.name}")
        st.write(guidance_text(GUIDANCE[topic]))
        template = st.selectbox(tr('Supplementary table type'), list(TEMPLATES), format_func={k: guidance_text(k) for k in TEMPLATES}.__getitem__, key=f"template-{directory.name}")
        st.download_button(tr('Download CSV template'), data=(TEMPLATES[template] + "\n").encode("utf-8-sig"),
                           file_name="source-template.csv", mime="text/csv", key=f"download-template-{directory.name}")
        st.caption(tr('Upload the completed table under Add source files and choose Save and analyze uploads. The CSV row becomes the source of the added evidence. Existing records are retained.'))
    if issues := manifest.get("source_evidence", {}).get("issues"):
        with st.expander(tr('Source evidence requiring review'), expanded=True):
            localized_rows([{"Сообщение импорта": issue, "Порядок проверки": issue_guidance(issue)} for issue in issues], hide_index=True)

    _render_dossier_import(directory)


_ATOM_PICKER_JS = """
export default function({parentElement, data, setStateValue}) {
    const image = document.createElement("img");
    image.src = data.image;
    image.alt = "Каркас и радикалы";
    const view = document.createElement("div");
    view.className = "view";
    view.append(image);
    const selected = new Set(data.selected);
    for (const atom of data.atoms) {
        const button = document.createElement("button");
        button.type = "button";
        button.setAttribute("aria-label", "Atom " + atom.label);
        button.title = atom.label;
        button.style.left = atom.x + "%";
        button.style.top = atom.y + "%";
        button.setAttribute("aria-pressed", String(selected.has(atom.index)));
        button.onclick = () => {
            if (selected.has(atom.index)) selected.delete(atom.index);
            else selected.add(atom.index);
            button.setAttribute("aria-pressed", String(selected.has(atom.index)));
            setStateValue("selected", [...selected]);
        };
        view.append(button);
    }
    parentElement.querySelector("section").replaceChildren(view);
}
"""
_ATOM_PICKER_CSS = """
.view { position: relative; width: 100%; max-width: 720px; margin: auto; }
img { display: block; width: 100%; }
button { position: absolute; width: 3.5%; aspect-ratio: 1; padding: 0; border-radius: 50%;
         transform: translate(-50%, -50%); background: transparent; border: 2px solid transparent; cursor: pointer; }
button:hover, button:focus-visible { border-color: #155f86; }
button[aria-pressed="true"] { border-color: #092331; background: #2379a74c; }
"""
_atom_picker = (st.components.v2.component("markush_atom_picker", html="<section></section>",
                                           js=_ATOM_PICKER_JS, css=_ATOM_PICKER_CSS)
                if hasattr(st.components, "v2") else None)


def _atom_transfer_editor(family, context, prefix):
    record, count, rows = context["representative"]
    if record is None:
        st.info("No verified generated family has a representative structure.")
        return
    current = context["current"]
    molecule = parse_fragment(record["smiles"])
    row = next((family["allowed_rows"][identifier] for identifier in context["aliases"]
                if identifier in family["allowed_rows"]), None)
    pinned = context["pin"] or {}
    expected = pinned.get("scaffold") if pinned.get("family") == current else None
    partition = atom_partition(family, row, molecule, scaffold=expected) or atom_partition(family, row, molecule)
    st.caption(f"{record['id']} · семейств с молекулой: {count}. Синим выделен каркас, голубым — радикалы.")
    if partition is None:
        st.info("This family does not contain the representative molecule.")
        if st.button("Открыть семейство с этой молекулой", key=f"{prefix}-open"):
            target = max(rows, key=context["coverage"].__getitem__)
            context["switch"](target, None, None)
        return
    scaffold, _ = partition
    number = context["coverage"].get(current, len(family["allowed_rows"]))
    st.caption(f"Покрытие семейства: {number}/{context['total']} ({number / context['total']:.1%})")
    svg, atoms = transfer_drawing(molecule, scaffold)
    key = f"{prefix}-selection"
    if _atom_picker is None:
        st.image(svg, width="stretch")
        names = {atom["index"]: atom["label"] for atom in atoms}
        selected = set(st.pills("Atoms to move", list(names), format_func=names.__getitem__,
                               selection_mode="multi", key=key))
    else:
        previous = st.session_state.get(key) or {}
        result = _atom_picker(
            data={"image": "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode(),
                  "atoms": atoms, "selected": previous.get("selected", [])},
            default={"selected": []}, on_selected_change=lambda: None, key=key,
        )
        selected = set(result.selected or ()) & {atom["index"] for atom in atoms}
    left, right = st.columns(2)
    into_scaffold = left.button("В каркас", disabled=not (selected - scaffold), key=f"{prefix}-to-core")
    into_radical = right.button("В радикал", disabled=not selected, key=f"{prefix}-to-radical")
    if into_scaffold or into_radical:
        desired = scaffold | selected if into_scaffold else scaffold - selected
        found = find_family(context["families"], rows, molecule, desired,
                            selected if into_radical else set(), context["coverage"], current[0])
        if found is None:
            st.warning("Среди готовых семейств нет совпадения с таким набором атомов.")
        else:
            target, group = found
            context["switch"](target, desired, group)


def _grouping_editor(original, family, base, records, selected, observed_only, prefix, transfer=None):
    edit_key = f"{prefix}-grouped-family"
    revision_key = f"{prefix}-grouping-revision"
    revision = st.session_state.get(revision_key, 0)
    active = st.session_state.get(edit_key, original)

    def apply(candidate):
        library = family.get("library_alternatives", {})
        preserved_library = {
            key: values for key, values in library.items()
            if family["presentation"][key] == candidate["presentation"].get(key)
        }
        new_base = compile_family(
            {**candidate, "library_alternatives": preserved_library},
            records, observed_only=True, studio=True,
        )
        changed = {
            key for key in base["keys"]
            if base["domains"][key] != new_base["domains"].get(key)
            or family["presentation"].get(key) != candidate["presentation"].get(key)
        }
        rules = family.get("forbidden_combinations", [])
        if any(key in changed for rule in rules for key in rule):
            raise ValueError("Remove joint constraints that refer to the affected groups before editing them.")
        if any(key in changed for key in library):
            raise ValueError("Clear the selected library alternatives for the affected groups before editing them.")
        if any(selected[key] != base["domains"][key] for key in changed):
            raise ValueError("Select all scope alternatives for the affected groups before editing them.")
        new_scope = {
            key: values if key in changed else selected.get(key, values)
            for key, values in new_base["domains"].items()
        }
        checked_family = {**candidate, "forbidden_combinations": rules, "library_alternatives": library}
        checked = compile_family(checked_family, records, new_scope, observed_only, studio=True)
        if all(checked["domains"][key] for key in candidate["presentation"]):
            verify_formula_display(checked_family, checked)
        st.session_state[edit_key] = candidate
        st.session_state[revision_key] = revision + 1
        st.rerun()

    with st.expander(tr('Group or expand atoms')):
        show_atoms = st.toggle(tr('Show numbered atom map for editing'), value=False,
                               key=f"{prefix}-show-atom-map")
        if not show_atoms:
            st.caption(tr('The complete formula is shown in the preview above. Open the atom map to edit it.'))
            return
        st.caption(tr('Editing map. Port 1, Port 2, … mark attachment points to omitted fragments. Small numbers identify atoms for selection.'))
        groups = expandable_groups(active)
        actions = ["Group atoms"] + (["Expand a group"] if groups else [])
        if transfer:
            actions.append("Перенос атомов")
        action = st.radio(
            tr('Edit formula'), actions,
            horizontal=True, format_func={k: tr(k) for k in actions}.__getitem__, key=f"{prefix}-group-action",
        )
        try:
            if action == "Group atoms":
                regions = {region: (molecule, indices) for region, molecule, indices in atom_regions(active) if indices}
                labels = {"core": "Scaffold"}
                labels.update({region: tr("Expanded fragment {0}", number)
                               for number, region in enumerate((name for name in regions if name != "core"), 1)})
                region = st.selectbox(
                    tr('Structure to edit'), list(regions), format_func={k: tr(v) for k, v in labels.items()}.__getitem__,
                    key=f"{prefix}-group-region-{revision}",
                )
                if region is not None:
                    molecule, indices = regions[region]
                    drawing = st.empty()
                    atoms = st.pills(
                        tr('Atoms to group'), list(indices),
                        format_func=lambda index: f"{index + 1} · {molecule.GetAtomWithIdx(index).GetSymbol()}",
                        selection_mode="multi",
                        key=f"{prefix}-group-atoms-{revision}-{region}",
                    )
                    drawing.image(draw_atom_region(molecule, indices, atoms), width=560)
                    kinds = {"ring": "Ring (A)", "substituent": "Substituent (R)"}
                    kind = st.radio(
                        tr('Group type'), list(kinds), format_func={k: tr(v) for k, v in kinds.items()}.__getitem__,
                        horizontal=True, key=f"{prefix}-group-kind",
                    )
                    if st.button(tr('Group selected atoms'), disabled=not atoms, key=f"{prefix}-group-apply"):
                        apply(group_atoms(active, region, atoms, kind))
            elif action == "Expand a group":
                group = st.pills(
                    tr('Group to expand'), list(groups), default=next(iter(groups)),
                    format_func=lambda key: display_symbol(groups[key]["symbol"]),
                    key=f"{prefix}-expand-group-{revision}",
                )
                show_key = f"{prefix}-show-alternatives-{revision}"
                if st.button(tr('Expand to atoms'), disabled=group is None, key=f"{prefix}-expand-atoms"):
                    candidate = expand_group(active, group)
                    if candidate is not None:
                        apply(candidate)
                    st.session_state[show_key] = group
                if group is not None and st.session_state.get(show_key) == group:
                    st.caption(tr('These alternatives have no common atom-by-atom template. Each structure is shown below.'))
                    if selected[group]:
                        st.image(render_alternatives([
                            {"label": f"{display_symbol(groups[group]['symbol'])}-{index}", "smiles": value}
                            for index, value in enumerate(selected[group], 1)
                        ]), width="stretch")
            else:
                _atom_transfer_editor(active, transfer, f"{prefix}-transfer-{revision}")
            if active != original and st.button(tr('Reset atom grouping'), key=f"{prefix}-group-reset"):
                apply(original)
        except (ValueError, RuntimeError) as error:
            st.warning(str(error))


def _markush_mode(prefix):
    exact, combinatorial, expanded = "Exact Markush", "Combinatorial Markush", "Expanded Markush"
    mode = st.radio(
        tr('Generation mode'), [exact, combinatorial], format_func={k: tr(k) for k in (exact, combinatorial)}.__getitem__, horizontal=True,
        key=f"{prefix}-generation-mode",
    )
    return mode == exact, mode == expanded


def _expanded_library(family, base, prefix, catalogue):
    library = build_library(catalogue)
    selected = {}
    for key in variable_keys(family):
        descriptor = family["presentation"][key]
        if descriptor["kind"] not in {"substituent", "ring"}:
            continue
        suggestions = recommend(base["domains"][key], library, family["core"])
        if not suggestions:
            continue
        symbol = descriptor["symbol"]
        choices = st.multiselect(
            tr('Library alternatives for {0}', symbol), sorted(suggestions),
            format_func=lambda value: (
                f"{suggestions[value]['label']} · {suggestions[value]['evidence']}"
            ),
            key=f"{prefix}-library-{key}",
        )
        if choices:
            selected[key] = {value: suggestions[value] for value in choices}
    if not selected:
        st.caption(tr('Select compatible library fragments to extend the scope.'))
    return {**family, "library_alternatives": selected}


def _render_markush_variant(directory, prefix, family, records, source, sheet, dossier, catalogue=(), transfer=None):
    original = family
    family = st.session_state.get(f"{prefix}-grouped-family", original)

    try:
        base = compile_family(family, records, observed_only=True, studio=True)
        observed_only, expanded_mode = _markush_mode(prefix)
        if expanded_mode:
            with st.expander(tr('Compatible R-group library'), expanded=True):
                family = _expanded_library(family, base, prefix, catalogue)
            base = compile_family(family, records, observed_only=True, studio=True)
        all_definitions = formula_definitions(family, base)
        if all_definitions:
            with st.expander(tr('Joint constraints')):
                rules = st.text_area(
                    tr('Forbidden combinations'), value="[]", key=f"{prefix}-constraints",
                    help=tr('Enter a JSON list. For example, [{"X¹":"N","X²":"N"}] excludes rows in which both sites are N.'),
                )
                resolved = resolve_joint_constraints(rules, family, base, all_definitions)
                if resolved:
                    family = {**family, "forbidden_combinations": resolved}
        grouping = st.container()
        definition_column, preview_column = st.columns([1, 1.45], gap="large")
        selected = dict(base["domains"])
        with definition_column:
            st.markdown(tr('#### Scope'))
            for key, definition in zip(variable_keys(family), all_definitions, strict=True):
                if definition["kind"] == "nested":
                    continue
                options = base["domains"][key]
                names = dict(zip(options, definition["domain"], strict=True))
                if definition["kind"] == "repeat":
                    options = sorted(options, key=lambda value: int(names[value]))
                title = f"{definition['symbol']} · {tr(KINDS[definition['kind']][0])}"
                if len(options) <= 6:
                    st.markdown(f"**{title}**")
                    selected[key] = [
                        value for index, value in enumerate(options)
                        if st.checkbox(names[value], value=True, key=f"{prefix}-{key}-{index}-{value}")
                    ]
                else:
                    selected[key] = st.multiselect(
                        title, options, default=options, format_func=names.__getitem__, key=f"{prefix}-{key}"
                    )

        compiled = compile_family(family, records, selected, observed_only, studio=True)
        dictionary = formula_definitions(family, compiled)
        wanted = {item["smiles"] for definition in dictionary for item in definition["structures"]}
        source_drawings = alternative_source_drawings(
            directory, family, records, wanted, source["id"] if source else None,
        )
        drawing_available = True
        with preview_column:
            st.markdown(tr('#### Formula (I)'))
            try:
                st.image(render_formula(family, compiled), width="stretch")
            except (ValueError, RuntimeError, OSError) as svg_error:
                try:
                    st.image(render_formula(family, compiled, svg=False), width="stretch")
                    st.warning(tr('Used a raster drawing after an SVG error: {0}', svg_error))
                except (ValueError, RuntimeError, OSError) as drawing_error:
                    drawing_available = False
                    st.warning(tr('Formula drawing unavailable: {0}. Coverage is still verified.', drawing_error))
            st.markdown(tr("**wherein,**" if dictionary else "**Fixed structure**"))
            for definition in dictionary:
                st.write(wherein(definition))
                if definition["structures"]:
                    try:
                        st.image(render_alternatives(definition["structures"], source_drawings=source_drawings), width="stretch")
                    except (ValueError, RuntimeError, OSError) as error:
                        st.warning(tr('Alternative drawing unavailable: {0}', error))
                        st.write(definition["structures"])

        with grouping:
            _grouping_editor(original, family, base, records, selected, observed_only, prefix, transfer)

        st.markdown(tr('#### Coverage and combinations'))
        metrics = st.columns(4)
        metrics[0].metric(tr('Source coverage'), f"{len(compiled['covered'])}/{len(records)}")
        metrics[1].metric(tr('Allowed combinations'), len(compiled["allowed"]))
        metrics[2].metric(tr('Unobserved combinations'), compiled["unobserved_combinations"])
        metrics[3].metric(tr('Structures in scope'), len(compiled["graphs"]))
        if compiled["invalid"]:
            st.caption(tr('{0} combinations were excluded because they could not be reconstructed.', compiled['invalid']))
        if compiled.get("constraint_exclusions"):
            st.caption(tr('{0} combinations were excluded by joint constraints.', compiled['constraint_exclusions']))
        covered = set(compiled["covered"])
        st.caption(
            tr('This formula covers {0} of {1} input structures. Compounds outside this formula remain in the dataset.', len(covered), len(records))
        )
        registry = {item["id"]: item for item in (dossier or {}).get("compound_registry", [])}
        coverage_rows = []
        for record in records:
            identifier = record["id"]
            compound = registry.get(identifier, {})
            aliases = compound.get("aliases") or []
            name = aliases[0] if aliases else identifier
            if name.startswith("INGEST_COMPOUND_"):
                name = f"Compound {compound['compound_no']}" if "compound_no" in compound else "Unnamed compound"
            coverage_rows.append({
                "Compound": name,
                "Coverage": "Covered" if identifier in covered else "Outside this formula",
            })
        with st.expander(tr('Check individual source compounds'), expanded=True):
            localized_rows(
                coverage_rows,
                hide_index=True, width="stretch",
            )
        if dossier:
            results = markush_activity_summary(dossier, covered, records)
            if results:
                with st.expander(tr('Assay evidence for covered structures')):
                    localized_rows([{key: value for key, value in row.items() if key != "Mixed categories"}
                                  for row in results], hide_index=True, width="stretch")
                    if any(row["Mixed categories"] for row in results):
                        st.warning(tr('Covered compounds have mixed recorded activity categories.'))
        table = combination_table(family, compiled, dictionary)
        if table and table["rows"]:
            with st.expander(tr('Allowed combinations of variables')):
                localized_rows(
                    [dict(zip(table["symbols"], row, strict=True)) for row in table["rows"]],
                    hide_index=True, width="stretch",
                )

        for label, key, child in nested_formulas(family, records, compiled):
            with st.expander(tr('{0} · {1}/{2} source compounds', label, len(child['covered']), len(records))):
                child_dictionary = formula_definitions(family, child)
                restriction = child_dictionary[variable_keys(family).index(key)]
                st.write(wherein(restriction))
                st.caption(tr('The drawing and remaining variable definitions are inherited from Formula (I).'))
                child_table = combination_table(family, child, child_dictionary)
                if child_table and child_table["rows"]:
                    localized_rows(
                        [dict(zip(child_table["symbols"], row, strict=True)) for row in child_table["rows"]],
                        hide_index=True, width="stretch",
                    )

        st.markdown(tr('#### Approval'))
        can_approve = bool(compiled["covered"]) and drawing_available
        if not compiled["covered"]:
            st.warning(tr('This selection covers no source compounds. Revise the scope before approval.'))
        if dossier:
            try:
                scope_records(dossier, records)
            except ValueError as error:
                can_approve = False
                st.warning(str(error))
        else:
            st.caption(tr('Approval creates the project dossier from this structure set.'))
        expanded = False
        if compiled["unobserved_combinations"] or expanded_mode:
            st.warning(tr('This scope requires expert review of proposed combinations and any library alternatives.'))
            review = json.dumps([family, compiled], sort_keys=True)
            review_key = hashlib.sha256(review.encode("utf-8")).hexdigest()[:24]
            expanded = st.checkbox(
                tr('I have reviewed and approve the unobserved combinations'),
                key=f"{prefix}-review-{review_key}",
            )
            can_approve = can_approve and expanded
        if st.button(tr('Approve and use in patent'), type="primary", disabled=not can_approve, key=f"{prefix}-approve"):
            approve_formula(directory, family, records, compiled, source=source, sheet=sheet, expanded=expanded)
            st.session_state[f"markush-approved-{directory.name}"] = True
            st.rerun()
    except (OSError, ValueError, RuntimeError, KeyError) as error:
        st.error(tr('Could not prepare the patent formula: {0}', error))


def _prepared_cover(variant_path, metadata, records):
    indices = metadata.get("selected_family_indices", [])
    if len(indices) < 2 or metadata.get("set_covered_records") != len(records):
        return []
    result = json.loads((variant_path / "discovery_result.json").read_text(encoding="utf-8"))
    alignments = json.loads((variant_path / "aligned" / "aligned.json").read_text(encoding="utf-8"))
    if any(alignments.get(str(index), {}).get("status") != "verified" for index in indices):
        raise ValueError("The complete formula set requires verified alignments.")
    return [prepare_family(result["families"][index], records, alignments[str(index)]) for index in indices]


def _render_markush(directory: Path, manifest: dict[str, Any]) -> None:
    st.subheader(tr('Markush Studio'))
    dossier = load_dossier(directory)
    if st.session_state.pop(f"markush-approved-{directory.name}", False):
        st.success(tr('Formula approved and saved to the patent dossier.'))
    if dossier and (approved := approved_formula_block(dossier)):
        try:
            saved_family, saved_scope, saved_records = read_studio_scope(directory, dossier, approved)
            with st.expander(tr('Approved Formula (I)')):
                st.image(render_formula(saved_family, saved_scope), width=520)
                for definition in approved["variable_dictionary"]:
                    st.write(wherein(definition))
                st.caption(
                    tr('{0}/{1} source compounds covered. Available in Draft & export and in the local prompt bundle.', len(saved_scope['covered']), len(saved_records))
                )
                st.download_button(
                    tr('Download approved formula block (Word)'), build_formula_docx(dossier, directory),
                    file_name="Markush-Formula-I.docx",
                    mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    key=f"markush-approved-word-{directory.name}",
                )
        except (OSError, ValueError, RuntimeError, KeyError, TypeError):
            st.warning(tr('The saved formula requires a new approval before it can be used.'))

    with st.expander(tr('Upload structures'), expanded=not (dossier or manifest["sources"])):
        upload = st.file_uploader(
            tr('Structure file'), type=["sdf", "smi", "smiles", "csv", "xlsx", "xlsm"],
            help=tr('SMILES files accept one structure per line, optionally followed by its source ID.'),
            key=f"markush-upload-{directory.name}",
        )
        if upload and st.button(tr('Add structure set'), key=f"markush-add-{directory.name}"):
            try:
                content = upload.getvalue()
                summary = analyze_source(upload.name, content)
                source, created = add_uploaded_source(directory, manifest, upload.name, content)
                if created:
                    record_analysis(directory, manifest, source["id"], result=summary)
                st.session_state[f"markush-source-{directory.name}"] = f"{source['filename']} ({source['id']})"
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(tr('Could not add structures: {0}', error))
    uploaded_structure_sources = [
        source
        for source in manifest["sources"]
        if Path(source["filename"]).suffix.lower() in {".sdf", ".smi", ".smiles", ".csv", ".xlsx", ".xlsm"}
    ]
    source_options = []
    if dossier is not None:
        source_options.append(("Dossier compound registry", None))
    source_options.extend(
        (f"{source['filename']} ({source['id']})", source) for source in uploaded_structure_sources
    )
    records: list[dict[str, str]] | None = None
    selected_source = None
    selected_sheet = None
    source_path = None
    if not source_options:
        st.info(tr('Upload a structure file or open a project dossier to begin.'))
    else:
        selected_label = st.selectbox(
            tr('Structure set'),
            [label for label, _ in source_options], format_func={k: tr(k) if source is None else k for k, source in source_options}.__getitem__,
            key=f"markush-source-{directory.name}",
        )
        selected_source = next(source for label, source in source_options if label == selected_label)
        if selected_source and Path(selected_source["filename"]).suffix.lower() in {
            ".xlsx",
            ".xlsm",
        }:
            source_summary = (
                manifest.get("analyses", {})
                .get(selected_source["id"], {})
                .get("summary", {})
            )
            sheet_names = [sheet["name"] for sheet in source_summary.get("sheets", [])]
            if sheet_names:
                selected_sheet = st.selectbox(
                    tr('Worksheet containing structures'),
                    sheet_names,
                    key=f"markush-sheet-{directory.name}-{selected_source['id']}",
                )
        try:
            if selected_source is None:
                if dossier is None:
                    raise ValueError("No dossier is loaded.")
                records = records_from_dossier(dossier)
            else:
                source_path = resolve_source_path(directory, selected_source)
                records = records_for_source(source_path, selected_sheet)
                if dossier:
                    matched = match_structure_records(dossier, records)
                    records = list({row["id"]: row for row in matched}.values())
        except (OSError, ValueError) as error:
            st.error(tr('Selected structure set cannot be processed: {0}', error))

    with st.expander(tr('Discovery settings')):
        wide_column, narrow_column = st.columns(2)
        with wide_column:
            wide_fraction = st.slider(
                tr('Wide: minimum fixed-heavy-atom fraction'),
                min_value=0.1,
                max_value=1.0,
                value=0.3,
                step=0.05,
                help=tr('Lower values tend to produce broader families with smaller fixed cores.'),
                key=f"markush-wide-fraction-{directory.name}",
            )
        with narrow_column:
            narrow_fraction = st.slider(
                tr('Narrow: minimum fixed-heavy-atom fraction'),
                min_value=0.1,
                max_value=1.0,
                value=0.75,
                step=0.05,
                help=tr('Higher values tend to produce narrower families with more fixed structure.'),
                key=f"markush-narrow-fraction-{directory.name}",
            )
        timeout = st.number_input(
            tr('Per-search MCS timeout (seconds)'),
            min_value=1,
            max_value=30,
            value=3,
            key=f"markush-timeout-{directory.name}",
        )
        thresholds_valid = wide_fraction < narrow_fraction
        if not thresholds_valid:
            st.warning(tr('The narrow fixed-atom fraction must be greater than the wide fraction.'))
    if st.button(
        tr('Generate Formula (I)'),
        key=f"discover-markush-comparison-{directory.name}",
        type="primary",
        disabled=not records or not thresholds_valid,
    ):
        job = start_job(
            directory,
            manifest,
            "markush_comparison",
            str(dossier.get("dossier_version")) if dossier else None,
        )
        try:
            reference_sdf = (
                source_path
                if source_path is not None
                and source_path.suffix.lower() == ".sdf"
                else None
            )
            with st.spinner(
                tr('Finding and aligning candidate structures...')
            ):
                comparison = run_markush_comparison(
                    records or [],
                    directory,
                    reference_sdf=reference_sdf,
                    wide_fraction=float(wide_fraction),
                    narrow_fraction=float(narrow_fraction),
                    timeout_seconds=int(timeout),
                    dossier=dossier,
                )
            st.session_state[f"markush-comparison-{directory.name}"] = comparison
            finish_job(
                directory,
                manifest,
                job["job_id"],
                "succeeded",
                "Wide and narrow candidate proposals generated and aligned.",
            )
            st.success(tr('Formula (I) is ready to review.'))
            try:
                members = _prepared_cover(directory / "analysis" / "markush" / "wide",
                                          comparison["variants"]["wide"], records)
                if members:
                    save_formula_set(directory, members, records, source=selected_source, sheet=selected_sheet)
            except (OSError, ValueError, RuntimeError) as error:
                st.warning(tr("The complete formula set could not be saved: {0}", error))
        except (OSError, ValueError, RuntimeError) as error:
            finish_job(
                directory,
                manifest,
                job["job_id"],
                "failed",
                "Markush comparison failed; see the visible error for details.",
            )
            st.error(tr('Markush comparison failed: {0}', error))

    comparison_key = f"markush-comparison-{directory.name}"
    comparison = st.session_state.get(comparison_key)
    fingerprint = records_fingerprint(records) if records else None
    if fingerprint is not None and (
        comparison is None
        or comparison.get("input_fingerprint") != fingerprint
        or comparison.get("variants", {}).get("wide", {}).get("fraction") != wide_fraction
        or comparison.get("variants", {}).get("narrow", {}).get("fraction") != narrow_fraction
    ):
        comparison_path = directory / "analysis" / "markush" / "comparison.json"
        if comparison_path.is_file():
            saved_comparison = json.loads(comparison_path.read_text(encoding="utf-8"))
            if (
                saved_comparison.get("input_fingerprint") == fingerprint
                and saved_comparison.get("variants", {}).get("wide", {}).get("fraction")
                == wide_fraction
                and saved_comparison.get("variants", {}).get("narrow", {}).get("fraction")
                == narrow_fraction
            ):
                comparison = saved_comparison
                st.session_state[comparison_key] = comparison
            else:
                comparison = None
        else:
            comparison = None

    if comparison and fingerprint == comparison.get("input_fingerprint") and records:
        analysis = directory / "analysis" / "markush"
        selection_key = f"markush-transfer-{directory.name}-{fingerprint}"
        pending = st.session_state.pop(f"{selection_key}-pending", None)
        if pending:
            target_variant, target_index = pending["family"]
            st.session_state[f"markush-search-{directory.name}-{fingerprint}"] = target_variant
            fraction = comparison["variants"][target_variant]["fraction"]
            st.session_state[f"markush-family-{directory.name}-{fingerprint}-{target_variant}-{fraction}"] = target_index
            st.session_state[selection_key] = pending

        with st.expander(tr('Candidate families and alignment')):
            variant = st.selectbox(
                tr('Discovery search'), ["wide", "narrow"], format_func={k: tr(k.title()) for k in ("wide", "narrow")}.__getitem__,
                key=f"markush-search-{directory.name}-{fingerprint}",
            )
            metadata = comparison["variants"][variant]
            result_path = analysis / variant / "discovery_result.json"
            result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.is_file() else {}
            families = result.get("families", [])
            selected_index = None
            if families:
                candidates = list(range(len(families)))
                default_index = metadata.get("default_family_index")
                selected_index = st.selectbox(
                    tr('Candidate family'), options=candidates, index=default_index if default_index in candidates else 0,
                    format_func={index: tr("Family {0} · {1}/{2} source compounds · {3}",
                                                 index + 1, len(families[index].get("allowed_rows", {})),
                                                 len(records), families[index].get("method", "unknown")) for index in candidates}.__getitem__,
                    key=f"markush-family-{directory.name}-{fingerprint}-{variant}-{metadata['fraction']}",
                )
            st.caption(
                tr('{0} candidate families at {1} minimum fixed core. {2} have verified atom alignments.', metadata['family_count'], f"{metadata['fraction']:.0%}", metadata['aligned_families'])
            )
            if warnings := metadata.get("visualization_warnings"):
                st.warning("\n".join(warnings))
            if excluded := result.get("excluded"):
                st.warning(tr('{0} unsupported inputs are outside this structure analysis.', len(excluded)))
        selected_indices = metadata.get("selected_family_indices", [])
        scores = result.get("candidate_scores", {})
        if "set_covered_records" in metadata:
            with st.expander(tr('Formula set covering the input'), expanded=len(selected_indices) > 1):
                st.caption(tr('{0}/{1} structures covered across the selected formulas.', metadata['set_covered_records'], len(records)))
                localized_rows([
                    {"Family": index + 1, "Method": families[index]["method"],
                     "Covered source IDs": ", ".join(scores[str(index)]["covered_ids"]),
                     "Score": scores[str(index)]["score"]}
                    for index in selected_indices
                ], hide_index=True, width="stretch")
                if len(selected_indices) > 1 and metadata["set_covered_records"] == len(records):
                    if st.button(tr("Approve formula set"), key=f"approve-set-{directory.name}-{fingerprint}-{variant}"):
                        try:
                            members = _prepared_cover(analysis / variant, metadata, records)
                            save_formula_set(directory, members, records, approve=True,
                                             source=selected_source, sheet=selected_sheet)
                        except (OSError, ValueError, RuntimeError) as error:
                            st.error(tr("The complete formula set could not be saved: {0}", error))
                        else:
                            st.rerun()
                if len(selected_indices) > 1 and st.toggle(
                    tr('Preview all selected formulas'), key=f"markush-all-{directory.name}-{fingerprint}-{variant}"
                ):
                    for number, index in enumerate(selected_indices, 1):
                        try:
                            member = prepare_family(families[index], records)
                            exact = compile_family(member, records, observed_only=True, studio=True)
                            st.markdown(tr('**Formula {0} · Family {1}**', number, index + 1))
                            st.image(render_formula(member, exact), width=520)
                        except (ValueError, RuntimeError) as error:
                            st.warning(tr('Family {0} preview failed: {1}', index + 1, error))
        if selected_index is None:
            st.warning(tr('No family is available. Review the discovery settings or select another search.'))
        else:
            try:
                catalogue, coverage, alignments = {}, {}, {}
                for search in comparison["variants"]:
                    root = analysis / search
                    path = root / "aligned" / "aligned.json"
                    alignment = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
                    alignments[search] = alignment
                    path = root / "discovery_result.json"
                    search_result = result if search == variant else (
                        json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
                    )
                    for index, candidate in enumerate(search_result.get("families", [])):
                        score = search_result.get("candidate_scores", {}).get(str(index))
                        if score is not None and alignment.get(str(index), {}).get("status") == "verified":
                            catalogue[search, index] = candidate
                            coverage[search, index] = len(set(score["covered_ids"]))
                representative = family_records(catalogue, records)
                record = representative[0]
                current = (variant, selected_index)
                pin = st.session_state.get(selection_key)
                raw = families[selected_index]
                if pin and pin["family"] == current and pin["group"] is not None:
                    family = grouped_presentation(raw, pin["group"])
                else:
                    family = prepare_family(raw, records, alignments[variant].get(str(selected_index)))
                family_token = hashlib.sha256(json.dumps(family, sort_keys=True).encode("utf-8")).hexdigest()[:16]
                prefix = f"studio-{directory.name}-{fingerprint}-{variant}-{selected_index}-{family_token}"

                def switch(target, scaffold, group):
                    st.session_state[f"{selection_key}-pending"] = {
                        "family": target, "scaffold": scaffold, "group": group,
                    }
                    st.rerun()

                if pending and pending["family"] == current:
                    st.session_state[f"{prefix}-group-action"] = "Перенос атомов"
                    st.session_state[f"{prefix}-show-atom-map"] = True
                    st.session_state.pop(f"{prefix}-grouped-family", None)
                    st.session_state[f"{prefix}-grouping-revision"] = st.session_state.get(
                        f"{prefix}-grouping-revision", 0,
                    ) + 1
                transfer = {
                    "representative": representative, "families": catalogue, "coverage": coverage,
                    "current": current, "total": len(records), "pin": pin,
                    "aliases": record["aliases"] if record else [],
                    "switch": switch,
                }
                _render_markush_variant(
                    directory, prefix, family, records, selected_source, selected_sheet, dossier, families, transfer,
                )
            except (ValueError, RuntimeError, OSError, KeyError) as error:
                st.error(tr('Could not verify the selected family: {0}', error))

    if manifest.get("demo"):
        st.divider()
        st.markdown(tr('#### Verify the bundled USP1 scope comparison'))
        st.caption(
            tr('This independent fixture check does not use the selected Markush structure set. It enumerates 11 H-series × 6 S-series combinations (66 structures); 15 match the listed USP1 source compounds. These expected counts guard the bundled demo and are not limits for other projects.')
        )
        if st.button(
            tr('Run USP1 scope verification'),
            key=f"scope-check-{directory.name}",
            type="primary",
        ):
            job = start_job(
                directory,
                manifest,
                "usp1_scope_verification",
                str(dossier.get("dossier_version")) if dossier else None,
            )
            try:
                with st.spinner(tr('Checking structure identities and coverage...')):
                    check = verify_demo_scope(directory)
                st.session_state[f"scope-check-result-{directory.name}"] = check
                finish_job(
                    directory,
                    manifest,
                    job["job_id"],
                    "succeeded",
                    "Verified "
                    f"{check['total_structures']} unique structures and "
                    f"{check['source_members']} source members.",
                )
            except (OSError, RuntimeError) as error:
                finish_job(
                    directory,
                    manifest,
                    job["job_id"],
                    "failed",
                    "USP1 scope verification failed; see the visible error for details.",
                )
                st.error(tr('Scope verification failed: {0}', error))
        check = st.session_state.get(f"scope-check-result-{directory.name}")
        if check:
            st.success(
                tr('Verified enumeration: {0} total structures; {1} source compounds are in the restricted set.', check['total_structures'], check['source_members'])
            )
            st.caption(check["verification"])

def _render_activity_settings(directory, dossier):
    overrides = activity_overrides(directory)
    assays = sorted({r["assay_id"] for r in dossier.get("assay_results", [])})
    defaults = {r["assay_id"]: r for r in dossier_category_settings(dossier)}
    settings = [r for key, r in (defaults | overrides).items() if key in assays]
    suggestions = proposed_activity_settings(dossier)
    labels = {r["id"]: f"{r['name']} · {r['endpoint']} ({r['unit']})" for r in dossier["assay_protocols"]}
    with st.expander(tr("Activity ranges and categories"), expanded=True):
        if not assays:
            st.info(tr("No assay results are available. Import measured activity in Sources to configure ranges."))
            return []
        assay = st.selectbox(tr("Assay"), assays, format_func=labels.__getitem__, key=f"activity-assay-{directory.name}")
        rule = next((rule for rule in settings if rule["assay_id"] == assay), None)
        if rule and rule.get("source_only"):
            st.info(tr("Using recorded categories by default. Save ranges below to replace them."))
        editor_rule = rule if rule and rule["categories"] else suggestions.get(assay)
        if editor_rule and editor_rule is not rule:
            st.info(tr("Proposed ranges are based on the measurements for this assay. Review the boundaries and approve them for Word export."))
        elif not editor_rule:
            st.caption(tr("There are no usable numeric results from which to propose ranges for this assay."))
        stored_unit = next(item["unit"] for item in dossier["assay_results"] if item["assay_id"] == assay)
        key = f"activity-{directory.name}-{assay}"
        key += "-" + st.session_state.get(f"{key}-reset-version", "")
        unit = st.text_input(tr("Display unit"), editor_rule["unit"] if editor_rule else stored_unit, key=f"{key}-unit")
        modes = ["categories", "ranges", "both"]
        mode = st.selectbox(tr("Disclosure format"), modes, format_func={m: tr(m) for m in modes}.__getitem__, index=modes.index(editor_rule["format"]) if editor_rule else 0,
                            key=f"{key}-format")
        st.caption(tr("Leave a bound blank for an open end. Only results wholly inside one selected category are disclosed."))
        columns = {
            "label": st.column_config.TextColumn(tr("Category"), required=True),
            "lower": st.column_config.TextColumn(tr("Lower bound")),
            "upper": st.column_config.TextColumn(tr("Upper bound")),
            "include_lower": st.column_config.CheckboxColumn(tr("Include lower"), default=False),
            "include_upper": st.column_config.CheckboxColumn(tr("Include upper"), default=False),
            "selected": st.column_config.CheckboxColumn(tr("Disclose"), default=True),
        }
        categories = [
            dict(spec, lower="" if spec["lower"] is None else str(spec["lower"]),
                 upper="" if spec["upper"] is None else str(spec["upper"]),
                 selected=spec["label"] in editor_rule.get("selected", [c["label"] for c in editor_rule["categories"]]))
            for spec in editor_rule["categories"]
        ] if editor_rule else [{"label": "", "lower": "", "upper": "", "include_lower": False,
                         "include_upper": False, "selected": True}]
        revision = hashlib.sha256(json.dumps(editor_rule, sort_keys=True).encode()).hexdigest()[:12]
        edited = st.data_editor(
            categories, num_rows="dynamic", column_config=columns, key=f"{key}-bins-{revision}"
        )
        if st.button(tr("Approve ranges"), key=f"{key}-save"):
            specs = [{
                "label": (row.get("label") or "").strip(),
                "lower": (row.get("lower") or "").strip() or None,
                "upper": (row.get("upper") or "").strip() or None,
                "include_lower": row.get("include_lower") is True,
                "include_upper": row.get("include_upper") is True,
            } for row in edited]
            approved_rule = {
                "assay_id": assay, "unit": unit.strip(), "format": mode, "categories": specs,
                "allow_recorded_categories": True,
                "selected": [spec["label"] for spec, row in zip(specs, edited) if row.get("selected")],
            }
            proposed = [entry for assay_id, entry in (defaults | overrides | {assay: approved_rule}).items()
                        if assay_id in assays]
            try:
                convert(Decimal(1), editor_rule["unit"] if editor_rule else stored_unit, unit.strip())
                activity_disclosures(dossier, proposed)
                public, public_settings, _ = publication_dossier(directory, dossier, proposed)
            except ValueError as error:
                st.error(str(error))
            else:
                draft_state = load_section_draft_state(directory)
                valid = {}
                if draft_state["sections"]:
                    before, _, _ = publication_dossier(directory, dossier, settings)
                    valid = {name: body for name, body in draft_state["sections"].items()
                             if draft_state["section_versions"].get(name) == before["dossier_version"]
                             and not publication_text_issue(body, public, dossier)
                             and export_readiness(public, {name: body}, True, directory, public_settings)["ready"]}
                update_activity_override(directory, assay, approved_rule)
                if valid:
                    save_section_drafts(directory, public["dossier_version"], valid)
                settings = proposed
                st.success(tr("Ranges approved for Word export."))
        if assay in overrides and st.button(tr("Restore dossier settings"), key=f"{key}-reset"):
            update_activity_override(directory, assay, None)
            st.session_state[f"activity-{directory.name}-{assay}-reset-version"] = uuid.uuid4().hex
            st.rerun()
    return settings


def _render_drafting(directory: Path) -> None:
    st.subheader(tr('Section drafting and editable DOCX'))
    original = load_dossier(directory)
    if original is None:
        st.info(tr('Load a validated dossier before preparing drafting prompts or an export.'))
        return
    try:
        dossier, activity_settings, numbering = publication_dossier(
            directory, original, _render_activity_settings(directory, original),
        )
    except (OSError, ValueError) as error:
        st.error(tr('Publication draft could not be prepared: {0}', error))
        return
    st.info(tr('Word drafts and prompt bundles use the permanent publication numbers assigned to this project.'))
    if numbering:
        with st.expander(tr('Local numbering crosswalk')):
            st.caption(tr('This crosswalk is for local use.'))
            aliases = local_numbering_aliases(directory)
            localized_rows(
                [{"Registry ID": compound["id"],
                  "Source IDs and aliases": ", ".join(label for label in aliases[numbering[compound["id"]]]
                                                     if label != compound["id"]),
                  "Publication number": numbering[compound["id"]]}
                 for compound in sorted(original["compound_registry"], key=lambda item: numbering[item["id"]])],
                hide_index=True,
            )
    if original.get("approved_scope", {}).get("status") in {"approved", "species_only_approved"} and (
        dossier["approved_scope"]["status"] == "pending"
    ):
        st.warning(tr('The approved source scope needs a separate publication definition. It was omitted from the packet.'))
    if activity_settings:
        _, rows = activity_disclosures(dossier, activity_settings)
        with st.expander(tr("Activity disclosure preview"), expanded=True):
            localized_rows(rows, hide_index=True)
            st.caption(tr("Use {{activity:RESULT_ID}} in the text or {{activity_table}} on a separate line for the table."))
    render_generation(directory, dossier, activity_settings)
    selected_for_bundle = st.multiselect(
        tr('Sections for prompt bundle'),
        options=list(SECTION_ORDER), format_func={k: tr(k) for k in SECTION_ORDER}.__getitem__,
        default=list(SECTION_ORDER),
        key=f"prompt-sections-{directory.name}",
    )
    if selected_for_bundle:
        bundle = build_prompt_bundle(dossier, selected_for_bundle, activity_settings)
        st.download_button(
            tr('Download local prompt bundle'),
            data=bundle,
            file_name="publication-prompts.json",
            mime="application/json",
            key=f"prompt-download-{directory.name}",
        )
    else:
        st.warning(tr('Choose at least one section.'))

    draft_state = load_section_draft_state(directory)
    drafts = dict(draft_state["sections"])
    current_version = dossier.get("dossier_version")
    section_name = st.selectbox(
        tr('Section to edit'),
        options=list(SECTION_ORDER),
        key=f"draft-section-{directory.name}",
    )
    editor_key = f"draft-text-{directory.name}-{section_name}"
    section_file = st.file_uploader(
        tr('Section file'),
        type=["txt", "md", "docx", "json"],
        help=tr('JSON fills and saves the selected section automatically. Word imports text and tables.'),
        key=f"draft-file-{directory.name}-{section_name}",
    )
    upload_key = f"{editor_key}-json-upload"
    if section_file is None:
        st.session_state.pop(upload_key, None)
    elif Path(section_file.name).suffix.lower() == ".json":
        if st.session_state.get(upload_key) != section_file.file_id:
            try:
                imported = read_section_file(
                    section_file.name, section_file.getvalue(), section_name, current_version
                )
                save_section_drafts(directory, current_version, {section_name: imported}, updated_section=section_name)
            except (OSError, ValueError) as error:
                st.error(str(error))
            else:
                st.session_state[editor_key] = imported
                st.session_state[upload_key] = section_file.file_id
                drafts[section_name] = imported
                draft_state["section_versions"][section_name] = current_version
                st.success(tr('Imported and saved {0}.', section_name))
    elif st.button(
        tr('Load file into editor'), key=f"load-section-file-{directory.name}-{section_name}"
    ):
        try:
            st.session_state[editor_key] = read_section_file(
                section_file.name, section_file.getvalue(), section_name, current_version
            )
        except ValueError as error:
            st.error(str(error))
        else:
            st.success(tr('File loaded into the editor. Use Save this section to keep it.'))
    if editor_key not in st.session_state:
        st.session_state[editor_key] = drafts.get(section_name, "")
    draft_text = st.text_area(
        tr('{0} (Markdown accepted)', section_name),
        value=None,
        height=320,
        key=editor_key,
    )
    if st.button(
        tr('Save this section'),
        key=f"save-section-{directory.name}-{section_name}",
        type="primary",
    ):
        drafts[section_name] = draft_text
        save_section_drafts(
            directory,
            str(current_version) if current_version else None,
            {section_name: draft_text},
            updated_section=section_name,
        )
        draft_state["section_versions"][section_name] = current_version
        st.success(tr('Saved {0} against dossier version {1}.', section_name, current_version))

    stale_sections = [
        section for section, text in drafts.items()
        if text.strip() and draft_state["section_versions"].get(section) != current_version
    ]
    version_mismatch = bool(stale_sections)
    if stale_sections:
        st.warning(
            tr('These saved sections are stale against dossier version {0}: {1}. Check each compound against the local crosswalk before saving.', current_version, ', '.join(stale_sections))
        )

    drafts_for_export = dict(drafts)
    drafts_for_export[section_name] = draft_text
    st.divider()
    st.markdown(tr('#### Export'))
    scope_status = dossier.get("approved_scope", {}).get("status", "pending")
    disclosure_status = dossier.get("disclosure_policy", {}).get("approval_status", "proposed")
    fully_approved = (
        scope_status in {"approved", "species_only_approved"}
        and disclosure_status == "approved"
        and not activity_settings
    )
    provisional_override = False
    if not fully_approved:
        provisional_override = st.checkbox(
            tr('I understand this export will be marked PROVISIONAL because scope or disclosure approval is unresolved for the current draft.'),
            value=False,
            key=f"provisional-{directory.name}",
        )
    readiness = export_readiness(
        dossier,
        drafts_for_export,
        provisional_override,
        project_dir=directory,
        activity_settings=activity_settings,
    )
    privacy_issues = {
        section: problem for section, body in drafts_for_export.items()
        if (problem := publication_text_issue(body, dossier, original))
    }
    if version_mismatch:
        st.error(tr('Export blocked until saved sections use the current publication numbers.'))
    elif privacy_issues:
        for section, problem in privacy_issues.items():
            st.error(f"{section}: {problem}")
    elif readiness["ready"]:
        docx = build_docx(
            dossier,
            drafts_for_export,
            readiness["provisional"],
            project_dir=directory,
            activity_settings=activity_settings,
        )
        st.download_button(
            tr('Download editable DOCX'),
            data=docx,
            file_name="publication-draft.docx",
            mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            key=f"docx-download-{directory.name}",
            type="primary",
        )
        st.caption(tr(readiness["message"]))
    else:
        st.warning(tr(readiness["message"]))
    if readiness["blocked_result_ids"]:
        st.error(tr("Exact activity values require disclosure approval. Affected results: {0}",
                    ", ".join(readiness["blocked_result_ids"])))
    if readiness["asset_issues"]:
        st.error(tr("Asset or activity checks failed: {0}", " ".join(readiness["asset_issues"])))
    st.caption(
        tr('The export scan checks dossier numeric assay values with their units; it is a guardrail, not a substitute for human review.')
    )


def main() -> None:
    st.set_page_config(
        page_title=APP_TITLE,
        page_icon="🧪",
        layout="wide",
    )
    st.sidebar.selectbox("Язык / Language", ["Русский", "English"], key="ui_language")
    _inject_brand_theme()
    status_label = tr("Demonstration prototype")
    subtitle = tr("AI tool for drafting patent applications for biologically active compounds")
    st.html(f"""
        <header class="chr-customer">
          <div><span class="chr-credit">{status_label}</span><h1>{APP_TITLE}</h1>
            <p class="chr-subtitle">{subtitle}</p></div>
        </header>
    """)

    with st.sidebar:
        st.header(tr('Projects'))
        st.caption(tr('Source files remain local to this computer.'))
        if deleted := st.session_state.pop("deleted-project-name", None):
            st.success(tr('Deleted {0}.', deleted))
        with st.form("create-project-form"):
            project_name = st.text_input(tr('New project name'), key='new-project-name')
            create_clicked = st.form_submit_button(tr('Create project'))
        if create_clicked:
            try:
                project = create_project(project_name)
                st.session_state["active_project_id"] = project["project_id"]
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(str(error))
        if st.button(tr('Load USP1 demonstration'), width="stretch"):
            try:
                project = create_demo_project()
                st.session_state["active_project_id"] = project["project_id"]
                st.rerun()
            except (OSError, ValueError) as error:
                st.error(str(error))

        try:
            projects = list_projects()
        except (OSError, ValueError) as error:
            st.error(tr('Could not list local projects: {0}', error))
            st.stop()
        if not projects:
            st.info(tr('Create a project or load the demonstration.'))
            st.stop()
        valid_ids = {project["project_id"] for project in projects}
        if st.session_state.get("active_project_id") not in valid_ids:
            st.session_state["active_project_id"] = projects[0]["project_id"]
        project_ids = [project["project_id"] for project in projects]
        project_labels = {
            project["project_id"]: f"{project['name']} ({project['project_id'][:8]})"
            for project in projects
        }
        selected_id = st.selectbox(
            tr('Open project'),
            options=project_ids,
            format_func=project_labels.__getitem__,
            key="active_project_id",
        )
        selected_project = next(item for item in projects if item["project_id"] == selected_id)
        if st.button(tr('Delete project…'), key=f"request-delete-{selected_id}"):
            st.session_state["confirm-project-deletion"] = selected_id
        if st.session_state.get("confirm-project-deletion") == selected_id:
            st.warning(tr('Delete {0} and its local files and drafts permanently?', selected_project['name']))
            remove, cancel = st.columns(2)
            if cancel.button(tr('Cancel'), key=f"cancel-delete-{selected_id}"):
                st.session_state.pop("confirm-project-deletion", None)
                st.rerun()
            if remove.button(tr('Delete permanently'), key=f"confirm-delete-{selected_id}"):
                try:
                    delete_project(selected_id)
                except (OSError, ValueError) as error:
                    st.error(tr('Could not delete project: {0}', error))
                else:
                    st.session_state.pop("confirm-project-deletion", None)
                    st.session_state["deleted-project-name"] = selected_project["name"]
                    st.rerun()
        st.caption(
            tr('Data directory: `{0}`', DATA_ROOT)
        )
        st.caption(tr('API drafting is available in Draft & export.'))

    try:
        directory, manifest = get_project(selected_id)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        st.error(tr('Could not open project: {0}', error))
        st.stop()

    try:
        synchronize_source_evidence(directory, manifest)
    except (OSError, ValueError) as error:
        st.warning(tr('Source evidence could not be reconciled: {0}', error))

    tabs = st.tabs([tr(label) for label in ("Overview", "Sources", "Markush", "Draft & export")])
    with tabs[0]:
        _render_overview(directory, manifest)
    with tabs[1]:
        _render_sources(directory, manifest)
    with tabs[2]:
        _render_markush(directory, manifest)
    with tabs[3]:
        notes = manifest.get("source_evidence", {}).get("notes", {})
        if any(note.get("status") in {"Read failed", "No evidence linked"} or note.get("unlinked_locations")
               or any(row.get("review") for row in note.get("passages", [])) for note in notes.values()):
            st.warning(tr('Some Word notes need review. Check Word evidence coverage in Sources before drafting.'))
        _render_drafting(directory)


if __name__ == "__main__":
    main()
elif hasattr(st, "App"):
    import asyncio
    from contextlib import asynccontextmanager
    from importlib.resources import files

    from starlette.responses import HTMLResponse, RedirectResponse
    from starlette.routing import Route
    from streamlit import cli_util, config
    from streamlit.web.server.server_util import get_display_address, get_url

    # Style the native status icon before the browser connects to the script.
    _startup_html = files("streamlit").joinpath("static", "index.html").read_text(encoding="utf-8")
    _startup_html = _startup_html.replace("</head>", f"{_BENZENE_LOADER_STYLE}</head>", 1)

    async def _startup_page(_request):
        return HTMLResponse(_startup_html, headers={"Cache-Control": "no-cache"})

    async def _startup_redirect(request):
        query = f"?{request.url.query}" if request.url.query else ""
        return RedirectResponse(f"{request.url.path}/{query}", status_code=301)

    @asynccontextmanager
    async def _open_browser_on_startup(_application):
        # Keep the browser-opening behavior of a standard Streamlit launch.
        if not config.get_option("server.headless"):
            address = "localhost"
            if config.is_manually_set("browser.serverAddress"):
                address = config.get_option("browser.serverAddress")
            elif config.is_manually_set("server.address"):
                address = get_display_address(config.get_option("server.address"))
            asyncio.get_running_loop().call_soon(cli_util.open_browser, get_url(address))
        yield

    _base_url = config.get_option("server.baseUrlPath").strip("/")
    _home_url = f"/{_base_url}/" if _base_url else "/"
    _startup_routes = [Route(_home_url, _startup_page), Route(f"{_home_url}index.html", _startup_page)]
    if _base_url:
        _startup_routes.append(Route(_home_url.rstrip("/"), _startup_redirect))
    app = st.App(Path(__file__).resolve(), routes=_startup_routes, lifespan=_open_browser_on_startup)
