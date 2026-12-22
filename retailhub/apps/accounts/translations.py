"""Chinese for Retail's pages without GNU gettext (system design 9).

Texts are written in English: in templates with {% translate %} / {% blocktranslate %}, in Python with
gettext as `_`, in page scripts with gettext() (Django's JavaScript catalog). Their Chinese lives in
locale/zh_Hans/LC_MESSAGES: django.po (pages and Python) and djangojs.po (scripts). `compile_po` turns a
.po into the .mo Django reads, as msgfmt does, so neither the server nor a developer needs gettext;
`source_texts` finds every translatable text in the code, so a test can name the ones without Chinese.
"""

import ast
import re
import struct
from pathlib import Path

from django.conf import settings

LOCALE_DIR = Path(settings.BASE_DIR) / "locale" / "zh_Hans" / "LC_MESSAGES"
DOMAINS = ("django", "djangojs")


# ---------- .po and .mo ----------

def read_po(path):
    """[(context, msgid, plural, [msgstr, ...], fuzzy)] in file order, the header ("") included."""
    entries, current, field, fuzzy = [], None, None, False

    def finish():
        nonlocal current
        if current is not None:
            entries.append((current.get("msgctxt"), current.get("msgid", ""), current.get("msgid_plural"),
                            [current[key] for key in sorted(k for k in current if k.startswith("msgstr"))], current.get("fuzzy")))
        current = None

    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if line.startswith("#,"):
            fuzzy = "fuzzy" in line
            continue
        if not line or line.startswith("#"):
            if not line:
                finish()
            continue
        if line.startswith('"'):
            current[field] += _unquote(line)
            continue
        keyword, _, rest = line.partition(" ")
        if keyword in ("msgctxt", "msgid") and current is not None and ("msgstr" in current or any(k.startswith("msgstr[") for k in current)):
            finish()
        if current is None:
            current, fuzzy_now = {}, fuzzy
            current["fuzzy"] = fuzzy_now
            fuzzy = False
        field = keyword
        current[field] = _unquote(rest)
    finish()
    return entries


def _unquote(text):
    return ast.literal_eval(text.strip())


def compile_po(path):
    """The .mo bytes for a .po (fuzzy and untranslated entries left out, as msgfmt does)."""
    messages = {}
    for context, msgid, plural, strings, fuzzy in read_po(path):
        if fuzzy and msgid or not any(strings):
            continue
        key = msgid if plural is None else f"{msgid}\0{plural}"
        if context is not None:
            key = f"{context}\x04{key}"
        messages[key] = "\0".join(strings)
    keys = sorted(messages, key=lambda key: key.encode("utf-8"))
    ids = b"".join(key.encode("utf-8") + b"\0" for key in keys)
    strs = b"".join(messages[key].encode("utf-8") + b"\0" for key in keys)
    count = len(keys)
    key_start = 7 * 4 + count * 16
    value_start = key_start + len(ids)
    offsets, key_offset, value_offset = [], 0, 0
    for key in keys:
        encoded_key, encoded_value = key.encode("utf-8"), messages[key].encode("utf-8")
        offsets.append((len(encoded_key), key_start + key_offset, len(encoded_value), value_start + value_offset))
        key_offset += len(encoded_key) + 1
        value_offset += len(encoded_value) + 1
    header = struct.pack("Iiiiiii", 0x950412DE, 0, count, 7 * 4, 7 * 4 + count * 8, 0, 0)
    table = b"".join(struct.pack("ii", length, offset) for length, offset, _, _ in offsets)
    table += b"".join(struct.pack("ii", length, offset) for _, _, length, offset in offsets)
    return header + table + ids + strs


def po_path(domain):
    return LOCALE_DIR / f"{domain}.po"


def translated(domain):
    """{msgid: Chinese} for one domain."""
    return {msgid: strings[0] for _, msgid, _, strings, fuzzy in read_po(po_path(domain)) if msgid and strings and strings[0] and not fuzzy}


# ---------- Finding the texts ----------

_TRANSLATE_TAG = re.compile(r"""\{%\s*(?:translate|trans)\s+("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""")
_TEMPLATE_UNDERSCORE = re.compile(r"""_\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*\)""")
_BLOCK = re.compile(r"\{%\s*blocktranslate(?P<options>[^%]*)%\}(?P<body>.*?)\{%\s*endblocktranslate\s*%\}", re.S)
_BLOCK_VARIABLE = re.compile(r"\{\{\s*(\w+)\s*\}\}")
_PYTHON_CALL = re.compile(r"""\b(?:_|gettext|gettext_lazy|pgettext_lazy|ngettext)\(\s*((?:"(?:[^"\\]|\\.)*"\s*)+)[,)]""")
_JS_CALL = re.compile(r"""\b(?:gettext|t)\(\s*("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\s*\)""")  # t = gettext in the scripts


def _literal(text):
    return ast.literal_eval(text)


def block_msgid(options, body):
    """The msgid Django builds for a {% blocktranslate %} block."""
    body = body.replace("%", "%%")
    body = _BLOCK_VARIABLE.sub(lambda match: f"%({match.group(1)})s", body)
    if "trimmed" in options.split():
        body = " ".join(line.strip() for line in body.splitlines() if line.strip())
    return body


def template_texts(text):
    found = [_literal(match.group(1)) for match in _TRANSLATE_TAG.finditer(text)]
    found += [_literal(match.group(1)) for match in _TEMPLATE_UNDERSCORE.finditer(text)]
    found += [block_msgid(match.group("options"), match.group("body")) for match in _BLOCK.finditer(text)]
    return found


def python_texts(text):
    texts = []
    for match in _PYTHON_CALL.finditer(text):
        texts.append("".join(_literal(part) for part in re.findall(r'"(?:[^"\\]|\\.)*"', match.group(1))))
    return texts


def js_texts(text):
    return [_literal(match.group(1)) for match in _JS_CALL.finditer(text)]


def source_texts():
    """{domain: {msgid: [file, ...]}} for Retail's templates, Python code and page scripts."""
    base = Path(settings.BASE_DIR)
    found = {domain: {} for domain in DOMAINS}

    def add(domain, texts, path):
        for msgid in texts:
            found[domain].setdefault(msgid, []).append(str(path.relative_to(base)))

    for path in sorted((base / "templates").rglob("*.html")):
        if "admin" not in path.relative_to(base / "templates").parts[:1]:
            add("django", template_texts(path.read_text(encoding="utf-8")), path)
    for folder in ("apps", "config"):
        for path in sorted((base / folder).rglob("*.py")):
            if "tests" in path.parts or "migrations" in path.parts or path.name.startswith("test"):
                continue
            add("django", python_texts(path.read_text(encoding="utf-8")), path)
    for path in sorted((base / "static" / "js").glob("*.js")):
        add("djangojs", js_texts(path.read_text(encoding="utf-8")), path)
    return found


def missing():
    """{domain: [msgid, ...]} of the texts in the code that have no Chinese yet."""
    texts = source_texts()
    return {domain: sorted(msgid for msgid in texts[domain] if msgid not in translated(domain)) for domain in DOMAINS}
