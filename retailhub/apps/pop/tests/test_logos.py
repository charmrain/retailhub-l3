import io

import pytest
from PIL import Image, ImageDraw

from apps.pop import logos
from apps.pop.logos import (
    LogoError, black_logo, check_image, colour_logo, is_block, logo_for, logo_paths, print_dpi, store_image,
)
from apps.pop.models import BrandLogo
from apps.pop.tests.helpers import make_store
from apps.pop.tests.samples import png
from apps.stores.models import Store

def test_transparent_logo_turns_black_and_is_trimmed(tmp_path):
    image = Image.new("RGBA", (100, 60), (0, 0, 0, 0))
    image.paste((200, 30, 30, 255), (20, 10, 80, 50))  # a red mark with a transparent margin
    image.save(tmp_path / "logo.png")

    data, size = black_logo(tmp_path / "logo.png")

    assert size == (60, 40)
    assert Image.open(io.BytesIO(data)).getpixel((30, 20)) == (0, 0, 0, 255)


def test_white_background_is_cut_out(tmp_path):
    image = Image.new("RGB", (100, 60), "white")
    image.paste((0, 80, 160), (10, 10, 90, 50))
    image.save(tmp_path / "logo.png")

    data, size = black_logo(tmp_path / "logo.png")

    logo = Image.open(io.BytesIO(data))
    assert size == (80, 40)
    assert logo.getpixel((40, 20)) == (0, 0, 0, 255)


def saved(image, format="PNG", **options):
    buffer = io.BytesIO()
    image.save(buffer, format=format, **options)
    buffer.seek(0)
    return buffer


def test_light_coloured_logos_stay_solid():
    yellow = Image.new("RGB", (100, 60), "white")
    yellow.paste((255, 220, 0), (10, 10, 90, 50))

    data, _ = colour_logo(saved(yellow))

    assert Image.open(io.BytesIO(data)).getpixel((40, 20)) == (0, 0, 0, 255)


def test_letters_on_a_full_bleed_box_are_the_logo():
    box = Image.new("RGB", (200, 60), "darkred")
    for left in range(20, 180, 20):  # white strokes on a red box that fills the picture
        box.paste((255, 255, 255), (left, 20, left + 8, 40))

    data, size = colour_logo(saved(box), "FFFFFF")

    assert size == (148, 20)  # the letters, not the box
    assert Image.open(io.BytesIO(data)).getpixel((4, 10)) == (255, 255, 255, 255)
    assert not is_block(saved(box))


def test_a_logo_on_its_own_white_card_is_the_letters():
    card = Image.new("RGBA", (200, 70), (0, 0, 0, 0))
    card.paste((255, 255, 255, 255), (10, 10, 190, 60))  # an opaque white card inside a transparent margin
    for left in range(30, 170, 20):
        card.paste((4, 0, 0, 255), (left, 25, left + 8, 45))

    data, size = colour_logo(saved(card))

    assert size == (128, 20)
    assert not is_block(saved(card))


def strokes(image, colour, box, step=20, width=8):
    left, top, right, bottom = box
    for x in range(left, right, step):
        image.paste(colour, (x, top, x + width, bottom))
    return image


@pytest.mark.parametrize("margin", [(0, 0, 0, 0), (255, 255, 255, 140), (255, 255, 255, 255)])
def test_white_letters_on_a_black_square_are_the_letters(margin):
    # KAILAS: a white symbol and name on a black square, around it transparency, a faint white
    # card, or an opaque white background
    square = Image.new("RGBA", (300, 240), margin)
    square.paste((0, 0, 0, 255), (80, 40, 240, 200))
    strokes(square, (255, 255, 255, 255), (100, 80, 220, 160))

    mask = logos.full_mask(square)

    assert mask.getpixel((104, 120)) == 255  # a white stroke prints
    assert mask.getpixel((90, 50)) == 0  # the square doesn't
    assert logos.visible_box(mask) == (100, 80, 208, 160)


def test_an_outline_and_name_on_a_white_oval_are_the_logo():
    # kidsland: a black outline and name on a white oval, transparent around it
    badge = Image.new("RGBA", (320, 160), (0, 0, 0, 0))
    draw = ImageDraw.Draw(badge)
    draw.ellipse((10, 10, 310, 150), fill=(255, 255, 255, 255), outline=(0, 0, 0, 255), width=8)
    strokes(badge, (0, 0, 0, 255), (90, 60, 230, 100))

    mask = logos.full_mask(badge)

    assert mask.getpixel((94, 80)) == 255  # the name
    assert mask.getpixel((160, 14)) == 255  # the outline
    assert mask.getpixel((160, 120)) == 0  # not the white inside
    assert not is_block(saved(badge))


def test_a_dark_oval_badge_keeps_its_shape():
    # KEEN: white letters on a black oval, on white; the oval is the brand's shape
    badge = Image.new("RGBA", (320, 160), (255, 255, 255, 255))
    ImageDraw.Draw(badge).ellipse((10, 10, 310, 150), fill=(0, 0, 0, 255))
    strokes(badge, (255, 255, 255, 255), (90, 60, 230, 100))

    mask = logos.full_mask(badge)

    assert mask.getpixel((160, 120)) == 255
    assert mask.getpixel((94, 80)) == 0


def test_a_coloured_box_with_a_margin_or_nothing_visible_needs_a_look():
    boxed = Image.new("RGB", (200, 60), "white")
    boxed.paste((120, 0, 0), (10, 5, 190, 55))
    wordmark = Image.new("RGB", (200, 60), "white")
    wordmark.paste((0, 0, 0), (10, 20, 190, 30))
    wordmark.paste((0, 0, 0), (10, 40, 100, 50))

    assert is_block(saved(boxed))
    assert is_block(saved(Image.new("RGB", (200, 60), "white")))
    assert not is_block(saved(wordmark))


def test_logos_are_drawn_at_print_resolution_with_clean_edges():
    small = Image.new("RGBA", (40, 10), (0, 0, 0, 0))
    small.paste((0, 0, 0, 255), (0, 0, 40, 10))

    data, size = colour_logo(saved(small), width_cm=4.0)

    drawn = Image.open(io.BytesIO(data))
    assert size == (40, 10)  # what the source has, for the resolution check
    assert drawn.size == (472, 118)  # 4 cm at 300 dpi
    histogram = drawn.getchannel("A").histogram()
    assert sum(histogram[30:225]) < 0.05 * sum(histogram)  # sharp: hardly any half-transparent pixels
    assert print_dpi(40, 4.0) == pytest.approx(25.4)


def test_photos_are_turned_upright():
    tall = Image.new("RGB", (20, 60), "white")
    tall.paste((0, 0, 0), (5, 5, 15, 55))
    exif = Image.Exif()
    exif[274] = 6  # taken rotated: shown turned by 90 degrees

    assert colour_logo(saved(tall, "JPEG", exif=exif))[1][0] > colour_logo(saved(tall, "JPEG"))[1][0]


def test_animated_and_oversized_pictures_are_refused(monkeypatch):
    frames = [Image.new("RGB", (10, 10), color) for color in ("red", "blue")]
    animated = saved(frames[0], "GIF", save_all=True, append_images=frames[1:])
    with pytest.raises(LogoError, match="动图"):
        check_image(animated.getvalue())

    monkeypatch.setattr(logos, "MAX_PIXELS", 100)
    with pytest.raises(LogoError, match="图片太大"):
        check_image(png((20, 20)))


@pytest.fixture
def stores(db):
    make_store("JOSEH1", "Joseph", brand_identity="15669")
    make_store("JOSEP2", "Joseph Pop-up", village_id="SZV", brand_identity="15669_Pop")
    make_store("JOSET3", "Joseph Temp", brand_identity="")
    make_store("FILAS1", "Fila", brand_identity="FILAS02")  # the store master gave it Fila Fusion's identity
    make_store("FILAS2", "Fila Fusion", brand_identity="FILAS02")


def saved_logo(brand, data=None):
    logo = BrandLogo(brand=brand)
    store_image(logo, data or png(), "png")
    return logo


def test_every_store_of_a_brand_prints_its_logo(stores, media):
    logo = saved_logo("JOSEPH")
    joseph = list(Store.objects.filter(lease_id__startswith="JOSE"))

    paths = logo_paths(joseph)

    assert {logo_for(store, paths) for store in joseph} == {media / logo.image.name}  # pop-up, Temp, no identity


def test_brands_sharing_a_dwh_identity_keep_their_own_logos(stores, media):
    fila, fusion = saved_logo("FILA", png((300, 100), "black")), saved_logo("FILA FUSION", png((200, 100), "black"))
    stores = list(Store.objects.filter(lease_id__startswith="FILA"))

    paths = logo_paths(stores)

    assert {store.brand_name: logo_for(store, paths).name for store in stores} == {
        "Fila": fila.image.name.split("/")[-1], "Fila Fusion": fusion.image.name.split("/")[-1],
    }


def test_a_lost_logo_file_counts_as_missing(stores, media):
    logo = saved_logo("JOSEPH")
    (media / logo.image.name).unlink()  # e.g. media restored from an older copy than the database

    assert logo_paths(Store.objects.filter(lease_id="JOSEH1")) == {}


def test_a_new_picture_replaces_the_old_file_unless_another_brand_uses_it(stores, media, django_capture_on_commit_callbacks):
    logo = saved_logo("JOSEPH", png((300, 100), "black"))
    first = logo.image.name
    BrandLogo.objects.create(brand="OTHER", image=first)

    with django_capture_on_commit_callbacks(execute=True):
        store_image(logo, png((200, 100), "black"), "png")
    assert (media / first).is_file()  # still OTHER's

    second = logo.image.name
    with django_capture_on_commit_callbacks(execute=True):
        store_image(logo, png((100, 100), "black"), "png")
    assert not (media / second).is_file()
    assert logo.manual and logo.digest and logo.width_px


def test_black_marks_on_a_light_disc_stay_visible():
    # Dr. Martens: black lettering printed on a yellow disc, a black name beside it, transparent around
    logo = Image.new("RGBA", (320, 140), (0, 0, 0, 0))
    draw = ImageDraw.Draw(logo)
    draw.ellipse((150, 10, 280, 130), fill=(240, 200, 30, 255))
    strokes(logo, (0, 0, 0, 255), (170, 50, 260, 80))  # on the disc
    strokes(logo, (0, 0, 0, 255), (10, 40, 140, 100))  # the name

    mask = logos.full_mask(logo)

    assert mask.getpixel((174, 65)) == 255  # the lettering on the disc
    assert mask.getpixel((14, 70)) == 255  # the name
    assert mask.getpixel((215, 115)) == 0  # the disc itself: paper, not a black blob


def test_a_light_colour_with_nothing_on_it_stays_ink():
    logo = Image.new("RGBA", (300, 100), (0, 0, 0, 0))
    strokes(logo, (0, 0, 0, 255), (10, 20, 150, 80))
    ImageDraw.Draw(logo).rectangle((180, 30, 290, 70), fill=(255, 160, 0, 255))  # an orange mark, nothing on it

    assert logos.full_mask(logo).getpixel((235, 50)) == 255


def test_light_lettering_in_a_dark_shape_is_cut_out_and_light_letters_beside_it_stay():
    # MLB: a white figure on a dark badge, white letters beside it; CASETiFY: white letters on a black bar
    logo = Image.new("RGBA", (360, 120), (0, 0, 0, 0))
    draw = ImageDraw.Draw(logo)
    draw.rectangle((10, 10, 170, 110), fill=(0, 40, 110, 255))
    draw.rectangle((60, 30, 120, 90), fill=(255, 255, 255, 255))  # the figure on the badge
    strokes(logo, (255, 255, 255, 255), (200, 40, 350, 80))  # letters beside it

    mask = logos.full_mask(logo)

    assert mask.getpixel((20, 20)) == 255  # the badge
    assert mask.getpixel((90, 60)) == 0  # the figure, cut out of it
    assert mask.getpixel((204, 60)) == 255  # the letters stay
