"""The language each page is shown in (system design 9).

Retail's pages are in English or Chinese, as the user picks with the EN / 中文 switch in the top bar
(Django's set_language view keeps the choice in a cookie); English when nothing was picked yet. The
admin defaults to Chinese, with English pages for Event Management.
"""

from django.conf import settings
from django.utils import translation

LANGUAGES = {code for code, _ in settings.LANGUAGES}


def language_for(request):
    if request.path.startswith("/admin/"):
        if request.path.startswith("/admin/events/booking/"):
            return "en"
        return settings.ADMIN_LANGUAGE
    chosen = request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME, "")
    return chosen if chosen in LANGUAGES else settings.RETAIL_DEFAULT_LANGUAGE


class LanguageMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        language = language_for(request)
        translation.activate(language)
        request.LANGUAGE_CODE = language
        response = self.get_response(request)
        response.headers.setdefault("Content-Language", language)
        return response
