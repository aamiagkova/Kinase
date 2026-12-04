from pathlib import Path

from streamlit.testing.v1 import AppTest

import patent_app.config as config
import patent_app.storage as storage


def test_streamlit_app_renders_demo_project_without_exceptions(
    tmp_path: Path,
    monkeypatch,
):
    monkeypatch.setattr(config, "DATA_ROOT", tmp_path)
    monkeypatch.setattr(storage, "DATA_ROOT", tmp_path)
    storage.create_demo_project(tmp_path)

    app = AppTest.from_file(str(config.ROOT_DIR / "app.py"), default_timeout=60).run()

    assert [tab.label for tab in app.tabs] == ["Обзор", "Источники", "Формула Маркуша", "Черновик и экспорт"]
    app = app.selectbox(key="ui_language").set_value("English").run()
    assert not app.exception
    assert not any(
        "Record a human scope decision" in item.value for item in app.markdown
    )
    assert [tab.label for tab in app.tabs] == [
        "Overview",
        "Sources",
        "Markush",
        "Draft & export",
    ]
    scope_button = next(
        button for button in app.button if button.label == "Run USP1 scope verification"
    )
    app = scope_button.click().run()
    assert not app.exception
    assert any("66 total structures" in item.value for item in app.success)

    discovery_button = next(
        button
        for button in app.button
        if button.label == "Generate Formula (I)"
    )
    app = discovery_button.click().run()
    assert not app.exception
    assert not app.error
    assert any("Formula (I) is ready to review" in item.value for item in app.success)
    assert any(item.value == "#### Formula (I)" for item in app.markdown)
    assert any("X⁷ · Ring atom" in item.value for item in app.markdown)
    assert any("A · Ring system" in item.value for item in app.markdown)
    metrics = {metric.label: metric.value for metric in app.metric}
    assert metrics["Source coverage"] == "15/15"
    assert metrics["Allowed combinations"] == "15"
    assert metrics["Unobserved combinations"] == "0"

    assert not any(option.label == "Restrict to observed combinations" for option in app.checkbox)
    mode = next(option for option in app.radio if option.label == "Generation mode")
    app = mode.set_value("Combinatorial Markush").run()
    assert not app.exception
    assert not app.error
    approval = next(button for button in app.button if button.label == "Approve and use in patent")
    assert approval.disabled
    assert int(next(metric.value for metric in app.metric if metric.label == "Unobserved combinations")) > 0

    mode = next(option for option in app.radio if option.label == "Generation mode")
    app = mode.set_value("Exact Markush").run()
    approval = next(button for button in app.button if button.label == "Approve and use in patent")
    app = approval.click().run()
    assert not app.exception
    assert not app.error
    assert any("Formula approved and saved" in item.value for item in app.success)
    assert any(expander.label == "Approved Formula (I)" for expander in app.expander)
