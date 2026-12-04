import json

from streamlit.testing.v1 import AppTest

import patent_app.config as config
import patent_app.storage as storage
from patent_app.activity import activity_disclosures, dossier_category_settings
from patent_app.drafting import build_prompt_bundle
from patent_app.publication import publication_dossier


def test_demo_uses_source_letters_without_disclosure_panel(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(storage, "DATA_ROOT", tmp_path)
    project = storage.create_demo_project(tmp_path)
    directory, _ = storage.get_project(project["project_id"], tmp_path)
    legacy = directory / "activity_settings.json"
    legacy.write_text(json.dumps([{"assay_id": "A_MDA", "unit": "nM", "format": "both"}]))

    app = AppTest.from_file(str(config.ROOT_DIR / "app.py"), default_timeout=60).run()
    assert not app.exception
    assert not app.error
    assert "Biological activity disclosure" not in [item.label for item in app.expander]
    assert legacy.is_file()
    original = storage.load_dossier(directory)
    public, settings, _ = publication_dossier(directory, original, dossier_category_settings(original))
    payload = json.loads(build_prompt_bundle(public, ["EXAMPLES"], settings))["dossier"]
    assert len(settings) == 2 and all(rule["source_only"] for rule in settings)
    facts = payload["activity_disclosures"]
    assert len(facts) == 21
    assert {f["display"] for f in facts.values()} == {"A", "B", "C", "D"}
    assert all(facts[r["id"]]["display"] == r["category"] for r in public["assay_results"] if r["id"] in facts)
    from patent_app.deepseek import attach_activity_sources, validate_packet
    from patent_app.activity import render_activity
    packet = {"section": "EXAMPLES", "dossier_version": payload["dossier_version"], "status": "draft",
              "body_markdown": "{{activity_table}}", "evidence": [], "handoff": {}, "review_notes": []}
    attach_activity_sources(packet, payload)
    validate_packet(packet, "EXAMPLES", payload)
    assert len(render_activity(packet["body_markdown"], facts).splitlines()) == 23
    assert all("value" not in entry for entry in payload["assay_results"])


def test_approved_dossier_intervals_produce_letters():
    dossier = {
        "disclosure_policy": {"category_rules": [
            {"assay_id": "A1", "unit": "nM", "status": "approved", "bins": [
                {"label": "A", "lower": None, "upper": 10, "lower_inclusive": False, "upper_inclusive": True},
                {"label": "B", "lower": 10, "upper": None, "lower_inclusive": False, "upper_inclusive": False},
            ]}
        ]},
        "assay_results": [
            {"id": "R1", "assay_id": "A1", "compound_id": "C1", "status": "reported",
             "value": 10, "unit": "nM", "qualifier": "="},
            {"id": "R2", "assay_id": "A1", "compound_id": "C2", "status": "reported", "category": "B"},
        ],
    }
    disclosures, _ = activity_disclosures(dossier, dossier_category_settings(dossier))
    assert {key: value["display"] for key, value in disclosures.items()} == {"R1": "A", "R2": "B"}


def test_range_editor_persists_and_previews_disclosure(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(storage, "DATA_ROOT", tmp_path)
    project = storage.create_project("UI range check", tmp_path)
    directory, manifest = storage.get_project(project["project_id"], tmp_path)
    storage.add_uploaded_source(directory, manifest, "data.csv",
                                b"compound_id,smiles,assay_id,endpoint,unit,value\nS5,CCO,A1,IC50,nM,5\n")
    app = AppTest.from_file(str(config.ROOT_DIR / "app.py"), default_timeout=60).run()
    assert not app.exception
    assert next(w for w in app.multiselect if w.label == "Разделы для пакета запросов").value == list(config.SECTION_ORDER)
    assert next(w for w in app.selectbox if w.label == "Раздел для редактирования").options == list(config.SECTION_ORDER)
    assert any(w.label == "Диапазоны и категории активности" for w in app.expander)
    assert not storage.activity_overrides(directory)
    next(w for w in app.text_area if w.label.startswith("EXAMPLES")).set_value("The stored example.")
    next(w for w in app.button if w.label == "Сохранить раздел").click()
    app.run()
    mode = next(w for w in app.selectbox if w.label == "Формат раскрытия")
    assert mode.value == "both"
    editor = next(w for w in app.dataframe if "bins-" in w.proto.id)
    assert editor.value.loc[0, "label"] == "A"
    assert editor.value.loc[0, "upper"] == "6"
    button = next(w for w in app.button if w.label == "Утвердить диапазоны")
    button.click()
    states = app._tree.get_widget_states()
    edited = states.widgets.add()
    edited.id = editor.proto.id
    edited.string_value = json.dumps({"edited_rows": {"0": {"label": "A", "upper": "10", "include_upper": True}},
                                     "added_rows": [], "deleted_rows": []})
    app._run(widget_state=states)
    assert not app.exception and not app.error
    rule, = storage.activity_overrides(directory).values()
    assert rule["format"] == "both" and rule["categories"][0]["upper"] == "10"
    assert any(w.label == "Предпросмотр раскрытия активности" for w in app.expander)
    assert any("Публикуемое значение" in w.value and "A x ≤ 10 nM" in w.value["Публикуемое значение"].tolist()
               for w in app.dataframe)
    assert storage.load_dossier(directory)["assay_results"][0]["value"] == 5
    current, _, _ = publication_dossier(directory, storage.load_dossier(directory), [rule])
    state = storage.load_section_draft_state(directory)
    assert state["sections"]["EXAMPLES"] == "The stored example."
    assert state["section_versions"]["EXAMPLES"] == current["dossier_version"]
