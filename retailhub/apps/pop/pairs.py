"""Split confirmed offer copy into the Chinese/English pairs a POP shows, one pair per offer
item, as in Retail's finished POPs ("中文在上，英文在下").

static/js/retailhub.js splits the same way for the review page's live preview: keep the two in step.
"""

import re

from django.utils.translation import gettext as _

from apps.pop.textfit import is_heading, is_note, is_scope_line, offer_kind

_CN_HEADING = re.compile(r"^(.+?)：\s*(.+)$")
_EN_HEADING = re.compile(r"^([^:]+):\s*(.+)$")
_ITEM_SEPARATOR = re.compile(r"[,，;；]")
_DIGITS = "0123456789０１２３４５６７８９"
_THOUSANDS = re.compile(r"[0-9０-９]{3}(?![0-9０-９])")


def _parts(text_cn, text_en):
    """(heading pair or None, rest of the Chinese, rest of the English). A heading ("以下折扣任选其一：" /
    "CHOOSE ONE OF THE FOLLOWING OFFERS:") counts only when both languages have one."""
    text_cn, text_en = text_cn.strip().rstrip("。."), text_en.strip().rstrip(".")
    cn_heading, en_heading = _CN_HEADING.match(text_cn), _EN_HEADING.match(text_en)
    if cn_heading and en_heading:
        c,e=cn_heading.group(1),en_heading.group(1)
        # A time or a colon inside a range qualifier is not a page-level heading.
        numeric=bool(re.search(r"\d$",c) or re.search(r"\d$",e))
        bracketed=any(prefix.count("（")!=prefix.count("）") or prefix.count("(")!=prefix.count(")") for prefix in (c,e))
        if not numeric and not bracketed:
            return (c,e),cn_heading.group(2),en_heading.group(2)
    return None, text_cn, text_en


def outside_brackets(pattern, text):
    """Find top-level separators without changing offsets or bracketed details."""
    masked, depth = [], 0
    for char in text:
        if char in "（(【[":
            depth += 1
        elif char in "）)】]":
            depth = max(0, depth - 1)
        masked.append("\0" if depth else char)
    return pattern.finditer("".join(masked))


def item_separator_positions(text):
    """Both languages accept half/full-width commas and semicolons (no space required)."""
    for match in outside_brackets(_ITEM_SEPARATOR, text):
        at = match.start()
        if text[at] in ",，" and at and text[at - 1] in _DIGITS and _THOUSANDS.match(text, at + 1):
            continue  # 10,500 is one amount, not two items
        yield at


def _items(text):
    items, start = [], 0
    for at in item_separator_positions(text):
        items.append(text[start:at])
        start = at + 1
    items.append(text[start:])
    return [item for item in items if item.strip()]


_TRAILING_NOTE = re.compile(r"^(.*\S)\s*([（(][^（）()]*[）)])$")


def _cn_offers(text):
    """[(offer, [notes])]: a bracketed item, or a bracketed end of an offer, is a note under the
    offer (实付满3,300元赠丝巾1件（数量有限，送完即止））. A scope's own brackets (精选商品（仅…系列）) stay."""
    offers = []
    for item in _items(text):
        item = item.strip()
        if is_note(item) and offers:
            offers[-1][1].append(item)
            continue
        match = _TRAILING_NOTE.match(item)
        if match and not is_scope_line(item) and offer_kind(match.group(1)) != "other":
            offers.append((match.group(1).strip(), [match.group(2)]))
        else:
            offers.append((item, []))
    return offers


def _en_offers(text):
    """English items; one in brackets alone, (WHILE STOCKS LAST), stays with the item before it."""
    offers = []
    for item in _items(text):
        item = item.strip()
        if is_note(item) and offers:
            offers[-1] = f"{offers[-1]} {item}"
        else:
            offers.append(item)
    return offers


def offer_pairs(text_cn, text_en):
    """([(cn, en), ...], itemized). Item by item when both languages list the same number of
    items; otherwise one pair holding the whole copy (itemized False, so the page can say so)."""
    heading, text_cn, text_en = _parts(text_cn, text_en)
    pairs = [heading] if heading else []
    cn_items, en_items = _cn_offers(text_cn), _en_offers(text_en)
    if len(cn_items) == len(en_items):
        for (cn, notes), en in zip(cn_items, en_items):
            pairs.append((cn, en))
            pairs += [(note, "") for note in notes]
        return pairs, True
    return pairs + [(text_cn, text_en)], False


def item_mismatch(text_cn, text_en):
    """None when the copy pairs item by item (or a language is still empty), else what to tell Retail."""
    if not text_cn.strip() or not text_en.strip():
        return None
    _, text_cn, text_en = _parts(text_cn, text_en)
    cn_count, en_count = len(_cn_offers(text_cn)), len(_en_offers(text_en))
    if cn_count == en_count:
        return None
    return mismatch_text(cn_count, en_count)


def mismatch_text(cn_count, en_count):
    return _("%(cn)s Chinese items but %(en)s English ones: the POP lays the copy out as one block. "
             "Split both with commas into items that match one to one.") % {"cn": cn_count, "en": en_count}


_SCOPE = re.compile(r"^(精选商品|正价商品|指定商品|部分商品|精选[^，,；;：:]*?商品)(.*\d.*)$")


def scope_on_own_line(pairs):
    """Copy rule R2 (Offer standardization spec, section 5): a scope (精选商品, 正价商品, 精选5折商品)
    followed by two or more offers, or by a single spend-and-save / spend-and-get, goes on a line of
    its own. A first offer without a condition (精选商品3折起) stays with the scope. True when the
    first line breaks the rule."""
    if not pairs:
        return False
    match = _SCOPE.match(pairs[0][0].strip())
    rest = re.sub(r"^\s*[（(][^）)]*[）)]", "", match.group(2)) if match else ""  # 精选商品（仅iPhone 15…）: brackets only
    if not re.search(r"\d", rest) or offer_kind(rest) == "headline":
        return False
    offers = 1 + sum(1 for cn, _ in pairs[1:] if not is_heading(cn) and not is_note(cn) and not is_scope_line(cn))
    return offers >= 2 or offer_kind(rest) in ("save", "gift")
