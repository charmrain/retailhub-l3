"""Resolve DrawingML text inheritance before mixing Chinese/English into one output box.

Only detached paragraph/run copies are materialised: uploaded slide XML is never edited.
POP owns paragraph spacing and indentation; font, colour, alignment and tracking stay template-led.
"""
import colorsys
import re
from copy import deepcopy
from functools import lru_cache
from lxml import etree
from pptx.opc.constants import RELATIONSHIP_TYPE as RT
from pptx.oxml import parse_xml
from pptx.oxml.ns import qn

_FILLS = {qn("a:" + x) for x in ("noFill", "solidFill", "gradFill", "blipFill", "pattFill", "grpFill")}


def _order(element, groups):
    ranks = {qn("a:" + name): i for i, group in enumerate(groups) for name in group.split()}
    element[:] = sorted(element, key=lambda child: ranks.get(child.tag, len(groups)))


def _merge(target, source):
    if source is None:
        return
    target.attrib.update(source.attrib)
    for child in source:
        same = _FILLS if child.tag in _FILLS else {child.tag}
        old = next((c for c in target if c.tag == child.tag), None)
        if child.tag == qn("a:defRPr") and old is not None:
            _merge(old, child)
            continue
        for previous in list(target):
            if previous.tag in same:
                target.remove(previous)
        target.append(deepcopy(child))


def _list(style, level):
    if style is not None:
        yield style.find(qn("a:defPPr"))
        yield style.find(qn(f"a:lvl{level + 1}pPr"))


def _placeholder(shape):
    return shape.find(f"{qn('p:nvSpPr')}/{qn('p:nvPr')}/{qn('p:ph')}")


def _inherited_shapes(shape, slide):
    ph = _placeholder(shape)
    if ph is None or slide is None:
        return []
    layout = next((s for s in slide.slide_layout.shapes if (p := _placeholder(s._element)) is not None
                   and p.get("idx", "0") == ph.get("idx", "0")), None)
    kind = _placeholder(layout._element).get("type", "obj") if layout is not None else ph.get("type", "obj")
    master = next((s for s in slide.slide_layout.slide_master.shapes
                   if (p := _placeholder(s._element)) is not None and p.get("type", "obj") == kind), None)
    return [s._element for s in (master, layout) if s is not None]


def resolve(shape, paragraph, run=None, *, slide=None, prs=None):
    """Effective pPr/rPr, low-to-high precedence: deck, master, placeholders, local, run."""
    ppr = etree.Element(qn("a:pPr"))
    local = paragraph.find(qn("a:pPr"))
    level = max(0, min(8, int(local.get("lvl", "0")))) if local is not None else 0
    if prs is not None:
        for source in _list(prs.part._element.find(qn("p:defaultTextStyle")), level):
            _merge(ppr, source)
    inherited = _inherited_shapes(shape, slide)
    if slide is not None:
        ph = _placeholder(inherited[-1] if inherited else shape)
        kind = ph.get("type", "obj") if ph is not None else "other"
        name = "titleStyle" if kind in ("title", "ctrTitle") else "bodyStyle" if kind in ("body", "obj", "subTitle") else "otherStyle"
        master = slide.slide_layout.slide_master._element
        for source in _list(master.find(f"{qn('p:txStyles')}/{qn('p:' + name)}"), level):
            _merge(ppr, source)
    for source_shape in [*inherited, shape]:
        body = source_shape.find(qn("p:txBody"))
        if body is None:
            continue
        for source in _list(body.find(qn("a:lstStyle")), level):
            _merge(ppr, source)
        if source_shape is not shape:
            first = body.find(qn("a:p"))
            if first is not None:
                _merge(ppr, first.find(qn("a:pPr")))
    _merge(ppr, local)
    rpr = etree.Element(qn("a:rPr"))
    _merge(rpr, ppr.find(qn("a:defRPr")))
    if run is not None:
        _merge(rpr, run.find(qn("a:rPr")))
    # Do not let the Chinese destination box reintroduce different inherited defaults.
    ppr.set("algn", ppr.get("algn", "l"))
    rpr.set("spc", rpr.get("spc", "0"))
    _order(ppr, ("lnSpc", "spcBef", "spcAft", "buClrTx buClr", "buSzTx buSzPct buSzPts",
                 "buFontTx buFont", "buNone buAutoNum buChar buBlip", "tabLst", "defRPr", "extLst"))
    _order(rpr, ("ln", "noFill solidFill gradFill blipFill pattFill grpFill", "effectLst effectDag", "highlight",
                 "uLnTx uLn", "uFillTx uFill", "latin", "ea", "cs", "sym", "hlinkClick", "hlinkMouseOver", "rtl", "extLst"))
    return ppr, rpr


def materialize(shape, paragraph, run, **context):
    ppr, rpr = resolve(shape, paragraph, run, **context)
    p, r = deepcopy(paragraph), deepcopy(run)
    old = p.find(qn("a:pPr"))
    if old is not None:
        p.remove(old)
    p.insert(0, ppr)
    old = r.find(qn("a:rPr"))
    if old is not None:
        r.remove(old)
    r.insert(0, rpr)
    return p, r


@lru_cache(maxsize=8)
def _theme_colors(blob):
    scheme = parse_xml(blob).find(f"{qn('a:themeElements')}/{qn('a:clrScheme')}")
    if scheme is None:
        return {}
    return {etree.QName(slot).localname: _rgb(slot[0]) for slot in scheme if len(slot)}


def _rgb(node):
    if node.tag == qn("a:sysClr"):
        return node.get("lastClr")
    if node.tag == qn("a:srgbClr"):
        return node.get("val")


def _scheme_color(slide, key):
    layout = slide.slide_layout
    master = layout.slide_master
    for source in (slide, layout):
        mapping = source._element.find(f"{qn('p:clrMapOvr')}/{qn('a:overrideClrMapping')}")
        if mapping is not None:
            break
    else:
        mapping = master._element.find(qn("p:clrMap"))
    if mapping is not None:
        key = mapping.get(key, key)
    try:
        theme = master.part.part_related_by(RT.THEME)
    except KeyError:
        return None
    return _theme_colors(theme.blob).get(key)


def text_color(rpr, slide):
    """Resolve the effective solid fill for sketches; leave editable PPT theme references intact."""
    fill = rpr.find(qn("a:solidFill")) if rpr is not None else None
    if fill is None or not len(fill):
        return "跟随模板"
    node = fill[0]
    value = node.get("val", "跟随模板")
    rgb = _scheme_color(slide, value) if slide is not None and node.tag == qn("a:schemeClr") else _rgb(node)
    if not rgb or not re.fullmatch(r"[0-9A-Fa-f]{6}", rgb):
        return value
    if not len(node):
        return rgb
    # PowerPoint's lighter/darker theme variants modify HSL luminance in XML order.
    hue, light, saturation = colorsys.rgb_to_hls(*(v / 255 for v in bytes.fromhex(rgb)))
    for transform in node:
        if transform.tag == qn("a:lumMod"):
            light *= int(transform.get("val", "100000")) / 100000
        elif transform.tag == qn("a:lumOff"):
            light += int(transform.get("val", "0")) / 100000
        light = min(1, max(0, light))
    return "".join(f"{round(v * 255):02X}" for v in colorsys.hls_to_rgb(hue, light, saturation))
