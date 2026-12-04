"""Local credentials and explicit project drafting through the existing API runner."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import subprocess

import streamlit as st

from patent_app.activity import activity_disclosures, render_activity

from patent_app.config import SECTION_ORDER
from patent_app.deepseek import SectionInterrupted, generate_sections
from patent_app.drafting import build_prompt_bundle
from patent_app.storage import DOSSIER_LOCK, load_section_draft_state, save_section_drafts
from patent_app.ui_language import tr


def read_key(source, location, account=""):
    location = location.strip()
    if not location:
        raise ValueError(tr("Specify the credential location."))
    if source == "Environment variable":
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", location):
            raise ValueError(tr("Enter the variable name, not its value."))
        value = os.environ.get(location, "")
    elif source == "macOS Keychain":
        command = ["/usr/bin/security", "find-generic-password", "-s", location]
        if account.strip():
            command += ["-a", account.strip()]
        result = subprocess.run(command + ["-w"], capture_output=True, timeout=30, check=False)
        value = result.stdout.decode() if result.returncode == 0 else ""
    elif source == "Local key file":
        path = Path(location).expanduser()
        if not path.is_absolute() or not path.is_file() or path.stat().st_size > 4096:
            raise ValueError(tr("Choose a small local file using its absolute path."))
        with path.open("rb") as stream:
            value = stream.read(4097).decode()
    else:
        raise ValueError(tr("Unknown credential source."))
    value = value.strip()
    if not value or len(value) > 4096 or not re.fullmatch(r"[A-Za-z0-9._-]+", value):
        raise ValueError(tr("No usable key was found at this location."))
    return value


def render_generation(directory, dossier, settings):
    version = dossier["dossier_version"]
    prefix = f"generate-{directory.name}"
    with st.expander(tr("Generate application draft"), expanded=True):
        sources = ["Environment variable", "Local key file"]
        if platform.system() == "Darwin":
            sources.insert(1, "macOS Keychain")
        source = st.selectbox(tr("API key source"), sources,
                              format_func={s: tr(s) for s in sources}.__getitem__, key=prefix+"-source")
        label, initial = {
            "Environment variable": ("Variable name", "DEEPSEEK_API_KEY"),
            "Local key file": ("Absolute path to a file containing only the key", ""),
            "macOS Keychain": ("Keychain service name", "DeepSeek"),
        }[source]
        location = st.text_input(tr(label), value=initial, key=f"{prefix}-{source}")
        account = st.text_input(tr("Keychain account (optional)"), key=prefix+"-account") if source == "macOS Keychain" else ""
        model = st.text_input(tr("DeepSeek model"), value=os.environ.get("DEEPSEEK_MODEL") or "deepseek-flash",
                              key=prefix+"-model").strip()
        if st.button(tr("Check local key access"), key=prefix+"-check"):
            try:
                read_key(source, location, account)
            except (ValueError, OSError, subprocess.TimeoutExpired):
                st.error(tr("Cannot read the key. Check the source, format and access permissions."))
            else:
                st.success(tr("Key is readable locally. API access has not been tested."))
        consent = st.checkbox(tr("I authorize sending the publication dossier and four prompts to DeepSeek."),
                              key=f"{prefix}-{version}-consent")
        pending = f"{prefix}-{version}-response"
        if st.button(tr("Generate four sections"), disabled=not consent or not model or not location.strip(),
                     key=prefix+"-run"):
            st.session_state.pop(pending, None)
            try:
                key = read_key(source, location, account)
                bundle = json.loads(build_prompt_bundle(dossier, SECTION_ORDER, settings))
                with st.spinner(tr("Generating and checking the draft…")):
                    progress = st.empty()
                    packets = generate_sections(bundle, key, model, on_section=lambda section: progress.caption(tr(section)))
                progress.empty()
                st.session_state[pending] = packets
            except SectionInterrupted as error:
                message = tr("Generation stopped in section “{0}”. {1}", tr(error.section), tr(error.description))
                if error.code:
                    message += " " + tr("Error code: {0}", error.code)
                st.error(message)
            except (ValueError, OSError, KeyError, TypeError, subprocess.TimeoutExpired) as error:
                if isinstance(error, UnicodeError):
                    st.error(tr("Cannot read the key. Check the source, format and access permissions."))
                else:
                    st.error(tr("Generation stopped: {0}", str(error)))
        packets = st.session_state.get(pending)
        if packets:
            facts = activity_disclosures(dossier, settings)[0] if settings else {}
            for section, packet in packets.items():
                st.caption(f"{tr(section)} · {tr(packet['status'])}")
                if packet["body_markdown"]:
                    st.text(render_activity(packet["body_markdown"], facts))
                for note in packet["review_notes"]:
                    st.write(note)
            st.download_button(tr("Download validated draft packets"), json.dumps(
                {"packets": packets}, ensure_ascii=False, indent=2), file_name="generated-sections.json")
            state = load_section_draft_state(directory)
            revision = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:16]
            if st.button(tr("Apply generated sections to editor (replace current text)"),
                         key=f"{prefix}-{version}-{revision}-apply"):
                with DOSSIER_LOCK:
                    if load_section_draft_state(directory) != state:
                        st.warning(tr("Drafts changed. Review the current text before applying."))
                        return
                    drafts = {s: p["body_markdown"] for s, p in packets.items()}
                    save_section_drafts(directory, version, drafts)
                for section, body in drafts.items():
                    st.session_state[f"draft-text-{directory.name}-{section}"] = body
                del st.session_state[pending]
                st.success(tr("Generated sections saved in the project editor."))
