"""Display structure over immutable effective copy. No rewriting and no inferred translation.

Source spans/owner ids survive every layout candidate. Mechanics are checked hints, never a
source from which a missing condition, value or sentence can be reconstructed.
"""
import hashlib
import json
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from apps.pop import textfit as tf
from apps.pop.pairs import item_separator_positions, offer_pairs, outside_brackets

NUMBER = r"\d+(?:,\d{3})*(?:\.\d+)?"
SCOPE_CN = re.compile(r"^(精选商品|正价商品|指定商品|部分商品|全场|所有商品|精选[^，,；;：:（(]*?商品)(.+)$")
SCOPE_EN = re.compile(r"^(SELECTED ITEMS|REGULAR-PRICED ITEMS|CURRENT SEASON BESTSELLERS|ALL ITEMS)\s+((?:ON TOP OF DISCOUNT\s+)?(?:BUY|SPEND|GET|RECEIVE|THE|SINGLE|EXTRA|ADDITIONAL)\b.+)$", re.I)
_OTHER_SEPARATORS = re.compile(r"(?<!\d)[：:]|[：:](?!\d)|[。.]$")
_SCOPE_MAP = {"精选商品": "SELECTED ITEMS", "正价商品": "REGULAR-PRICED ITEMS", "指定商品": "SELECTED ITEMS", "部分商品": "SELECTED ITEMS", "全场": "ALL ITEMS", "全场商品": "ALL ITEMS", "所有商品": "ALL ITEMS"}


def _separator_positions(text):
    return set(item_separator_positions(text)) | {match.start() for match in outside_brackets(_OTHER_SEPARATORS, text)}


def content_key(text):
    """Only top-level layout separators/whitespace may disappear, not numeric/qualifier punctuation."""
    text=text or ""
    removed=_separator_positions(text)
    return "".join(c for i,c in enumerate(text) if i not in removed and not c.isspace())


def _number(value):
    return str(Decimal(value.replace(",", "")).normalize())


def facts(text, language):
    """Comparable business signatures, including equivalent rates/ranges/quantity wordings."""
    text = tf.normalize_fact_width(text)
    result = {}
    if language == "cn":
        ranges = list(re.finditer(rf"({NUMBER})\s*折?\s*[-–~至到]\s*({NUMBER})\s*折", text))
        rate = lambda value: str((Decimal(100)-Decimal(value.replace(",", ""))*10).normalize())
        if ranges:
            result["off_range"] = tuple(sorted(rate(v) for m in ranges for v in m.groups()))
        rest = text
        for m in reversed(ranges):rest=rest[:m.start()]+rest[m.end():]
        below = re.search(rf"低于\s*({NUMBER})\s*折", rest)
        if below:
            result["price_below_pct"] = (_number(str(Decimal(below.group(1).replace(",", "")) * 10)),)
            rest = rest[:below.start()] + rest[below.end():]
        fixed = re.search(rf"(?:一口价|特价|特惠)[^，,；;]*?({NUMBER})\s*元(\s*(?:1\s*个|/个))?$", rest)
        if fixed:
            result["fixed_each" if fixed.group(2) else "fixed_price"] = (_number(fixed.group(1)),)
        discounts=re.findall(rf"({NUMBER})\s*折",rest)
        if discounts:result["off"]=tuple(rate(v) for v in discounts)
        if "半价" in rest:result["off"]=(*result.get("off",()),_number("50"))
        spend=re.findall(rf"(?:满|购买|买|消费|实付)\s*({NUMBER})\s*元",text)
        save=re.findall(rf"(?:减|立减)\s*({NUMBER})\s*元?",text)
        bogo=re.search(rf"买\s*({NUMBER})\s*件?\s*得\s*({NUMBER})\s*件",text)
        bundle=re.search(rf"({NUMBER})\s*元\s*(?:得)?\s*({NUMBER})\s*件",text)
        ordinals=list(re.finditer(r"第\s*(\d+|[一二三四五六七八九十])\s*件",text))
        chinese={"一":"1","二":"2","三":"3","四":"4","五":"5","六":"6","七":"7","八":"8","九":"9","十":"10"}
        if ordinals:result["ordinal"]=tuple(_number(chinese.get(m.group(1),m.group(1))) for m in ordinals)
        if bogo:
            result["bogo"]=tuple(_number(v) for v in bogo.groups())
        elif bundle:
            result["bundle"]=tuple(_number(v) for v in bundle.groups())
        else:
            quantities=[]
            for m in re.finditer(rf"({NUMBER})\s*件",text):
                if any(o.start()<=m.start()<o.end() for o in ordinals):continue
                if re.search(r"[赠送得][^，,；;]*$",text[:m.start()]):continue
                quantities.append(_number(m.group(1)))
            if not quantities and re.search(r"单件|单价",text):quantities=[_number("1")]
            if quantities:result["buy"]=tuple(quantities)
    else:
        ranges=list(re.finditer(rf"({NUMBER})\s*%?\s*(?:[-–~]|TO)\s*({NUMBER})\s*%\s*OFF",text,re.I))
        if ranges:result["off_range"]=tuple(sorted(_number(v) for m in ranges for v in m.groups()))
        rest=text
        for m in reversed(ranges):rest=rest[:m.start()]+rest[m.end():]
        below = re.search(rf"\bBELOW\s+({NUMBER})\s*%\s+OF\s+THE\s+ORIGINAL\s+PRICE\b", rest, re.I)
        if below:
            result["price_below_pct"] = (_number(below.group(1)),)
        fixed = re.search(rf"\bAT\s+({NUMBER})\s+RMB(\s+EACH)?$", rest, re.I)
        if fixed:
            result["fixed_each" if fixed.group(2) else "fixed_price"] = (_number(fixed.group(1)),)
        discounts=re.findall(rf"({NUMBER})\s*%\s*OFF",rest,re.I)
        if discounts:result["off"]=tuple(_number(v) for v in discounts)
        spend=re.findall(rf"SPEND\s+({NUMBER})(?:\s+RMB)?",text,re.I)
        if not spend:spend=re.findall(rf"({NUMBER})\s+RMB\s+SPENT",text,re.I)
        save=re.findall(rf"SAVE\s+({NUMBER})(?:\s+RMB)?",text,re.I)
        bogo=re.search(rf"BUY\s+({NUMBER})\s+(?:ITEMS?\s+)?GET\s+({NUMBER})\s+ITEMS?",text,re.I)
        bundle=re.search(rf"({NUMBER})\s+RMB\s+(?:GET|FOR)\s+({NUMBER})\s+(?:ITEMS?|PCS|PIECES)",text,re.I)
        ordinals=re.findall(r"\b(\d+)(?:ST|ND|RD|TH)\s+ITEM|\b(SECOND|THIRD|FIRST)\s+ITEM",text,re.I)
        words={"FIRST":"1","SECOND":"2","THIRD":"3"}
        if ordinals:result["ordinal"]=tuple(_number(a or words[b.upper()]) for a,b in ordinals)
        if bogo:
            result["bogo"]=tuple(_number(v) for v in bogo.groups())
        elif bundle:
            result["bundle"]=tuple(_number(v) for v in bundle.groups())
        else:
            quantities=re.findall(rf"(?:BUY|PURCHASE)\s+({NUMBER})",text,re.I)
            if not quantities and discounts:quantities=re.findall(rf"\bFOR\s+({NUMBER})(?:\s+(?:FULL-PRICE\s+)?(?:ITEMS?|PCS|PIECES)\b|\s*$)",text,re.I)
            if not quantities and discounts and re.search(r"\b(?:PER|SINGLE|ONE)\s+ITEM\b",text,re.I):quantities=["1"]
            if quantities:result["buy"]=tuple(_number(v) for v in quantities)
    if "bogo" not in result and "bundle" not in result:
        pattern=rf"[赠送][^，,；;]*?({NUMBER})\s*(?:件|套|张|个)" if language=="cn" else rf"(?:GET|RECEIVE)[^,;]*?({NUMBER})\s+(?:FREE\s+)?(?:ITEMS?|SETS?|TICKETS?)"
        gifts=tuple(_number(v) for v in re.findall(pattern,text,re.I) if Decimal(v.replace(",",""))!=1)
        if gifts:result["gift_count"]=gifts
    fee = re.findall(rf"({NUMBER})\s*元(?:入会|会员费)",text) if language=="cn" else re.findall(rf"(?:JOIN FOR|MEMBERSHIP FEE)\s+({NUMBER})\s+RMB",text,re.I)
    if fee:result["fee"]=tuple(_number(v) for v in fee)
    if spend:result["spend"]=tuple(_number(v) for v in spend)
    if save:result["save"]=tuple(_number(v) for v in save)
    return result


def compatible(cn, en):
    if not cn.strip() or not en.strip():
        return True  # an intentionally unpaired note still has its own source and owner
    c, e = facts(cn, "cn"), facts(en, "en")
    return all(c.get(key) == e.get(key) for key in set(c) | set(e))


def _known_label(cn,en):
    c,e=cn.strip(),en.strip().upper()
    if c in _SCOPE_MAP:
        return e==_SCOPE_MAP[c]
    if re.search(r"任选|选其一",c) and re.search(r"CHOOSE|EITHER",e):
        return True
    if tf.is_note(c):
        return True
    return False


def _aligned(pairs):
    if not all(compatible(c,e) for c,e in pairs):
        return False
    # A single remaining untranslated phrase has no competing partner. Multiple unsupported
    # phrases cannot be declared corresponding merely because comma counts happen to match.
    unknown=[(c,e) for c,e in pairs if c.strip() and e.strip()
             and not facts(c,"cn") and not facts(e,"en") and not _known_label(c,e)]
    return len(unknown)<=1


def _partial_layout(pairs):
    """Retain in-order, unique fact matches. Isolate unresolved fragments without assigning a partner."""
    cn_facts = [facts(cn, "cn") for cn, _ in pairs]
    en_facts = [facts(en, "en") for _, en in pairs]
    anchors = {i for i, (c, e) in enumerate(zip(cn_facts, en_facts))
               if c and c == e and cn_facts.count(c) == en_facts.count(e) == 1}
    if len(anchors) < 2:
        return pairs, ()  # not enough evidence to preserve local pairing safely
    result, reviews = [], []
    pending_cn, pending_en = [], []
    i = 0
    while i < len(pairs):
        cn, en = pairs[i]
        end = i + 1
        while end < len(pairs) and not pairs[end][1] and tf.is_note(pairs[end][0]):
            end += 1
        notes = pairs[i + 1:end]
        note = "".join(c for c, _ in notes)
        # A freestanding all-items heading and a regular-price-only note need an explicit decision.
        previous = pairs[i-1] if i else ("", "")
        mixed_scope = (previous[0] in ("全场", "全场商品", "所有商品") and "save" in cn_facts[i]
                       and "正价" in note)
        # Don't assert the equivalence of two different range expressions in the fixed-price mix.
        scope_conflict = cn.startswith("正价商品") and en.upper().startswith("CURRENT SEASON BESTSELLERS ")
        if mixed_scope and i in anchors:
            reviews.append((previous[0] + "，" + cn + note, previous[1] + ", " + en))
        trusted = i in anchors or _known_label(cn, en) or not (cn and en)
        if trusted and not scope_conflict:
            result.extend([*pending_cn, *pending_en, *pairs[i:end]])
            pending_cn.clear()
            pending_en.clear()
        else:
            reviews.append((cn + note, en))
            pending_cn.extend([(cn, ""), *notes])
            pending_en.append(("", en))
        i = end
    result.extend([*pending_cn, *pending_en])
    return (result, tuple(reviews)) if reviews else (pairs, ())


def scope_parts(cn, en):
    c, e = SCOPE_CN.match(cn.strip()), SCOPE_EN.match(en.strip())
    if not c or not e or c.group(2).lstrip().startswith(("（", "(")):
        return None
    expected = _SCOPE_MAP.get(c.group(1))
    if expected and e.group(1).upper() != expected:
        return None
    return (c.group(1), e.group(1)), (c.group(2).strip(), e.group(2).strip())


def kind(text):
    signature=facts(text,"cn")
    if "bogo" in signature:return "bogo"
    if "ordinal" in signature:return "ordinal"
    if "buy" in signature and ("off" in signature or "off_range" in signature):return "tier"
    return tf.offer_kind(text)


@dataclass(frozen=True)
class Span:
    start: int
    end: int


@dataclass(frozen=True)
class Group:
    id: str
    role: str
    cn: str
    en: str
    owner_id: str
    scope: str
    parallel_key: str
    relation: str
    cn_spans: tuple = ()
    en_spans: tuple = ()
    scope_pair: tuple | None = None
    body_pair: tuple | None = None
    scope_owner_id: str = ""


@dataclass(frozen=True)
class Document:
    text_cn: str
    text_en: str
    groups: tuple
    aligned: bool
    issues: tuple
    fingerprint: str
    hint_rejections: tuple = ()
    hint_count: int = 0
    review_copy: tuple = ()

    @property
    def itemized(self):
        return self.aligned or bool(self.review_copy)

    @property
    def pairs(self):
        return [(g.cn, g.en) for g in self.groups]

    @property
    def offers(self):
        return tuple(g for g in self.groups if g.role not in (tf.NOTE, tf.HEADING))


def _spans(source, fragments):
    # Build a canonical stream AND offsets, so repeated fragments consume distinct occurrences.
    removed = _separator_positions(source)
    offsets = [i for i, c in enumerate(source) if i not in removed and not c.isspace()]
    stream = "".join(source[i] for i in offsets)
    cursor, spans = 0, []
    for text in fragments:
        key = content_key(text)
        if not key:
            spans.append(())
            continue
        at = stream.find(key, cursor)
        if at != cursor:
            return None
        spans.append((Span(offsets[at], offsets[at+len(key)-1]+1),))
        cursor = at + len(key)
    if cursor != len(stream):
        return None
    return spans


def _qualifier(text):
    before = re.split(r"\d", text, maxsplit=1)[0]
    return re.sub(r"消费|实付|购物|购买|买|满|折上|单件|单价|精选商品|正价商品|指定商品|部分商品", "", before).strip()


def _hints(mechanics, cn, en):
    rejected = []
    observed = facts(cn, "cn")
    for i, hint in enumerate(mechanics or ()):
        if not isinstance(hint, dict):
            rejected.append(f"hint:{i}:format")
            continue
        scope, condition = hint.get("scope") or "", hint.get("condition") or ""
        if not isinstance(scope,str) or not isinstance(condition,str):
            rejected.append(f"hint:{i}:format")
            continue
        condition_facts = facts(condition, "cn")
        bad_scope = bool(scope) and content_key(scope) not in content_key(cn) and content_key(scope).upper() not in content_key(en).upper()
        bad_condition = any(not set(vals).issubset(set(observed.get(key, ()))) for key, vals in condition_facts.items())
        value = hint.get("value")
        value_key = "off" if hint.get("type") in ("percent_off", "extra_percent_off") else "save" if hint.get("type") == "amount_off" else ""
        try:
            bad_value = value is not None and value_key and observed.get(value_key) and _number(str(value)) not in observed[value_key]
        except (InvalidOperation,ValueError,TypeError):
            rejected.append(f"hint:{i}:format")
            continue
        if bad_scope or bad_condition or bad_value:
            rejected.append(f"hint:{i}:not-in-effective-copy")
    return tuple(rejected)


def parse(text_cn, text_en, *, mechanics=(), provided_pairs=None):
    text_cn, text_en = text_cn or "", text_en or ""
    if provided_pairs is not None:
        pairs, itemized = list(provided_pairs), True
        text_cn = text_cn or "，".join(c for c, _ in pairs)
        text_en = text_en or ", ".join(e for _, e in pairs if e)
    else:
        pairs, itemized = offer_pairs(text_cn, text_en)
    issues = []
    aligned = itemized and _aligned(pairs)
    review_copy = ()
    if itemized and (not aligned or re.search(r"一口价|特价|特惠", text_cn)):
        pairs, review_copy = _partial_layout(pairs)
    if not aligned or review_copy:
        aligned = False
        issues.append("bilingual")
        if not review_copy:
            pairs = [(text_cn.strip(), text_en.strip())]
    if not pairs:
        pairs, aligned = [(text_cn, text_en)], False
        issues.append("empty-copy")
    cn_spans = _spans(text_cn, [c for c, _ in pairs])
    en_spans = _spans(text_en, [e for _, e in pairs])
    if cn_spans is None or en_spans is None:
        issues.append("source_coverage")
        review_copy = ()
        pairs, aligned = [(text_cn.strip(), text_en.strip())], False
        cn_spans, en_spans = [(Span(0, len(text_cn)),)] if text_cn else [()], [(Span(0, len(text_en)),)] if text_en else [()]
    grouped = aligned or bool(review_copy)
    choice = "choice" if pairs and re.search(r"任选|选其一|CHOOSE|EITHER", pairs[0][0]+" "+pairs[0][1], re.I) and tf.is_heading(pairs[0][0]) else "parallel"
    groups, global_scope, prior = [], "", None
    global_scope_id = ""
    owner = ""
    for i, ((cn, en), cs, es) in enumerate(zip(pairs, cn_spans, en_spans)):
        gid = f"g{i}"
        role = tf.NOTE if tf.is_note(cn) else tf.HEADING if tf.is_heading(cn) or tf.is_scope_line(cn) else tf.BODY
        qualification = tf.is_note(cn) and bool(re.search(r"仅限|仅适用|不含|不适用|系列|iPhone|不与", cn, re.I))
        if qualification:
            role = tf.HEADING
        if re.search(r"任意消费|消费.*[送赠]|购买.*[送赠]", cn):
            role = tf.BODY
        if not grouped:
            role = tf.BODY
        parts = scope_parts(cn, en) if grouped else None
        body = parts[1][0] if parts else cn
        cn_scope=SCOPE_CN.match(cn.strip()) if grouped and en else None
        scope = parts[0][0] if parts else cn_scope.group(1) if cn_scope else global_scope
        scope_id = gid+":scope" if parts or cn_scope else global_scope_id
        if tf.is_scope_line(cn):
            if not review_copy:
                global_scope = cn
                global_scope_id = gid
            scope = cn
            scope_id = gid
        family = kind(body)
        qualifier = _qualifier(body)
        if prior and not scope and prior[0] == family and prior[2] == qualifier and family in ("tier", "bogo", "ordinal", "save", "spend"):
            scope = prior[1]
            scope_id = prior[3]  # implicit scope only for adjacent comparable tiers, not unrelated gifts
        parallel = f"{family}|{scope}|{qualifier}" if family != "other" and role == tf.BODY and (not review_copy or (cn and en)) else ""
        if role != tf.NOTE and not qualification:
            owner = gid
        groups.append(Group(gid, role, cn, en, owner, scope, parallel, choice, cs, es,
                            parts[0] if parts else None, parts[1] if parts else None, scope_id))
        if role == tf.BODY:
            prior = (family, scope, qualifier, scope_id)
    fingerprint = hashlib.sha256(json.dumps([text_cn, text_en], ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
    return Document(text_cn, text_en, tuple(groups), aligned, tuple(dict.fromkeys(issues)), fingerprint,
                    _hints(mechanics, text_cn, text_en), len(mechanics or ()), review_copy)
