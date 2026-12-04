from pathlib import Path

import pytest

from patent_app.storage import (
    add_uploaded_source,
    create_project,
    get_project,
    load_section_draft_state,
    resolve_source_path,
    save_section_drafts,
    finish_job,
    start_job,
)


def test_uploaded_file_name_never_controls_storage_path(tmp_path: Path):
    project = create_project("Chemistry pilot", tmp_path)
    directory, manifest = get_project(project["project_id"], tmp_path)

    source, created = add_uploaded_source(
        directory,
        manifest,
        "../../outside.sdf",
        b"content",
    )

    assert created is True
    assert source["filename"] == "outside.sdf"
    path = resolve_source_path(directory, source)
    assert path.is_relative_to(directory)
    assert path.read_bytes() == b"content"


def test_duplicate_upload_is_not_written_twice(tmp_path: Path):
    project = create_project("Chemistry pilot", tmp_path)
    directory, manifest = get_project(project["project_id"], tmp_path)
    first, created = add_uploaded_source(directory, manifest, "first.csv", b"id,smiles\nA,CC\n")
    second, duplicate_created = add_uploaded_source(
        directory, manifest, "renamed.csv", b"id,smiles\nA,CC\n"
    )

    assert created is True
    assert duplicate_created is False
    assert first["id"] == second["id"]
    assert len(manifest["sources"]) == 1


def test_source_path_escape_is_rejected(tmp_path: Path):
    project = create_project("Chemistry pilot", tmp_path)
    directory, _ = get_project(project["project_id"], tmp_path)

    with pytest.raises(ValueError, match="outside"):
        resolve_source_path(
            directory,
            {"path": "../outside.txt"},
        )


def test_saving_one_section_does_not_relabel_other_stale_packets(tmp_path: Path):
    project = create_project("Chemistry pilot", tmp_path)
    directory, _ = get_project(project["project_id"], tmp_path)
    save_section_drafts(
        directory,
        "version-1",
        {"EXAMPLES": "Example text", "CLAIMS": "Claim text"},
    )

    save_section_drafts(
        directory,
        "version-2",
        {"EXAMPLES": "Reconciled example", "CLAIMS": "Claim text"},
        updated_section="EXAMPLES",
    )

    state = load_section_draft_state(directory)
    assert state["section_versions"] == {
        "EXAMPLES": "version-2",
        "CLAIMS": "version-1",
    }


def test_processing_job_status_is_persisted(tmp_path: Path):
    project = create_project("Chemistry pilot", tmp_path)
    directory, manifest = get_project(project["project_id"], tmp_path)
    job = start_job(directory, manifest, "markush_discovery", "version-1")

    finish_job(directory, manifest, job["job_id"], "succeeded", "Proposal generated.")

    _, reloaded = get_project(project["project_id"], tmp_path)
    stored_job = reloaded["jobs"][0]
    assert stored_job["status"] == "succeeded"
    assert stored_job["dossier_version"] == "version-1"
    assert stored_job["finished_at"] is not None


def test_delete_project_removes_only_the_confirmed_project(tmp_path):
    from patent_app.storage import delete_project, list_projects

    removed = create_project("Remove me", tmp_path)
    kept = create_project("Keep me", tmp_path)
    directory, manifest = get_project(removed["project_id"], tmp_path)
    add_uploaded_source(directory, manifest, "private.csv", b"id,smiles\nA,CC\n")
    delete_project(removed["project_id"], tmp_path)
    assert not directory.exists()
    assert [project["project_id"] for project in list_projects(tmp_path)] == [kept["project_id"]]
    with pytest.raises(FileNotFoundError):
        save_section_drafts(directory, "v1", {"EXAMPLES": "Stale write"})
    with pytest.raises(ValueError):
        delete_project("../", tmp_path)
