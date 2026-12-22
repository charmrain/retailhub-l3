"""Template Logo colour policy. Measure only the planned mark on a clean slide raster."""
import math

from PIL import Image

from apps.pop.layout import PPT_LOGO_COLOUR_SOURCES

MODES = ("auto", "white", "black")
MANUAL = {"white": "FFFFFF", "black": "000000"}
# Linear sRGB luminance at which black and white provide equal contrast.
_EQUAL_CONTRAST = math.sqrt(0.05 * 1.05) - 0.05
# Use a template preference only in the narrow band where black and white both
# have substantial contrast. This is a tie-break, not a publication requirement.
_BALANCED_CONTRAST = 4.0
_WHITE_LUMINANCE_LIMIT = 1.05 / _BALANCED_CONTRAST - 0.05
_BLACK_LUMINANCE_LIMIT = _BALANCED_CONTRAST * 0.05 - 0.05
_SRGB = tuple(v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4
              for v in (n / 255 for n in range(256)))


def load_background(path):
    if path is not None:
        try:
            with Image.open(path) as picture:
                return picture.convert("RGB")
        except (OSError, ValueError, Image.DecompressionBombError):
            return None  # optional measurement, not a prerequisite for writing a POP
    return None


def uses_background(sample, mode):
    return mode not in MANUAL and sample.logo.color_source not in PPT_LOGO_COLOUR_SOURCES.values()


def _copy_foreground(color):
    """Near-white or near-black body text says which foreground the template uses."""
    try:
        channels = bytes.fromhex(color)
    except ValueError:
        return None  # unresolved theme/non-RGB colour is not a cue
    if len(channels) != 3:
        return None
    if min(channels) >= 200:
        return "FFFFFF"
    if max(channels) <= 55:
        return "000000"
    return None


def choose(sample, mode, background, *, top, width, height):
    original = sample.logo.color
    if mode in MANUAL:
        return MANUAL[mode], "manual"
    if not uses_background(sample, mode):
        return original, "powerpoint-brightness"
    if background is None or width <= 0 or height <= 0:
        return original, "background-unavailable"
    left, right = sample.column_x - width / 2, sample.column_x + width / 2
    if not (0 <= left < right <= sample.page_width and 0 <= top < top + height <= sample.page_height):
        return original, "background-unavailable"
    sx, sy = background.width / sample.page_width, background.height / sample.page_height
    pixels = background.crop((math.floor(left * sx), math.floor(top * sy),
                              math.ceil(right * sx), math.ceil((top + height) * sy)))
    rgb = pixels.tobytes()
    preferred = _copy_foreground(sample.cn.color)
    dark = white_ok = black_ok = 0
    for r, g, b in zip(rgb[::3], rgb[1::3], rgb[2::3]):
        luminance = 0.2126 * _SRGB[r] + 0.7152 * _SRGB[g] + 0.0722 * _SRGB[b]
        dark += luminance < _EQUAL_CONTRAST
        if preferred:
            white_ok += luminance <= _WHITE_LUMINANCE_LIMIT
            black_ok += luminance >= _BLACK_LUMINANCE_LIMIT
    count = pixels.width * pixels.height
    if preferred and min(white_ok, black_ok) * 5 >= count * 4:
        return preferred, "background-balanced-template"
    if dark * 5 >= count * 4:
        return "FFFFFF", "background-dark"
    if (count - dark) * 5 >= count * 4:
        return "000000", "background-light"
    return original, "background-mixed"
