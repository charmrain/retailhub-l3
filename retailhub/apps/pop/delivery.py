"""Frozen inputs, bounded candidate verification and one final publication per POP job.

The sidecar is deliberately separate from PopJobItem's Master-comparison fields. It holds the
actual printed copy, assets, template parameters and winner; no user configuration is added.
"""
import hashlib
import json
import shutil
import time
from copy import deepcopy
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from pptx import Presentation

from apps.pop import logo_contrast, render, tasks, validation
from apps.pop.composition import MAX_CANDIDATES,policy_fingerprint
from apps.pop.errors import PopError
from apps.pop.generator import Page, build_deck, prepare_logo_background
from apps.pop.models import PopJob, PopJobItem


def _file(job):
    return Path(settings.MEDIA_ROOT)/job.file


def manifest_path(job):
    return _file(job).with_suffix(".layout.json")


def read_manifest(job):
    return json.loads(manifest_path(job).read_text(encoding="utf-8"))


def _save(job, state):
    path=manifest_path(job);path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+".tmp")
    temporary.write_text(json.dumps(state,ensure_ascii=False,indent=2),encoding="utf-8")
    temporary.replace(path)


def _asset(value):
    path=Path(value)
    return path if path.is_absolute() else Path(settings.MEDIA_ROOT)/path


def freeze(job, template, pages, records):
    folder=_file(job).with_suffix(".inputs");folder.mkdir(parents=True,exist_ok=True)
    content=template.path.read_bytes();source=folder/"template.pptx";source.write_bytes(content)
    frozen=[];asset_issues=[]
    for index,page in enumerate(pages,1):
        logo=None
        if page.logo_path:
            path=Path(page.logo_path)
            try:
                blob=path.read_bytes()
            except OSError:
                asset_issues.append(dict(page=index,issue="unreadable-logo"))
            else:
                logo=folder/(hashlib.sha256(blob).hexdigest()+path.suffix.lower())
                if not logo.exists():logo.write_bytes(blob)
        frozen.append(dict(brand_name=page.brand_name,text_cn=page.text_cn,text_en=page.text_en,
                           logo_path=str(logo.relative_to(settings.MEDIA_ROOT)) if logo else None,logo_scale=page.logo_scale,
                           logo_percent=page.logo_percent,
                           mechanics=deepcopy(page.mechanics),copy_source=page.copy_source,items=page.items))
    modules=("structure.py","composition.py","textfit.py","generator.py","validation.py","delivery.py","render.py","logo_contrast.py")
    code_hashes={name:hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest() for name in modules}
    blank=None
    # Only the clean backdrop is reusable while a template colour refresh is pending.
    # Its source is the immutable sample, never a trial with old foreground ink.
    backdrop = template.preview_dir / "blank.jpg"
    if backdrop.is_file():
        try:
            shutil.copyfile(backdrop, folder / "blank.jpg")
        except OSError:
            pass  # optional cached backdrop; it may have been replaced by a preview refresh
        else:
            blank = folder / "blank.jpg"
    state=dict(schema=1,job_id=job.pk,policy="structure-selection-1",layout_policy=policy_fingerprint(),code_sha256=code_hashes,status="planning",
               frozen_at=timezone.now().isoformat(),blank_picture=str(blank.relative_to(settings.MEDIA_ROOT)) if blank else None,
               template=dict(file=str(source.relative_to(settings.MEDIA_ROOT)),sha256=hashlib.sha256(content).hexdigest(),page=template.page,
                             learned=deepcopy(template.learned),adjust=deepcopy(template.layout_adjust)),
               inputs=frozen,asset_issues=asset_issues,master_records=deepcopy(records),ranks=[0]*len(pages),attempts=[],plans=[])
    _save(job,state)
    return state


def build_attempt(job,state):
    number=len(state["attempts"])
    folder=_file(job).with_suffix(".work")/f"attempt-{number}";folder.mkdir(parents=True,exist_ok=True)
    deck=folder/"candidate.pptx"
    pages=[Page(**{**row,"logo_path":_asset(row["logo_path"]) if row["logo_path"] else None},layout_rank=rank)
           for row,rank in zip(state["inputs"],state["ranks"])]
    template=state["template"]
    def progress(stage,done):
        tasks.report(PopJob,job.pk,stage=PopJob.Stage.LAYOUT if stage=="layout" else PopJob.Stage.FILE,laid_out=done)
    # Freeze the optional colour reference once, including the decision to fall back. Render
    # verification may later recreate its own blank; it must not change colours on candidate retry.
    if "logo_background_picture" not in state:
        reference = state.get("blank_picture")
        background = logo_contrast.load_background(_asset(reference)) if reference else None
        if background is None:
            background = prepare_logo_background(_asset(template["file"]), template["page"], template["learned"],
                                                 mode=template["adjust"].get("logo_color", "auto"))
            if background is not None:
                target = _asset(template["file"]).with_name("logo-background.png")
                try:
                    background.save(target)
                except OSError:
                    background = None  # cannot freeze an optional colour reference
                else:
                    reference = str(target.relative_to(settings.MEDIA_ROOT))
                    state["blank_picture"] = reference
        state["logo_background_picture"] = reference if background is not None else None
        _save(job, state)
    else:
        reference = state["logo_background_picture"]
        background = logo_contrast.load_background(_asset(reference)) if reference else None
    results=build_deck(_asset(template["file"]),pages,deck,template["page"],template["learned"] or None,progress,
                       template["adjust"],logo_background=background)
    state["plans"]=[r.plan for r in results]
    state["results"]=[asdict(r) for r in results]
    state["attempts"].append(dict(index=number,ranks=list(state["ranks"]),file=str(deck),
                                  sha256=hashlib.sha256(deck.read_bytes()).hexdigest(),failures=[]))
    state["status"]="candidate-written";_save(job,state)
    tasks.report(PopJob,job.pk,stage=PopJob.Stage.PREVIEWS,previews_done=0)
    return results


def _update_items(job,state):
    keys=("cn_pt","en_pt","overflow","itemized","logo_missing","logo_dpi","notes")
    for item,row in zip(job.items.order_by("page"),state["results"]):
        for key in keys:setattr(item,key,row[key])
        item.logo_width_cm=row["logo_width_cm"] or None
        item.logo_height_cm=row["logo_height_cm"] or None
        item.save(update_fields=[*keys,"logo_width_cm","logo_height_cm"])


def _review_pages(state, rendered=None):
    pages = {row["page"]: dict(row) for row in (rendered or [])}
    for number, (result, plan) in enumerate(zip(state["results"], state["plans"]), 1):
        reasons = (["layout-overflow"] if result["overflow"] else []) + list(plan["issues"])
        if reasons:
            pages.setdefault(number, {"page": number, "errors": []})["errors"].extend(reasons)
    for number, row in pages.items():
        row["brand"] = state["inputs"][number - 1]["brand_name"]
        row["errors"] = list(dict.fromkeys(row["errors"]))
        notes = state["results"][number - 1]["notes"]
        if "review" not in notes:
            notes.append("review")
    return [pages[number] for number in sorted(pages)]


def _publish(job, state, pictures, note, audit, geometry, review=None):
    attempt = state["attempts"][-1]
    source = Path(attempt["file"])
    problems = validation.check_written(source, state["plans"])
    if problems:
        raise PopError(f"最终文件与打印输入/计划不一致：{problems[:3]}")
    review = _review_pages(state, review)
    state["review_pages"] = review
    if review:
        # Warnings travel with the editable file too, without covering or deleting slide content.
        prs = Presentation(source)
        prs.core_properties.title = "DRAFT — POP needs adjustment"
        prs.core_properties.subject = "Editable draft; adjust flagged slides before printing. Full copy is retained."
        for row in review:
            notes = prs.slides[row["page"] - 1].notes_slide.notes_text_frame
            notes.text = (notes.text + "\n" if notes.text else "") + (
                f"DRAFT — Page {row['page']} · {row['brand']}: {', '.join(row['errors'])}. "
                "Adjust this slide before printing. Full editable copy is retained; the preview may be clipped.")
            for cn, en in state["plans"][row["page"] - 1].get("review_copy", ()):
                notes.text += f"\nCN / EN to review: {cn} / {en}"
        source = source.with_name("needs-adjustment.pptx")
        prs.save(source)
        problems = validation.check_written(source, state["plans"])
        if problems:
            raise PopError(f"待调整文件内容校验失败：{problems[:3]}")
        attempt["published_file"] = str(source)
    path = _file(job)
    temporary = path.with_suffix(".publishing")
    shutil.copyfile(source, temporary)
    temporary.replace(path)
    job.preview_dir.mkdir(parents=True, exist_ok=True)
    for page, picture in pictures.items():
        shutil.copyfile(picture, job.preview_dir / f"{page}.jpg")
    ambiguous = sum(bool(plan["issues"]) for plan in state["plans"])
    if ambiguous:
        note = (note + "；" if note else "") + f"有 {ambiguous} 页中英文业务对应待核对，已保留完整文案"
    state["status"] = "needs-review" if review else "verified" if geometry else "not-rendered" if not pictures else "text-checked"
    state["published_at"] = timezone.now().isoformat()
    state["file_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    state["geometry_checked"] = bool(geometry and not review)
    # Persist the final manifest before exposing a download. Failure cannot leave a ready flag.
    _save(job, state)
    with transaction.atomic():
        _update_items(job, state)
        job.file_ready_at = timezone.now()
        job.previews_done = len(pictures)
        job.preview_note = note
        job.save(update_fields=["file_ready_at", "previews_done", "preview_note"])
        audit("pop_generate", job, job.created_by)


def _reviewable_render(plan, shown, errors):
    """Allow layout deviations only when the editable PPT is intact and visible copy is present.

    Text explicitly planned outside A4 can be absent from a draft preview; an in-page missing or
    corrupted phrase, a missing page, or a renderer/background failure is not a layout warning.
    """
    allowed = {"render-line", "render-bounds", "render-visible-bounds", "render-overlap",
               "render-unexpected", "render-no-visible-copy"}
    if any(error.split(":", 1)[0] not in allowed for error in errors):
        return False
    visible = validation.line_key("".join(shown))
    cursor = 0
    page_height = plan["page_size_cm"][1]
    for row in plan["lines"]:
        wanted = validation.line_key(row["text"])
        if not wanted:
            continue
        at = visible.find(wanted, cursor)
        if at >= 0:
            cursor = at + len(wanted)
        elif 0 <= row["top_cm"] and row["top_cm"] + row["line_height_cm"] <= page_height:
            return False
    return True


def _blank_reference(job,state,force=False):
    if not force and state.get("blank_picture"):
        cached = _asset(state["blank_picture"])
        if logo_contrast.load_background(cached) is not None:
            return cached
    template=state["template"]
    folder=_file(job).with_suffix(".inputs")
    deck=folder/"blank.pptx"
    build_deck(_asset(template["file"]),[],deck,template["page"],template["learned"] or None,adjust=template["adjust"],blank=True)
    pictures=render.render(deck,folder/"background")
    blank=folder/"validation-blank.jpg";shutil.copyfile(pictures[1],blank)
    state["blank_picture"]=str(blank.relative_to(settings.MEDIA_ROOT));_save(job,state)
    return blank

def finish(job, audit):
    state = read_manifest(job)
    for _ in range(MAX_CANDIDATES):
        attempt = state["attempts"][-1]
        if not render.available():
            _publish(job, state, {}, render.unavailable_note(), audit, False)
            return
        texts = {}
        def progress(done, total):
            tasks.report(PopJob, job.pk, stage=PopJob.Stage.PREVIEWS, previews_done=done)
        started = time.monotonic()
        try:
            pictures = render.render(attempt["file"], Path(attempt["file"]).parent / "pictures", texts=texts, on_page=progress)
        except Exception as exc:
            state["status"] = "render-service-failed"
            state["render_error"] = str(exc)
            _save(job, state)
            raise PopError("实际预览生成失败，尚未发布PPT，请重试；这不是业务文案需要逐页确认") from exc
        blank = _blank_reference(job, state) if any(getattr(lines, "boxes", None) is not None for lines in texts.values()) else None
        if blank and pictures:
            from PIL import Image
            with Image.open(blank) as reference, Image.open(next(iter(pictures.values()))) as picture:
                matching_size = reference.size == picture.size
            if not matching_size:
                blank = _blank_reference(job, state, force=True)
        failures = []
        for number, plan in enumerate(state["plans"], 1):
            issues = validation.check_rendered(plan, texts[number], picture=pictures.get(number), blank=blank) if number in texts else ["missing-render-text"]
            if number not in pictures:
                issues.append("missing-render-picture")
            if issues:
                failures.append(dict(page=number, errors=issues))
        evidence = Path(attempt["file"]).parent / "render-evidence.json"
        evidence.write_text(json.dumps({str(n): dict(lines=list(lines), boxes=getattr(lines, "boxes", None), ink=getattr(lines, "ink_metrics", None))
                                        for n, lines in texts.items()}, ensure_ascii=False, indent=2), encoding="utf-8")
        attempt["render_evidence"] = str(evidence)
        attempt["failures"] = failures
        attempt["render_seconds"] = round(time.monotonic() - started, 3)
        _save(job, state)
        review, fatal, advance = [], [], False
        for failure in failures:
            index = failure["page"] - 1
            plan = state["plans"][index]
            layout_only = _reviewable_render(plan, texts.get(index + 1, []), failure["errors"])
            has_next = state["ranks"][index] + 1 < plan["candidate_count"]
            if layout_only and (state["results"][index]["overflow"] or not has_next):
                review.append(failure)
            elif has_next:
                state["ranks"][index] += 1
                advance = True
            else:
                fatal.append(failure["page"])
        if fatal:
            state["status"] = "render-layout-exhausted"
            _save(job, state)
            raise PopError(f"第{','.join(map(str, fatal[:12]))}页渲染内容或输出不完整，尚未发布PPT")
        if not advance:
            geometry = all(getattr(texts[n], "boxes", None) is not None and getattr(texts[n], "ink_metrics", None) is not None
                           for n in range(1, len(state["plans"]) + 1))
            _publish(job, state, pictures, "", audit, geometry, review)
            return
        state["status"] = "retrying"
        _save(job, state)
        build_attempt(job, state)
    state["status"] = "retry-budget-exhausted"
    _save(job, state)
    raise PopError("排版验证已达到重试上限，尚未发布PPT；完整输入与诊断结果已保留")


@lru_cache(maxsize=4)
def _cached_manifest(path,mtime,size):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def with_winner(template,page):
    """Unchanged Edit POP sketches replay the accepted rank; newly typed input is replanned."""
    if page.items is not None:
        return page
    logo_hash=None
    if page.logo_path:
        try:logo_hash=hashlib.sha256(Path(page.logo_path).read_bytes()).hexdigest()
        except (OSError,TypeError):return page
    versions={name:hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
              for name in ("structure.py","composition.py","textfit.py","generator.py","validation.py","delivery.py","render.py","logo_contrast.py")}
    jobs=PopJob.objects.filter(source_template=template,template_version=template.version,status="done",file_ready_at__isnull=False).order_by("-pk")[:5]
    for job in jobs:
        path=manifest_path(job)
        try:
            stat=path.stat();state=_cached_manifest(str(path),stat.st_mtime_ns,stat.st_size)
        except (OSError,ValueError):continue
        if state.get("review_pages"):
            continue
        if state.get("layout_policy")!=policy_fingerprint() or state.get("code_sha256")!=versions or state["template"]["adjust"]!=template.layout_adjust or (state["template"]["learned"] or {})!=(template.learned or {}):
            continue
        for i,row in enumerate(state["inputs"]):
            prior_logo=Path(row["logo_path"]).stem if row["logo_path"] else None
            if row.get("logo_percent", 100) != page.logo_percent:
                continue
            if (row["brand_name"],row["text_cn"],row["text_en"],row["logo_scale"],prior_logo)==(page.brand_name,page.text_cn,page.text_en,page.logo_scale,logo_hash):
                return replace(page,layout_rank=state["ranks"][i])
    return page


def render_trial_candidates(template_path, pages, deck, page, learned, adjust, work, *, logo_background, blank_snapshot):
    """Same bounded candidate policy as normal jobs; publish the exact raster that chose the colours."""
    ranks = [0] * len(pages)
    blank_number = len(pages) + 1

    def draw():
        selected = [replace(item, layout_rank=rank) for item, rank in zip(pages, ranks)]
        results = build_deck(template_path, selected, deck, page, learned,
                             adjust=adjust, blank=True, logo_background=logo_background)
        texts = {}
        pictures = render.render(deck, Path(work) / "test", texts=texts)
        return results, pictures, texts

    for _ in range(MAX_CANDIDATES):
        results, pictures, texts = draw()
        blank = pictures.get(blank_number)
        # The full render may succeed even if preparing its optional blank separately failed.
        # Rebuild this same candidate once before publishing any fallback-coloured thumbnails.
        if logo_background is None and any(r.plan.get("logo_color_reason") == "background-unavailable" for r in results):
            logo_background = logo_contrast.load_background(blank)
            if logo_background is not None:
                shutil.copyfile(blank, blank_snapshot)
                results, pictures, texts = draw()
                blank = pictures.get(blank_number)
        failed = [i for i, result in enumerate(results) if result.overflow or i + 1 not in texts or
                  validation.check_rendered(result.plan, texts[i + 1], picture=pictures.get(i + 1), blank=blank)]
        advanced = False
        for i in failed:
            if not results[i].overflow and ranks[i] + 1 < results[i].plan["candidate_count"]:
                ranks[i] += 1
                advanced = True
        if not advanced:
            break
    if logo_background is not None:
        pictures[blank_number] = blank_snapshot
    return results, pictures, texts
