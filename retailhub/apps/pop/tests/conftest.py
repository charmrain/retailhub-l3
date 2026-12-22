import pytest

from apps.pop import library
from apps.pop.tests.samples import VILLAGE_A4


@pytest.fixture
def media(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path / "media"
    return settings.MEDIA_ROOT


@pytest.fixture
def village_template(db, media):
    """The bundled A4 template, uploaded and enabled."""
    return library.add(VILLAGE_A4.read_bytes(), "Village A4 POP", activate=True)
