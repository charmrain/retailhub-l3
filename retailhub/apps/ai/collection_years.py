"""Collection years are distinct from quantities, dates and offer amounts."""
import re
from collections import Counter

# Match only an explicit season or the two supported stock-age qualifiers.
_YEAR = r"(?<![\w.])(?P<year>20[0-9]{2}|[0-9]{2})"  # English word/number boundary
_CN_YEAR = r"(?<![A-Za-z0-9.])(?P<year>20[0-9]{2}|[0-9]{2})"
_EN_SEASONS = (
    r"AUTUMN(?:\s+AND\s+|\s*/\s*)WINTER|SPRING(?:\s+AND\s+|\s*/\s*)SUMMER|SPRING|SUMMER|AUTUMN|WINTER"
)
_PATTERNS = (
    re.compile(_CN_YEAR + r"(?P<suffix>\s*年?\s*(?P<season>秋冬|春夏|春季|夏季|秋季|冬季))"),
    re.compile(_CN_YEAR + r"(?P<suffix>\s*年\s*(?:及|和)?\s*以前(?:款)?)"),
    re.compile(_YEAR + rf"(?P<suffix>\s+(?P<season>{_EN_SEASONS})\b"
               r"(?=\s*(?:[0-9]|[,;.)]|$)|\s+(?:COLLECTION|BUYOUT|GET)\b))", re.I),
    re.compile(r"(?P<prefix>\bSTYLES\s+FROM\s+)" + _YEAR + r"(?P<suffix>\s+AND\s+EARLIER\b)", re.I),
)
_KINDS = dict(zip(("春季", "夏季", "秋季", "冬季", "秋冬", "春夏"),
                  ("spring", "summer", "autumn", "winter", "autumn winter", "spring summer")))
_QUANTITY_PREFIX = re.compile(r"\b(?:BUY|PURCHASE|GET|RECEIVE|SAVE|SPEND)\s+$|(?:购买|买|购)$", re.I)


def _transform(text, *, display=False):
    years = Counter()
    for index, pattern in enumerate(_PATTERNS):
        def replace(match):
            if _QUANTITY_PREFIX.search(text[:match.start()]):
                return match.group()
            fields = match.groupdict()
            year = ("20" if len(fields["year"]) == 2 else "") + fields["year"]
            season = fields.get("season", "")
            kind = _KINDS.get(season) or (re.sub(r"\s+AND\s+|\s*/\s*", " ", season.upper()).lower() if season else "earlier")
            years[year, kind] += 1
            suffix = fields["suffix"]
            if index == 0 and "年" not in suffix:
                suffix = "年" + suffix.lstrip()
            return (fields.get("prefix") or "") + (year if display else " ") + suffix
        text = pattern.sub(replace, text)
    return text, years


def expand(text):
    return _transform(text, display=True)[0]


def split_numbers(text):
    """Mask only recognized years and count each use, including repeated years in different seasons."""
    return _transform(text)
