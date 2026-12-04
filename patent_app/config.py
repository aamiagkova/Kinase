import os
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
PIPELINE_DIR = ROOT_DIR / "02_pipeline"
GENERATOR_DIR = ROOT_DIR / "03_generator"
SCOPE_DIR = ROOT_DIR / "01_scope"
SCHEMA_PATH = PIPELINE_DIR / "project_dossier.schema.json"
DEMO_DOSSIER_PATH = PIPELINE_DIR / "dossier.json"
DISCOVER_SCRIPT = GENERATOR_DIR / "discover.py"
ALIGN_SCRIPT = GENERATOR_DIR / "align.py"
SCOPE_REBUILD_SCRIPT = SCOPE_DIR / "rebuild.py"
SCOPE_SPEC_PATH = SCOPE_DIR / "scope.json"
PROMPT_DIR = PIPELINE_DIR / "prompts"
DATA_ROOT = Path(
    os.environ.get(
        "CHEMRAR_DATA_DIR",
        Path.home() / ".local" / "share" / "chemrar-patent-app",
    )
).expanduser()

SECTION_ORDER = ("EXAMPLES", "DETAILED DESCRIPTION", "CLAIMS", "SUMMARY")
SECTION_PROMPTS = {
    "EXAMPLES": "01_examples_system_prompt.txt",
    "DETAILED DESCRIPTION": "02_detailed_description_system_prompt.txt",
    "CLAIMS": "03_claims_system_prompt.txt",
    "SUMMARY": "04_summary_system_prompt.txt",
}

MAX_UPLOAD_BYTES = 50 * 1024 * 1024
