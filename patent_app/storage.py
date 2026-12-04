import hashlib
import json
import os
import re
import shutil
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from patent_app.config import (
    DATA_ROOT,
    DEMO_DOSSIER_PATH,
    PIPELINE_DIR,
    SCHEMA_PATH,
)

PROJECT_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
DOSSIER_LOCK = RLock()


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.chmod(0o600)
    temporary.replace(path)


def activity_overrides(directory):
    path = directory / "activity_overrides.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def update_activity_override(directory, assay_id, rule):
    with DOSSIER_LOCK:
        saved = activity_overrides(directory)
        if rule is None:
            saved.pop(assay_id, None)
        else:
            saved[assay_id] = rule
        _write_json(directory / "activity_overrides.json", saved)


def _project_path(project_id: str, root: Path | None = None) -> Path:
    if not PROJECT_ID_PATTERN.fullmatch(project_id):
        raise ValueError("Invalid project identifier.")
    base = (root or DATA_ROOT).expanduser().resolve()
    candidate = (base / "projects" / project_id).resolve()
    if not candidate.is_relative_to(base / "projects"):
        raise ValueError("Project path is outside the configured data directory.")
    return candidate


def ensure_data_root(root: Path | None = None) -> Path:
    base = (root or DATA_ROOT).expanduser()
    base.mkdir(parents=True, exist_ok=True, mode=0o700)
    (base / "projects").mkdir(parents=True, exist_ok=True, mode=0o700)
    (base / "projects").chmod(0o700)
    return base.resolve()


def create_project(name: str, root: Path | None = None) -> dict[str, Any]:
    cleaned_name = " ".join(name.split()).strip()
    if not cleaned_name:
        raise ValueError("Project name is required.")
    base = ensure_data_root(root)
    project_id = uuid.uuid4().hex
    directory = _project_path(project_id, base)
    directory.mkdir(parents=True, mode=0o700)
    (directory / "sources").mkdir(mode=0o700)
    manifest = {
        "project_id": project_id,
        "name": cleaned_name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "demo": False,
        "sources": [],
        "scope_decisions": [],
        "analyses": {},
        "jobs": [],
    }
    _write_json(directory / "project.json", manifest)
    return manifest


def create_demo_project(root: Path | None = None) -> dict[str, Any]:
    manifest = create_project("USP1 demonstration", root)
    directory = _project_path(manifest["project_id"], root)
    shutil.copy2(DEMO_DOSSIER_PATH, directory / "dossier.json")
    shutil.copy2(SCHEMA_PATH, directory / "project_dossier.schema.json")
    shutil.copytree(PIPELINE_DIR / "assets", directory / "assets")
    formula_asset_dir = directory / "formula"
    formula_asset_dir.mkdir(mode=0o700)
    for asset in (PIPELINE_DIR / "formula").glob("*.png"):
        shutil.copy2(asset, formula_asset_dir / asset.name)
    manifest["demo"] = True
    manifest["demo_note"] = (
        "The bundled dossier and assets are a demonstration fixture. "
        "Primary source files listed in the dossier are not copied."
    )
    _write_json(directory / "project.json", manifest)
    return manifest


def list_projects(root: Path | None = None) -> list[dict[str, Any]]:
    base = ensure_data_root(root) / "projects"
    projects: list[dict[str, Any]] = []
    for path in base.iterdir():
        if not path.is_dir() or not PROJECT_ID_PATTERN.fullmatch(path.name):
            continue
        manifest_path = path / "project.json"
        if not manifest_path.is_file():
            continue
        try:
            project = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise ValueError(f"Cannot read project manifest at {manifest_path}.") from error
        if project.get("project_id") == path.name and isinstance(project.get("name"), str):
            projects.append(project)
    return sorted(projects, key=lambda project: project["created_at"], reverse=True)


def get_project(project_id: str, root: Path | None = None) -> tuple[Path, dict[str, Any]]:
    directory = _project_path(project_id, root)
    manifest_path = directory / "project.json"
    if not manifest_path.is_file():
        raise FileNotFoundError("Project does not exist.")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("project_id") != project_id:
        raise ValueError("Project manifest identifier does not match its directory.")
    return directory, manifest


def delete_project(project_id: str, root: Path | None = None) -> None:
    with DOSSIER_LOCK:
        directory, _ = get_project(project_id, root)
        parent = (root or DATA_ROOT).expanduser().resolve() / "projects"
        if directory != parent / project_id or (parent / project_id).is_symlink():
            raise ValueError("Project is not a direct local project directory.")
        staged = directory.with_name(f".deleting-{uuid.uuid4().hex}")
        directory.rename(staged)
        shutil.rmtree(staged)


def save_manifest(directory: Path, manifest: dict[str, Any]) -> None:
    if directory.name != manifest.get("project_id"):
        raise ValueError("Project manifest identifier does not match its directory.")
    _write_json(directory / "project.json", manifest)


def add_uploaded_source(
    directory: Path,
    manifest: dict[str, Any],
    filename: str,
    content: bytes,
) -> tuple[dict[str, Any], bool]:
    if not content:
        raise ValueError("The uploaded file is empty.")
    digest = hashlib.sha256(content).hexdigest()
    existing = next(
        (source for source in manifest["sources"] if source["sha256"] == digest),
        None,
    )
    if existing is not None:
        return existing, False

    extension = Path(filename).suffix.lower()
    source_id = f"SRC_{uuid.uuid4().hex[:16]}"
    relative_path = f"sources/{source_id}{extension}"
    target = directory / relative_path
    target.write_bytes(content)
    target.chmod(0o600)
    record = {
        "id": source_id,
        "filename": Path(filename).name[:200] or "unnamed",
        "path": relative_path,
        "sha256": digest,
        "size_bytes": len(content),
        "uploaded_at": datetime.now(timezone.utc).isoformat(),
        "analysis_status": "pending",
    }
    manifest["sources"].append(record)
    save_manifest(directory, manifest)
    return record, True


def resolve_source_path(directory: Path, source: dict[str, Any]) -> Path:
    relative = Path(source["path"])
    if relative.is_absolute():
        raise ValueError("Source path must be relative.")
    resolved = (directory / relative).resolve()
    if not resolved.is_relative_to(directory.resolve()) or not resolved.is_file():
        raise ValueError("Source file is missing or outside the project directory.")
    return resolved


def load_dossier(directory: Path) -> dict[str, Any] | None:
    path = directory / "dossier.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


_WORD_READER_VERSION = 9


def synchronize_source_evidence(directory, manifest, *, replacement=None):
    """Reconcile saved sources locally when the set of uploads changes."""
    from patent_app.dossier import carry_registry_aliases, merge_source_evidence
    from patent_app.intake import evidence_rows

    current = [item["sha256"] for item in manifest["sources"]]
    previous = manifest.get("source_evidence", {})
    if replacement is None and (
        not current or (previous.get("files") == current and previous.get("word_reader_version") == _WORD_READER_VERSION)
    ):
        return previous.get("issues", [])
    entries, issues, notes = [], [], {}
    with DOSSIER_LOCK:
        for source in manifest["sources"]:
            coverage = {} if source["filename"].lower().endswith(".docx") else None
            if coverage is not None:
                notes[source["id"]] = coverage
            try:
                path = resolve_source_path(directory, source)
                rows = evidence_rows(source["filename"], path.read_bytes(), coverage=coverage)
            except (OSError, ValueError, RuntimeError, zipfile.BadZipFile) as error:
                issues.append(f"{source['filename']}: {error}")
                if coverage is not None:
                    coverage["status"] = "Read failed"
                continue
            if coverage is not None:
                coverage["recognized_locations"] = [location for location, _ in rows]
            if not rows and coverage is None:
                issues.append(f"{source['filename']}: no labelled evidence could be linked automatically.")
            entries.append((source, rows))
        old = load_dossier(directory)
        base = carry_registry_aliases(replacement, old) if replacement is not None else old
        dossier, matches = merge_source_evidence(directory.name, base, entries) if entries else (base, [])
        issues.extend(matches)
        if dossier is not None and dossier != old:
            from jsonschema import Draft202012Validator, ValidationError
            from patent_app.publication import publication_numbers

            schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
            try:
                Draft202012Validator(schema).validate(dossier)
            except ValidationError as error:
                raise ValueError(f"Combined dossier failed validation at {error.json_path}: {error.message}") from error
            publication_numbers(directory, dossier["compound_registry"])
            _write_json(directory / "dossier.json", dossier)
        evidence_groups = ("synthetic_routes", "characterisation", "assay_protocols", "assay_results")
        from docx import Document
        from patent_app.word_notes import read_note

        for source in manifest["sources"]:
            note = notes.get(source["id"])
            if note is not None and note.get("status") != "Read failed":
                document = Document(resolve_source_path(directory, source))
                note["passages"] = read_note(document,
                                             (dossier or {}).get("compound_registry", []))
                names = {row["id"]: next(iter(row.get("aliases", [])), row["id"])
                         for row in (dossier or {}).get("compound_registry", [])}
                for passage in note["passages"]:
                    passage["compound_names"] = [names[key] for key in passage["compound_ids"]]
                handled = {item["locator"] for item in note["passages"] if not item["review"]}
                note["unrecognized_paragraphs"] = [loc for loc in note["unrecognized_paragraphs"] if loc not in handled]
                pending = set(note["unrecognized_paragraphs"])
                note["review_text"] = {loc: p.text for i, p in enumerate(document.paragraphs, 1)
                                       if (loc := f"Word paragraph {i}") in pending}
        for source_id, coverage in notes.items():
            if coverage.get("status") == "Read failed":
                continue
            linked_locations = set()
            coverage["linked"] = {}
            for group in evidence_groups:
                linked_rows = 0
                for row in (dossier or {}).get(group, []):
                    locations = {ref["locator"] for ref in row.get("sources", [])
                                 if ref["source_id"] == source_id}
                    if locations:
                        linked_rows += 1
                        linked_locations.update(locations)
                coverage["linked"][group] = linked_rows
            recognized = set(coverage.pop("recognized_locations"))
            coverage["unlinked_locations"] = sorted(recognized - linked_locations)
            if not linked_locations and coverage["passages"] and not any(p["review"] for p in coverage["passages"]):
                coverage["status"] = "Source context only"
            elif coverage["passages"]:
                coverage["status"] = "Source notes extracted" if not any(item["review"] for item in coverage["passages"]) else "Review needed"
            elif not linked_locations:
                coverage["status"] = "No evidence linked"
            elif coverage["unlinked_locations"] or coverage["unrecognized_paragraphs"]:
                coverage["status"] = "Review needed"
            else:
                coverage["status"] = "Evidence linked"
        manifest["source_evidence"] = {"files": current, "issues": issues, "notes": notes, "word_reader_version": _WORD_READER_VERSION}
        save_manifest(directory, manifest)
    return issues


def load_section_draft_state(directory: Path) -> dict[str, Any]:
    path = directory / "section_drafts.json"
    if not path.is_file():
        return {"dossier_version": None, "sections": {}, "section_versions": {}}
    payload = json.loads(path.read_text(encoding="utf-8"))
    sections = payload.get("sections", {})
    if not isinstance(sections, dict):
        sections = {}
    section_versions = payload.get("section_versions", {})
    if not isinstance(section_versions, dict):
        section_versions = {}
    legacy_version = payload.get("dossier_version")
    for section in sections:
        section_versions.setdefault(section, legacy_version)
    return {
        "dossier_version": legacy_version,
        "sections": sections,
        "section_versions": section_versions,
    }


def save_section_drafts(
    directory: Path,
    dossier_version: str | None,
    drafts: dict[str, str],
    updated_section: str | None = None,
) -> None:
    with DOSSIER_LOCK:
        if not (directory / "project.json").is_file():
            raise FileNotFoundError("Project does not exist.")
        state = load_section_draft_state(directory)
        sections = dict(state["sections"])
        sections.update(drafts)
        versions = dict(state["section_versions"])
        if updated_section is None:
            versions.update({section: dossier_version for section in drafts})
        elif updated_section in sections:
            versions[updated_section] = dossier_version
        _write_json(
            directory / "section_drafts.json",
            {
                "dossier_version": dossier_version,
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "sections": sections,
                "section_versions": versions,
            },
        )


def record_analysis(
    directory: Path,
    manifest: dict[str, Any],
    source_id: str,
    result: dict[str, Any] | None = None,
    error: str | None = None,
) -> None:
    source = next((item for item in manifest["sources"] if item["id"] == source_id), None)
    if source is None:
        raise ValueError("Unknown source identifier.")
    source["analysis_status"] = "needs_review" if error else "complete"
    manifest["analyses"][source_id] = (
        {"error": error} if error else {"summary": result}
    )
    save_manifest(directory, manifest)


def record_scope_decision(
    directory: Path,
    manifest: dict[str, Any],
    *,
    formula_id: str,
    dossier_version: str,
    reviewer: str,
    decision: str,
    rationale: str,
) -> dict[str, Any]:
    allowed = {"approved_for_working_draft", "rejected", "changes_requested"}
    if decision not in allowed:
        raise ValueError("Unsupported scope decision.")
    if not reviewer.strip() or not rationale.strip():
        raise ValueError("Reviewer and rationale are required.")
    event = {
        "formula_id": formula_id,
        "dossier_version": dossier_version,
        "reviewer": reviewer.strip()[:120],
        "decision": decision,
        "rationale": rationale.strip()[:2000],
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "note": (
            "Local editorial decision only; this record does not certify "
            "chemical support, legal sufficiency, or patentability."
        ),
    }
    manifest["scope_decisions"].append(event)
    save_manifest(directory, manifest)
    return event


def start_job(
    directory: Path,
    manifest: dict[str, Any],
    job_type: str,
    dossier_version: str | None,
) -> dict[str, Any]:
    job = {
        "job_id": uuid.uuid4().hex,
        "type": job_type,
        "status": "running",
        "dossier_version": dossier_version,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "finished_at": None,
        "message": "Running locally.",
    }
    manifest.setdefault("jobs", []).append(job)
    save_manifest(directory, manifest)
    return job


def finish_job(
    directory: Path,
    manifest: dict[str, Any],
    job_id: str,
    status: str,
    message: str,
) -> None:
    if status not in {"succeeded", "failed"}:
        raise ValueError("Job completion status must be succeeded or failed.")
    job = next(
        (item for item in manifest.setdefault("jobs", []) if item["job_id"] == job_id),
        None,
    )
    if job is None:
        raise ValueError("Unknown job identifier.")
    job["status"] = status
    job["finished_at"] = datetime.now(timezone.utc).isoformat()
    job["message"] = message[:500]
    save_manifest(directory, manifest)
