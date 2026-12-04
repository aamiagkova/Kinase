from pathlib import Path
import json
import pytest
from streamlit.testing.v1 import AppTest

from patent_app import config, storage, generation_ui
from patent_app.deepseek import generate_sections, markush_bundle


def test_key_sources(tmp_path, monkeypatch):
    token = "local-test-credential"
    path = tmp_path / "key.txt"
    path.write_text(token + "\n")
    monkeypatch.setenv("LOCAL_TEST_KEY", token)
    assert generation_ui.read_key("Local key file", str(path)) == token
    assert generation_ui.read_key("Environment variable", "LOCAL_TEST_KEY") == token
    path.write_text("first\nsecond")
    with pytest.raises(ValueError):
        generation_ui.read_key("Local key file", str(path))


def test_replay_archived_packets_offline(monkeypatch):
    archived = json.loads((config.ROOT_DIR / "synthetic/deepseek-markush-runs/verified-pro-chat.json").read_text())
    order = []
    def replay(key, model, system, payload, api_style):
        assert list(payload["section_packets"]) == order
        order.append(payload["requested_section"])
        return archived["packets"][order[-1]]
    monkeypatch.setattr("patent_app.deepseek.complete", replay)
    assert generate_sections(json.loads(markush_bundle()), "local-test", "test") == archived["packets"]
    assert order == list(config.SECTION_ORDER)


def test_generation_controls_and_apply(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(storage, "DATA_ROOT", tmp_path)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    project = storage.create_demo_project(tmp_path)
    directory, _ = storage.get_project(project["project_id"], tmp_path)
    app = AppTest.from_file(str(config.ROOT_DIR / "app.py"), default_timeout=60).run()
    run = lambda: next(w for w in app.button if w.label == "Сгенерировать заявку")
    assert run().disabled
    next(w for w in app.checkbox if "Разрешаю передать" in w.label).check().run()
    run().click().run()
    assert app.error and not storage.load_section_draft_state(directory)["sections"]
    monkeypatch.setenv("DEEPSEEK_API_KEY", "local-test")
    monkeypatch.setattr(generation_ui, "generate_sections", lambda *a, **kw: {
        section: {"body_markdown": "Local UI test", "status": "draft", "review_notes": []}
        for section in config.SECTION_ORDER})
    run().click().run()
    assert not app.exception and not storage.load_section_draft_state(directory)["sections"]
    next(w for w in app.button if w.label.startswith("Применить разделы")).click().run()
    assert not app.exception
    assert set(storage.load_section_draft_state(directory)["sections"]) == set(config.SECTION_ORDER)
    assert any(w.value == "Local UI test" for w in app.text_area)


@pytest.mark.parametrize("style,envelope,code", [
    ("chat", {"choices": [{"finish_reason": "length"}]}, "length"),
    ("chat", {"choices": [{"finish_reason": "content_filter"}]}, "content_filter"),
    ("chat", {"choices": [{}]}, None),
    ("responses", {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"}}, "max_output_tokens"),
    ("responses", {"status": "failed", "error": {"code": "server_error"}}, "server_error"),
])
def test_interrupted_section(monkeypatch, style, envelope, code):
    import io
    from unittest.mock import Mock
    from patent_app import deepseek, ui_language

    opener = Mock()
    opener.open.return_value = io.BytesIO(json.dumps(envelope).encode())
    monkeypatch.setattr(deepseek, "build_opener", lambda *args: opener)
    with pytest.raises(deepseek.SectionInterrupted) as caught:
        deepseek.complete("test", "test", "test", {"requested_section": "EXAMPLES"}, style)
    request_body = json.loads(opener.open.call_args.args[0].data)
    token_field = "max_output_tokens" if style == "responses" else "max_tokens"
    assert request_body[token_field] == 100_000
    error = caught.value
    assert error.section == "EXAMPLES"
    assert error.code == code
    for language, section in [("Русский", "Примеры"), ("English", "EXAMPLES")]:
        monkeypatch.setattr(ui_language.st, "session_state", {"ui_language": language})
        assert ui_language.tr(error.section) == section
        assert (ui_language.tr(error.description) == error.description) == (language == "English")


def test_usp1_renderer_cites_disclosed_rows_without_retry(tmp_path, monkeypatch):
    from patent_app import deepseek
    from patent_app.publication import publication_dossier

    project = storage.create_demo_project(tmp_path)
    directory, _ = storage.get_project(project["project_id"], tmp_path)
    original = storage.load_dossier(directory)
    assay = original["assay_results"][0]["assay_id"]
    rules = [{"assay_id": assay, "unit": "nM", "format": "categories", "categories": [
        {"label": "B", "lower": 100, "upper": 1000, "include_lower": True, "include_upper": False}]}]
    public, rules, _ = publication_dossier(directory, original, rules)
    bundle = json.loads(generation_ui.build_prompt_bundle(public, config.SECTION_ORDER, rules))
    dossier = bundle["dossier"]
    facts = dossier["activity_disclosures"]
    assert len(facts) >= 2
    calls = []

    def reply(key, model, system, payload, api_style):
        section = payload["requested_section"]
        calls.append(section)
        examples = section == "EXAMPLES"
        return {"section": section, "dossier_version": dossier["dossier_version"],
                "status": "draft" if examples else "blocked",
                "body_markdown": "{{activity_table}}" if examples else "",
                "evidence": [], "review_notes": [], "handoff": {}}

    monkeypatch.setattr(deepseek, "complete", reply)
    packet = generate_sections(bundle, "local-test", "test")["EXAMPLES"]
    assert calls == list(config.SECTION_ORDER)
    sources = {r["id"]: [s["locator"] for s in r["sources"]] for r in dossier["assay_results"]}
    assert {e["subject_id"]: e["source_locator"] for e in packet["evidence"]} == {
        identifier: sources[identifier] for identifier in facts}
    damaged = {**packet, "evidence": []}
    damaged_dossier = {**dossier, "assay_results": [{**row, "sources": []} for row in dossier["assay_results"]]}
    deepseek.attach_activity_sources(damaged, damaged_dossier)
    with pytest.raises(ValueError, match="Missing evidence"):
        deepseek.validate_packet(damaged, "EXAMPLES", damaged_dossier)
