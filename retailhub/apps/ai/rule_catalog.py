"""Business index over the actual snapshot. Metadata never controls generation."""

import hashlib
import json
import re
from pathlib import Path

import yaml
from django.conf import settings

from apps.ai.standardize import MAX_CN_CHARS

INDEX = settings.BASE_DIR / "prompts" / "standardization_catalog.yaml"
GROUPS = {
    "CN": "中文文案",
    "EN": "英文文案",
    "ST": "文案结构",
    "GL": "固定用语",
    "CK": "程序校验",
    "EX": "参考案例",
}
CHECKS = {
    "CK01": (
        "数字一致性",
        "number_mismatch",
        "折扣换算后比较数字集合，忽略数字 1，考虑移入备注的数字。另核对识别出的系列年份和次数。集合相同仍可能错配档位。",
    ),
    "CK02": ("中英文分项", "items_mismatch", "核对中英项数。数量相同不代表每一档都翻译正确。"),
    "CK03": ("补充适用范围", "scope_added", "AI 新增精选商品时提示核对；原文已有「精选款」属于用语规范，不作为新增范围。"),
    "CK04": ("中文长度", "too_long", f"超过 {MAX_CN_CHARS} 个字符提示精简，不截断文案。"),
    "CK05": (
        "金额疑似缺位",
        "ambiguous",
        "满1000-00 等零值满减提示核对，不自动猜测减免金额。模型也可主动返回歧义。",
    ),
    "CK06": ("不宣传", "not_promoted", "保留 Offer 供比较，默认不进入 POP。"),
    "CK07": ("非优惠内容", "not_an_offer", "TBD 等提示核对；不代表人工已保存为无 Offer。"),
    "CK08": ("移出正文", "moved_to_notes", "提示从文案移出的日期、内部备注等。"),
    "CK09": ("标签与结构", "tags", "过滤和去重标签；未知机制归入 other，有效优惠必须有中文和英文。"),
}


def digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def bundle_id(snapshot):
    """Do not reuse a prompt hash as proof of program or catalogue identity."""
    root = Path(__file__).parent
    files = [
        INDEX,
        root / "standardize.py",
        root / "schemas.py",
        root / "rule_catalog.py",
        root.parent / "pop" / "pairs.py",
        root.parent / "pop" / "textfit.py",
    ]
    if (root / "collection_years.py").is_file():
        files.append(root / "collection_years.py")
    try:
        manifest = {p.name: digest(p.read_text(encoding="utf-8")) for p in files}
    except (OSError, UnicodeError):
        return ""
    return digest(json.dumps({"format": 1, "system": snapshot.digest, "sources": manifest}, sort_keys=True))


def clauses(template):
    sections = {"POP 格式": "ST", "中文文案": "CN", "英文文案": "EN"}
    for part in template.split("\n## ")[1:]:
        heading, _, body = part.partition("\n")
        group = sections.get(heading.split("（")[0])
        if group:
            for match in re.finditer(r"^(\d+)\. (.*?)(?=^\d+\. |\Z)", body, re.M | re.S):
                yield group, match[2].strip()


def examples(template):
    for src, answer in re.findall(r"^输入：(.*?)\n输出：(.*)$", template, re.M):
        try:
            original, result = json.loads(src), json.loads(answer)
            if not isinstance(original, dict) or not isinstance(result, dict):
                raise ValueError("invalid example")
            if any(
                not isinstance(result.get(k, []), list) or not all(isinstance(x, str) for x in result.get(k, []))
                for k in ("notes", "ambiguities")
            ):
                raise ValueError("invalid notes")
            yield original, result
        except ValueError:
            yield {}, {}


def key_for(group, source):
    return group + ":" + digest(source)[:16]


def catalog(snapshot):
    try:
        data = yaml.safe_load(INDEX.read_text(encoding="utf-8"))
        index = data["index"]
        if not (
            isinstance(index, dict)
            and isinstance(data.get("review", []), list)
            and isinstance(data.get("notes", {}), dict)
            and isinstance(data.get("history", []), list)
            and all(isinstance(h, dict) and {"sha", "reason"} <= h.keys() for h in data.get("history", []))
        ):
            raise ValueError("invalid index")
    except (OSError, ValueError, yaml.YAMLError, KeyError, TypeError):
        data, index = {}, {}
    rows = []

    def add(group, source, title, body, executor, **extra):
        meta = index.get(key_for(group, source), {})
        if not isinstance(meta, dict) or not re.fullmatch(r"[A-Z]{2}[0-9]+", str(meta.get("id", ""))):
            meta = {}
        code = meta.get("id", "")
        rows.append(
            dict(
                group=group,
                code=code,
                title=meta.get("name", title),
                body=body,
                executor=executor,
                state="待复核" if not code or code in data.get("review", []) else "执行中",
                note=(data.get("notes") or {}).get(code, ""),
                **extra,
            )
        )

    for group, clause in clauses(snapshot.template):
        add(group, clause, "未映射条目", clause.replace("{{GLOSSARY}}", "见「固定用语」"), "AI 指令")
    for term in snapshot.terms:
        add(
            "GL",
            json.dumps(term, sort_keys=True, ensure_ascii=False),
            term["cn"],
            term["en"],
            "词库 + 程序" if term.get("en_aliases") else "词库",
            aliases="、".join(term.get("en_aliases", ())),
        )
    for src, output in examples(snapshot.template):
        add(
            "EX",
            json.dumps([src, output], sort_keys=True, ensure_ascii=False),
            src.get("brand", "无法解析"),
            src.get("offer_text", ""),
            "示例",
            cn=output.get("standardized_cn"),
            en=output.get("standardized_en"),
            notes="；".join(output.get("ambiguities", []) + output.get("notes", [])),
        )
    for code, (title, flag, body) in CHECKS.items():
        rows.append(
            dict(group="CK", code=code, title=title, body=body, executor="程序", note=flag, state="执行中")
        )
    return rows, data.get("history", [])
