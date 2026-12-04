"""Display translations. Widget values and project data retain their original identifiers."""
import json
from pathlib import Path

import streamlit as st

_RU = json.loads(Path(__file__).with_name("ui_ru.json").read_text(encoding="utf-8"))
_EN_GUIDANCE = json.loads(Path(__file__).with_name("guidance_en.json").read_text(encoding="utf-8"))


def tr(label, *values):
    text = label if st.session_state.get("ui_language") == "English" else _RU.get(label, label)
    return text.format(*values) if values else text


def guidance_text(value):
    return _EN_GUIDANCE.get(value, value) if st.session_state.get("ui_language") == "English" else value


def localized_rows(rows, **kwargs):
    if isinstance(rows, list):
        converted = []
        for row in rows:
            if not isinstance(row, dict):
                converted.append(row)
                continue
            item = {}
            for key, value in row.items():
                if isinstance(value, str):
                    if key in ("Основание проверки", "Порядок проверки"):
                        value = guidance_text(value)
                    elif key in ("Coverage", "Status", "kind"):
                        value = tr(value)
                item[guidance_text(tr(key))] = value
            converted.append(item)
        rows = converted
    return st.dataframe(rows, **kwargs)
