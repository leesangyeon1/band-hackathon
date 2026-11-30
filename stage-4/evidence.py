"""Interpret provider excerpts according to the Stage 1 evidence rules."""

import re
from decimal import Decimal, localcontext


STATEMENTS = {
    "legal_name": ("legal name", "registered name", "registered as", "registered company",
                   "legal entity", "name of record"),
    "hq_city": ("headquartered in", "headquarters in", "head office in", "based in",
                "registered office in", "registered seat in"),
    "ceo": ("chief executive officer", "chief executive", "CEO"),
    "founded_year": ("founded", "founding", "established", "incorporated"),
    "headcount_range": ("employs", "employees", "staff", "people", "headcount", "workforce"),
    "funding_total": ("raised", "funding", "invested", "investment"),
}
FIELD_NAMES = tuple(STATEMENTS)
EXECUTIVE_TITLES = {
    "cfo": ("chief financial officer", "CFO"),
    "coo": ("chief operating officer", "COO"),
    "cto": ("chief technology officer", "CTO"),
}
STATEMENTS.update(EXECUTIVE_TITLES)
STATEMENTS["investors"] = ("investor", "investors", "led by", "backed by", "participated")
INVESTOR_ENDINGS = {"Ventures", "Capital", "Partners", "Fund", "Investments", "Holdings", "Equity"}
NEGATIONS = ("in talks to", "plans to", "planning to", "wants to", "expects to",
             "hopes to", "aims to", "seeking", "could", "would", "might", "reportedly",
             "rumoured", "former", "formerly", "will become", "not")
LEGAL_SUFFIXES = (
    "Inc.", "Corp.", "LLC", "LLP", "L.P.", "Ltd", "Limited", "Pty Ltd", "plc", "PLC",
    "GmbH", "AG", "KG", "SE", "AS", "A/S", "ASA", "AB", "Oy", "Oyj", "B.V.", "N.V.",
    "S.A.", "S.A.S.", "S.L.", "S.r.l.", "S.p.A.", "s.r.o.", "a.s.", "K.K.",
)
HEADCOUNT = ((10, "1-10"), (50, "11-50"), (200, "51-200"), (500, "201-500"),
             (1000, "501-1000"), (5000, "1001-5000"), (10000, "5001-10000"))
SCALES = {
    "": 1, "k": 1000, "thousand": 1000, "m": 1000000, "mn": 1000000,
    "million": 1000000, "bn": 1000000000, "billion": 1000000000,
}
ALNUM = r"[^\W_]"
NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
WORD = re.compile(ALNUM + "+")
NUMBER_PATTERN = re.compile(
    rf"(?<!{ALNUM})(?<!\d[,.]){NUMBER}(?!{ALNUM}|[,.]\d)"
)
AMOUNT = re.compile(
    rf"(?<!{ALNUM})(?<!\d[,.])(?:"
    rf"(?:US\$|USD|\$) ?(?P<prefixed>{NUMBER})"
    rf"(?P<prefix_scale>mn|bn|k|m| thousand| million| billion)?"
    rf"|(?P<suffixed>{NUMBER})(?P<suffix_scale> thousand| million| billion)?"
    rf" (?:US )?dollars)(?!{ALNUM}|[,.]\d)",
    re.IGNORECASE,
)
SENTENCE_END = re.compile(r'[.!?]["”’)]*(?=\s)')


def _alternatives(values) -> str:
    return "|".join(re.escape(value) for value in sorted(values, key=len, reverse=True))


def _whole_phrase(values) -> re.Pattern:
    return re.compile(rf"(?<!{ALNUM})(?:{_alternatives(values)})(?!{ALNUM})", re.IGNORECASE)


STATEMENT_PATTERNS = {field: _whole_phrase(phrases) for field, phrases in STATEMENTS.items()}
FUNDING_LEADS = _whole_phrase(("led by", "backed by"))
NEGATION_PATTERN = _whole_phrase(NEGATIONS)
SUFFIX_AT_DOT = re.compile(
    rf"(?<!{ALNUM})(?:{_alternatives(s for s in LEGAL_SUFFIXES if s.endswith('.'))})\Z"
)
SUFFIX_AFTER_NAME = re.compile(
    rf",? (?:{'|'.join(re.escape(s) for s in sorted(LEGAL_SUFFIXES, key=len))})(?!{ALNUM})"
)


def empty_fields() -> dict:
    return {field: {"value": None, "status": "unknown", "citations": []} for field in FIELD_NAMES}


def _capital(word: str) -> bool:
    return len(word) > 1 and word.isalpha() and word[0].isupper() and word[1:].islower()


def _uppercase(word: str) -> bool:
    return len(word) > 1 and word.isalpha() and all(letter.isupper() for letter in word)


def _sentences(line: str):
    start = 0
    for mark in SENTENCE_END.finditer(line):
        if line[mark.start()] == "." and SUFFIX_AT_DOT.search(line[:mark.start() + 1]):
            continue
        sentence = line[start:mark.end()].strip()
        if sentence:
            yield sentence
        start = mark.end()
    if remainder := line[start:].strip():
        yield remainder


def _is_header(line: str) -> bool:
    key, separator, _ = line.partition(": ")
    return bool(separator and all(_capital(part) for part in key.split("-")))


def _prose(text: str) -> list[str]:
    lines = text.splitlines()
    if not lines or not _is_header(lines[0]):
        return lines
    first_empty = next((index for index, line in enumerate(lines) if not line.strip()), len(lines))
    return lines[first_empty + 1:]


def _company_pattern(domain: str) -> re.Pattern:
    name = domain.split(".", 1)[0].replace("-", " ")
    return _whole_phrase((domain, name))


def _legal_names(sentence: str, companies: re.Pattern):
    for company in companies.finditer(sentence):
        position = company.end()
        while position < len(sentence):
            suffix = SUFFIX_AFTER_NAME.match(sentence, position)
            if suffix:
                yield sentence[company.start():suffix.end()]
                break
            if sentence[position] != " ":
                break
            word = WORD.match(sentence, position + 1)
            if not word or not (_capital(word.group()) or _uppercase(word.group())):
                break
            position = word.end()


def _cities(sentence: str, places):
    for phrase in places:
        start = phrase.end() + 1
        if sentence[phrase.end():start] != " ":
            continue
        end = start
        word = WORD.match(sentence, start)
        while word and _capital(word.group()):
            end = word.end()
            if sentence[end:end + 1] not in (" ", "-"):
                break
            word = WORD.match(sentence, end + 1)
        if end > start:
            yield sentence[start:end]


def _capital_runs(text: str):
    run = []
    end = 0
    for word in WORD.finditer(text):
        capital = _capital(word.group())
        if not capital or text[end:word.start()] != " ":
            if run:
                yield tuple(run)
            run.clear()
        if capital:
            run.append(word)
        end = word.end()
    if run:
        yield tuple(run)


def _mask(pattern, text):
    return pattern.sub(lambda match: "\x00" * (match.end() - match.start()), text)


def _people(sentence: str, companies: re.Pattern, field: str):
    text = _mask(STATEMENT_PATTERNS[field], _mask(companies, sentence))
    for run in _capital_runs(text):
        if 2 <= len(run) <= 3:
            yield sentence[run[0].start():run[-1].end()]


def _investor_names(sentence, companies):
    leads = {
        phrase.end() + 1 for phrase in FUNDING_LEADS.finditer(sentence)
        if sentence[phrase.end():phrase.end() + 1] == " "
    } if AMOUNT.search(sentence) else set()
    text = _mask(STATEMENT_PATTERNS["investors"], _mask(companies, sentence))
    for run in _capital_runs(text):
        if run[0].start() in leads or (len(run) >= 2 and run[-1].group() in INVESTOR_ENDINGS):
            yield sentence[run[0].start():run[-1].end()]


def _amounts(amounts):
    for match in amounts:
        raw = match["prefixed"] or match["suffixed"]
        scale = (match["prefix_scale"] or match["suffix_scale"] or "").strip().lower()
        with localcontext() as context:
            context.prec = len(raw) + 10
            dollars = Decimal(raw.replace(",", "")) * SCALES[scale]
            if dollars == dollars.to_integral_value():
                yield int(dollars)


def _non_monetary_numbers(sentence: str, amounts):
    for match in NUMBER_PATTERN.finditer(sentence):
        if any(amount.start() <= match.start() < amount.end() for amount in amounts):
            continue
        digits = match.group().replace(",", "")
        if "." not in digits:
            yield digits


def _bucket(count: int) -> str:
    return next((label for upper, label in HEADCOUNT if count <= upper), "10001+")


def _values(field: str, sentence: str, companies: re.Pattern, statements):
    if field == "legal_name":
        return _legal_names(sentence, companies)
    if field == "hq_city":
        return _cities(sentence, statements)
    if field == "ceo" or field in EXECUTIVE_TITLES:
        return _people(sentence, companies, field)
    amounts = tuple(AMOUNT.finditer(sentence))
    if field == "funding_total":
        return _amounts(amounts)
    numbers = _non_monetary_numbers(sentence, amounts)
    if field == "founded_year":
        return (int(digits) for digits in numbers if len(digits) == 4 and 1800 <= int(digits) <= 2099)
    return (_bucket(int(digits)) for digits in numbers if int(digits) > 0)


def _support(companies: re.Pattern, field: str, sentence: str):
    statements = tuple(STATEMENT_PATTERNS[field].finditer(sentence))
    if not statements:
        return None
    if field == "investors":
        values = set(_investor_names(sentence, companies))
    else:
        values = set(_values(field, sentence, companies, statements))
    return next(iter(values)) if len(values) == 1 else None


def _eligible(companies: re.Pattern, sentence: str) -> bool:
    return (
        1 <= len(sentence) <= 500
        and bool(companies.search(sentence))
        and not NEGATION_PATTERN.search(sentence)
    )


def supported_value(domain: str, field: str, excerpt: str) -> str | int | None:
    """Return the single supported value from a research citation, if any."""
    sentence = " ".join(excerpt.split())
    companies = _company_pattern(domain)
    if (
        field in STATEMENTS
        and _eligible(companies, sentence)
        and len(tuple(_sentences(sentence))) == 1
    ):
        return _support(companies, field, sentence)
    return None


def supports(domain, field, excerpt, value):
    """Check a supplied candidate value, including one of several investor names."""
    if field != "investors":
        supported = supported_value(domain, field, excerpt)
        return supported is not None and type(supported) is type(value) and supported == value
    sentence = " ".join(excerpt.split())
    companies = _company_pattern(domain)
    return (
        _eligible(companies, sentence)
        and len(tuple(_sentences(sentence))) == 1
        and bool(STATEMENT_PATTERNS[field].search(sentence))
        and value in _investor_names(sentence, companies)
    )


def page_evidence(domain: str, text: str):
    """Yield field, value and excerpt tuples from statements in provider prose."""
    companies = _company_pattern(domain)
    for line in _prose(text):
        for sentence in _sentences(line):
            excerpt = " ".join(sentence.split())
            if not _eligible(companies, excerpt):
                continue
            for field in STATEMENTS:
                if field == "investors":
                    if STATEMENT_PATTERNS[field].search(excerpt):
                        for name in dict.fromkeys(_investor_names(excerpt, companies)):
                            yield field, name, excerpt
                    continue
                value = _support(companies, field, excerpt)
                if value is not None:
                    yield field, value, excerpt
