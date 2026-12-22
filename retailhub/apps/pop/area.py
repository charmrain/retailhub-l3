"""The area logo + copy may use, measured on the sample page's picture (system design 8.1, v0.39):
a campaign title drawn into the background picture ("12 周年庆 SALE"), the edge of the paper drawn
on it, or artwork at the bottom are not shapes the reading can see. Along the copy's column, the
first row with artwork above the sample logo, and the first one below the sample copy, are found
in the rendered sample page; logo + copy keep clear of them. Never wider than what was read."""

import statistics

from PIL import Image, ImageFilter

WIDTH_PX = 420  # the picture is measured at this width: about 0.5 mm a pixel on A4
BUSY_SD = 20  # a row whose grey levels spread more than this has artwork on it (paper texture: 0-10)
CLEAR_ABOVE_CM = 0.8  # room left under artwork above the logo
CLEAR_BELOW_CM = 0.5  # and over artwork below the copy
SKIP_CM = 0.15  # rows this close to the sample logo or copy are theirs, not the background's


def measure(picture, page_size, column_x, column_width, logo_top, copy_bottom, limits):
    """{"top_cm", "bottom_cm"} where the area is tighter than `limits` (cm from the top of the page;
    either may be missing), from the picture of the sample page (a path or a file)."""
    page_width, page_height = page_size
    with Image.open(picture) as image:
        grey = image.convert("L")
        grey = grey.resize((WIDTH_PX, round(grey.height * WIDTH_PX / grey.width))).filter(ImageFilter.GaussianBlur(1.2))
    pixels, height = grey.load(), grey.height
    per_cm = height / page_height
    inset = column_width * 0.03  # the column's own edges may touch a drawn frame
    left = max(0, int((column_x - column_width / 2 + inset) / page_width * WIDTH_PX))
    right = min(WIDTH_PX, int((column_x + column_width / 2 - inset) / page_width * WIDTH_PX))

    def busy(row):
        return statistics.pstdev([pixels[x, row] for x in range(left, right)]) > BUSY_SD

    area = {}
    top, bottom = limits
    start = int((logo_top - SKIP_CM) * per_cm)
    # Upwards from the logo, to a little above the read limit: artwork just above it needs room too.
    for row in range(start, max(-1, int((top - CLEAR_ABOVE_CM) * per_cm) - 1), -1):
        if busy(row):
            candidate = round((row + 1) / per_cm + CLEAR_ABOVE_CM, 1)
            if top < candidate <= logo_top:
                area["top_cm"] = candidate
            break
    start = int((copy_bottom + SKIP_CM) * per_cm)
    for row in range(start, min(height, int((bottom + CLEAR_BELOW_CM) * per_cm) + 1)):  # downwards from the copy
        if busy(row):
            candidate = round(row / per_cm - CLEAR_BELOW_CM, 1)
            if copy_bottom <= candidate < bottom:
                area["bottom_cm"] = candidate
            break
    return area
