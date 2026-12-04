import json
from pathlib import Path

from patent_app.config import ROOT_DIR
from patent_app.dossier import load_dossier, validate_dossier_file
from patent_app.markush import (
    records_from_dossier,
    run_alignment,
    run_discovery,
    verify_demo_scope,
)
from patent_app.storage import create_demo_project, get_project


def test_demo_project_validates_and_scope_rebuild_is_repeatable(tmp_path: Path):
    project = create_demo_project(tmp_path)
    directory, _ = get_project(project["project_id"], tmp_path)

    validation = validate_dossier_file(
        directory / "dossier.json",
        ROOT_DIR / "02_pipeline" / "validate_dossier.py",
        directory / "project_dossier.schema.json",
    )
    scope = verify_demo_scope(directory)
    dossier = load_dossier(directory / "dossier.json")
    discovery = run_discovery(records_from_dossier(dossier), directory)
    alignment = run_alignment(
        directory / "analysis" / "markush" / "discovery_result.json",
        directory,
    )

    assert validation["status"] == "pass"
    assert scope["status"] == "pass"
    assert scope["total_structures"] == 66
    assert scope["source_members"] == 15
    assert len(discovery["identities"]) == 15
    assert alignment["status"] == "complete"
    assert alignment["assets"] > 0
    aligned_families = json.loads(
        (directory / "analysis" / "markush" / "aligned" / "aligned.json").read_text()
    )
    assert alignment["aligned_families"] == sum(
        family.get("status") == "verified" for family in aligned_families.values()
    )
