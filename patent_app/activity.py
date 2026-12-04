"""Derive public assay disclosures without mutating the evidence dossier."""

import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_FLOOR, localcontext

from patent_app.publication import CATEGORY, UNIT, WITHHELD_CATEGORY

MOLAR = {"M": 0, "mM": -3, "uM": -6, "nM": -9, "pM": -12, "fM": -15}
TOKEN = re.compile(r"\{\{activity:([^{}]+)\}\}")
IDENTIFIER = re.compile(r"[A-Za-z0-9_.-]+")
MODES = {"categories", "ranges", "both"}
_PROCEDURE_UNITS = {"s", "min", "h", "d", "%", "1"}
_ASSAY_LANGUAGE = re.compile(
    r"(?i)\b(?:[IEAGL]C\s*50|K[di]|MIC|AUC|Cmax|T1/2|half.life|inhibition|viability|potency|"
    r"response|activity|efficacy|brain/plasma|активност\w*|ингибирован\w*|жизнеспособност\w*)\b"
)
_PROCEDURE_LANGUAGE = re.compile(
    r"(?i)\b(?:stirr\w*|heat\w*|cool\w*|incubat\w*|react\w*|elut\w*|substrate|enzyme|buffer|"
    r"reagent|retention time|sampled|перемеш\w*|нагрев\w*|инкуб\w*|реакц\w*|буфер\w*)\b"
)
_QUANTITY = r"\d+(?:[.,]\d+)?(?:[eE][+−-]?\d+)?"
_REAGENT_ROLE = re.compile(
    r"(?i)\b(?:(?P<enzyme>recombinant|protein|enzyme|белок|белк\w*|фермент\w*)"
    r"|(?P<substrate>substrate|субстрат\w*))\b"
)
_MOLAR_ALIASES = {"М": "M", "мМ": "mM", "мкМ": "uM", "нМ": "nM", "пМ": "pM", "фМ": "fM"}
_SOURCE_CONCENTRATION = re.compile(
    rf"(?<![\w.,+−-])({_QUANTITY})\s*([fpnumµμ]?M|мкМ|[мнпф]?М)(?!\w)"
)
_ENDPOINT_DECLARATION = re.compile(r"(?i)^\s*(?:the\s+)?endpoints?\s+(?:were|are|include[ds]?)\s+")
_TIMED_ENDPOINT = re.compile(rf"(?i)(.+)\s+at\s+({_QUANTITY})\s*(s|min|h|d)")


def number(value):
    try:
        result = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Expected a decimal number.") from None
    if not result.is_finite() or abs(result.adjusted()) > 100:
        raise ValueError("Expected a finite decimal number with exponent within ±100.")
    return result


def unit_name(unit):
    return unit.replace("µ", "u").replace("μ", "u")


def convert(value, source, target):
    source, target = unit_name(source), unit_name(target)
    if source == target:
        return value
    if source not in MOLAR or target not in MOLAR:
        raise ValueError("Incompatible units.")
    with localcontext() as context:
        context.prec = len(value.as_tuple().digits)
        return value.scaleb(MOLAR[source] - MOLAR[target])


def decimal_text(value):
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


@dataclass(frozen=True)
class Interval:
    low: Decimal | None
    high: Decimal | None
    include_low: bool = False
    include_high: bool = False

    def __post_init__(self):
        if self.low is not None and self.high is not None:
            if self.low > self.high or (
                self.low == self.high and not (self.include_low and self.include_high)
            ):
                raise ValueError("Empty or reversed interval.")

    def contains(self, other):
        lower = self.low is None or (
            other.low is not None and (
                other.low > self.low or (
                    other.low == self.low and (self.include_low or not other.include_low)
                )
            )
        )
        upper = self.high is None or (
            other.high is not None and (
                other.high < self.high or (
                    other.high == self.high and (self.include_high or not other.include_high)
                )
            )
        )
        return lower and upper

    def overlaps(self, other):
        for left, right in ((self, other), (other, self)):
            if left.high is not None and right.low is not None:
                if left.high < right.low or (
                    left.high == right.low and not (left.include_high and right.include_low)
                ):
                    return False
        return True

    def render(self, unit):
        if self.low is None:
            return f"x {'≤' if self.include_high else '<'} {decimal_text(self.high)} {unit}"
        if self.high is None:
            return f"x {'≥' if self.include_low else '>'} {decimal_text(self.low)} {unit}"
        start = "[" if self.include_low else "("
        end = "]" if self.include_high else ")"
        return f"{start}{decimal_text(self.low)}, {decimal_text(self.high)}{end} {unit}"


def observation(item, unit):
    value = convert(number(item["value"]), item["unit"], unit)
    qualifier = item.get("qualifier")
    if qualifier == "=":
        return Interval(value, value, True, True)
    if qualifier in {"<", "<="}:
        return Interval(None, value, False, qualifier == "<=")
    if qualifier in {">", ">="}:
        return Interval(value, None, qualifier == ">=", False)
    if qualifier == "interval":
        upper = convert(number(item["upper_value"]), item["unit"], unit)
        return Interval(value, upper, True, True)
    raise ValueError("Unsupported or missing measurement qualifier.")


def _category_band(spec):
    flags = spec["include_lower"], spec["include_upper"]
    if any(type(flag) is not bool for flag in flags):
        raise ValueError("Inclusivity flags must be true or false.")
    low, high = (number(spec[key]) if spec[key] is not None else None for key in ("lower", "upper"))
    if low == high:
        raise ValueError("A disclosure bin needs at least one bound and nonzero width.")
    return Interval(low, high, *flags)


def _category_display(category, band, mode, unit):
    if mode == "categories":
        return category
    bounds = band.render(unit)
    return f"{category} {bounds}" if mode == "both" else bounds


def proposed_activity_settings(dossier):
    """Seed up to three adjacent ranges per assay from its usable numeric observations."""
    units = {assay["id"]: assay.get("unit") for assay in dossier.get("assay_protocols", [])}
    observations = defaultdict(list)
    for row in dossier.get("assay_results", []):
        if row["status"] not in {"reported", "below_quantification"} or row.get("value") is None:
            continue
        assay = row["assay_id"]
        unit = units.get(assay) or row.get("unit")
        if not unit or not UNIT.fullmatch(unit):
            continue
        if row["status"] == "below_quantification" and row.get("qualifier") not in {"<", "<="}:
            continue
        try:
            interval = observation(row, unit)
        except (ValueError, KeyError, AttributeError):
            continue
        units[assay] = unit
        observations[assay].append(interval)

    proposals = {}
    for assay, intervals in observations.items():
        with localcontext() as context:
            context.prec = 240
            anchors = sorted({(band.low + band.high) / 2 if band.low is not None and band.high is not None
                              else band.low if band.low is not None else band.high for band in intervals})
            count = min(len(anchors), 3)
            if count == 1 and all(band.high is not None for band in intervals):
                highest = max(band.high for band in intervals)
                step = Decimal(1).scaleb(highest.adjusted())
                cut = ((highest / step).to_integral_value(rounding=ROUND_FLOOR) + 1) * step
                bands = [Interval(None, cut if cut.adjusted() <= 100 else highest, False, True)]
            elif count == 1 and all(band.low is not None for band in intervals):
                bands = [Interval(min(band.low for band in intervals), None, True)]
            else:
                positions = [len(anchors) * part // count for part in range(1, count)]
                cuts = [(anchors[i - 1] + anchors[i]) / 2 for i in positions] or anchors
                bands = [Interval(low, high, False, high is not None)
                         for low, high in zip([None, *cuts], [*cuts, None], strict=True)]
        proposals[assay] = {
            "assay_id": assay, "unit": units[assay], "format": "both",
            "allow_recorded_categories": True,
            "categories": [
                {"label": label, "lower": decimal_text(band.low) if band.low is not None else None,
                 "upper": decimal_text(band.high) if band.high is not None else None,
                 "include_lower": band.include_low, "include_upper": band.include_high}
                for label, band in zip("ABC", bands)
            ],
        }
    return proposals


def activity_disclosures(dossier, settings):
    display_numbers = {
        item["id"]: item["compound_no"] for item in dossier.get("compound_registry", [])
    } if dossier.get("publication_numbering") else {}
    assays = set()
    identifiers = set()
    disclosures = {}
    rows = []
    for rule in settings:
        assay = rule["assay_id"]
        unit = rule["unit"]
        mode = rule["format"]
        if assay in assays or mode not in MODES or not isinstance(unit, str) or not unit.strip():
            raise ValueError("Each assay needs one rule, a unit and a supported format.")
        if not re.fullmatch(r"[\w%µμ/ .·×^()⁻⁺−+-]+", unit):
            raise ValueError("Unsupported characters in unit.")
        assays.add(assay)
        bins = {}
        for spec in rule["categories"]:
            label = spec["label"]
            if not isinstance(label, str) or not IDENTIFIER.fullmatch(label) or label in bins:
                raise ValueError("Category labels must be unique identifiers.")
            band = _category_band(spec)
            if any(band.overlaps(previous) for previous in bins.values()):
                raise ValueError("Category intervals overlap, including at shared endpoints.")
            bins[label] = band
        source_only = rule.get("source_only") is True and mode == "categories" and not bins
        if not bins and not source_only:
            raise ValueError("Add at least one category.")
        selected = rule.get("selected", list(bins))
        if not source_only and (not selected or set(selected) - bins.keys()):
            raise ValueError("Select one or more defined categories.")
        items = [item for item in dossier.get("assay_results", []) if item["assay_id"] == assay]
        if not items:
            raise ValueError(f"No results for assay {assay}.")
        for item in items:
            result_id = item["id"]
            if not IDENTIFIER.fullmatch(result_id) or result_id in identifiers:
                raise ValueError("Configured assay results need unique, token-safe IDs.")
            identifiers.add(result_id)
            category = None
            status = item["status"]
            if source_only:
                label = item.get("category") or ""
                if status in {"reported", "below_quantification"}:
                    if CATEGORY.fullmatch(label) and label.casefold() != WITHHELD_CATEGORY.casefold():
                        fact = {"assay_id": assay, "compound_id": item["compound_id"], "display": label}
                        if item["compound_id"] in display_numbers:
                            fact["compound_no"] = display_numbers[item["compound_id"]]
                        disclosures[result_id] = fact
                        status = "disclosed"
                    else:
                        status = "no_source_category"
            elif status in {"reported", "below_quantification"} and item.get("value") is not None:
                try:
                    if status == "below_quantification" and item.get("qualifier") not in {"<", "<="}:
                        raise ValueError("Missing quantification bound.")
                    interval = observation(item, unit)
                except (ValueError, KeyError, AttributeError):
                    status = "invalid_measurement"
                else:
                    category = next((label for label, band in bins.items() if band.contains(interval)), None)
                    if category is None:
                        status = "unresolved_interval"
                    elif category not in selected:
                        status = "category_not_selected"
                    elif item.get("category") and item["category"] != category:
                        status = "source_category_conflict"
                    else:
                        disclosures[result_id] = {
                            "assay_id": assay,
                            "compound_id": item["compound_id"],
                            "display": _category_display(category, bins[category], mode, unit),
                        }
                        if item["compound_id"] in display_numbers:
                            disclosures[result_id]["compound_no"] = display_numbers[item["compound_id"]]
                        status = "disclosed"
            elif status == "reported" and rule.get("allow_recorded_categories") and item.get("category") in bins:
                category = item["category"]
                status = "category_not_selected"
                if category in selected:
                    disclosures[result_id] = {
                        "assay_id": assay, "compound_id": item["compound_id"],
                        "display": _category_display(category, bins[category], mode, unit),
                    }
                    if item["compound_id"] in display_numbers:
                        disclosures[result_id]["compound_no"] = display_numbers[item["compound_id"]]
                    status = "disclosed"
            elif status == "reported":
                status = "missing_value"
            rows.append({
                "result_id": result_id, "assay_id": assay, "compound_id": item["compound_id"],
                "source_category": item.get("category"), "derived_category": category,
                "status": status, "display": disclosures.get(result_id, {}).get("display"),
            })
    return disclosures, rows


def dossier_category_settings(dossier):
    """Use source categories and derive letter labels from approved dossier bins."""
    assays = {row["assay_id"] for row in dossier.get("assay_results", [])}
    rules = dossier.get("disclosure_policy", {}).get("category_rules", [])
    settings = [
        {"assay_id": rule["assay_id"], "unit": rule["unit"], "format": "categories",
         "allow_recorded_categories": True,
         "categories": [
             {"label": entry["label"], "lower": entry["lower"], "upper": entry["upper"],
              "include_lower": entry["lower_inclusive"], "include_upper": entry["upper_inclusive"]}
             for entry in rule["bins"]
         ]}
        for rule in rules
        if rule["status"] == "approved" and rule["assay_id"] in assays and rule["bins"]
    ]
    configured = {rule["assay_id"] for rule in settings}
    policy = dossier.get("disclosure_policy", {})
    if policy.get("activity_representation") in {"categories", "both"}:
        for row in dossier.get("assay_results", []):
            assay = row["assay_id"]
            if assay not in configured and row.get("category") and row.get("unit"):
                settings.append({"assay_id": assay, "unit": row["unit"], "format": "categories",
                                 "categories": [], "source_only": True})
                configured.add(assay)
    return settings


def _table_text(headers, rows):
    def line(cells):
        return "| " + " | ".join(str(cell).replace("|", "&#124;").replace("\n", " ") for cell in cells) + " |"

    return "\n".join([line(headers), line(["---"] * len(headers)), *(line(row) for row in rows)])


def activity_table(disclosures, assay_labels=None):
    assay_labels = assay_labels or {}
    rows = []
    for fact in disclosures.values():
        compound = f"Compound {fact['compound_no']}" if "compound_no" in fact else fact["compound_id"]
        assay = fact["assay_id"]
        rows.append((compound, assay_labels.get(assay, assay), fact["display"]))
    return _table_text(["Compound", "Assay", "Disclosure"], rows)


def activity_range_table(settings, assay_labels):
    rows = [(assay_labels.get(rule["assay_id"], rule["assay_id"]), spec["label"],
             _category_band(spec).render(rule["unit"]))
            for rule in settings for spec in rule["categories"]
            if "selected" not in rule or spec["label"] in rule["selected"]]
    return _table_text(["Assay", "Category", "Range"], rows) if rows else ""


def render_activity(text, disclosures, assay_labels=None):
    def substitute(match):
        fact = disclosures.get(match[1])
        if fact is None:
            raise ValueError(f"Unknown or unavailable activity reference: {match[1]}")
        return fact["display"]

    if "{{activity_table}}" in text and not disclosures:
        raise ValueError("No activity disclosures are available for the table.")
    text = re.sub(r"(?m)^\{\{activity_table\}\}[ \t]*$", lambda _: activity_table(disclosures, assay_labels), text)
    if "{{activity_table}}" in text:
        raise ValueError("Put the activity table reference on a line by itself.")
    return TOKEN.sub(substitute, text)


def _quantity_value(text):
    try:
        return number(text.replace(",", "."))
    except ValueError:
        return None


def _documented_method_parameter(prefix, suffix, raw_value, unit, protocols):
    """Recognize a documented endpoint time or a reagent's final concentration."""
    value = _quantity_value(raw_value)
    if value is None:
        return False
    if unit in {"s", "min", "h", "d"} and re.match(r"^\s*(?:[.!?]|$)", suffix):
        clause = re.split(r"(?<=[.!?])\s+", prefix)[-1]
        if _ENDPOINT_DECLARATION.match(clause) and (timing := re.search(r"(?i)\s+at\s+$", clause)):
            described = clause[:timing.start()]

            def endpoint_words(text):
                words = re.findall(r"\w+", text.casefold())
                return " ".join(word for word in words if word not in {"to", "concentration", "ratio"})

            for assay in protocols:
                endpoint = _TIMED_ENDPOINT.fullmatch(assay.get("endpoint") or "")
                if (endpoint and endpoint[3].lower() == unit and _quantity_value(endpoint[2]) == value
                        and endpoint_words(described).endswith(" " + endpoint_words(endpoint[1]))):
                    return True

    if unit_name(unit) not in MOLAR or not re.match(r"(?i)^\s+final\s*\)", suffix):
        return False
    parenthetical = re.search(r"\([^();]*;\s*$", prefix)
    if not parenthetical:
        return False
    subject = re.split(r"[;,.!?)]\s+|\band\s+", prefix[:parenthetical.start()])[-1]
    role = next(reversed(list(_REAGENT_ROLE.finditer(subject))), None)
    if role is None or _ASSAY_LANGUAGE.search(subject):
        return False
    for assay in protocols:
        for paragraph in assay.get("raw_paragraphs", ()):
            source = paragraph["text"]
            for concentration in _SOURCE_CONCENTRATION.finditer(source):
                source_unit = _MOLAR_ALIASES.get(concentration[2], unit_name(concentration[2]))
                if source_unit != unit_name(unit) or _quantity_value(concentration[1]) != value:
                    continue
                source_clause = re.split(r"[,;\n]|(?<=[.!?])\s+", source[:concentration.start()])[-1]
                if _ASSAY_LANGUAGE.search(source_clause):
                    continue
                label = re.search(r"([\w-]+)(?:\s+concentration)?\s*[:=]?\s*$", source_clause)
                if label and (source_role := _REAGENT_ROLE.fullmatch(label[1])) and role.lastgroup == source_role.lastgroup:
                    return True
    return False


def activity_text_issues(text, disclosures, units, *, section=None, protocols=()):
    issues = []
    try:
        render_activity(text, disclosures)
    except ValueError as error:
        issues.append(str(error))
    remaining = TOKEN.sub("", text)
    for line in text.splitlines():
        if "|" in line and TOKEN.search(line):
            issues.append("Use the canonical activity table rather than placing activity references in manual rows.")
            break
    spellings = set(units) | set(MOLAR) | {
        "µM", "μM", "nanomolar", "micromolar", "millimolar", "picomolar",
    }
    alternatives = "|".join(re.escape(unit) for unit in sorted(spellings - {"", "1"}, key=len, reverse=True))
    measurement = rf"({_QUANTITY})\s*(?:[)\]]\s*)?(" + alternatives + r")(?![\w])"
    if "1" in spellings:
        measurement += rf"|({_QUANTITY})[ \t]+(1)(?![\w.])"
    for match in re.finditer(measurement, remaining):
        raw_value, unit = (match[1], match[2]) if match[1] is not None else (match[3], match[4])
        line_start = remaining.rfind("\n", 0, match.start()) + 1
        prefix = remaining[max(line_start, match.start() - 160):match.start()]
        clause = re.split(r"[;\n]|(?<=[.!?])\s+", prefix)[-1]
        assay_at = max((word.start() for word in _ASSAY_LANGUAGE.finditer(clause)), default=-1)
        procedure_at = max((word.start() for word in _PROCEDURE_LANGUAGE.finditer(clause)), default=-1)
        if procedure_at > assay_at or (unit in _PROCEDURE_UNITS and assay_at < 0):
            continue
        if protocols and _documented_method_parameter(prefix, remaining[match.end():match.end() + 16],
                                                      raw_value, unit, protocols):
            continue
        line = remaining.count("\n", 0, line_start) + 1
        location = f"{section}, line {line}" if section else f"Line {line}"
        issues.append(f"Use activity references for numeric assay disclosures instead of typing values or ranges. "
                      f"{location}: {match[0]!r}.")
        break
    if "{{activity:" in remaining:
        issues.append("Malformed activity reference.")
    return issues


def markush_activity_summary(dossier, covered_ids, structures):
    """Summarize local assay evidence for the verified members of a family."""
    from patent_app.markush_compiler import canonical

    registry = {item["id"]: item.get("smiles") for item in dossier.get("compound_registry", [])}
    selected = set(covered_ids)
    covered = set()
    for structure in structures:
        identifier = structure["id"]
        if identifier not in selected or not registry.get(identifier):
            continue
        try:
            if canonical(registry[identifier]) == canonical(structure["smiles"]):
                covered.add(identifier)
        except ValueError:
            continue
    if not covered:
        return []
    results = dossier.get("assay_results", [])
    rows = []
    for assay in dossier.get("assay_protocols", []):
        observations = [result for result in results if result["assay_id"] == assay["id"]
                        and result["compound_id"] in covered and result.get("status") == "reported"]
        reported = {result["compound_id"] for result in observations}
        categories = sorted({result["category"] for result in observations if result.get("category")})
        rows.append({
            "Assay": assay.get("name") or assay["id"], "With reported data": len(reported),
            "Covered structures": len(covered), "Recorded categories": ", ".join(categories),
            "Mixed categories": len(categories) > 1,
        })
    return rows
