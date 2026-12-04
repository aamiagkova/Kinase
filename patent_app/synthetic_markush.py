"""Independent, fictional acetate fixture for DeepSeek regression checks."""

from patent_app.config import SECTION_ORDER
from patent_app.drafting import build_prompt_bundle


def markush_bundle():
    def source(locator):
        return [{"source_id": "SYNTHETIC", "locator": locator}]

    formula = source("Fixture Formula I, acetate scaffold and closed list of substituents")
    members = [
        ("M01", "methyl acetate", "COC(C)=O", "methyl"),
        ("M02", "ethyl acetate", "CCOC(C)=O", "ethyl"),
        ("M03", "propan-2-yl acetate", "CC(C)OC(C)=O", None),
        ("M04", "propyl acetate", "CCCOC(C)=O", None),
    ]
    assays = [
        ("BIND_A", "Fictional binding assay A", "IC50", "nM", 10,
         [(10, "=", "nM"), (25, "=", "nM"), (20, "<", "nM"), (None, None, "nM")]),
        ("BIND_B", "Fictional binding assay B", "EC50", "uM", 0.25,
         [(250, "=", "nM"), (0.5, "=", "uM"), (0.25, ">", "uM"), (0.25, "<=", "uM")]),
    ]
    dossier = {
        "dossier_version": "synthetic-markush-1",
        "project_id": "fictional-acetate-series",
        "source_registry": [{"id": "SYNTHETIC", "name": "Fabricated regression fixture"}],
        "approved_scope": {
            "status": "approved", "selected_formula_id": "FORMULA_I",
            "approved_species_ids": ["M01", "M02"], "claim_categories": ["compound"],
            "sources": formula,
        },
        "markush_candidates": [{
            "id": "FORMULA_I", "designation": "Formula (I)", "asset_id": "DRAW_I",
            "scaffold_smarts": "CC(=O)O[*:1]", "scaffold_text": "CH3–C(=O)–O–R",
            "variable_dictionary": [
                {"symbol": "R", "attachment": "Single bond from ester oxygen to R",
                 "domain": ["methyl", "ethyl"], "constraints": ["Closed list of two alternatives."]},
            ],
            "joint_constraints": ["R is limited to methyl or ethyl."],
            "coverage": [
                {"compound_id": compound_id, "membership": "verified_in" if substituent else "verified_out",
                 "basis": f"R = {substituent}" if substituent else "R is outside the closed list"}
                for compound_id, _, _, substituent in members
            ],
            "additional_combinations": [], "status": "approved", "sources": formula,
        }],
        "structure_assets": [{
            "id": "DRAW_I", "kind": "formula", "path": "synthetic/formula-i.png",
            "format": "png", "subject_ids": ["M01", "M02"], "sources": formula,
        }],
        "compound_registry": [
            {"id": compound_id, "compound_no": index, "name": name, "smiles": smiles,
             "role": "illustrative member" if substituent else "out-of-scope comparator",
             "sources": source(f"Fixture identity table, row {index}")}
            for index, (compound_id, name, smiles, substituent) in enumerate(members, 1)
        ],
        "assay_protocols": [],
        "assay_results": [],
        "disclosure_policy": {"activity_representation": "categories", "approval_status": "proposed",
                              "allow_exact_values_in_patent": False, "category_rules": []},
    }
    settings = []
    for assay, name, endpoint, unit, boundary, values in assays:
        dossier["assay_protocols"].append({
            "id": assay, "name": name, "endpoint": endpoint, "unit": unit,
            "system": "Fictional in vitro assay. No biological target or procedure is supplied.",
            "sources": source(f"Fixture assay register, {assay}"),
        })
        settings.append({
            "assay_id": assay, "unit": unit, "format": "both",
            "categories": [
                {"label": "LOW", "lower": None, "upper": boundary,
                 "include_lower": False, "include_upper": True},
                {"label": "HIGH", "lower": boundary, "upper": None,
                 "include_lower": False, "include_upper": False},
            ],
        })
        for (compound_id, *_), (value, qualifier, input_unit) in zip(members, values):
            dossier["assay_results"].append({
                "id": f"{assay}_{compound_id}", "assay_id": assay, "compound_id": compound_id,
                "value": value, "qualifier": qualifier, "unit": input_unit,
                "status": "reported" if value is not None else "not_reported",
                "sources": source(f"Fixture results, {assay}, {compound_id}"),
            })
    return build_prompt_bundle(dossier, SECTION_ORDER, settings)
