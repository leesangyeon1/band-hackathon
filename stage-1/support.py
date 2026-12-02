"""The Stage 1 Appendix A support and citation rules."""

from collections import defaultdict
from decimal import Decimal, localcontext

import regex as re


PHRASES = {
    "legal_name": ("legal name", "registered name", "registered as", "registered company", "legal entity", "name of record"),
    "hq_city": ("headquartered in", "headquarters in", "head office in", "based in", "registered office in", "registered seat in"),
    "ceo": ("chief executive officer", "chief executive", "CEO"),
    "founded_year": ("founded", "founding", "established", "incorporated"),
    "headcount_range": ("employs", "employees", "staff", "people", "headcount", "workforce"),
    "funding_total": ("raised", "funding", "invested", "investment"),
}
FIELDS = tuple(PHRASES)
NEGATIONS = (
    "in talks to", "plans to", "planning to", "wants to", "expects to", "hopes to",
    "aims to", "seeking", "could", "would", "might", "reportedly", "rumoured",
    "former", "formerly", "will become", "not",
)
SUFFIXES = (
    "Inc.", "Corp.", "LLC", "LLP", "L.P.", "Ltd", "Limited", "Pty Ltd", "plc",
    "PLC", "GmbH", "AG", "KG", "SE", "AS", "A/S", "ASA", "AB", "Oy", "Oyj",
    "B.V.", "N.V.", "S.A.", "S.A.S.", "S.L.", "S.r.l.", "S.p.A.", "s.r.o.",
    "a.s.", "K.K.",
)
HEADCOUNTS = (
    (10, "1-10"), (50, "11-50"), (200, "51-200"), (500, "201-500"),
    (1000, "501-1000"), (5000, "1001-5000"), (10000, "5001-10000"),
)
SCALES = {
    "k": 1_000, "thousand": 1_000, "m": 1_000_000, "mn": 1_000_000,
    "million": 1_000_000, "bn": 1_000_000_000, "billion": 1_000_000_000,
}

LEFT = r"(?<![\p{L}\p{Nd}])"
RIGHT = r"(?![\p{L}\p{Nd}])"
CAPITALIZED = r"\p{Lu}\p{Ll}+"
UPPERCASE = r"\p{Lu}{2,}"
NUMBER = r"(?:\p{Nd}{1,3}(?:,\p{Nd}{3})+|\p{Nd}+)(?:\.\p{Nd}+)?"
NUMBER_LEFT = LEFT + r"(?<!\p{Nd}[.,])"
NUMBER_RIGHT = RIGHT + r"(?![.,]\p{Nd})"
NUMBER_END = r"(?![\p{Nd}]|[.,]\p{Nd})"
NUMBER_PATTERN = re.compile(NUMBER_LEFT + NUMBER + NUMBER_RIGHT)
AMOUNT_PATTERN = re.compile(
    rf"{LEFT}(?:"
    rf"(?:US\$|USD|\$) ?(?P<prefixed>{NUMBER}){NUMBER_END}"
    rf"(?:(?P<short>mn|bn|k|m)| (?P<long>thousand|million|billion))?"
    rf"|(?<!\p{{Nd}}[.,])(?P<spelled>{NUMBER}){NUMBER_END}"
    rf"(?: (?P<scale>thousand|million|billion))? (?:US )?dollars"
    rf"){RIGHT}(?![.,]\p{{Nd}})",
    re.IGNORECASE,
)
SENTENCE_END = re.compile(r"""(?P<mark>[.!?])["”’)]+(?=\s)|(?P<bare>[.!?])(?=\s)""")
HEADER_LINE = re.compile(rf"^{CAPITALIZED}(?:-{CAPITALIZED})*: ")
SPACE = re.compile(r"\s+")
CEO_NAME = re.compile(rf"{LEFT}{CAPITALIZED}(?: {CAPITALIZED})*{RIGHT}")
CITY_NAME = re.compile(rf"{LEFT}{CAPITALIZED}(?:[ -]{CAPITALIZED})*{RIGHT}")


def alternatives(values):
    return "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))


def whole_words(values):
    return rf"{LEFT}(?i:{alternatives(values)}){RIGHT}"


STATEMENTS = {field: re.compile(whole_words(phrases)) for field, phrases in PHRASES.items()}
NEGATED = re.compile(whole_words(NEGATIONS))
ABBREVIATION_END = re.compile(rf"{LEFT}(?:{alternatives(s for s in SUFFIXES if s.endswith('.'))})$")


def squeeze(text):
    return SPACE.sub(" ", text).strip()


def prose(text):
    lines = text.splitlines()
    if lines and HEADER_LINE.match(lines[0]):
        for index, line in enumerate(lines):
            if not line.strip():
                return lines[index + 1:]
        return []
    return lines


def sentences(line):
    start = 0
    for boundary in SENTENCE_END.finditer(line):
        punctuation = boundary.group("mark") or boundary.group("bare")
        if punctuation == "." and ABBREVIATION_END.search(line, start, boundary.start() + 1):
            continue
        sentence = line[start:boundary.end()].strip()
        if sentence:
            yield sentence
        start = boundary.end()
    remaining = line[start:].strip()
    if remaining:
        yield remaining


def headcount(number):
    return next((label for maximum, label in HEADCOUNTS if number <= maximum), "10001+")


def amounts(excerpt):
    for match in AMOUNT_PATTERN.finditer(excerpt):
        number = match["prefixed"] or match["spelled"]
        scale = match["short"] or match["long"] or match["scale"]
        with localcontext() as context:
            context.prec = len(number) + 10
            dollars = Decimal(number.replace(",", "")) * SCALES.get((scale or "").lower(), 1)
            yield match.span(), int(dollars) if dollars == dollars.to_integral_value() else None


def plain_integers(excerpt, taken):
    for match in NUMBER_PATTERN.finditer(excerpt):
        start, end = match.span()
        if any(start < right and left < end for left, right in taken):
            continue
        if "." not in match[0]:
            yield match[0], int(match[0].replace(",", ""))


def unknown_fields():
    return {field: {"value": None, "status": "unknown", "citations": []} for field in FIELDS}


class Support:
    def __init__(self, domain):
        company = domain.split(".")[0].replace("-", " ")
        self.company = re.compile(whole_words((domain, company)))
        self.legal_name = re.compile(
            self.company.pattern
            + rf"(?: (?:{CAPITALIZED}|{UPPERCASE}))*?,? (?:{alternatives(SUFFIXES)}){RIGHT}"
        )
        self.ceo_boundaries = re.compile(whole_words((company, *PHRASES["ceo"])))

    def statements(self, excerpt):
        if not excerpt or len(excerpt) > 500 or not self.company.search(excerpt) or NEGATED.search(excerpt):
            return {}
        if sum(1 for _ in sentences(excerpt)) != 1:
            return {}

        stated = {field for field, pattern in STATEMENTS.items() if pattern.search(excerpt)}
        values = {}

        if "legal_name" in stated:
            values["legal_name"] = {m[0] for m in self.legal_name.finditer(excerpt, overlapped=True)}
        if "hq_city" in stated:
            cities = set()
            for phrase in STATEMENTS["hq_city"].finditer(excerpt):
                if excerpt[phrase.end():phrase.end() + 1] == " ":
                    city = CITY_NAME.match(excerpt, phrase.end() + 1)
                    if city:
                        cities.add(city[0])
            values["hq_city"] = cities
        if "ceo" in stated:
            names = self.ceo_boundaries.sub("|", excerpt)
            values["ceo"] = {m[0] for m in CEO_NAME.finditer(names) if m[0].count(" ") in (1, 2)}
        if stated.intersection(("founded_year", "headcount_range", "funding_total")):
            found_amounts = list(amounts(excerpt))
            numbers = list(plain_integers(excerpt, [span for span, _ in found_amounts]))
            if "founded_year" in stated:
                values["founded_year"] = {
                    number for text, number in numbers if len(text) == 4 and 1800 <= number <= 2099
                }
            if "headcount_range" in stated:
                values["headcount_range"] = {headcount(number) for _, number in numbers if number >= 1}
            if "funding_total" in stated:
                values["funding_total"] = {number for _, number in found_amounts if number is not None}

        return {field: next(iter(found)) for field, found in values.items() if len(found) == 1}


class Evidence:
    def __init__(self, domain):
        self.support = Support(domain)
        self.citations = {field: defaultdict(list) for field in FIELDS}

    def add(self, field, value, citation):
        existing = self.citations[field][value]
        if citation not in existing:
            existing.append(citation)

    def page(self, url, text, provider):
        if not url or not isinstance(text, str):
            return
        for line in prose(text):
            for sentence in sentences(line):
                excerpt = squeeze(sentence)
                for field, value in self.support.statements(excerpt).items():
                    self.add(field, value, {"url": url, "excerpt": excerpt, "provider": provider})

    def claim(self, field, value, url, excerpt, provider):
        if field not in self.citations or not isinstance(url, str) or not url or not isinstance(excerpt, str):
            return
        excerpt = squeeze(excerpt)
        supported = self.support.statements(excerpt).get(field)
        if supported is not None and type(value) is type(supported) and value == supported:
            self.add(field, value, {"url": url, "excerpt": excerpt, "provider": provider})

    def missing(self):
        return [field for field, options in self.citations.items() if not options]

    def fields(self):
        fields = unknown_fields()
        for field, options in self.citations.items():
            if options:
                value = max(options, key=lambda key: len({item["url"] for item in options[key]}))
                fields[field] = {"value": value, "status": "known", "citations": options[value]}
        return fields
