"""Offer standardization (system design 7.2) to Retail's POP copy rules (docs/Offer_Standardization_Spec.md:
《POP指令》 plus Retail's edits of 2026-11-09): Chinese on top, upper-case English below, fixed English
terms, normalized numbers, one line per item with a shared scope on its own line.

The AI writes the copy; the checks that decide what Retail must look at are done here, in code.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field

import yaml
from django.conf import settings
from django.utils import translation
from django.utils.translation import gettext as _

from apps.ai import collection_years, tracing
from apps.ai.client import AIError, complete_json
from apps.ai.schemas import StandardizeOutput
from apps.pop.pairs import item_mismatch

PROMPT_NAME = "standardize_v3"
PROMPT_FILE = settings.BASE_DIR / "prompts" / f"{PROMPT_NAME}.md"
TAGS_FILE = settings.BASE_DIR / "prompts" / "tags.yaml"
GLOSSARY_FILE = settings.BASE_DIR / "prompts" / "pop_glossary.yaml"
# POP rule "避免字数过多": longer Chinese copy is flagged for Retail to shorten.
MAX_CN_CHARS = 30
# Retail's rule: an offer that names no scope gets "精选商品" (to be safe). The AI adds it; code flags
# every one, so Retail can check the scope without relying on the AI to mention it.
ADDED_SCOPE = "精选商品"


@dataclass
class StandardizeResult:
    output: StandardizeOutput
    model: str
    prompt_version: str
    flags: list[dict] = field(default_factory=list)  # {"code": ..., "message": ...} for the review page


def prompt_version(name, text):
    """Recorded with every result, so any answer can be traced to the exact prompt that produced it."""
    return f"{name}:{hashlib.sha256(text.encode()).hexdigest()[:8]}"


def load_tags():
    return yaml.safe_load(TAGS_FILE.read_text(encoding="utf-8"))["tags"]


def load_glossary():
    return yaml.safe_load(GLOSSARY_FILE.read_text(encoding="utf-8"))["terms"]


def normalize_fixed_terms(text_cn, text_en, terms=None, *, corrections=None):
    """Enforce confirmed lexical aliases on NEW AI copy only, never saved Retail edits.

    Only replace known complete English phrases when the Chinese names that concept.
    Numbers, conditions, punctuation, mechanics and the Chinese wording stay untouched.
    Aliases live beside the canonical term in the glossary (and enter the prompt hash).
    """
    for term in load_glossary() if terms is None else terms:
        if not any(cn in text_cn for cn in term["cn"].split("/")):
            continue
        for alias in term.get("en_aliases", ()):
            pattern = re.escape(alias).replace(r"\ ", r"\s+").replace(r"\-", r"[-‐‑–— ]")
            text_en, hits = re.subn(r"(?<!\w)" + pattern + r"(?!\w)", term["en"], text_en, flags=re.IGNORECASE)
            if hits and corrections is not None:
                corrections.append({"cn": term["cn"], "alias": alias, "replacement": term["en"], "count": hits})
    return text_en


@dataclass(frozen=True)
class StandardizationSnapshot:
    template: str
    system: str
    terms: tuple
    tags: tuple

    @property
    def digest(self):
        return hashlib.sha256(self.system.encode()).hexdigest()

    @property
    def version(self):
        return prompt_version(PROMPT_NAME, self.system)


def build_standardization_snapshot():
    """One read of the execution inputs. No AI, database or catalogue dependency."""
    tags = load_tags()
    terms = load_glossary()
    glossary = "\n".join(
        f"   - {term['cn']} → {term['en']}"
        + (f"（不使用：{'、'.join(term['en_aliases'])}）" if term.get("en_aliases") else "")
        for term in terms
    )
    template = PROMPT_FILE.read_text(encoding="utf-8")
    system = template.replace("{{TAGS}}", "、".join(tags)).replace("{{GLOSSARY}}", glossary)
    return StandardizationSnapshot(template, system, tuple(terms), tuple(tags))


def standardize(brand_name, offer_text, *, object_ref=""):
    try:
        snapshot = build_standardization_snapshot()
    except (OSError, LookupError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise AIError(f"无法加载标准化资源（{type(exc).__name__}），请核对运行端的提示词、词库与标签文件。") from exc
    terms, tags, system = snapshot.terms, snapshot.tags, snapshot.system
    user = json.dumps({"brand": brand_name, "offer_text": offer_text}, ensure_ascii=False)
    version = snapshot.version
    run = tracing.active_run.get()
    if run is not None:
        tracing.capture_snapshot(run, snapshot)
    result = complete_json(
        "standardize",
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
        StandardizeOutput,
        prompt_version=version,
        object_ref=object_ref, run_id=run.event_id if run is not None else None,
    )
    output = result.data
    if run is not None:
        run.payload.update(call_id=result.call_log_id, raw={'cn': output.standardized_cn, 'en': output.standardized_en},
                           raw_tags=list(output.tags))
    if output.is_offer:
        output.standardized_cn = collection_years.expand(output.standardized_cn)
        corrected = normalize_fixed_terms(
            output.standardized_cn, output.standardized_en, terms,
            corrections=run.payload.setdefault('corrections', []) if run is not None else None,
        )
        output.standardized_en = collection_years.expand(corrected)
    output.tags = [tag for tag in dict.fromkeys(output.tags) if tag in tags]
    return StandardizeResult(output=output, model=result.model, prompt_version=version, flags=review_flags(offer_text, output))


def review_flags(original, output):
    """What Retail should look at when reading or editing this offer. Stored in Chinese, whatever language the
    process runs in; the review page shows them in the page's language (apps/offers/review.py notice_text)."""
    with translation.override("zh-hans"):
        return _review_flags(original, output)


def not_an_offer_text():
    return _("The original isn't an offer (TBD, store closed, renovation...): click Edit and save the copy empty, "
             "and the period has no offer.")


def not_promoted_text():
    return _("The original says not to promote it: it is compared with last year, but gets no POP.")


def scope_added_text():
    return _("The original does not say SELECTED ITEMS. AI added a scope; please check it.")


def too_long_text(count):
    return _("The Chinese copy has %(count)s characters, over %(max)s: it may not fit on the POP. "
             "Shorten it if you can.") % {"count": count, "max": MAX_CN_CHARS}


def moved_text(note):
    return _("Moved out of the copy: %(note)s") % {"note": note}


def language_name(code):
    return _("Chinese") if code == "cn" else _("English")


def _review_flags(original, output):
    if not output.is_offer:
        return [{"code": "not_an_offer", "message": not_an_offer_text()}]
    flags = []
    if not output.promote:
        flags.append({"code": "not_promoted", "message": not_promoted_text()})
    # 精选款 → 精选商品 normalizes an existing scope, rather than adding one.
    if ADDED_SCOPE in output.standardized_cn and not any(scope in original for scope in (ADDED_SCOPE, "精选款")):
        flags.append({"code": "scope_added", "message": scope_added_text()})
    for language, text in (("cn", output.standardized_cn), ("en", output.standardized_en)):
        if problem := check_numbers(original, text, output.notes, language):
            flags.append({"code": "number_mismatch", "message": problem})
    if problem := item_mismatch(output.standardized_cn, output.standardized_en):
        flags.append({"code": "items_mismatch", "message": problem})
    if len(output.standardized_cn) > MAX_CN_CHARS:
        flags.append({
            "code": "too_long",
            "message": too_long_text(len(output.standardized_cn)),
        })
    for match in re.finditer(r"满\s*[\d,]+\s*[-－—]\s*0+(?![\d.])", original):
        flags.append({
            "code": "ambiguous",
            "message": f"原文「{match.group()}」的减免金额为0或疑似缺位，请核对店铺原文；不能自动推定为100元。",
        })
    flags.extend({"code": "ambiguous", "message": note} for note in output.ambiguities)
    flags.extend({"code": "moved_to_notes", "message": moved_text(note)} for note in output.notes)
    return flags


# Number check. Both texts are rewritten to plain numbers first (Arabic digits, no thousand
# separators, every 折 as % off), so "满1500减100" and "SPEND 1,500 RMB AND SAVE 100 RMB" compare equal.

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}
_CN_UNITS = {"十": 10, "百": 100, "千": 1000}
_CN_NUMBER = re.compile(r"[零〇一二两三四五六七八九十百千]+")
_ZHE_RANGE = re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d+)?)\s*[-~至到]\s*(\d{1,2}(?:\.\d+)?)\s*折")
_ZHE = re.compile(r"(?<![\d.])(\d{1,2}(?:\.\d+)?)\s*折")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _format(number):
    return f"{number:g}"


def _cn_to_int(chars):
    """七 -> 7, 五五 (as in 五五折) -> 55, 十五 -> 15, 二十 -> 20, 一千五百 -> 1500."""
    if not any(char in _CN_UNITS for char in chars):
        return int("".join(str(_CN_DIGITS[char]) for char in chars))
    total, digit = 0, 0
    for char in chars:
        if char in _CN_DIGITS:
            digit = _CN_DIGITS[char]
        else:
            total += (digit or 1) * _CN_UNITS[char]
            digit = 0
    return total + digit


def _percent_off(zhe):
    # 9折 = 10% off, 8.5折 = 15% off, 85折 = 15% off
    value = float(zhe)
    return _format(100 - value * 10 if value < 10 else 100 - value)


def _normalize(text):
    text = re.sub(r"(?m)^\s*\d+\s*[、.)）]\s*", "", text)  # list numbering: "1、新会员…"
    text = text.replace("一口价", "口价").replace("单件", "1件").replace("半价", "5折")
    text = _CN_NUMBER.sub(lambda m: m.group() if m.group() in ("零", "〇") else str(_cn_to_int(m.group())), text)
    text = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", text)  # 1,500 -> 1500
    text = re.sub(r"(\d{3,})\s*折\s*(\d+(?:\.\d+)?)", r"\1 \2折", text)  # 满5000折9 -> 5000 9折
    text = _ZHE_RANGE.sub(lambda m: f"{_percent_off(m.group(1))}%-{_percent_off(m.group(2))}%", text)
    return _ZHE.sub(lambda m: f"{_percent_off(m.group(1))}%", text)


def numbers_in(text):
    # "1" is left out: it stands in for "a" or "single" too often to be compared reliably.
    return {_format(float(number)) for number in _NUMBER.findall(_normalize(text))} - {"1"}


def _ordered(numbers):
    return "、".join(sorted(numbers, key=float))


def check_numbers(original, standardized, moved=(), language="cn"):
    """None if the copy (Chinese: "cn", English: "en") keeps exactly the original's numbers (numbers moved
    to notes count as kept), else a message for the reviewer."""
    original, source_years = collection_years.split_numbers(original)
    standardized, copy_years = collection_years.split_numbers(standardized)
    before, after = numbers_in(original), numbers_in(standardized)
    kept_in_notes = set().union(*(numbers_in(collection_years.split_numbers(note)[0]) for note in moved))
    # A collection-year qualifier belongs to the printed offer, not to internal notes.
    missing = (before - after - kept_in_notes) | {year for year, _ in source_years - copy_years}
    added = (after - before) | {year for year, _ in copy_years - source_years}
    if not missing and not added:
        return None
    return numbers_text(language, _ordered(missing) if missing else "", _ordered(added) if added else "")


def numbers_text(language, missing, added):
    parts = ([_("missing %(numbers)s") % {"numbers": missing}] if missing else [])
    parts += ([_("extra %(numbers)s") % {"numbers": added}] if added else [])
    return _("%(language)s numbers don't match the original: %(parts)s") % {
        "language": language_name(language), "parts": _("; ").join(parts)}
