"""Explicit outbound drafting runner. The default input is entirely synthetic."""

import argparse
import json
import os
import re
import ssl
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

import certifi

from patent_app.activity import TOKEN, activity_text_issues, render_activity
from patent_app.config import SECTION_ORDER
from patent_app.docx_export import ASSET_TOKEN
from patent_app.drafting import build_prompt_bundle
from patent_app.disclosure import find_disallowed_exact_values
from patent_app.synthetic_markush import markush_bundle
from patent_app.publication import PUBLIC_NUMBERING, publication_text_issue

ENDPOINT = "https://api.deepseek.com/chat/completions"
SECTION_OUTPUT_TOKENS = 100_000


class InvalidCompletion(ValueError):
    pass


class SectionInterrupted(ValueError):
    reasons = {
        "length": "The response reached a length limit.",
        "max_output_tokens": "The response reached a length limit.",
        "content_filter": "The provider stopped the response during content filtering.",
        "insufficient_system_resource": "The provider had insufficient resources.",
        "tool_calls": "The model requested a tool call.",
    }

    def __init__(self, section, reason):
        self.section = section
        self.code = reason if isinstance(reason, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", reason) else None
        self.description = self.reasons.get(self.code, "The provider returned an unfinished response."
                                            if self.code else "The provider gave no usable stop reason.")
        super().__init__(f"{section}: {self.description}" + (f" ({self.code})" if self.code else ""))


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def complete(key, model, system, payload, api_style="chat"):
    body = {"model": model}
    user_content = json.dumps(payload, ensure_ascii=False)
    url = ENDPOINT
    if api_style == "responses":
        url = "https://api.deepseek.com/responses"
        body.update(instructions=system, input=user_content, reasoning={"effort": "none"},
                    text={"format": {"type": "json_object"}}, store=False, max_output_tokens=SECTION_OUTPUT_TOKENS)
    else:
        body.update(thinking={"type": "disabled"}, response_format={"type": "json_object"},
                    max_tokens=SECTION_OUTPUT_TOKENS, messages=[{"role": "system", "content": system},
                              {"role": "user", "content": user_content}])
    request = Request(
        url, data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        context = ssl.create_default_context(cafile=os.environ.get("SSL_CERT_FILE") or certifi.where())
        opener = build_opener(NoRedirect(), HTTPSHandler(context=context))
        with opener.open(request, timeout=120) as response:
            envelope = json.load(response)
        if api_style == "responses":
            if envelope["status"] != "completed":
                details = envelope.get("incomplete_details") or envelope.get("error")
                reason = details.get("reason") or details.get("code") if isinstance(details, dict) else None
                raise SectionInterrupted(payload["requested_section"], reason or envelope["status"])
            content = "".join(part["text"] for item in envelope["output"]
                              if item["type"] == "message" for part in item["content"]
                              if part["type"] == "output_text")
        else:
            completion = envelope["choices"][0]
            if completion.get("finish_reason") != "stop":
                raise SectionInterrupted(payload["requested_section"], completion.get("finish_reason"))
            content = completion["message"]["content"]
        return json.loads(content)
    except HTTPError as error:
        raise ValueError(f"DeepSeek HTTP {error.code}.") from None
    except URLError as error:
        if isinstance(error.reason, ssl.SSLCertVerificationError):
            raise ValueError("DeepSeek TLS certificate verification failed.") from None
        raise ValueError("DeepSeek network request failed or timed out.") from None
    except (TimeoutError, OSError):
        raise ValueError("DeepSeek network request failed or timed out.") from None
    except (KeyError, IndexError, TypeError, json.JSONDecodeError):
        raise InvalidCompletion("DeepSeek returned a malformed or empty completion.") from None


def validate_packet(packet, section, dossier):
    if not isinstance(packet, dict) or packet.get("section") != section:
        raise ValueError(f"Invalid section packet for {section}.")
    body = packet.get("body_markdown")
    status = packet.get("status")
    if ("dossier_version" not in packet or packet["dossier_version"] != dossier.get("dossier_version")
            or status not in ("draft", "needs_review", "blocked") or not isinstance(body, str)
            or bool(body.strip()) == (status == "blocked")
            or not isinstance(packet.get("handoff"), dict)
            or not isinstance(packet.get("review_notes"), list)
            or not isinstance(packet.get("evidence"), list)):
        raise ValueError(f"Invalid output contract for {section}.")
    privacy_issue = publication_text_issue(body, dossier)
    if privacy_issue:
        raise ValueError(f"{section}: {privacy_issue}")
    records = {
        str(record["id"]): record for collection in dossier.values()
        if isinstance(collection, list) for record in collection
        if isinstance(record, dict) and "id" in record
    }
    cited = set()
    for citation in packet["evidence"]:
        subject = citation.get("subject_id") if isinstance(citation, dict) else None
        if not isinstance(subject, str) or subject not in records:
            raise ValueError(f"Unknown evidence subject in {section}.")
        cited.add(subject)
        sources = records[subject].get("sources", [])
        valid = {s.get("locator") for s in sources if isinstance(s.get("locator"), str)}
        locators = citation.get("source_locator")
        if isinstance(locators, str):
            locators = [locators]
        if not isinstance(locators, list) or not locators or any(
            not isinstance(locator, str) or locator not in valid for locator in locators
        ):
            expected = json.dumps(sorted(valid), ensure_ascii=False)
            raise ValueError(f"Unsupported evidence locator in {section} for {subject}. "
                             f"Use only these exact locators for that record: {expected}.")
    if body.strip() and not packet["evidence"]:
        raise ValueError(f"Missing evidence in {section}.")
    assets = {asset["id"]: asset.get("kind") for asset in dossier.get("structure_assets", [])}
    for kind, asset_id in ASSET_TOKEN.findall(body):
        if kind == "table" or assets.get(asset_id) != kind:
            raise ValueError(f"{section} references an unavailable {kind} asset: {asset_id}.")
    facts = dossier.get("activity_disclosures", {})
    protocols = dossier.get("assay_protocols", [])
    if protocols and not any(item.get("parameters") or item.get("raw_paragraphs") for item in protocols):
        details = re.search(
            r"(?:measurement principle|assay conditions|comparator|calculation method|method of result calculation|specific assay protocols)"
            r"[^.\n]{0,220}\b(?:are|is|were|was)\s+(?:as\s+)?(?:documented|specified|provided|described)\b",
            body, re.IGNORECASE,
        )
        if details:
            raise ValueError(f"{section} asserts assay protocol details absent from the dossier.")
    scope = dossier.get("approved_scope", {})
    candidate = records.get(scope.get("selected_formula_id"), {})
    fixed_domain = any(
        "closed list" in constraint.lower()
        for variable in candidate.get("variable_dictionary", [])
        for constraint in variable.get("constraints", [])
    )
    if section == "DETAILED DESCRIPTION":
        if scope.get("claim_categories") == ["compound"] and not dossier.get("proposed_uses") and re.search(
            r"\bmay\s+be\s+used[^.\n]{0,180}\butilit(?:y|ies)\b", body, re.IGNORECASE
        ):
            raise ValueError("DETAILED DESCRIPTION asserts a use without a supporting record.")
        if not dossier.get("synthetic_routes") and re.search(
            r"\bpreparation[^.\n]{0,100}\b(?:is|are)\s+(?:described|set out|provided)\b",
            body, re.IGNORECASE,
        ):
            raise ValueError("DETAILED DESCRIPTION asserts a preparation without a documented route.")
        if (dossier.get("approved_scope", {}).get("status") == "species_only_approved"
                and re.search(
                    r"\bdirected to[^.\n]{0,160}\b(?:compositions? and methods?|methods? of use)\b",
                    body, re.IGNORECASE,
                )):
            raise ValueError("DETAILED DESCRIPTION extends species-only scope to compositions or methods.")
    if section != "EXAMPLES" and "{{activity_table}}" in body:
        raise ValueError(f"The canonical activity table belongs in EXAMPLES, not {section}.")
    if section == "CLAIMS" and "{{activity" in body:
        raise ValueError("Claims contain activity references.")
    if (section in {"CLAIMS", "SUMMARY"}
            and (scope.get("status") == "species_only_approved"
                 or (scope.get("status") == "approved" and fixed_domain
                     and scope.get("claim_categories") == ["compound"]))
            and re.search(r"\bor\s+(?:(?:a|an|any|the|pharmaceutically acceptable)\s+)*"
                          r"(?:salts?|solvates?|hydrates?|stereoisomers?|tautomers?|prodrugs?)\s+thereof\b",
                          body, re.IGNORECASE)):
        raise ValueError(f"{section} extends the approved species with an unspecified derivative form.")
    if section == "CLAIMS" and dossier.get("approved_scope", {}).get("status") not in {
        "approved", "species_only_approved"
    } and status != "blocked":
        raise ValueError("Claims require approved scope.")
    if "activity_disclosures" in dossier:
        units = {item.get("unit", "") for item in dossier.get("assay_results", [])}
        units.update(dossier.get("activity_display_units", []))
        required = set(TOKEN.findall(body))
        if "{{activity_table}}" in body:
            required.update(facts)
        if required - cited:
            missing = ", ".join(sorted(required - cited))
            raise ValueError(f"An activity reference lacks a source citation in {section}: {missing}.")
        issues = activity_text_issues(body, facts, units, section=section,
                                      protocols=dossier.get("assay_protocols", ()))
        if issues:
            raise ValueError(f"Invalid activity disclosure in {section}. " + " ".join(issues))
    elif "{{activity" in body or find_disallowed_exact_values(dossier, body):
        raise ValueError(f"Invalid activity disclosure in {section}.")


def synthetic_bundle(approved_species=False):
    results = []
    for index, (value, qualifier, status) in enumerate([
        (10, "=", "reported"), (25, "=", "reported"), (10, "<", "reported"),
        (10, ">", "reported"), (20, "<", "reported"), (None, None, "not_reported"),
    ], 1):
        results.append({
            "id": f"R{index}", "compound_id": f"S{index}", "assay_id": "DEMO",
            "value": value, "unit": "nM", "qualifier": qualifier, "status": status,
            "sources": [{"source_id": "FIXTURE", "locator": f"Synthetic fixture row {index}"}],
        })
    dossier = {
        "dossier_version": "synthetic-1", "project_id": "fictional",
        "assay_results": results, "approved_scope": {"status": "pending"},
        "compound_registry": [
            {"id": f"S{i}", "compound_no": i, "sources": results[i - 1]["sources"]}
            for i in range(1, 7)
        ],
        "source_registry": [{"id": "FIXTURE", "name": "Fictional test fixture"}],
        "assay_protocols": [{"id": "DEMO", "name": "Fictional binding assay", "endpoint": "IC50",
                             "unit": "nM", "sources": [{"source_id": "FIXTURE",
                                                         "locator": "Synthetic fixture protocol"}]}],
        "disclosure_policy": {"activity_representation": "categories", "approval_status": "proposed",
                              "allow_exact_values_in_patent": False, "category_rules": []},
    }
    settings = [{"assay_id": "DEMO", "unit": "nM", "format": "both", "categories": [
        {"label": "A", "lower": None, "upper": 10, "include_lower": False, "include_upper": True},
        {"label": "B", "lower": 10, "upper": None, "include_lower": False, "include_upper": False},
    ]}]
    if approved_species:
        dossier["dossier_version"] = "synthetic-species-1"
        dossier["approved_scope"] = {
            "status": "species_only_approved", "approved_species_ids": ["S1", "S2"],
            "selected_formula_id": None,
        }
        for record, name, smiles in zip(dossier["compound_registry"],
                                        ("methyl acetate", "ethyl acetate"), ("COC(C)=O", "CCOC(C)=O")):
            record.update(name=name, smiles=smiles)
        dossier["assay_protocols"][0]["system"] = "Fictional in vitro binding system; no biological target is specified."
    return json.loads(build_prompt_bundle(dossier, SECTION_ORDER, settings))


def model_dossier(dossier):
    """Keep numeric display strings in the controller until rendering."""
    if "activity_disclosures" not in dossier:
        return dossier
    return {
        **dossier,
        "activity_disclosures": {
            result_id: {key: fact[key] for key in ("assay_id", "compound_id")}
            for result_id, fact in dossier["activity_disclosures"].items()
        },
    }


def attach_activity_sources(packet, dossier):
    """Cite the dossier rows used by the local activity renderer."""
    if not isinstance(packet, dict):
        return
    body = packet.get("body_markdown")
    evidence = packet.get("evidence")
    if not isinstance(body, str) or not isinstance(evidence, list):
        return
    facts = dossier.get("activity_disclosures", {})
    references = set(TOKEN.findall(body))
    table = "{{activity_table}}"
    has_table = table in body.splitlines()
    cited = {item["subject_id"] for item in evidence
             if isinstance(item, dict) and isinstance(item.get("subject_id"), str)}
    for result in dossier.get("assay_results", []):
        identifier = result["id"]
        if identifier in cited or identifier not in facts or not (has_table or identifier in references):
            continue
        locators = [source["locator"] for source in result.get("sources", [])
                    if isinstance(source.get("locator"), str) and source["locator"].strip()]
        if locators:
            fragment = "{{activity:" + identifier + "}}" if identifier in references else table
            evidence.append({"fragment": fragment, "subject_id": identifier, "source_locator": locators})
            cited.add(identifier)


def generate_sections(bundle, key, model, api_style="chat", on_section=None):
    prompts = {item["section"]: item["system_prompt"] for item in bundle["sections"]}
    if set(prompts) != set(SECTION_ORDER):
        raise ValueError("The DeepSeek run requires all four section prompts.")
    packets = {}
    dossier_for_model = model_dossier(bundle["dossier"])
    for section in SECTION_ORDER:
        if on_section:
            on_section(section)
        payload = {
            "requested_section": section,
            "dossier": dossier_for_model,
            "section_packets": packets,
        }
        for attempt in range(2):
            try:
                packet = complete(key, model, prompts[section], payload, api_style)
            except InvalidCompletion:
                if attempt:
                    raise
                print(f"{section}: invalid JSON response, retrying once", file=sys.stderr)
                continue
            attach_activity_sources(packet, bundle["dossier"])
            try:
                validate_packet(packet, section, bundle["dossier"])
            except ValueError as error:
                if attempt:
                    raise
                print(f"{section}: validation failed, retrying once", file=sys.stderr)
                payload["validation_feedback"] = str(error)
            else:
                break
        packets[section] = packet
        print(f"{section}: {packet['status']}", file=sys.stderr)
    return packets


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--bundle", type=Path, help="Local prompt bundle to send instead of synthetic data")
    source.add_argument("--synthetic-approved-species", action="store_true",
                        help="Use the fictional scenario with two individually approved structures")
    source.add_argument("--synthetic-markush", action="store_true",
                        help="Use the fictional approved Markush and two-assay scenario")
    parser.add_argument("--api-style", choices=("chat", "responses"), default="chat")
    parser.add_argument("--allow-external-upload", action="store_true", help="Authorize sending the entire supplied bundle")
    parser.add_argument("--output", type=Path, required=True, help="New JSON file for the validated draft packets")
    args = parser.parse_args()
    if args.bundle and not args.allow_external_upload:
        parser.error("Sending a project bundle requires explicit --allow-external-upload.")
    key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not key:
        parser.exit(2, "DEEPSEEK_API_KEY is not configured. No request was sent.\n")
    if args.output.exists():
        parser.error("Choose a new output file.")
    model = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
    try:
        if args.bundle:
            bundle = json.loads(args.bundle.read_text(encoding="utf-8"))
            if bundle["dossier"].get("publication_numbering") != PUBLIC_NUMBERING:
                raise ValueError("Regenerate the project prompt bundle with publication numbering before sending it.")
        elif args.synthetic_markush:
            bundle = json.loads(markush_bundle())
        else:
            bundle = synthetic_bundle(args.synthetic_approved_species)
        packets = generate_sections(bundle, key, model, args.api_style)
        facts = bundle["dossier"].get("activity_disclosures", {})
        rendered = {section: render_activity(packet["body_markdown"], facts)
                    for section, packet in packets.items()}
        with open(args.output, "x", encoding="utf-8", opener=lambda p, f: os.open(p, f, 0o600)) as output:
            json.dump({"model": model, "api_style": args.api_style, "packets": packets, "rendered_sections": rendered},
                      output, indent=2, ensure_ascii=False)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"Drafting stopped: {error}\n")


if __name__ == "__main__":
    main()
