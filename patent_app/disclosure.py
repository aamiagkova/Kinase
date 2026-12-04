import re
from decimal import Decimal, InvalidOperation
from typing import Any


def _decimal_text(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not number.is_finite():
        return None
    return format(number.normalize(), "f")


def _numeric_pattern(value: Any) -> str | None:
    text = _decimal_text(value)
    if text is None:
        return None
    sign = ""
    if text.startswith("-"):
        sign, text = "-", text[1:]
    elif text.startswith("+"):
        sign, text = r"\+?", text[1:]
    if "." in text:
        integer, fraction = text.split(".", maxsplit=1)
        fraction = fraction.rstrip("0")
        if fraction:
            return sign + re.escape(integer) + r"\." + re.escape(fraction) + r"0*"
        return sign + re.escape(integer) + r"(?:\.0+)?"
    return sign + re.escape(text) + r"(?:\.0+)?"


def _measurement_pattern(
    numeric: str,
    unit: str,
) -> re.Pattern[str]:
    escaped_unit = re.escape(unit.strip())
    escaped_unit = escaped_unit.replace(r"\ ", r"\s+")
    qualifier_pattern = r"(?:<=|>=|<|>|=)?\s*"
    expression = qualifier_pattern + numeric + r"\s*" + escaped_unit
    return re.compile(r"(?<![\w.])" + expression + r"(?!\w)", re.IGNORECASE)


def find_disallowed_exact_values(
    dossier: dict[str, Any],
    section_text: str,
) -> list[str]:
    policy = dossier.get("disclosure_policy", {})
    exact_values_allowed = (
        policy.get("approval_status") == "approved"
        and policy.get("allow_exact_values_in_patent") is True
        and policy.get("activity_representation") in {"numeric", "both"}
    )
    if exact_values_allowed or not section_text:
        return []

    blocked_ids = []
    for result in dossier.get("assay_results", []):
        unit = str(result.get("unit") or "").strip()
        if not unit:
            continue
        numeric_patterns: set[str] = set()
        raw_value = result.get("raw_value")
        if isinstance(raw_value, str) and raw_value.strip():
            raw_match = re.fullmatch(
                r"\s*(<=|>=|<|>|=)?\s*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)"
                r"\s*(?:([A-Za-zµμ/%]+))?\s*",
                raw_value,
            )
            if raw_match and (
                raw_match.group(3) is None
                or raw_match.group(3).casefold() == unit.casefold()
            ):
                pattern = _numeric_pattern(raw_match.group(2))
                if pattern:
                    numeric_patterns.add(pattern)
        value_pattern = _numeric_pattern(result.get("value"))
        if value_pattern:
            numeric_patterns.add(value_pattern)
        upper_pattern = _numeric_pattern(result.get("upper_value"))
        if upper_pattern:
            numeric_patterns.add(upper_pattern)
        if any(
            _measurement_pattern(pattern, unit).search(section_text)
            for pattern in numeric_patterns
        ):
            blocked_ids.append(str(result.get("id", "unidentified")))
    return sorted(set(blocked_ids))


def assay_prose_filter(dossier, configured_assays):
    """Protect known activity measurements quoted in prose, while retaining method conditions."""
    policy = dossier.get("disclosure_policy", {})
    exact_allowed = (policy.get("approval_status") == "approved"
                     and policy.get("allow_exact_values_in_patent") is True
                     and policy.get("activity_representation") in {"numeric", "both"})
    protected = {}
    for result in dossier.get("assay_results", []):
        if exact_allowed and result["assay_id"] not in configured_assays:
            continue
        if not (unit := result.get("unit")):
            continue
        for value in (result.get("value"), result.get("upper_value")):
            if numeric := _numeric_pattern(value):
                protected.setdefault(unit, set()).add(numeric.replace(r"\.", r"[.,]"))
    if not protected:
        return lambda text: text

    measurements = re.compile("|".join(
        _measurement_pattern("(?:" + "|".join(sorted(values)) + ")", unit).pattern
        for unit, values in protected.items()
    ), re.IGNORECASE)
    endpoint = re.compile(
        r"(?i)\b(?:[IEAGL]C\s*50|K[di]|MIC|AUC|activity|potency|inhibition|viability|активност\w*)\b"
    )
    conditions = re.compile(r"(?i)\b(?:substrate|enzyme|buffer|reagent|concentration|концентрац\w*)\b")

    def protect(text):
        def substitute(match):
            prefix = text[max(0, match.start() - 100):match.start()]
            last_endpoint = max((item.start() for item in endpoint.finditer(prefix)), default=-1)
            last_condition = max((item.start() for item in conditions.finditer(prefix)), default=-1)
            return "[activity measurement withheld]" if last_endpoint > last_condition else match[0]

        return measurements.sub(substitute, text)

    return protect
