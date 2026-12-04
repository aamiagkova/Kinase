# ChemRar Patent Drafting Pilot

A patent drafting application built around the existing USP1 dossier, prompts, validators, and RDKit tooling. User source files are stored outside the repository by default at `~/.local/share/chemrar-patent-app`; set `CHEMRAR_DATA_DIR` to choose another private local directory.

## Run locally

Python 3.12 is selected for compatibility with the chemistry tooling. `uv` creates the environment and installs the locked dependencies:

```sh
uv sync --locked --python 3.12
```

The launch command below binds the app to localhost and disables usage statistics. The workspace stays local. The separate DeepSeek runner sends the built-in synthetic fixture by default and requires explicit authorization to send a project bundle.

```sh
uv run --locked streamlit run app.py --server.address 127.0.0.1 --browser.gatherUsageStats false --server.maxUploadSize 50
```


## Workflow

- Create a local project or load the bundled USP1 dossier demonstration.
- Upload structure and evidence files in **Sources**. The project merges identifiable records locally and lists ambiguous records for review.
- Upload an SDF/CSV/XLSX structure set and generate wide and narrow Markush proposals by varying the minimum fixed-core fraction. Compare observed member coverage, choose candidate families, then edit both 2D cores in the embedded Ketcher editor. Shared multi-port R groups are shown as one bridge attached to their fixed-core sites; disconnected structures cannot be saved or downloaded as draft Markush structures.
- View observed R-group alternatives as structure drawings, add/remove R placeholders at selected core atoms, and download the editable Markush draft. The displayed independent-combination count is hypothetical; only complete observed member combinations are verified, and no new combinations are chemically validated.
- Run the existing RDKit Markush discovery and atom-alignment steps; generated families and SVG assets remain proposals, not legal or scientific approval.
- Track local processing-job status, dossier version, and review decisions in the project workspace.
- Verify the bundled USP1 scope comparison using a copy of the verification script inside the private project data directory. This check is independent of the selected Markush structure set: its 11 H-series × 6 S-series combinations yield 66 structures, including 15 listed USP1 source compounds. These are fixture expectations, not limits for other projects.
- Download section prompt bundles, edit reviewed Markdown, and export an editable DOCX. Registered structure, scheme, and formula image assets can be embedded with `{{structure:ASSET_ID}}`, `{{scheme:ASSET_ID}}`, and `{{formula:ASSET_ID}}` tokens; use inline Markdown tables because table-asset embedding is not supported. Exports are visibly marked provisional while scope or disclosure approval is unresolved; detected exact assay values block export when they are not approved.

The application does not perform OCR, infer chemistry from images, construct a dossier automatically from arbitrary source files, generate LLM text inside the app, or validate arbitrary user-entered R-group definitions. Generated families contain only complete observed rows; the app does not infer that arbitrary independent combinations are supported or patentable.

## Activity categories

Prompt bundles use the letter categories recorded in the dossier. When the dossier supplies approved category rules, the existing activity calculation applies those intervals and exports the resulting labels. Use `{{activity_table}}` on its own line for assays configured by approved dossier rules. The project's disclosure policy governs exact measurements.

## DeepSeek

In **Draft & export → Generate application draft**, select the name of an environment variable,
a local single-line key file, or a macOS Keychain generic-password service and optional account.
The location selection lasts for this app session. The application reads the key on demand.
Check local access, confirm transmission of the publication dossier to DeepSeek and generate.
Review the four sections and apply them to the editor before exporting Word.
The command-line runner below remains available.

Provision `DEEPSEEK_API_KEY` through your environment or secret manager. The runner reads it from the environment and does not log it. The optional `DEEPSEEK_MODEL` defaults to `deepseek-flash`. The [DeepSeek Chat Completions API](https://api-docs.deepseek.com/api/create-chat-completion/) exchanges JSON with the runner.

```sh
uv run --locked python -m patent_app.deepseek --output synthetic-drafts.json
```

The default command transmits only the built-in fictional assay fixture and the four prompts. It generates Experimental (`EXAMPLES`), Detailed Description, Claims and Summary in that order. Claims should be blocked for this fixture because its scope is pending. The runner passes earlier validated packets forward and writes the output only after all four pass its checks. The output includes Markdown with references and a rendered preview. The runner verifies TLS using the bundled CA certificates; set `SSL_CERT_FILE` if your environment requires a custom CA bundle.

To exercise the four sections with a fictional approved species-only scope:

```sh
uv run --locked python -m patent_app.deepseek --synthetic-approved-species --output synthetic-species-drafts.json
```

DeepSeek receives the configured assay references and disclosure statuses. The controller retains the corresponding display values locally and inserts them in the rendered preview.

To use a real project, first download a local prompt bundle with all four sections and inspect the whole file, including the dossier and sources. Run the following only if you are authorized to send its contents to DeepSeek.

```sh
uv run --locked python -m patent_app.deepseek --bundle project-prompts.json --allow-external-upload --output project-drafts.json
```

Review citations, their relationship to each assertion, numerical disclosures and claim scope before pasting `body_markdown` into Draft & export. The automatic checks cover the packet contract, recorded source locators, activity references and explicit numeric assay units. Free-form scientific assertions and paraphrased numbers require human review.

## Tests

```sh
uv run --locked python -m pytest -q
```

## Markush regression scenario

The independent fictional Markush fixture defines Formula (I) as CH₃–C(=O)–O–R with R limited to methyl and ethyl. Two comparator structures are outside that scope. The fixture uses two fictional assays in nM and uM, with an exact boundary, mixed input units, censored observations and a missing result.

```sh
uv run --locked python -m patent_app.deepseek --synthetic-markush --output markush-flash.json
DEEPSEEK_MODEL=deepseek-v4-pro uv run --locked python -m patent_app.deepseek --synthetic-markush --output markush-pro.json
uv run --locked python -m patent_app.deepseek --synthetic-markush --api-style responses --output markush-responses.json
```

Both API styles run the same section and disclosure checks. Chat Completions is the default. The Responses path requests JSON without tools and sets `store=false`. [DeepSeek Responses API reference](https://api-docs.deepseek.com/api/create-response/)

## Publication compound numbers

Each project assigns a permanent publication number when a compound enters its registry. For example, the first source labels S5, S4 and S2 receive 1, 2 and 3. Reordering, removing or adding records preserves existing assignments. **Local numbering crosswalk** shows the registry IDs and source aliases associated with each number.

The Word draft and the prompt bundle use the same publication numbers. Replace legacy sections with text under the current publication version before exporting. Use the numbered compound reference in prose and captions and the canonical activity table token for results. Markush discovery and source intake continue to use the original local dossier.

The publication bundle links preparation, characterisation, assay methods and results through the publication registry. It uses publication record locators in place of private filenames and row references, and applies the project's activity disclosure settings. Compound images are redrawn from their structure strings. Source images and scheme annotations stay in the local project.

**Sources** combines structure records by exact isomeric identity and resolves evidence-only rows by unambiguous source IDs. In CSV, Excel or Word tables, use headings such as `compound_id`, `smiles`, `synthesis`, `characterisation`, `assay_id`, `endpoint`, `unit` and `value`. An explicit `result_id` and batch identifier help join complementary records. Word and text-based PDFs can supply prose under headings such as `Preparation of Compound LAB-91` or `Assay: Binding`. The **Source evidence requiring review** panel lists ambiguous or unsupported imports. Original files remain local for review.
