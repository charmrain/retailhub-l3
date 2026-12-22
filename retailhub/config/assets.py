"""{% asset "css/retailhub.css" %}: the static URL with ?v=<content hash> (template library "assets").

Without it a browser keeps using a stylesheet or script it has cached, while the page itself is new: the
dev server sends no cache headers (so browsers guess, often for days), and whitenoise lets them keep a
file for 60 seconds after a deploy. A new page with the old CSS shows broken controls. The hash changes
with the file, so the link does too, and the browser fetches it again.
"""

import hashlib
import os
from functools import lru_cache

from django import template
from django.contrib.staticfiles import finders
from django.templatetags.static import static

register = template.Library()


@lru_cache(maxsize=64)
def _version(path, modified):  # `modified` is part of the key: a changed file is read again
    with open(path, "rb") as file:
        return hashlib.sha256(file.read()).hexdigest()[:12]


@register.simple_tag
def asset(name):
    path = finders.find(name)
    if not path:
        return static(name)
    return f"{static(name)}?v={_version(path, os.stat(path).st_mtime_ns)}"
