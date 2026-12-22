"""Brand logos on POPs: one colour (the template's, black by default), no border, centred above
the copy (Retail's POP rules).

One logo per brand (BrandLogo, by brand_group_key: the store master's brand name without the Pop-up,
Temp or A4 suffix), so every store of a brand prints the same one. Retail uploads them on the 品牌
Logo page (apps/pop/brand_logos.py) or hands over files for import_brand_logos. They are not taken
from the DWH any more: its pictures are small (most about 400 x 140 px, 40-80 dpi on an A4 POP).

Turned into one colour, the logo is a mask: it is drawn at 300 dpi for the size it prints at,
smoothed and with sharpened edges, which prints much cleaner than letting PowerPoint stretch a
small picture.
"""

import hashlib
import io
import warnings
from collections import Counter
from pathlib import Path

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from PIL import Image, ImageChops, ImageFilter, ImageOps

from apps.pop.models import BrandLogo
from apps.stores.brands import brand_group_key

MASK_VERSION = 3  # raised when the one-colour rules change: cached previews are drawn again
BLOCK_COVERAGE = 0.9  # a one-colour logo covering this much of its frame is probably a coloured box
FORMATS = {"PNG": "png", "JPEG": "jpg", "WEBP": "webp", "GIF": "gif"}
MAX_PIXELS = 40_000_000  # a small file can unpack into a huge image; logos are far smaller than this
PRINT_DPI = 300
MAX_SIDE_PX = 4000
FAINT = 20  # in opaque logos, this little difference from the background is still background
EDGE_CURVE = [0 if v <= 60 else 255 if v >= 196 else round((v - 60) / 136 * 255) for v in range(256)]


class LogoError(Exception):
    pass


def open_image(source):
    """The image as RGBA, upright (photo orientation applied). Refuses animations and images so
    large that they could only be an attack or a mistake."""
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        try:
            with Image.open(source) as image:
                if getattr(image, "n_frames", 1) > 1:
                    raise LogoError("不支持动图，请用静态图片")
                if image.width * image.height > MAX_PIXELS:
                    raise LogoError(f"图片太大（{image.width} × {image.height} 像素）")
                return ImageOps.exif_transpose(image).convert("RGBA")
        except LogoError:
            raise
        except (Image.DecompressionBombError, Image.DecompressionBombWarning):
            raise LogoError("图片太大") from None
        except Exception:
            raise LogoError("不是能识别的图片") from None


def logo_mask(source):
    """Where the logo is (0-255), trimmed to its visible part (see full_mask)."""
    mask = full_mask(open_image(source))
    if box := visible_box(mask):
        mask = mask.crop(box)
    return mask


def full_mask(rgba):
    """Where the logo is (0-255) in an RGBA image, untrimmed (see _plain_mask). A logo printed on a
    solid shape of its own, a card or badge, is what is printed on it (see _on_card): white letters on
    a black square are the letters, a black outline and name on a white oval are the outline and name.
    Retail's POPs show the logo itself, with no box behind it."""
    mask = _without_tints(rgba, _plain_mask(rgba))
    for _ in range(2):  # a black square on a white card with a transparent margin: two layers
        inner = _on_card(rgba, mask)
        if inner is None:
            break
        mask = inner
    return mask


def _plain_mask(rgba):
    """Where the logo is, taking the image as it is. Transparent logos use their alpha,
    unless the logo sits on an opaque card of its own (a white box with a transparent margin):
    then, as in opaque logos, the logo is whatever differs from the background colour (the
    corners, or the card's edge), at full strength from the logo's own contrast on, so light
    colours stay solid and the soft anti-aliased edge is kept."""
    alpha = rgba.getchannel("A")
    if alpha.getextrema()[0] == 255:
        rgb = rgba.convert("RGB")
        corners = [rgb.getpixel(xy) for xy in ((0, 0), (rgb.width - 1, 0), (0, rgb.height - 1), (rgb.width - 1, rgb.height - 1))]
        mask = _difference_mask(rgb, tuple(sorted(corner[i] for corner in corners)[1] for i in range(3)))
        return mask if visible_box(mask) else alpha  # all one colour: the whole picture is the logo (a block)
    if card := _card_colour(rgba):
        on_card = ImageChops.multiply(alpha, _difference_mask(rgba.convert("RGB"), card))
        if visible_box(on_card):  # else the solid shape is the logo itself
            return on_card
    return alpha


TINT_SHARE = 0.5  # a colour lighter than this share of the logo's darkest marks may be a tint
TINT_CARRIES = 0.05  # darker marks covering this much of a colour's area are printed on it
TINT_MIN_SHARE = 0.005  # of the logo: smaller colours are edges and specks, judged with what they edge
TINT_SIDE_PX = 300  # which colours are tints is judged on the image shrunk to this


def _without_tints(rgba, mask):
    """`mask` without the light colours that darker marks are printed on. One colour can't show black
    letters on a yellow disc (Dr. Martens): both would be ink, the letters lost in a black blob. So a
    colour that is clearly lighter than the logo's darkest marks, and that has such marks on it, is a
    tint: it turns to paper, the marks stay. A light colour with nothing printed on it (an orange
    swoosh beside a black name) is part of the logo and stays ink. Lightness is judged against the
    paper: white behind a transparent logo, the background colour of an opaque one."""
    rgb = rgba.convert("RGB")
    alpha = rgba.getchannel("A")
    if alpha.getextrema()[0] == 255:
        corners = [rgb.getpixel(xy) for xy in ((0, 0), (rgb.width - 1, 0), (0, rgb.height - 1), (rgb.width - 1, rgb.height - 1))]
        paper = tuple(sorted(corner[i] for corner in corners)[1] for i in range(3))
    else:
        paper = (255, 255, 255)
    paper_light = round(0.299 * paper[0] + 0.587 * paper[1] + 0.114 * paper[2])
    darkness = ImageChops.difference(rgb.convert("L"), Image.new("L", rgb.size, paper_light))

    scale = min(1.0, TINT_SIDE_PX / max(mask.size))
    size = (max(1, round(mask.width * scale)), max(1, round(mask.height * scale)))
    width, height = size
    small_ink = [value > 128 for value in mask.resize(size, Image.Resampling.BOX).getdata()]
    small_dark = list(darkness.resize(size, Image.Resampling.BOX).getdata())
    small_colour = [tuple(value // 32 for value in pixel) for pixel in rgb.resize(size, Image.Resampling.BOX).getdata()]
    inked = sorted(small_dark[i] for i, on in enumerate(small_ink) if on)
    if not inked:
        return mask
    strong = inked[int(0.9 * (len(inked) - 1))]  # the logo's darkest marks
    if strong < 128:  # no dark marks: nothing can be printed on a tint
        return mask
    light = TINT_SHARE * strong
    marks = [on and small_dark[i] >= light for i, on in enumerate(small_ink)]
    pale = [on and not marks[i] for i, on in enumerate(small_ink)]
    if not any(pale):
        return mask
    # Where a light colour is paper: in the holes of the dark marks (lettering cut out of a black ring,
    # the stripes in a black letter; not the marks' own soft edges), and on a tint, edges included (the
    # rim of a yellow disc). Tints are judged shape by shape: white letters beside a white figure on a
    # badge stay letters.
    zone = [inside and not marks[i] for i, inside in enumerate(_filled(marks, width, height))]
    tint = [False] * (width * height)
    for colour in {small_colour[i] for i, on in enumerate(pale) if on}:
        same = [on and small_colour[i] == colour for i, on in enumerate(pale)]
        for piece in _pieces(same, width, height, eight=True):
            if len(piece) < TINT_MIN_SHARE * len(inked):
                continue
            shape = [False] * (width * height)
            for i in piece:
                shape[i] = True
            area = _filled(shape, width, height)
            if sum(1 for i, inside in enumerate(area) if inside and marks[i]) >= TINT_CARRIES * sum(area):
                tint = [a or b for a, b in zip(tint, area)]
    if any(tint):
        rim = Image.new("L", size)
        rim.putdata([255 if on else 0 for on in tint])
        rim = list(rim.filter(ImageFilter.MaxFilter(3)).getdata())
        zone = [inside or rim[i] > 0 for i, inside in enumerate(zone)]
    if not any(on and zone[i] for i, on in enumerate(pale)):
        return mask
    paper = Image.new("L", size)
    paper.putdata([255 if inside else 0 for inside in zone])
    paper = paper.resize(mask.size, Image.Resampling.BILINEAR).point(lambda v: 255 if v >= 128 else 0)
    knock = ImageChops.multiply(paper, darkness.point(lambda v: 255 if v < light else 0))
    return ImageChops.subtract(mask, knock)


def visible_box(mask):
    """(left, top, right, bottom) of the visible part of a mask, or None."""
    return mask.point(lambda v: 255 if v > FAINT else 0).getbbox()


def _difference_mask(rgb, background, within=None):
    """How far each pixel is from `background`, at full strength from the logo's own contrast on.
    `within` (a mask) leaves out everything outside it."""
    difference = _difference(rgb, background)
    if within is not None:
        difference = ImageChops.multiply(difference, within)
    full = _strong(difference.histogram())
    return difference.point(lambda v: 0 if v <= FAINT else 255 if v >= full else round((v - FAINT) / (full - FAINT) * 255))


def _difference(rgb, colour):
    red, green, blue = ImageChops.difference(rgb, Image.new("RGB", rgb.size, colour)).split()
    return ImageChops.lighter(ImageChops.lighter(red, green), blue)


CARD_SIDE_PX = 200  # a card's shape is judged on the image shrunk to this
CARD_MIN_AREA = 0.02  # of the image
CARD_MIN_FILL = 0.7  # of its bounding box: a square, a circle or an oval, not letters
CARD_MIN_COLOUR = 0.4  # the card's own colour covers at least this much of it
CARD_CONTENT = (0.03, 0.6)  # and what is printed on it this much: no plain boxes, no rings
CARD_LIGHT = 160  # a card this light (average of R, G, B) is the paper the logo is printed on
CARD_BOX_FILL = 0.95  # a dark card counts only when it is a box (like DIESEL's); a dark oval badge stays


def _on_card(rgba, mask):
    """The logo printed on a card or badge, or None when `mask` isn't one.

    A card is one solid shape (filling most of its bounding box) of mostly one colour, with at least
    two separate things of other colours on it (letters, a symbol, an outline), and either light (a
    white oval or box: the paper) or a dark box (white letters on a black square, like DIESEL). Then
    the logo is whatever differs from the card's colour, inside the card. A dark oval or round badge
    (KEEN) is the brand's own shape and stays, with what is on it left out. A plain box (nothing on
    it), a ring or a letter O (one hole), and logos of separate letters are left as they are too. The
    shape is judged on a small copy; the new mask is drawn at full size."""
    scale = min(1.0, CARD_SIDE_PX / max(mask.size))
    size = (max(1, round(mask.width * scale)), max(1, round(mask.height * scale)))
    small = rgba.resize(size, Image.Resampling.BOX)
    width, height = size
    card = _filled([value > 128 for value in mask.resize(size, Image.Resampling.BOX).getdata()], width, height)
    count = sum(card)
    if count < CARD_MIN_AREA * width * height:
        return None
    if max(len(piece) for piece in _pieces(card, width, height)) < 0.95 * count:  # one shape, not letters
        return None
    xs = [i % width for i, on in enumerate(card) if on]
    ys = [i // width for i, on in enumerate(card) if on]
    fill = count / ((max(xs) - min(xs) + 1) * (max(ys) - min(ys) + 1))
    if fill < CARD_MIN_FILL:
        return None
    pixels = list(small.getdata())
    opaque = [i for i, on in enumerate(card) if on and pixels[i][3] > 128]
    if not opaque:
        return None
    colour = _main_colour([pixels[i][:3] for i in opaque])
    if sum(colour) / 3 < CARD_LIGHT and fill < CARD_BOX_FILL:  # a dark round or oval badge is the brand's shape
        return None
    printed = [i for i in opaque if max(abs(a - b) for a, b in zip(pixels[i][:3], colour)) > 2 * FAINT]
    share = len(printed) / len(opaque)
    if len(opaque) - len(printed) < CARD_MIN_COLOUR * len(opaque) or not CARD_CONTENT[0] <= share <= CARD_CONTENT[1]:
        return None
    marks = [False] * (width * height)
    for i in printed:
        marks[i] = True
    if len(_pieces(marks, width, height, eight=True)) < 2:
        return None

    inside = Image.new("L", size)
    inside.putdata([255 if on else 0 for on in card])
    inside = inside.resize(mask.size, Image.Resampling.BILINEAR).point(lambda v: 255 if v >= 128 else 0)
    # Keep clear of the card's edge, where it blends into what is around it; on a transparent picture
    # the card's opaque edge itself counts (an outline round a badge), up to where the picture ends.
    within = inside.filter(ImageFilter.MinFilter(2 * max(1, round(1 / scale)) + 1))
    alpha = rgba.getchannel("A")
    if alpha.getextrema()[0] < 255:
        edge = ImageChops.multiply(inside.filter(ImageFilter.MaxFilter(3)), alpha.point(lambda v: 255 if v > 250 else 0))
        within = ImageChops.multiply(ImageChops.lighter(within, edge), alpha)
    logo = _difference_mask(rgba.convert("RGB"), colour, within)
    return logo if visible_box(logo) else None


def _main_colour(colours):
    """The colour most of `colours` are close to."""
    buckets = Counter(tuple(value // 32 for value in colour) for colour in colours)
    bucket = buckets.most_common(1)[0][0]
    near = [colour for colour in colours if tuple(value // 32 for value in colour) == bucket]
    return tuple(sorted(colour[i] for colour in near)[len(near) // 2] for i in range(3))


def _filled(solid, width, height):
    """`solid` with its holes filled: everything not reachable from the edge without crossing it."""
    outside = [False] * (width * height)
    queue = [i for i in range(width * height)
             if not solid[i] and (i % width in (0, width - 1) or i // width in (0, height - 1))]
    for i in queue:
        outside[i] = True
    while queue:
        i = queue.pop()
        x, y = i % width, i // width
        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < width and 0 <= ny < height:
                j = ny * width + nx
                if not outside[j] and not solid[j]:
                    outside[j] = True
                    queue.append(j)
    return [not out for out in outside]


def _pieces(on, width, height, eight=False):
    """The separate shapes in a mask (lists of pixel indexes), touching sideways (or diagonally too)."""
    steps = [(-1, 0), (1, 0), (0, -1), (0, 1)] + ([(-1, -1), (1, -1), (-1, 1), (1, 1)] if eight else [])
    seen = [False] * (width * height)
    pieces = []
    for start in range(width * height):
        if not on[start] or seen[start]:
            continue
        seen[start] = True
        piece, queue = [], [start]
        while queue:
            i = queue.pop()
            piece.append(i)
            x, y = i % width, i // width
            for dx, dy in steps:
                nx, ny = x + dx, y + dy
                if 0 <= nx < width and 0 <= ny < height:
                    j = ny * width + nx
                    if on[j] and not seen[j]:
                        seen[j] = True
                        queue.append(j)
        pieces.append(piece)
    return pieces


def _card_colour(rgba):
    """The colour of an opaque card the logo sits on, if any: the edge of the opaque part is one colour."""
    box = rgba.getchannel("A").point(lambda v: 255 if v > 128 else 0).getbbox()
    if not box:
        return None
    left, top, right, bottom = box[0], box[1], box[2] - 1, box[3] - 1
    edge = [rgba.getpixel((x, y)) for x in range(left, right + 1) for y in (top, bottom)]
    edge += [rgba.getpixel((x, y)) for y in range(top, bottom + 1) for x in (left, right)]
    solid = [pixel[:3] for pixel in edge if pixel[3] > 128]
    if len(solid) < 0.9 * len(edge):
        return None
    colour = tuple(sorted(pixel[i] for pixel in solid)[len(solid) // 2] for i in range(3))
    close = sum(max(abs(a - b) for a, b in zip(pixel, colour)) <= 2 * FAINT for pixel in solid)
    return colour if close >= 0.9 * len(solid) else None


def _strong(histogram):
    """The difference from the background that counts as fully logo: most of the logo's pixels reach it."""
    counts = histogram[2 * FAINT:]
    total = sum(counts)
    if not total:
        return 255
    running = 0
    for value, count in enumerate(counts, start=2 * FAINT):
        running += count
        if running >= 0.5 * total:
            return max(value, 3 * FAINT)
    return 255


def logo_size(source):
    """(width, height) in pixels of the logo's visible part."""
    return logo_mask(source).size


def print_dpi(width_px, width_cm):
    return width_px / (width_cm / 2.54) if width_cm else 0.0


REFERENCE_AREA_CM2 = 22.0  # about the room Retail's POPs give a logo
REFERENCE_MAX_WIDTH_CM = 17.0


def typical_print_dpi(width_px, height_px):
    """The logo's print resolution at a typical POP size (REFERENCE_AREA_CM2 at its proportions): very
    low ones print blurred even after smoothing."""
    width_cm = min(REFERENCE_MAX_WIDTH_CM, (REFERENCE_AREA_CM2 * width_px / height_px) ** 0.5)
    return print_dpi(width_px, width_cm)


def colour_logo(source, color="000000", width_cm=None):
    """(PNG bytes, visible size in source pixels) of the logo in one colour (see draw_logo)."""
    mask = logo_mask(source)
    return draw_logo(mask, color, width_cm), mask.size


def draw_logo(mask, color="000000", width_cm=None):
    """PNG bytes of a logo mask in one colour. With `width_cm`, it is drawn at PRINT_DPI for that
    printed width: smoothly enlarged, edges sharpened."""
    if width_cm:
        width = min(MAX_SIDE_PX, round(width_cm / 2.54 * PRINT_DPI))
        if width > mask.width:
            source_width = mask.width
            height = max(1, round(width * mask.height / mask.width))
            histogram = mask.histogram()
            stepped = sum(histogram[16:240]) < 0.02 * sum(histogram)  # hardly any soft edge: stair-stepped
            mask = mask.resize((width, height), Image.Resampling.LANCZOS)
            if stepped:  # round the steps off before sharpening
                mask = mask.filter(ImageFilter.GaussianBlur(width / source_width * 0.5))
            mask = mask.point(EDGE_CURVE)
    image = Image.new("RGBA", mask.size, (*bytes.fromhex(color), 0))
    image.putalpha(mask)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def black_logo(source):
    """(PNG bytes, (width, height)) of the logo in black at its own size: previews in the admin."""
    return colour_logo(source)


def is_block(source):
    """True when someone should look at the logo before it prints: in one colour it is nearly a
    solid rectangle (a coloured box with a margin around it), or nothing of it is visible."""
    histogram = logo_mask(source).histogram()
    pixels = sum(histogram)
    coverage = sum(value * count for value, count in enumerate(histogram)) / (255 * pixels) if pixels else 0
    return coverage >= BLOCK_COVERAGE or coverage == 0


def _usable(logos):
    return [logo for logo in logos if logo.image and Path(logo.image.path).is_file()]  # a lost file counts as missing


def chosen_logos(stores):
    """{brand_group_key: BrandLogo} for the stores' brands that have a logo."""
    keys = {brand_group_key(store.brand_name) for store in stores}
    return {logo.brand: logo for logo in _usable(BrandLogo.objects.filter(brand__in=keys).exclude(image=""))}


def logo_paths(stores):
    """What logo_for looks up: the logo image of each of the stores' brands that has one."""
    return {key: Path(logo.image.path) for key, logo in chosen_logos(stores).items()}


def logo_for(store, found):
    """The store's entry in logo_paths (or logo_scales), or None."""
    return found.get(brand_group_key(store.brand_name))


def logo_scales(stores):
    """Like logo_paths, the display size as a factor of each logo shown bigger or smaller."""
    return {key: logo.display_scale / 100 for key, logo in chosen_logos(stores).items() if logo.display_scale != 100}


def store_image(logo, data, extension):
    """Save a new image for the logo (checked with check_image first), measure it and check it for a
    coloured box. The old file goes once the change is committed, so a rolled-back change still has
    its image, unless another brand's logo uses the same file."""
    old = logo.image.name if logo.image else ""
    logo.image.save(f"{hashlib.sha256(data).hexdigest()[:16]}.{extension}", ContentFile(data), save=False)
    logo.manual = True
    logo.suspect = is_block(io.BytesIO(data))
    logo.digest = hashlib.sha256(data).hexdigest()
    logo.width_px, logo.height_px = logo_size(io.BytesIO(data))
    logo.updated_at = timezone.now()
    logo.save()
    if old and old != logo.image.name and not BrandLogo.objects.filter(image=old).exists():
        storage = logo.image.storage
        transaction.on_commit(lambda: storage.delete(old))


def check_image(data):
    """The file extension for image bytes. Raises LogoError when it isn't a picture we can use."""
    open_image(io.BytesIO(data))  # decodes it fully: broken, animated or oversized images stop here
    with Image.open(io.BytesIO(data)) as image:
        image_format = image.format
    if image_format not in FORMATS:
        raise LogoError(f"不支持 {image_format} 格式，请用 PNG、JPG 或 WebP")
    return FORMATS[image_format]
