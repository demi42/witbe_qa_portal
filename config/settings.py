"""Django settings for the QA portal.

Two database connections:

  default  our own small tables (markets, features, test cases, mappings).
           SQLite is fine until rollups arrive; switch to Postgres then.
  witbe    the existing Witbe MySQL database, READ ONLY. Never migrated,
           never written to. See witbesource/models.py.
"""

import os
import sys
from pathlib import Path

import pymysql
from dotenv import load_dotenv

# PyMySQL instead of mysqlclient: pure Python, so no build toolchain on Windows.
pymysql.install_as_MySQLdb()

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")


def _env(key, default=None, required=False):
    value = os.environ.get(key, default)
    if required and not value:
        raise RuntimeError(f"Missing required environment variable: {key}")
    return value


DATA_UPLOAD_MAX_NUMBER_FIELDS = 5000  # the labels page has three fields per script

SECRET_KEY = _env("DJANGO_SECRET_KEY", "dev-only-insecure-key-change-me")
DEBUG = _env("DJANGO_DEBUG", "1") == "1"
ALLOWED_HOSTS = [h for h in _env("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",") if h]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "catalog",
    "portal",
    "reports",
    "planner",
    "witbesource",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    # CSS/JS in production, from STATIC_ROOT; no web server needed in front
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Every view requires a login unless decorated @login_not_required.
    # Opt-out beats opt-in here: a new view added later is private by default.
    "django.contrib.auth.middleware.LoginRequiredMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        # In Docker: /data/portal.sqlite3, a volume, so labels and accounts survive a deploy
        "NAME": _env("DJANGO_SQLITE_PATH", str(BASE_DIR / "portal.sqlite3")),
    },
    "witbe": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": _env("WITBE_DB_NAME", "witbe"),
        "USER": _env("WITBE_DB_USER", ""),
        "PASSWORD": _env("WITBE_DB_PASSWORD", ""),
        "HOST": _env("WITBE_DB_HOST", ""),
        "PORT": _env("WITBE_DB_PORT", "3306"),
        "OPTIONS": {
            "charset": "utf8mb4",
            # The source mixes latin1_swedish_ci and utf8mb4_general_ci across
            # tables. We never JOIN across that boundary in SQL -- each table is
            # read on its own and joined in Python. See docs/design/witbe-db-analysis.md 4.2
            "init_command": "SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED",
        },
        "CONN_MAX_AGE": 60,
        "TIME_ZONE": _env("WITBE_DB_TIMEZONE", "UTC"),
    },
}

# The Planner writes through its own connection. Give it its own user with write rights on the planning tables
# only (.env.example); without one it uses the reading user.
DATABASES["witbe_write"] = DATABASES["witbe"] | {
    "USER": _env("WITBE_WRITE_DB_USER") or DATABASES["witbe"]["USER"],
    "PASSWORD": _env("WITBE_WRITE_DB_PASSWORD") or DATABASES["witbe"]["PASSWORD"],
    "TEST": {"MIRROR": "witbe"},
}
#: A python-scripts checkout, so the Planner can offer its scripts and flag paths that no longer exist.
PYTHON_SCRIPTS_DIR = _env("PYTHON_SCRIPTS_DIR", "")
#: Where test logs, screenshots and videos are served: /mnt/mycloud/... on the runner is <WITBE_FILES_URL>/mycloud/...
WITBE_FILES_URL = _env("WITBE_FILES_URL", "http://172.20.117.10:9000").rstrip("/")
WITBE_FILES_MOUNT = _env("WITBE_FILES_MOUNT", "/mnt").rstrip("/")
#: A run's report in Witbe, followed by its run_uuid
WITBE_ANALYTICS_URL = _env("WITBE_ANALYTICS_URL", "https://skyde-ai.cloud.witbe.net/analytics/#/reports/")

# The tests run the real queries, on throwaway SQLite tables.
if sys.argv[1:2] == ["test"]:
    DATABASES["witbe"] = {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}
    DATABASES["witbe_write"] = DATABASES["witbe"] | {"TEST": {"MIRROR": "witbe"}}
    PLANNER_DB = "witbe"  # two connections to one in-memory SQLite lock each other

DATABASE_ROUTERS = ["witbesource.router.WitbeRouter"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ----------------------------------------------------------------- auth
#
# Local username/password accounts with three roles. Deliberately modest: the
# requirement is "different rights for different people", not a security
# boundary against an attacker. See docs/auth.md.
#
# When this outgrows local accounts, the replacement is SSO (mozilla-django-oidc
# against Entra ID), not a bigger home-grown permission system.

LOGIN_URL = "portal:login"
LOGIN_REDIRECT_URL = "reports:home"
LOGOUT_REDIRECT_URL = "portal:login"

# Sessions last a working week, so management is not re-authenticating daily.
SESSION_COOKIE_AGE = 60 * 60 * 24 * 5
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"

# Set DJANGO_SECURE_COOKIES=1 once this is served over HTTPS.
_secure = _env("DJANGO_SECURE_COOKIES", "0") == "1"
SESSION_COOKIE_SECURE = _secure
CSRF_COOKIE_SECURE = _secure

CSRF_TRUSTED_ORIGINS = [o for o in _env("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",") if o]

# Short password rules only. Honest about what this is: these accounts gate a
# read-only internal report, not anything that can be spent or deleted.
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
]

# ----------------------------------------------------------------- email
#
# Console backend by default, so `send_report` is safe to run and to test
# before any SMTP server is configured -- it prints the message instead of
# sending it. Set EMAIL_HOST to switch to real delivery.

EMAIL_HOST = _env("EMAIL_HOST", "")
if EMAIL_HOST:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_PORT = int(_env("EMAIL_PORT", "587"))
    EMAIL_HOST_USER = _env("EMAIL_HOST_USER", "")
    EMAIL_HOST_PASSWORD = _env("EMAIL_HOST_PASSWORD", "")
    EMAIL_USE_TLS = _env("EMAIL_USE_TLS", "1") == "1"
else:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

DEFAULT_FROM_EMAIL = _env("DEFAULT_FROM_EMAIL", "qa-portal@localhost")

#: Absolute base for links inside emails -- a relative URL is useless in a
#: mail client. Without it, emailed reports carry no links back to the portal.
PORTAL_BASE_URL = _env("PORTAL_BASE_URL", "").rstrip("/")

LANGUAGE_CODE = "en-gb"
TIME_ZONE = "Europe/Berlin"  # a reporting day starts at 06:00 local time
USE_I18N = False
USE_TZ = True

STATIC_URL = "static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
if not DEBUG:
    # file names carry a hash of the content, so a browser never keeps an old home.js after a deploy
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
    }

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "handlers": {"console": {"class": "logging.StreamHandler"}},
    "root": {"handlers": ["console"], "level": "INFO"},
}
