FROM python:3.12-slim

# Override at build time to use a PyPI mirror, e.g.
#   docker compose build --build-arg PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG INSTALL_DEV=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    TZ=Asia/Shanghai

WORKDIR /app

# Fonts for measuring POP text (apps/pop/textfit.py): Noto Sans CJK for Chinese,
# DejaVu Sans standing in for the template's BrownStd (wider, so what fits here fits in print).
# LibreOffice Impress (headless) and poppler draw the POP page previews (apps/pop/render.py):
# PPTX to PDF, then one picture per page. About 400 MB of the image; preview only, printing
# uses the downloaded PPT. deploy/fontconfig.conf maps the templates' fonts to the ones here.
# Override at build time to use a Debian mirror, e.g. --build-arg APT_MIRROR=https://mirrors.aliyun.com
ARG APT_MIRROR=
RUN if [ -n "$APT_MIRROR" ]; then sed -i "s|http://deb.debian.org|${APT_MIRROR}|g" /etc/apt/sources.list.d/debian.sources; fi \
    && apt-get update \
    && apt-get install -y --no-install-recommends fonts-noto-cjk fonts-dejavu-core \
       libreoffice-impress poppler-utils \
       build-essential default-libmysqlclient-dev pkg-config \
    && rm -rf /var/lib/apt/lists/*
COPY deploy/fontconfig.conf /etc/fonts/local.conf

# supercronic runs the scheduled jobs in the scheduler service (deploy/crontab). If github.com can't
# be reached, pass SUPERCRONIC_URL for a mirror; the SHA1 is checked whichever URL is used.
# Local development has no scheduler service, so compose.override.yaml skips it (INSTALL_SUPERCRONIC=false).
ARG INSTALL_SUPERCRONIC=true
ARG SUPERCRONIC_URL=
ARG SUPERCRONIC_VERSION=v0.2.51
ARG SUPERCRONIC_SHA1SUM=1692066e350a88ff4d7d6474fe3c7a6c41ec5e89
RUN if [ "$INSTALL_SUPERCRONIC" = "true" ]; then \
        url="${SUPERCRONIC_URL:-https://github.com/aptible/supercronic/releases/download/${SUPERCRONIC_VERSION}/supercronic-linux-amd64}" \
        && python -c "import sys, urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" "$url" /usr/local/bin/supercronic \
        && echo "${SUPERCRONIC_SHA1SUM}  /usr/local/bin/supercronic" | sha1sum -c - \
        && chmod +x /usr/local/bin/supercronic; \
    fi

COPY requirements.txt requirements-dev.txt ./
RUN pip install --index-url "$PIP_INDEX_URL" -r requirements.txt \
    && if [ "$INSTALL_DEV" = "true" ]; then pip install --index-url "$PIP_INDEX_URL" -r requirements-dev.txt; fi

COPY . .

# Collect static files into the image; the secret key is only needed for Django to start.
RUN DJANGO_SECRET_KEY=collectstatic-only python manage.py collectstatic --noinput

RUN useradd --create-home --uid 1000 app && mkdir -p /app/media && chown -R app:app /app
USER app

EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "120"]
