import csv
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from patent_app.config import (
    ALIGN_SCRIPT,
    DISCOVER_SCRIPT,
    SCOPE_REBUILD_SCRIPT,
    SCOPE_SPEC_PATH,
)


def records_from_dossier(dossier: dict[str, Any]) -> list[dict[str, str]]:
    records = []
    for compound in dossier.get("compound_registry", []):
        identifier = str(compound.get("id", "")).strip()
        smiles = str(compound.get("smiles", "")).strip()
        if compound.get("role") in {"comparator", "reference"} and not compound.get("smiles"):
            continue
        if not identifier or not smiles:
            raise ValueError("Every compound needs a stable ID and structure for discovery.")
        records.append({"id": identifier, "smiles": smiles})
    if not records:
        raise ValueError("Dossier has no registered compound structures.")
    return records


def records_fingerprint(records: list[dict[str, str]]) -> str:
    payload = json.dumps(records, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def run_discovery(
    records: list[dict[str, str]],
    project_dir: Path,
    fraction: float = 0.45,
    timeout_seconds: int = 3,
    analysis_dir: Path | None = None,
) -> dict[str, Any]:
    if not records:
        raise ValueError("At least one structure is required for discovery.")
    if not 0 < fraction <= 1 or timeout_seconds < 1:
        raise ValueError("Discovery parameters are outside supported limits.")
    if not DISCOVER_SCRIPT.is_file():
        raise FileNotFoundError(f"Markush discovery script not found: {DISCOVER_SCRIPT}")
    output_dir = analysis_dir or project_dir / "analysis" / "markush"
    output_dir = output_dir.resolve()
    if not output_dir.is_relative_to(project_dir.resolve()):
        raise ValueError("Markush analysis output must stay inside the project directory.")
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    input_path = output_dir / "discovery_input.csv"
    output_path = output_dir / "discovery_result.json"
    with input_path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=("id", "smiles"))
        writer.writeheader()
        writer.writerows(records)
    input_path.chmod(0o600)
    command = [
        sys.executable,
        str(DISCOVER_SCRIPT),
        str(input_path),
        str(output_path),
        "--fraction",
        str(fraction),
        "--timeout",
        str(timeout_seconds),
    ]
    try:
        process = subprocess.run(
            command,
            cwd=DISCOVER_SCRIPT.parent,
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Markush discovery exceeded the 15-minute job limit.") from error
    if process.returncode:
        details = (process.stderr or process.stdout).strip()
        raise RuntimeError(f"Markush discovery failed: {details[-4000:]}")
    if not output_path.is_file():
        raise RuntimeError("Discovery completed without producing its JSON result.")
    output_path.chmod(0o600)
    return json.loads(output_path.read_text(encoding="utf-8"))


def run_alignment(
    discovery_path: Path,
    project_dir: Path,
    reference_sdf: Path | None = None,
    analysis_dir: Path | None = None,
) -> dict[str, Any]:
    if not ALIGN_SCRIPT.is_file():
        raise FileNotFoundError(f"Markush alignment script not found: {ALIGN_SCRIPT}")
    if not discovery_path.is_file():
        raise FileNotFoundError("Discovery output is missing; alignment cannot run.")
    base_dir = analysis_dir or project_dir / "analysis" / "markush"
    base_dir = base_dir.resolve()
    if not base_dir.is_relative_to(project_dir.resolve()):
        raise ValueError("Markush analysis output must stay inside the project directory.")
    output_dir = base_dir / "aligned"
    output_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    aligned_path = output_dir / "aligned.json"
    command = [sys.executable, str(ALIGN_SCRIPT), str(discovery_path), str(aligned_path)]
    if reference_sdf is not None:
        if not reference_sdf.is_file():
            raise FileNotFoundError("Reference SDF is missing.")
        command.extend(["--reference-sdf", str(reference_sdf)])
    try:
        process = subprocess.run(
            command,
            cwd=ALIGN_SCRIPT.parent,
            capture_output=True,
            text=True,
            timeout=900,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError("Markush alignment exceeded the 15-minute job limit.") from error
    if process.returncode:
        details = (process.stderr or process.stdout).strip()
        raise RuntimeError(f"Markush alignment failed: {details[-4000:]}")
    if not aligned_path.is_file():
        raise RuntimeError("Alignment completed without producing its JSON result.")
    aligned = json.loads(aligned_path.read_text(encoding="utf-8"))
    architecture_path = output_dir / "architecture.json"
    index_path = output_dir / "assets" / "markush" / "index.json"
    if not architecture_path.is_file():
        raise RuntimeError("Alignment did not produce its chemical architecture.")
    architecture = json.loads(architecture_path.read_text(encoding="utf-8"))
    warnings, asset_index = [], []
    report_path = output_dir / "visualization.json"
    if report_path.is_file():
        try:
            warnings.extend(json.loads(report_path.read_text(encoding="utf-8"))["warnings"])
        except (OSError, ValueError, KeyError):
            warnings.append("The visualization report could not be read.")
    try:
        asset_index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        if not warnings:
            warnings.append("No alignment images were indexed. Chemical verification is available.")
    for path in output_dir.rglob("*"):
        if path.is_file():
            path.chmod(0o600)
    return {
        "status": "complete",
        "mode": architecture.get("mode", process.stdout.strip()),
        "aligned_families": sum(
            family.get("status") == "verified" for family in aligned.values()
        ),
        "assets": len(asset_index),
        "asset_files": [item.get("file") for item in asset_index],
        "visualization_warnings": warnings,
        "output_dir": str(output_dir),
    }


def run_markush_comparison(
    records: list[dict[str, str]],
    project_dir: Path,
    reference_sdf: Path | None = None,
    wide_fraction: float = 0.3,
    narrow_fraction: float = 0.75,
    timeout_seconds: int = 3,
    dossier: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if not 0 < wide_fraction < narrow_fraction <= 1:
        raise ValueError("Require 0 < wide fraction < narrow fraction <= 1.")
    comparison: dict[str, Any] = {
        "input_fingerprint": records_fingerprint(records),
        "input_records": len(records),
        "variants": {},
    }
    from patent_app.markush_optimizer import rank_and_cover

    for variant, fraction in (
        ("wide", wide_fraction),
        ("narrow", narrow_fraction),
    ):
        analysis_dir = project_dir / "analysis" / "markush" / variant
        result = run_discovery(
            records,
            project_dir,
            fraction=fraction,
            timeout_seconds=timeout_seconds,
            analysis_dir=analysis_dir,
        )
        rank_and_cover(result, records, dossier)
        discovery_path = analysis_dir / "discovery_result.json"
        discovery_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        alignment = run_alignment(
            discovery_path,
            project_dir,
            reference_sdf=reference_sdf,
            analysis_dir=analysis_dir,
        )
        selected_indices = result.get("selected_family_indices", [])
        family_index = max(
            selected_indices,
            key=lambda index: (
                len(result["candidate_scores"][str(index)]["covered_ids"]),
                -result["candidate_scores"][str(index)]["score"],
                -selected_indices.index(index),
            ),
            default=None,
        )
        family = result["families"][family_index] if family_index is not None else None
        comparison["variants"][variant] = {
            "fraction": fraction,
            "family_count": len(result.get("families", [])),
            "selected_family_indices": selected_indices,
            "default_family_index": family_index,
            "covered_records": len(family.get("allowed_rows", {})) if family else 0,
            "aligned_families": alignment["aligned_families"],
            "assets": alignment["assets"],
            "alignment_mode": alignment["mode"],
            "set_covered_records": len(set().union(*(
                set(result["candidate_scores"][str(index)]["covered_ids"]) for index in selected_indices
            ))),
            "fixed_species_count": len(result["fixed_species_ids"]),
            "visualization_warnings": alignment["visualization_warnings"],
        }
    comparison_path = project_dir / "analysis" / "markush" / "comparison.json"
    comparison_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    comparison_path.write_text(
        json.dumps(comparison, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    comparison_path.chmod(0o600)
    return comparison


def verify_demo_scope(project_dir: Path) -> dict[str, Any]:
    if not SCOPE_REBUILD_SCRIPT.is_file() or not SCOPE_SPEC_PATH.is_file():
        raise FileNotFoundError("USP1 scope verification files are missing.")
    check_dir = project_dir / "analysis" / "scope_verification"
    check_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    local_script = check_dir / "rebuild.py"
    shutil.copy2(SCOPE_REBUILD_SCRIPT, local_script)
    shutil.copy2(SCOPE_SPEC_PATH, check_dir / "scope.json")
    process = subprocess.run(
        [sys.executable, str(local_script)],
        cwd=check_dir,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if process.returncode:
        details = (process.stderr or process.stdout).strip()
        raise RuntimeError(f"USP1 scope verification failed: {details[-4000:]}")
    coverage_path = check_dir / "coverage.csv"
    with coverage_path.open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    family_count = len(rows)
    source_members = sum(row.get("claim_2") == "True" for row in rows)
    if family_count != 66 or source_members != 15:
        raise RuntimeError(
            "USP1 scope verification returned unexpected coverage "
            f"({family_count} total; {source_members} source members)."
        )
    coverage_path.chmod(0o600)
    return {
        "status": "pass",
        "total_structures": family_count,
        "source_members": source_members,
        "verification": process.stdout.strip(),
        "coverage_path": str(coverage_path),
    }
