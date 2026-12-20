import os
from pathlib import Path
from urllib.parse import urlsplit
from django.core.exceptions import ImproperlyConfigured

ROOT = Path(__file__).resolve().parent.parent
DEBUG = os.getenv("ALERTS_DEV") == "1"
SECRET_KEY = os.getenv("DJANGO_SECRET_KEY") or ("local-test-key" if DEBUG else "")
BASE_URL = os.getenv("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
WEBHOOK_SECRET = os.getenv("WEBHOOK_SECRET", "")
DEFAULT_FROM_EMAIL = os.getenv("MAIL_FROM", "alerts@example.invalid")
REDIS_URL = os.getenv("REDIS_URL", "")
if not DEBUG and (
    len(SECRET_KEY) < 50
    or not BASE_URL.startswith("https://")
    or not os.getenv("PGHOST")
    or not REDIS_URL
):
    raise ImproperlyConfigured(
        "Set a 50+ character secret, HTTPS BASE_URL, PGHOST and REDIS_URL for production."
    )
ALLOWED_HOSTS = [urlsplit(BASE_URL).hostname] + (
    ["testserver", "localhost", "127.0.0.1"] if DEBUG else []
)
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django_otp",
    "django_otp.plugins.otp_totp",
    "rest_framework",
    "alerts",
]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "alerts.api.private_responses",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "alerts.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]
STATIC_URL = "/static/"
STATIC_ROOT = ROOT / "staticfiles"
STATICFILES_DIRS = [ROOT / "assets"] if (ROOT / "assets").exists() else []
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "UTC"
if os.getenv("PGHOST"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("PGDATABASE", "alerts"),
            "HOST": os.environ["PGHOST"],
            "USER": os.getenv("PGUSER", "alerts"),
            "PASSWORD": os.getenv("PGPASSWORD", ""),
            "PORT": os.getenv("PGPORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": os.getenv("LOCAL_DATABASE", ROOT / "local.sqlite3"),
        }
    }
if REDIS_URL:
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.redis.RedisCache",
            "LOCATION": REDIS_URL,
        }
    }
CELERY_BROKER_URL = REDIS_URL or "redis://127.0.0.1:6379/0"
CELERY_TASK_IGNORE_RESULT = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_BEAT_SCHEDULE = {
    "sources": {"task": "alerts.tasks.poll", "schedule": 60},
    "matches": {"task": "alerts.tasks.schedule_matches", "schedule": 20},
    "delivery": {"task": "alerts.tasks.dispatch", "schedule": 30},
    "cleanup": {"task": "alerts.tasks.cleanup", "schedule": 86400},
}
CELERY_TASK_ROUTES = {
    "alerts.tasks.collect": {"queue": "collect"},
    "alerts.tasks.refresh": {"queue": "match"},
    "alerts.tasks.refresh_batch": {"queue": "match"},
    "alerts.tasks.prepare_mail": {"queue": "mail"},
    "alerts.tasks.send": {"queue": "mail"},
}
SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = SECURE_SSL_REDIRECT = not DEBUG
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 86400 * 7
SECURE_HSTS_SECONDS = 0 if DEBUG else int(os.getenv("HSTS_SECONDS", "86400"))
SECURE_HSTS_INCLUDE_SUBDOMAINS = os.getenv("HSTS_SUBDOMAINS") == "1"
SECURE_HSTS_PRELOAD = os.getenv("HSTS_PRELOAD") == "1"
if os.getenv("TRUST_PROXY") == "1":
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_REFERRER_POLICY = "no-referrer"
PASSWORD_RESET_TIMEOUT = 3600
DATA_UPLOAD_MAX_MEMORY_SIZE = 131072
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation." + k}
    for k in (
        "UserAttributeSimilarityValidator",
        "MinimumLengthValidator",
        "CommonPasswordValidator",
        "NumericPasswordValidator",
    )
]
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework.authentication.SessionAuthentication"
    ],
    "DEFAULT_PERMISSION_CLASSES": ["rest_framework.permissions.IsAuthenticated"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_THROTTLE_CLASSES": ["rest_framework.throttling.UserRateThrottle"],
    "DEFAULT_THROTTLE_RATES": {"user": "180/min", "anon": "15/min"},
    "NUM_PROXIES": 1 if os.getenv("TRUST_PROXY") == "1" else 0,
}
EMAIL_BACKEND = (
    "django.core.mail.backends.console.EmailBackend"
    if DEBUG
    else "django.core.mail.backends.dummy.EmailBackend"
)
SEND_ENABLED = os.getenv("SEND_ENABLED") == "1"
