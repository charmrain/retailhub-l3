"""Input -> planned/written content, and plan -> actual rendered line instances.

These are separate gates: extracting an already-corrupt PPT is not a content oracle.
"""
import re
from collections import Counter
from pptx import Presentation

from apps.pop.structure import content_key


def line_key(text):
    return re.sub(r"\s+", "", text or "")


def check_plan(plan):
    errors = []
    pairs = plan["pairs"]
    for lang, source in (("cn", plan["source_cn"]), ("en", plan["source_en"])):
        if content_key("".join(pair[lang] for pair in pairs)) != content_key(source):
            errors.append(f"source-coverage:{lang}")
        for group in plan["groups"]:
            printed = "".join(pair[lang] for pair in pairs if pair["owner_id"] == group["id"])
            if content_key(printed) != content_key(group[lang]):
                errors.append(f"owner-coverage:{group['id']}:{lang}")
    owners = {group["id"] for group in plan["groups"]}
    if any(pair["owner_id"] not in owners for pair in pairs):
        errors.append("unknown-owner")
    return errors


def check_written(path, plans):
    prs = Presentation(path)
    errors = []
    if len(prs.slides) != len(plans):
        return [dict(page=0, errors=["page-count"])]
    for number, (slide, plan) in enumerate(zip(prs.slides, plans), 1):
        problems = check_plan(plan)
        boxes = [s for s in slide.shapes if s.name == "POP 文案" and s.has_text_frame]
        if len(boxes) != 1:
            problems.append("copy-box-count")
        else:
            actual = [line_key(p.text) for p in boxes[0].text_frame.paragraphs if p.text.strip()]
            expected = [line_key(row["text"]) for row in plan["lines"] if row["text"].strip()]
            if actual != expected:
                problems.append("written-line-instances")
        if problems:
            errors.append(dict(page=number, errors=problems))
    return errors


def _merge_rows(boxes):
    rows = []
    for box in sorted(boxes, key=lambda b: (b["y0"], b["x0"])):
        if rows and abs(rows[-1]["y0"]-box["y0"]) < .07:
            row = rows[-1]
            if box["x0"] < row["x0"]:
                row["text"] = box["text"]+" "+row["text"]
            else:
                row["text"] += " "+box["text"]
            row.update(x0=min(row["x0"],box["x0"]),x1=max(row["x1"],box["x1"]),y1=max(row["y1"],box["y1"]))
        else:
            rows.append(dict(box))
    return rows



def _ink_data(plan,picture,blank):
    from PIL import Image,ImageChops
    with Image.open(picture) as p,Image.open(blank) as b:
        image,background=p.convert("RGB"),b.convert("RGB")
    if image.size!=background.size:
        return None
    page_w,page_h=plan["page_size_cm"]
    sx,sy=image.width/page_w,image.height/page_h
    left,top,width,height=plan["bounds_cm"]
    crop=(max(0,int((left-.4)*sx)),max(0,int((plan["copy_top_cm"]-.2)*sy)),
          min(image.width,int((left+width+.4)*sx)),min(image.height,int((top+height+2)*sy)))
    channels=ImageChops.difference(image.crop(crop),background.crop(crop)).split()
    mask=ImageChops.lighter(ImageChops.lighter(channels[0],channels[1]),channels[2]).point(lambda value:255 if value>12 else 0)
    bbox=mask.getbbox()
    projection=mask.resize((1,mask.height),Image.Resampling.BOX)
    rows=list(getattr(projection,"get_flattened_data",projection.getdata)())
    bounds=[(bbox[0]+crop[0])/sx,(bbox[1]+crop[1])/sy,(bbox[2]+crop[0])/sx,(bbox[3]+crop[1])/sy] if bbox else None
    return dict(bounds=bounds,rows=rows,y_origin=crop[1],y_scale=sy)


def _blank_strip(ink,above,below):
    start=max(0,int((above["y0"]+above["y1"])/2*ink["y_scale"])-ink["y_origin"])
    end=min(len(ink["rows"]),int((below["y0"]+below["y1"])/2*ink["y_scale"])-ink["y_origin"])
    required=max(1,round(.025*ink["y_scale"]))
    run=0
    for value in ink["rows"][start:end]:
        run=run+1 if value==0 else 0
        if run>=required:return True
    return False

def check_rendered(plan, shown, *, picture=None, blank=None):
    expected = [row for row in plan["lines"] if row["text"].strip()]
    ink=getattr(shown,"_ink_data",None)
    if picture is not None and blank is not None and getattr(shown,"boxes",None) is not None:
        ink=_ink_data(plan,picture,blank)
        shown._ink_data=ink
        shown.ink_metrics=dict(bounds_cm=ink["bounds"] if ink else None,method="page-minus-blank")
    geometry = getattr(shown, "boxes", None)
    left, top, width, height = plan["bounds_cm"]
    bottom = top+height
    if geometry is not None:
        # Include escaped copy below the allowed region so it is detected, not filtered away.
        actual = _merge_rows([b for b in geometry if b["y1"] >= plan["copy_top_cm"]-.15 and b["y0"] <= bottom+2])
        rows = [row["text"] for row in actual]
    else:
        actual, rows = None, list(shown)
    keys = [line_key(row) for row in rows]
    cursor, errors, matched = 0, [], []
    if picture is not None and blank is not None and geometry is not None and ink is None:
        errors.append("render-background-size")
    used=set()
    for index, row in enumerate(expected):
        wanted = line_key(row["text"])
        at = next((i for i in range(cursor,len(keys)) if keys[i] == wanted), None)
        if at is None:
            errors.append(f"render-line:{index}")
            continue
        cursor = at+1
        used.add(at)
        if actual is not None:
            box = actual[at]
            matched.append(box)
            if ink is None and (box["x0"] < left-.08 or box["x1"] > left+width+.08 or box["y0"] < top-.08 or box["y1"] > bottom+.08):
                errors.append(f"render-bounds:{index}")
    if ink is not None:
        if ink["bounds"] is None and expected:
            errors.append("render-no-visible-copy")
        elif ink["bounds"] is not None:
            x0,y0,x1,y1=ink["bounds"]
            if x0<left-.08 or x1>left+width+.08 or y0<top-.08 or y1>bottom+.08:
                errors.append("render-visible-bounds")
    if actual is not None:
        wanted_counts = Counter(line_key(r["text"]) for r in expected)
        visible_counts = Counter(line_key(b["text"]) for b in actual if plan["copy_top_cm"]-.1 <= b["y0"] <= bottom)
        if any(visible_counts[key] > count for key,count in wanted_counts.items()):
            errors.append("render-duplicate")
        for i,box in enumerate(actual):
            if i not in used and plan["copy_top_cm"]-.1 <= box["y0"] <= bottom and left-.08 <= (box["x0"]+box["x1"])/2 <= left+width+.08:
                errors.append("render-unexpected")
        for above, below in zip(matched,matched[1:]):
            if min(above["y1"],below["y1"])-max(above["y0"],below["y0"]) > .08 and min(above["x1"],below["x1"])-max(above["x0"],below["x0"]) > .05:
                if ink is None or not _blank_strip(ink,above,below):
                    errors.append("render-overlap")
    return list(dict.fromkeys(errors))
