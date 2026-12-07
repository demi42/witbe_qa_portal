# The portal as one image: Python 3.14, the locked packages, the code, the static files.
# The tests run during the build, so an image that exists has passed them.
FROM python:3.14-slim

COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/app/.venv PYTHONUNBUFFERED=1
WORKDIR /app

# packages first: this layer is reused while pyproject.toml and uv.lock stay the same
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY . .
ENV PATH=/app/.venv/bin:$PATH DJANGO_DEBUG=0
RUN DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput \
 && DJANGO_SECRET_KEY=build-only python manage.py test

# uid 1000 is tamuc on the server, so the data folder stays writable for both
RUN useradd --uid 1000 --create-home portal && mkdir /data && chown portal /data
USER portal
EXPOSE 8000
CMD ["sh", "-c", "python manage.py migrate --noinput && exec gunicorn config.wsgi --bind 0.0.0.0:8000 --workers 3 --timeout 180 --access-logfile -"]
