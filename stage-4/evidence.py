"""Extract values and verbatim citations using the Stage 1 support rules."""

from collections import defaultdict
from functools import lru_cache
from typing import NamedTuple

import regex as re


PHRASES = {
    "legal_name": ("legal name", "registered name", "registered as", "registered company",
                   "legal entity", "name of record"),
    "hq_city": ("headquartered in", "headquarters in", "head office in", "based in",
                "registered office in", "registered seat in"),
    "ceo": ("chief executive officer", "chief executive", "CEO"),
    "founded_year": ("founded", "founding", "established", "incorporated"),
    "headcount_range": ("employs", "employees", "staff", "people", "headcount", "workforce"),
    "funding_total": ("raised", "funding", "invested", "investment"),
}
FIELDS = tuple(PHRASES)
EXECUTIVE_PHRASES = {
    "cfo": ("chief financial officer", "CFO"),
    "coo": ("chief operating officer", "COO"),
    "cto": ("chief technology officer", "CTO"),
}
TITLES = tuple(EXECUTIVE_PHRASES)
HEADCOUNT_RANGES = ((10, "1-10"), (50, "11-50"), (200, "51-200"), (500, "201-500"),
                    (1000, "501-1000"), (5000, "1001-5000"), (10000, "5001-10000"))
SUFFIXES = (
    "Inc.", "Corp.", "LLC", "LLP", "L.P.", "Ltd", "Limited", "Pty Ltd", "plc", "PLC",
    "GmbH", "AG", "KG", "SE", "AS", "A/S", "ASA", "AB", "Oy", "Oyj", "B.V.", "N.V.",
    "S.A.", "S.A.S.", "S.L.", "S.r.l.", "S.p.A.", "s.r.o.", "a.s.", "K.K.",
)
ALNUM = r"[\p{L}\p{Nd}]"
LEFT = rf"(?<!{ALNUM})"
RIGHT = rf"(?!{ALNUM})"
CAPITALIZED_WORD = r"\p{Lu}\p{Ll}+"
CAPITALIZED = rf"{LEFT}{CAPITALIZED_WORD}{RIGHT}"
UPPERCASE = rf"{LEFT}\p{{Lu}}{{2,}}{RIGHT}"
NAME_WORD = rf"(?:{CAPITALIZED}|{UPPERCASE})"
NUMBER = r"(?:[0-9]{1,3}(?:,[0-9]{3})+|[0-9]+)(?:\.[0-9]+)?"
NUMBER_LEFT = r"(?<![0-9][,.])"
NUMBER_RIGHT = r"(?![,.][0-9])"
NUMBER_TOKEN = re.compile(rf"{LEFT}{NUMBER_LEFT}{NUMBER}{NUMBER_RIGHT}{RIGHT}")
SCALES = {"k": 3, "thousand": 3, "m": 6, "mn": 6, "million": 6, "bn": 9, "billion": 9}
SCALE_WORD = "thousand|million|billion"
AMOUNT = re.compile(
    rf"{LEFT}(?:(?:US\$|\$|USD) ?(?P<prefix_number>{NUMBER}){NUMBER_RIGHT}"
    rf"(?P<prefix_scale>mn|bn|k|m| (?:{SCALE_WORD}))?"
    rf"|{NUMBER_LEFT}(?P<suffix_number>{NUMBER}){NUMBER_RIGHT}"
    rf"(?: (?P<suffix_scale>{SCALE_WORD}))? (?:US )?dollars){RIGHT}",
    re.I,
)
PERSON_RUN = re.compile(rf"{CAPITALIZED}(?: {CAPITALIZED})*")
PLACE_RUN = re.compile(rf"{CAPITALIZED}(?:[ -]{CAPITALIZED})*")
HEADER_LINE = re.compile(rf"{CAPITALIZED_WORD}(?:-{CAPITALIZED_WORD})*: .*")
END_OF_SENTENCE = re.compile(r"""[.!?]["”’)]*(?=\s)""")


def alternatives(words):
    return "|".join(re.escape(word) for word in words)


def whole_words(words):
    return re.compile(rf"{LEFT}(?:{alternatives(words)}){RIGHT}", re.I)


STATEMENT = {field: whole_words(words) for field, words in (PHRASES | EXECUTIVE_PHRASES).items()}
INVESTOR_PHRASES = whole_words(("investor", "investors", "led by", "backed by", "participated"))
ROUND_LEAD = whole_words(("led by", "backed by"))
INVESTOR_SUFFIXES = {"Ventures", "Capital", "Partners", "Fund", "Investments", "Holdings", "Equity"}
NEGATING = whole_words((
    "in talks to", "plans to", "planning to", "wants to", "expects to", "hopes to", "aims to",
    "seeking", "could", "would", "might", "reportedly", "rumoured", "former", "formerly",
    "will become", "not",
))
SENTENCE_SUFFIX = re.compile(
    rf"{LEFT}(?:{alternatives(s for s in SUFFIXES if s.endswith('.'))})$"
)


class Source(NamedTuple):
    url: str
    text: str
    provider: str = "nimble"
    title: str | None = None
    operation: str = "search"
    requested_url: str | None = None


def unknown_fields():
    return {field: {"value": None, "status": "unknown", "citations": []} for field in FIELDS}


def split_sentences(line):
    start = 0
    for punctuation in END_OF_SENTENCE.finditer(line):
        if line[punctuation.start()] == "." and SENTENCE_SUFFIX.search(line, start, punctuation.start() + 1):
            continue
        sentence = line[start:punctuation.end()].strip()
        if sentence:
            yield sentence
        start = punctuation.end()
    remainder = line[start:].strip()
    if remainder:
        yield remainder


def split_page(text):
    lines = text.splitlines()
    if lines and HEADER_LINE.fullmatch(lines[0]):
        first_blank = next((i for i, line in enumerate(lines) if not line.strip()), len(lines))
        return lines[:first_blank], lines[first_blank + 1:]
    return [], lines


def prose_sentences(text):
    _, prose = split_page(text)
    for line in prose:
        yield from split_sentences(" ".join(line.split()))


@lru_cache(maxsize=1024)
def company_patterns(domain):
    name = domain.split(".", 1)[0].replace("-", " ")
    names = rf"{LEFT}(?i:{alternatives((domain, name))}){RIGHT}"
    suffixes = alternatives(sorted(SUFFIXES, key=len))
    legal = re.compile(rf"{names}(?: {NAME_WORD})*?,? (?:{suffixes}){RIGHT}")
    return re.compile(names), legal


def funding_value(amount):
    number = amount["prefix_number"] or amount["suffix_number"]
    scale = (amount["prefix_scale"] or amount["suffix_scale"] or "").strip().lower()
    whole, _, fraction = number.replace(",", "").partition(".")
    numerator = int(whole + fraction) * 10 ** SCALES.get(scale, 0)
    result, remainder = divmod(numerator, 10 ** len(fraction))
    return None if remainder else result


def number_values(sentence, field):
    amounts = list(AMOUNT.finditer(sentence))
    if field == "funding_total":
        return {value for amount in amounts if (value := funding_value(amount)) is not None}
    numbers = (
        number.group() for number in NUMBER_TOKEN.finditer(sentence)
        if not any(number.start() < amount.end() and amount.start() < number.end() for amount in amounts)
    )
    if field == "founded_year":
        digits = (number.replace(",", "") for number in numbers)
        return {int(n) for n in digits if len(n) == 4 and n.isdecimal() and 1800 <= int(n) <= 2099}
    return {headcount_range(int(n.replace(",", ""))) for n in numbers
            if "." not in n and int(n.replace(",", "")) > 0}


def headcount_range(count):
    return next((label for end, label in HEADCOUNT_RANGES if count <= end), "10001+")


def supported_values(domain, excerpt, fields=FIELDS):
    """Return at most one value per field, after considering every match for that field."""
    sentence = " ".join(excerpt.split())
    if not 0 < len(sentence) <= 500 or len(list(split_sentences(sentence))) != 1:
        return {}
    names, legal = company_patterns(domain)
    if not names.search(sentence) or NEGATING.search(sentence):
        return {}
    supported = {}
    for field in fields:
        phrases = STATEMENT[field]
        if not phrases.search(sentence):
            continue
        if field == "legal_name":
            values = {match.group() for match in legal.finditer(sentence, overlapped=True)}
        elif field == "hq_city":
            values = set()
            for phrase in phrases.finditer(sentence):
                start = phrase.end() + 1
                if sentence[phrase.end():start] == " " and (place := PLACE_RUN.match(sentence, start)):
                    values.add(place.group())
        elif field == "ceo" or field in EXECUTIVE_PHRASES:
            masked = phrases.sub("\0", names.sub("\0", sentence))
            values = {match.group() for match in PERSON_RUN.finditer(masked) if match.group().count(" ") in (1, 2)}
        else:
            values = number_values(sentence, field)
        if len(values) == 1:
            supported[field] = values.pop()
    return supported


def investor_names(domain, excerpt):
    """Return all investor names supported by one Appendix A sentence."""
    sentence = " ".join(excerpt.split())
    if not 0 < len(sentence) <= 500 or len(list(split_sentences(sentence))) != 1:
        return set()
    names, _ = company_patterns(domain)
    if not names.search(sentence) or NEGATING.search(sentence) or not INVESTOR_PHRASES.search(sentence):
        return set()
    without_company = names.sub(lambda match: "\0" * len(match.group()), sentence)
    masked = INVESTOR_PHRASES.sub(lambda match: "\0" * len(match.group()), without_company)
    investors = set()
    for match in PERSON_RUN.finditer(masked):
        name = match.group()
        if " " in name and name.rsplit(" ", 1)[1] in INVESTOR_SUFFIXES:
            investors.add(name)
    if AMOUNT.search(sentence):
        for lead in ROUND_LEAD.finditer(without_company):
            start = lead.end() + 1
            if masked[lead.end():start] == " " and (name := PERSON_RUN.match(masked, start)):
                investors.add(name.group())
    return investors


class Evidence:
    def __init__(self, domain):
        self.domain = domain
        self.candidates = {field: defaultdict(list) for field in FIELDS}
        self.pages = set()
        self.claims = set()

    def cite(self, field, value, url, excerpt, provider):
        citation = {"url": url, "excerpt": excerpt, "provider": provider}
        citations = self.candidates[field][value]
        if citation not in citations:
            citations.append(citation)

    def add_page(self, source):
        if not source.url or source in self.pages:
            return
        self.pages.add(source)
        for sentence in prose_sentences(source.text):
            for field, value in supported_values(self.domain, sentence).items():
                self.cite(field, value, source.url, sentence, source.provider)

    def add_claim(self, field, value, source):
        excerpt = " ".join(source.text.split())
        supported = supported_values(self.domain, excerpt)
        if (source.url and field in supported and type(supported[field]) is type(value)
                and supported[field] == value):
            self.cite(field, value, source.url, excerpt, source.provider)
            self.claims.add((field, value, source))
            return True
        return False

    def fields(self):
        fields = unknown_fields()
        for field, candidates in self.candidates.items():
            if candidates:
                value, citations = max(
                    candidates.items(),
                    key=lambda item: (len({citation["url"] for citation in item[1]}), item[0]),
                )
                citations.sort(key=lambda citation: (citation["url"], citation["excerpt"]))
                fields[field] = {"value": value, "status": "known", "citations": citations}
        return fields
