"""Import the brand logos Retail provides as files (system design 5.12): a folder or a zip of one picture
per brand, named after the brand ("UGG.svg", "Ray-Ban.png"; A-Z subfolders are fine).

A file is matched to brands by its name against the store master, ignoring case, spaces, punctuation
and accents ("rayban" = "Ray-Ban", "Klättermusen" = "Klattermusen"). When the whole name doesn't match,
the words that describe the file are dropped ("MACKAGE_Logo_Large", "Hunter-Logo600x375", "LESS_logo_CMYK-3"),
and a name in two scripts ("Haglofs火柴棍") is tried one script at a time. Names that differ otherwise are
mapped with aliases; the report lists the files that matched no brand with the closest store names.

The brand (brand_group_key: the store name without Pop-up, Temp or A4) gets the logo, saved like one
uploaded on the 品牌 Logo page. SVG is drawn to a transparent PNG SVG_LONG_SIDE_PX on its long side
(sharp at any POP size); AVIF becomes PNG.
"""

import difflib
import io
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.db import transaction
from PIL import Image

from apps.audit.events import record_event
from apps.audit.models import AuditLog
from apps.pop.logos import LogoError, check_image, is_block, logo_size, open_image, store_image, typical_print_dpi
from apps.pop.models import BrandLogo
from apps.stores.brands import brand_group_key, brand_group_name
from apps.stores.models import Store

PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".avif", ".svg"}
SKIP = {".ds_store", "thumbs.db", "desktop.ini"}
SVG_LONG_SIDE_PX = 3000
MAX_ZIP_MB = 500  # unpacked: a small zip can expand into far more than logos ever need
# Words in file names that describe the file, not the brand: "logo", "Large", "white", "CMYK", sizes
# ("600x375", "7x7cm"), numbers, pieces of an id ("3bd15bb0"), and Chinese notes ("官网", "透明底白色").
_NOISE_WORD = re.compile(
    r"logo.*|large|white|black|cmyk.*|negativ.*|\d+(?:[x×]\d+)?(?:cm|px)?|(?=[0-9a-f]*\d)[0-9a-f]{4,}",
    re.IGNORECASE,
)
_CJK_NOTES = re.compile(r"官网|透明底|透明|白色|黑色|白底|黑底|白|黑")
_CJK = re.compile(r"[一-鿿]+")


class LogoImportError(Exception):
    """The source can't be read at all (not a folder or zip, too big)."""


def name_key(name):
    """"Ray-Ban" -> "RAYBAN", "Klättermusen" -> "KLATTERMUSEN": letters, digits and Chinese only."""
    text = unicodedata.normalize("NFKD", name)
    text = "".join(char for char in text if not unicodedata.combining(char)).upper()
    return re.sub(r"[^0-9A-Z一-鿿]", "", text)


def brand_index():
    """{name_key: {brand_group_key: brand name}} over the store master. Pop-up, Temp and A4 stores count
    under their brand's name."""
    index = {}
    for name in Store.objects.filter(is_deleted=False).order_by("brand_name").values_list("brand_name", flat=True):
        base = brand_group_name(name)
        if base:
            index.setdefault(name_key(base), {}).setdefault(brand_group_key(name), base)
    return index


def parse_aliases(pairs):
    """["rayban=Ray-Ban"] -> {"RAYBAN": "RAYBAN"}: the file's name (without extension), then the store master's."""
    aliases = {}
    for pair in pairs:
        file_name, sep, brand = pair.partition("=")
        if not sep or not name_key(file_name) or not name_key(brand):
            raise LogoImportError(f"别名要写成「文件名=店铺主数据里的品牌名」：{pair}")
        aliases[name_key(file_name)] = name_key(brand)
    return aliases


def read_aliases(path):
    """Alias lines from a text file, "文件名=品牌名" one per line; blank lines and # comments are skipped."""
    lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
    return parse_aliases(line.strip() for line in lines if line.strip() and not line.strip().startswith("#"))


def stem(file_name):
    """The name without its picture extensions ("x.png.avif" -> "x")."""
    name = PurePosixPath(file_name).name
    while (suffix := Path(name).suffix.lower()) in PICTURES:
        name = name[: -len(suffix)]
    return name.strip()


def _drop_noise(name):
    """"MACKAGE_Logo_Large" -> "MACKAGE", "FPA_logo 官网600_375" -> "FPA"."""
    spaced = _CJK.sub(lambda m: f" {_CJK_NOTES.sub('', m.group())} ", name)  # 官网600 -> 600, 透明底白色 -> ""
    words = [word for word in re.split(r"[\s_\-.]+", spaced) if word]
    kept = [word for word in words if not _NOISE_WORD.fullmatch(word)]
    return " ".join(kept or words)


def candidates(file_name, aliases=None):
    """[(name_key, how)] to look up, best first."""
    aliases = aliases or {}
    name = stem(file_name)
    tries = [(name_key(name), "名称")]
    cleaned = _drop_noise(name)
    tries.append((name_key(cleaned), "去掉 logo、尺寸等字样"))
    latin, chinese = _CJK.sub(" ", cleaned).strip(" -_"), "".join(_CJK.findall(cleaned))
    if latin and chinese:
        tries += [(name_key(latin), "英文部分"), (name_key(chinese), "中文部分")]
    keys = [(aliases[key], "别名") for key, _ in tries if key in aliases]
    seen, result = set(), []
    for key, how in keys + tries:
        if key and key not in seen:
            seen.add(key)
            result.append((key, how))
    return result


def closest(key, index, n=3):
    """Store names to suggest for a file that matched none: names containing it (or contained in it) first."""
    near = [k for k in index if len(key) >= 3 and (k.startswith(key) or (len(k) >= 3 and key.startswith(k)) or key in k)]
    near += [k for k in difflib.get_close_matches(key, list(index), n=n, cutoff=0.6) if k not in near]
    return [next(iter(index[k].values())) for k in near[:n]]


# ---------- Reading the files ----------


def read_source(path):
    """[(name inside the folder or zip, bytes)] of the pictures, skipping macOS and Windows extras."""
    path = Path(path)
    if path.is_dir():
        files = sorted(p for p in path.rglob("*") if p.is_file())
        return [(p.relative_to(path).as_posix(), p.read_bytes()) for p in files if _wanted(p.relative_to(path).as_posix())]
    if zipfile.is_zipfile(path):
        return _read_zip(path)
    raise LogoImportError(f"要给一个文件夹或 zip 文件：{path}")


def _wanted(name):
    parts = PurePosixPath(name).parts
    leaf = parts[-1]
    return (
        parts[0] != "__MACOSX" and not leaf.startswith(".") and leaf.lower() not in SKIP
        and any(leaf.lower().endswith(suffix) for suffix in PICTURES)
    )


def _zip_name(info):
    """Zips made on a Mac store UTF-8 names without saying so; Windows ones use GBK."""
    if info.flag_bits & 0x800:
        name = info.filename
    else:
        raw = info.filename.encode("cp437")
        for codec in ("utf-8", "gbk"):
            try:
                name = raw.decode(codec)
                break
            except UnicodeDecodeError:
                name = info.filename
    return unicodedata.normalize("NFC", name)


def _read_zip(path):
    with zipfile.ZipFile(path) as archive:
        entries = [(info, _zip_name(info)) for info in archive.infolist() if not info.is_dir()]
        entries = [(info, name) for info, name in entries if _wanted(name)]
        if sum(info.file_size for info, _ in entries) > MAX_ZIP_MB * 1024 * 1024:
            raise LogoImportError(f"zip 解压后超过 {MAX_ZIP_MB} MB")
        limit = settings.POP_LOGO_MAX_MB * 1024 * 1024
        return [(name, archive.read(info) if info.file_size <= limit else b"") for info, name in entries]


def picture(file_name, data):
    """(bytes, extension) the logo library can store: SVG drawn to PNG, AVIF converted to PNG."""
    if not data or len(data) > settings.POP_LOGO_MAX_MB * 1024 * 1024:  # too big ones come out of a zip empty
        raise LogoError(f"文件超过 {settings.POP_LOGO_MAX_MB} MB")
    suffix = Path(file_name).suffix.lower()
    if suffix == ".svg":
        data = svg_to_png(data)
    elif suffix == ".avif":
        buffer = io.BytesIO()
        open_image(io.BytesIO(data)).save(buffer, format="PNG")
        data = buffer.getvalue()
    return data, check_image(data)


def svg_to_png(data):
    """A transparent PNG of the SVG, SVG_LONG_SIDE_PX on its long side. External files and XML entities
    are not followed (CairoSVG's default)."""
    import cairosvg  # only needed here; keeps the module importable where SVG isn't used

    try:
        png = cairosvg.svg2png(bytestring=data, output_width=SVG_LONG_SIDE_PX, unsafe=False)
        with Image.open(io.BytesIO(png)) as image:
            width, height = image.size
        if height > width:
            png = cairosvg.svg2png(bytestring=data, output_height=SVG_LONG_SIDE_PX, unsafe=False)
    except Exception:
        raise LogoError("SVG 画不出来，请换 PNG") from None
    return png


# ---------- Matching and importing ----------


@dataclass
class Match:
    file: str
    brand: str
    keys: list  # brand_group_key: one, or a few spelt the same apart from punctuation
    how: str
    data: bytes
    extension: str
    size: tuple  # visible part, in pixels
    suspect: bool = False  # in one colour it is nearly a solid box: look at it before printing
    old: dict = field(default_factory=dict)  # brand key -> {"source": ..., "size": (w, h) or None}
    action: str = ""  # REPLACE, ADD or KEEP
    reason: str = ""

    @property
    def dpi(self):
        return round(typical_print_dpi(*self.size))

    @property
    def old_size(self):
        """The sharpest of the brand's current logos, (w, h), or None."""
        sizes = [old["size"] for old in self.old.values() if old["size"]]
        return max(sizes, key=lambda size: size[0] * size[1]) if sizes else None

    @property
    def old_dpi(self):
        return round(typical_print_dpi(*self.old_size)) if self.old_size else None


REPLACE, ADD, KEEP = "替换", "新增", "保留原来的"


@dataclass
class ImportPlan:
    files: int = 0
    matches: list = field(default_factory=list)
    unmatched: list = field(default_factory=list)  # (file, [closest store names])
    unreadable: list = field(default_factory=list)  # (file, why)
    duplicates: list = field(default_factory=list)  # (brand, file kept, file left out)


def _preference(match):
    """Several files for one brand: SVG first, then the sharpest."""
    return (match.file.lower().endswith(".svg"), match.size[0] * match.size[1])


def plan_import(path, aliases=None, force=False):
    """What importing `path` would do; nothing is saved. A brand keeps its current logo when the new
    file turns into a solid box in one colour, or (unless `force`) prints less sharp than the current one."""
    index, plan, chosen = brand_index(), ImportPlan(), {}
    files = read_source(path)
    plan.files = len(files)
    for file_name, data in files:
        found = next(((key, how) for key, how in candidates(file_name, aliases) if key in index), None)
        if not found:
            plan.unmatched.append((file_name, closest(name_key(stem(file_name)), index)))
            continue
        key, how = found
        try:
            image, extension = picture(file_name, data)
            size, suspect = logo_size(io.BytesIO(image)), is_block(io.BytesIO(image))
        except LogoError as exc:
            plan.unreadable.append((file_name, str(exc)))
            continue
        brands = index[key]
        match = Match(file_name, next(iter(brands.values())), sorted(brands), how, image, extension, size, suspect)
        if key in chosen:
            keep, drop = sorted([chosen[key], match], key=_preference, reverse=True)
            plan.duplicates.append((match.brand, keep.file, drop.file))
            chosen[key] = keep
        else:
            chosen[key] = match
    plan.matches = sorted(chosen.values(), key=lambda match: match.brand.upper())
    _describe_old(plan.matches)
    for match in plan.matches:
        _decide(match, force)
    return plan


def _decide(match, force):
    if match.suspect:
        match.action, match.reason = KEEP, "新文件变成单色后是一整块色块（字和底色分不开），在 POP 上不能用"
    elif match.old_dpi and match.dpi < match.old_dpi and not force:
        match.action, match.reason = KEEP, f"新文件打印约 {match.dpi} dpi，原来的约 {match.old_dpi} dpi，原来的更清楚"
    else:
        match.action, match.reason = (REPLACE if match.old_size else ADD), ""


def _describe_old(matches):
    logos = BrandLogo.objects.in_bulk([key for match in matches for key in match.keys])
    for match in matches:
        for key in match.keys:
            logo = logos.get(key)
            old = {"source": "没有 Logo", "size": None}
            if logo and logo.image:
                old["source"] = "手动上传" if logo.manual else "原 DWH 图片"
                try:
                    old["size"] = logo_size(logo.image.path)
                except (OSError, LogoError):
                    old["source"] += "（文件丢失或损坏）"
            match.old[key] = old


def import_logos(plan, source_name):
    """Save the new logos (not the ones decided KEEP) for their brands. One audit record for the whole
    import. Returns the number of brands changed."""
    taken = [match for match in plan.matches if match.action != KEEP]
    with transaction.atomic():  # no audit record, no change
        for match in taken:
            for key in match.keys:
                logo = BrandLogo.objects.filter(brand=key).first() or BrandLogo(brand=key)
                logo.name = match.brand
                store_image(logo, match.data, match.extension)
        record_event(
            AuditLog.Category.ADMIN, "brand_logo_import", object_type="brand_logo",
            detail={
                "source": source_name, "files": plan.files, "brands": len(taken),
                "brand_names": [match.brand for match in taken],
                "kept": [match.brand for match in plan.matches if match.action == KEEP],
                "unmatched": [file_name for file_name, _ in plan.unmatched],
            },
        )
    return sum(len(match.keys) for match in taken)


# ---------- Report ----------


def write_report(plan, path, min_dpi):
    """An Excel workbook: each matched brand with its old and new resolution and what was done, the files
    that matched no brand, and a summary. `min_dpi` is the level the POP page flags as low resolution."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    book = Workbook()
    sheet = book.active
    sheet.title = "品牌"
    sheet.append(["品牌（店铺主数据）", "结果", "说明", "文件", "匹配方式", "原来的 Logo", "原 Logo 像素（可见部分）",
                  "原打印分辨率 dpi", "新 Logo 格式", "新 Logo 像素（可见部分）", "新打印分辨率 dpi", "提升倍数"])
    low, keep, bold = PatternFill("solid", fgColor="FEF2F2"), PatternFill("solid", fgColor="FFFBEB"), Font(bold=True)
    for match in plan.matches:
        source_format = Path(match.file).suffix.lower().lstrip(".").upper()
        sheet.append([
            match.brand, match.action, match.reason, match.file, match.how,
            "、".join(sorted({old["source"] for old in match.old.values()})),
            f"{match.old_size[0]} × {match.old_size[1]}" if match.old_size else "", match.old_dpi,
            f"{source_format} → PNG" if source_format in ("SVG", "AVIF") else source_format,
            f"{match.size[0]} × {match.size[1]}", match.dpi,
            round(match.dpi / match.old_dpi, 1) if match.old_dpi else "",
        ])
        row = sheet.max_row
        if match.action == KEEP:
            for cell in sheet[row][:3]:
                cell.fill = keep
        if match.old_dpi is not None and match.old_dpi < min_dpi:
            sheet.cell(row, 8).fill = low
        if match.dpi < min_dpi:
            sheet.cell(row, 11).fill = low
    _finish(sheet, [22, 10, 36, 34, 14, 14, 14, 10, 12, 14, 10, 9], bold)

    missing = book.create_sheet("没对上的文件")
    missing.append(["文件", "最接近的店铺品牌名", "处理"])
    for file_name, near in plan.unmatched:
        missing.append([file_name, "、".join(near), "店铺主数据里有这个品牌的，在别名文件里加一行「文件名=品牌名」后重新导入"])
    for file_name, why in plan.unreadable:
        missing.append([file_name, "", f"读不出来：{why}"])
    for brand, kept, dropped in plan.duplicates:
        missing.append([dropped, brand, f"同一品牌有两个文件，用了 {kept}"])
    _finish(missing, [44, 36, 60], bold)

    summary = book.create_sheet("汇总", 0)
    for line in summary_rows(plan, min_dpi):
        summary.append(list(line))
        if line[0] and line[1] == "":
            summary.cell(summary.max_row, 1).font = bold
    _finish(summary, [40, 70], bold, header=False)
    for sheet_ in book.worksheets:
        for row in sheet_.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
    book.save(path)


def _finish(sheet, widths, bold, header=True):
    from openpyxl.utils import get_column_letter

    for index, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    if header:
        for cell in sheet[1]:
            cell.font = bold
        sheet.freeze_panes = "B2"
        sheet.auto_filter.ref = sheet.dimensions


def _median(values):
    values = sorted(values)
    if not values:
        return None
    middle = len(values) // 2
    return values[middle] if len(values) % 2 else round((values[middle - 1] + values[middle]) / 2, 1)


def _share(values, test):
    return f"{sum(1 for value in values if test(value))} / {len(values)}" if values else "—"


def summary_rows(plan, min_dpi):
    """(label, value) lines for the summary sheet and the command's output."""
    by_action = {action: [m for m in plan.matches if m.action == action] for action in (REPLACE, ADD, KEEP)}
    replaced = by_action[REPLACE]
    taken = replaced + by_action[ADD]
    gains = [m.dpi / m.old_dpi for m in replaced if m.old_dpi]
    formats = {}
    for match in plan.matches:
        key = Path(match.file).suffix.lower().lstrip(".").upper()
        formats[key] = formats.get(key, 0) + 1
    svg = [m.dpi for m in taken if m.file.lower().endswith(".svg")]
    raster = [m.dpi for m in taken if not m.file.lower().endswith(".svg")]
    return [
        ("导入", ""),
        ("文件", plan.files),
        ("对上的品牌", f"{len(plan.matches)} 个品牌"),
        ("替换原来的 Logo / 新增（原来没有）", f"{len(replaced)} / {len(by_action[ADD])}"),
        ("保留原来的（新文件是色块或不如原来的清楚）", "、".join(m.brand for m in by_action[KEEP]) or "0"),
        ("文件格式", "、".join(f"{k} {v}" for k, v in sorted(formats.items(), key=lambda kv: -kv[1]))),
        ("没对上的文件", len(plan.unmatched) + len(plan.unreadable)),
        ("", ""),
        ("打印分辨率（Logo 按 POP 上常见的大小，约 22 cm²）", ""),
        ("被替换的品牌：原来的中位数", f"{_median([m.old_dpi for m in replaced])} dpi" if replaced else "—"),
        ("被替换的品牌：新的中位数", f"{_median([m.dpi for m in replaced])} dpi" if replaced else "—"),
        ("清晰度提升倍数（中位数）", f"{_median([round(g, 1) for g in gains])} 倍" if gains else "—"),
        ("SVG 画成的 PNG：中位数 / 最低", f"{_median(svg)} / {min(svg)} dpi" if svg else "—"),
        ("PNG、JPG 等图片：中位数 / 最低", f"{_median(raster)} / {min(raster)} dpi" if raster else "—"),
        (f"原来低于 {min_dpi} dpi（POP 页提示「Logo 分辨率低」）", _share([m.old_dpi for m in replaced], lambda v: v < min_dpi)),
        (f"导入后低于 {min_dpi} dpi", _share([m.dpi for m in taken], lambda v: v < min_dpi)),
        ("导入后低于 150 dpi（能用，放大看偏软）", _share([m.dpi for m in taken], lambda v: v < 150)),
        ("导入后达到 300 dpi（印刷清晰）", _share([m.dpi for m in taken], lambda v: v >= 300)),
    ]
