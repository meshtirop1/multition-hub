"""
Django settings for Multition Health Tech modular monolith.

Supports local development out of the box with SQLite and environment-driven
configuration for staging/production (PostgreSQL, secure cookies, TLS headers).
"""

import hashlib
import os
from pathlib import Path

from multition.secrets_check import require_own_secret

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv_file(dotenv_path: Path) -> None:
    """Load key=value pairs from .env if present without overriding already-set OS env vars."""
    if not dotenv_path.is_file():
        return
    try:
        for raw_line in dotenv_path.read_text(encoding='utf-8').splitlines():
            line = raw_line.strip()
            if not line or line.startswith('#') or '=' not in line:
                continue
            if line.startswith('export '):
                line = line[7:].strip()
            key, val = line.split('=', 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
                val = val[1:-1]
            if key and key not in os.environ:
                os.environ[key] = val
    except OSError:
        pass


_load_dotenv_file(BASE_DIR / '.env')

SECRET_KEY = os.environ.get(
    'DJANGO_SECRET_KEY',
    'django-insecure-local-dev-key-change-in-production',
)

DEBUG = os.environ.get('DJANGO_DEBUG', 'true').lower() in {'1', 'true', 'yes', 'on'}

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get('DJANGO_ALLOWED_HOSTS', 'localhost,127.0.0.1').split(',')
    if host.strip()
]

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.environ.get('DJANGO_CSRF_TRUSTED_ORIGINS', '').split(',')
    if origin.strip()
]

INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.sitemaps',
    # Third-party
    'rest_framework',
    'rest_framework.authtoken',
    'django_filters',
    'drf_spectacular',
    # Multition modular monolith apps
    'divisions.apps.DivisionsConfig',
    'accounts.apps.AccountsConfig',
    'website.apps.WebsiteConfig',
    'workspace.apps.WorkspaceConfig',
    'research.apps.ResearchConfig',
    'publishing.apps.PublishingConfig',
    'internships.apps.InternshipsConfig',
    'deployments.apps.DeploymentsConfig',
    'security_ops.apps.SecurityOpsConfig',
    'payments.apps.PaymentsConfig',
    'services.apps.ServicesConfig',
    'ai_cloud.apps.AiCloudConfig',
    'annotation.apps.AnnotationConfig',
    'chat.apps.ChatConfig',
    'reminders.apps.RemindersConfig',
    'demo_data.apps.DemoDataConfig',
    'api.apps.ApiConfig',
]

MIDDLEWARE = [
    'django.middleware.security.SecurityMiddleware',
    'whitenoise.middleware.WhiteNoiseMiddleware',
    'accounts.middleware.RequestIDMiddleware',
    'divisions.middleware.DivisionSnapshotMiddleware',
    'security_ops.middleware.SecurityHeadersAndCSPHeadersMiddleware',
    'publishing.journal_sites.JournalSiteMiddleware',
    'accounts.middleware.PortalSessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'accounts.middleware.PortalAccountGuardMiddleware',
    'security_ops.middleware.HospitalWAFAndDLPMiddleware',
    'accounts.middleware.PartnerPortalIsolationMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'security_ops.middleware.StrictSessionAndMFAEnforcementMiddleware',
    'website.middleware.SeoHeadersMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

ROOT_URLCONF = 'multition.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'website.context_processors.site_metadata',
                'divisions.context_processors.divisions',
                'workspace.context_processors.workspace_notifications',
                'accounts.context_processors.email_verification',
            ],
        },
    },
]

WSGI_APPLICATION = 'multition.wsgi.application'
ASGI_APPLICATION = 'multition.asgi.application'

# Database: PostgreSQL when POSTGRES_DB is provided, otherwise SQLite for local dev
if os.environ.get('POSTGRES_DB'):
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.postgresql',
            'NAME': os.environ['POSTGRES_DB'],
            'USER': os.environ.get('POSTGRES_USER', 'multition'),
            'PASSWORD': os.environ.get('POSTGRES_PASSWORD', ''),
            'HOST': os.environ.get('POSTGRES_HOST', '127.0.0.1'),
            'PORT': os.environ.get('POSTGRES_PORT', '5432'),
            'CONN_MAX_AGE': int(os.environ.get('DB_CONN_MAX_AGE', '120')),
            'CONN_HEALTH_CHECKS': True,
        }
    }
else:
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            # SQLITE_PATH lets a second local server run against a scratch copy (e.g. for QA walkthroughs).
            'NAME': os.environ.get('SQLITE_PATH') or BASE_DIR / 'db.sqlite3',
            'OPTIONS': {
                'timeout': 30,
            },
        }
    }

AUTH_USER_MODEL = 'accounts.User'

AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.UserAttributeSimilarityValidator'},
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 10}},
    {'NAME': 'django.contrib.auth.password_validation.CommonPasswordValidator'},
    {'NAME': 'django.contrib.auth.password_validation.NumericPasswordValidator'},
]

# Public base URL used in links inside scheduled emails (no request available in background jobs).
SITE_BASE_URL = os.environ.get('SITE_BASE_URL', '').strip()
# Journals may have their own address below this one, see docs/JOURNAL_ADDRESSES.md. Empty: none has.
JOURNAL_SITES_DOMAIN = os.environ.get('JOURNAL_SITES_DOMAIN', '').strip().lower()
# Tells Bing and others about new pages at once, and proves who owns the site. See docs/SEARCH_ENGINES.md.
INDEXNOW_KEY = os.environ.get('INDEXNOW_KEY', '').strip()
SEARCH_ENGINE_VERIFICATION = {
    name: code
    for name, code in {
        'google-site-verification': os.environ.get('GOOGLE_SITE_VERIFICATION', '').strip(),
        'msvalidate.01': os.environ.get('BING_SITE_VERIFICATION', '').strip(),
        'yandex-verification': os.environ.get('YANDEX_SITE_VERIFICATION', '').strip(),
    }.items()
    if code
}
REMINDERS_ENABLED = os.environ.get('REMINDERS_ENABLED', 'true').lower() in {'1', 'true', 'yes', 'on'}
# ORCID sign-in (/authenticate scope). Use https://sandbox.orcid.org while testing.
ORCID_CLIENT_ID = os.environ.get('ORCID_CLIENT_ID', '').strip()
ORCID_CLIENT_SECRET = os.environ.get('ORCID_CLIENT_SECRET', '').strip()
ORCID_BASE_URL = os.environ.get('ORCID_BASE_URL', 'https://orcid.org').strip()
EMAIL_VERIFICATION_MAX_AGE_HOURS = int(os.environ.get('EMAIL_VERIFICATION_MAX_AGE_HOURS', '72'))

LOGIN_URL = '/workspace/login/'
LOGIN_REDIRECT_URL = '/workspace/'
LOGOUT_REDIRECT_URL = '/'

LANGUAGE_CODE = 'en-us'
TIME_ZONE = os.environ.get('DJANGO_TIME_ZONE', 'Africa/Nairobi')
USE_I18N = True
USE_TZ = True

STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = os.environ.get('DJANGO_MEDIA_ROOT') or BASE_DIR / 'media'

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

# Email / SMTP configuration
# Automatically activates Django's SMTP backend when EMAIL_HOST is populated (unless DJANGO_EMAIL_BACKEND overrides it).
# When EMAIL_HOST is blank (default in local dev/CI), prints emails safely to the console.
EMAIL_HOST = os.environ.get('EMAIL_HOST', '').strip()
EMAIL_PORT = int(os.environ.get('EMAIL_PORT', '587'))
EMAIL_HOST_USER = os.environ.get('EMAIL_HOST_USER', '').strip()
EMAIL_HOST_PASSWORD = os.environ.get('EMAIL_HOST_PASSWORD', '')
EMAIL_USE_SSL = os.environ.get('EMAIL_USE_SSL', 'false').lower() in {'1', 'true', 'yes', 'on'}
EMAIL_USE_TLS = (
    False
    if EMAIL_USE_SSL
    else os.environ.get('EMAIL_USE_TLS', 'true').lower() in {'1', 'true', 'yes', 'on'}
)
EMAIL_TIMEOUT = int(os.environ.get('EMAIL_TIMEOUT', '15'))
EMAIL_BACKEND = os.environ.get(
    'DJANGO_EMAIL_BACKEND',
    'multition.email_backends.BrandedSMTPEmailBackend'
    if EMAIL_HOST
    else 'multition.email_backends.BrandedConsoleEmailBackend',
)
DEFAULT_FROM_EMAIL = os.environ.get('DEFAULT_FROM_EMAIL', 'no-reply@multition.com')
SERVER_EMAIL = os.environ.get('SERVER_EMAIL', DEFAULT_FROM_EMAIL)
EMAIL_SUBJECT_PREFIX = os.environ.get('EMAIL_SUBJECT_PREFIX', '[Multition Health Tech] ')
MULTITION_CONTACT_INBOX = os.environ.get('MULTITION_CONTACT_INBOX', 'inquiries@multition.com')

# Signed HMAC-SHA256 webhook secrets for Academic Publishing and Internship fee reconciliation
PUBLISHING_FEE_WEBHOOK_SECRET = os.environ.get('PUBLISHING_FEE_WEBHOOK_SECRET', '').strip()
IMS_FEE_WEBHOOK_SECRET = os.environ.get('IMS_FEE_WEBHOOK_SECRET', '').strip()

# Django REST Framework
# How many of our own proxies add to X-Forwarded-For before a request reaches Django. The caller's address is
# read that many places from the right, because everything further left can be made up by the caller. IP
# allowlists, sign-in lockouts, IP blocks and rate limits all depend on it.
#   0: nothing in front of Django. The header is ignored.
#   1: one proxy, such as the nginx in docker/nginx (default).
#   2: Cloudflare in front of nginx. Cloudflare adds the visitor and nginx adds Cloudflare. With 1 here, all
#      visitors would share Cloudflare's addresses, so one lockout or IP block would hit many people. With 2,
#      the server must accept web traffic only from Cloudflare: someone reaching nginx directly controls the
#      value that is read. If nginx restores the visitor's address itself (real_ip_header), keep 1.
TRUSTED_PROXY_COUNT = max(0, int(os.environ.get('TRUSTED_PROXY_COUNT', '').strip() or '1'))

REST_FRAMEWORK = {
    'NUM_PROXIES': TRUSTED_PROXY_COUNT,
    'DEFAULT_AUTHENTICATION_CLASSES': [
        'rest_framework.authentication.SessionAuthentication',
        'rest_framework.authentication.TokenAuthentication',
    ],
    'DEFAULT_PERMISSION_CLASSES': [
        'rest_framework.permissions.IsAuthenticated',
    ],
    'DEFAULT_PAGINATION_CLASS': 'rest_framework.pagination.PageNumberPagination',
    'PAGE_SIZE': 25,
    'DEFAULT_FILTER_BACKENDS': [
        'django_filters.rest_framework.DjangoFilterBackend',
        'rest_framework.filters.SearchFilter',
        'rest_framework.filters.OrderingFilter',
    ],
    'DEFAULT_THROTTLE_CLASSES': [
        'rest_framework.throttling.AnonRateThrottle',
        'rest_framework.throttling.UserRateThrottle',
    ],
    'DEFAULT_THROTTLE_RATES': {
        'anon': '60/minute',
        'user': '300/minute',
        'inquiry': '10/hour',
    },
    'DEFAULT_SCHEMA_CLASS': 'drf_spectacular.openapi.AutoSchema',
}

ENABLE_API_DOCS = os.environ.get('MULTITION_ENABLE_API_DOCS', 'false').lower() in {'1', 'true', 'yes', 'on'}

SPECTACULAR_SETTINGS = {
    'TITLE': 'Multition Health Tech API',
    'DESCRIPTION': (
        'Versioned API (/api/v1/) for Multition Health Tech public content, '
        'Multition Workspace operations, AI Research Institute, and '
        'Security Operations, Data Recovery & Vulnerability Detection.'
    ),
    'VERSION': '1.0.0',
    'SERVE_INCLUDE_SCHEMA': False,
    'SERVE_PUBLIC': False,
    'SERVE_PERMISSIONS': ['rest_framework.permissions.IsAdminUser'],
    'ENUM_NAME_OVERRIDES': {
        'VulnerabilityFindingSeverityEnum': 'security_ops.models.VulnerabilityFinding.Severity',
        'SecurityIncidentSeverityEnum': 'security_ops.models.SecurityIncident.Severity',
        'PublicationNoticeTypeEnum': 'publishing.models.PublicationRecord.NoticeType',
        'ResearchSubmissionNoticeTypeEnum': 'research.models.ManuscriptSubmission.NoticeType',
    },
}

# Company configuration (editable via environment until legal facts are confirmed)
MULTITION_SITE = {
    'COMPANY_NAME': 'Multition Health Tech',
    'TAGLINE': 'Journals, internships, software and AI for health, farming, transport and tourism, from Nairobi, Kenya.',
    'DOMAIN': os.environ.get('MULTITION_DOMAIN', 'multition.com'),
    'CONTACT_EMAIL': os.environ.get('MULTITION_PUBLIC_EMAIL', 'contact@multition.com'),
    'PRIVACY_EMAIL': os.environ.get('MULTITION_PRIVACY_EMAIL', 'privacy@multition.com'),
    'LOCATION': os.environ.get('MULTITION_LOCATION', 'Nairobi, Kenya'),
    'LEGAL_STATUS_NOTE': 'Company registration details will appear here once they are confirmed.',
}

# Paystack payment configuration (Module M14: USD publication & optional submission fees)
# PAYSTACK_SECRET_KEY takes a secret key (sk_) or a restricted key (rk_) with the
# transactions:write and disputes_refunds:write scopes.
PAYSTACK_SECRET_KEY = os.environ.get('PAYSTACK_SECRET_KEY', '').strip()
PAYSTACK_PUBLIC_KEY = os.environ.get('PAYSTACK_PUBLIC_KEY', '').strip()
# Webhook signing secret (whsec_) for the Paystack-Signature header. Comma-separate two while rotating.
PAYSTACK_WEBHOOK_SIGNING_SECRET = os.environ.get('PAYSTACK_WEBHOOK_SIGNING_SECRET', '').strip()
# Optional override for the deprecated X-Paystack-Signature header; defaults to an sk_ secret key.
PAYSTACK_WEBHOOK_SECRET = os.environ.get('PAYSTACK_WEBHOOK_SECRET', '').strip()
PAYSTACK_API_BASE = os.environ.get('PAYSTACK_API_BASE', 'https://api.paystack.co')
PAYSTACK_CURRENCY = os.environ.get('PAYSTACK_CURRENCY', 'USD')
# Prices are set in USD. A KES-settling Paystack account charges the KES equivalent:
# set PAYSTACK_CHARGE_CURRENCY=KES and keep PAYSTACK_USD_TO_KES_RATE current.
PAYSTACK_CHARGE_CURRENCY = os.environ.get('PAYSTACK_CHARGE_CURRENCY', '').strip().upper()
PAYSTACK_FX_RATES = {'USD:KES': os.environ.get('PAYSTACK_USD_TO_KES_RATE', '129').strip()}
# Local sandbox checkout (simulated settlement) is ONLY possible when DEBUG is on and no live key is set.
# Production without Paystack keys shows "online payment unavailable" instead of a fake pay button.
PAYSTACK_SANDBOX_ENABLED = DEBUG and os.environ.get('PAYSTACK_SANDBOX_ENABLED', 'true').lower() in {'1', 'true', 'yes', 'on'}
# Reconciliation: pending checkouts are re-verified with Paystack after this many minutes (catches missed
# webhooks) and research fee checkouts abandoned for longer than the expiry window are marked expired.
PAYMENT_RECONCILE_MIN_AGE_MINUTES = int(os.environ.get('PAYMENT_RECONCILE_MIN_AGE_MINUTES', '15'))
PAYMENT_CHECKOUT_EXPIRY_HOURS = int(os.environ.get('PAYMENT_CHECKOUT_EXPIRY_HOURS', '24'))
PAYMENT_RECONCILE_BATCH_SIZE = int(os.environ.get('PAYMENT_RECONCILE_BATCH_SIZE', '200'))

# ------------------------------------------------------------------------------
# Redis Cache & Session Backend (uses Redis when REDIS_URL is set, LocMem fallback locally)
# ------------------------------------------------------------------------------
REDIS_URL = os.environ.get('REDIS_URL', '').strip()

if REDIS_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django_redis.cache.RedisCache',
            'LOCATION': REDIS_URL,
            'OPTIONS': {
                'CLIENT_CLASS': 'django_redis.client.DefaultClient',
                'SOCKET_CONNECT_TIMEOUT': 5,
                'SOCKET_TIMEOUT': 5,
                'IGNORE_EXCEPTIONS': False,
            },
            'KEY_PREFIX': 'multition',
        }
    }
    SESSION_ENGINE = 'django.contrib.sessions.backends.cached_db'
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'multition-local-cache',
        }
    }

# ------------------------------------------------------------------------------
# Celery Distributed Task Queue & Scheduled Security/Recovery Jobs (JSON-only)
# ------------------------------------------------------------------------------
from celery.schedules import crontab  # noqa: E402

CELERY_BROKER_URL = os.environ.get('CELERY_BROKER_URL', REDIS_URL or 'memory://')
CELERY_RESULT_BACKEND = os.environ.get('CELERY_RESULT_BACKEND', REDIS_URL or 'cache+memory://')
CELERY_TASK_SERIALIZER = 'json'
CELERY_RESULT_SERIALIZER = 'json'
CELERY_ACCEPT_CONTENT = ['json']  # Strictly prohibit pickle deserialization
CELERY_TIMEZONE = TIME_ZONE
CELERY_ENABLE_UTC = True
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_ACKS_LATE = True
CELERY_TASK_REJECT_ON_WORKER_LOST = True
CELERY_WORKER_PREFETCH_MULTIPLIER = 1
CELERY_TASK_SOFT_TIME_LIMIT = 300
CELERY_TASK_TIME_LIMIT = 600
CELERY_TASK_DEFAULT_QUEUE = 'default'
# Outbound client webhooks default to the "default" queue so a deployment that upgrades without
# adding a dedicated webhook worker does not silently stop sending webhooks. docker-compose.yml sets
# CELERY_WEBHOOK_QUEUE=webhooks alongside the celery_webhooks service so slow endpoints stay isolated.
CELERY_WEBHOOK_QUEUE = os.environ.get('CELERY_WEBHOOK_QUEUE', 'default').strip() or 'default'
CELERY_WORKER_HIJACK_ROOT_LOGGER = False  # keep Django LOGGING (request ids, admin alerts) in workers
CELERY_TASK_ROUTES = {
    'publishing.run_manuscript_verification_pipeline': {'queue': 'publishing_verify'},
    'publishing.generate_branded_publication_pdf': {'queue': 'publishing_pdf'},
    'deployments.tasks.deliver_inference_webhook_task': {'queue': CELERY_WEBHOOK_QUEUE},
}
CELERY_TASK_ALWAYS_EAGER = os.environ.get(
    'CELERY_TASK_ALWAYS_EAGER',
    'false' if REDIS_URL else 'true',
).lower() in {'1', 'true', 'yes', 'on'}

CELERY_BEAT_SCHEDULE = {
    'nightly-close-expired-quotes': {
        'task': 'services.tasks.expire_quotes',
        'schedule': crontab(hour=0, minute=10),
        'options': {'queue': 'default'},
    },
    'recheck-waiting-client-files': {
        'task': 'services.tasks.check_waiting_files',
        'schedule': crontab(minute='*/10'),
        'options': {'queue': 'default'},
    },
    'annotation-upkeep': {
        'task': 'annotation.tasks.upkeep',
        'schedule': crontab(minute='*/10'),
        'options': {'queue': 'default'},
    },
    'emails-about-unread-messages': {
        'task': 'chat.tasks.tell_about_unread',
        'schedule': crontab(minute='*/5'),
        'options': {'queue': 'default'},
    },
    'nightly-annotator-numbers': {
        'task': 'annotation.tasks.refresh_shown_numbers',
        'schedule': crontab(hour=1, minute=20),
        'options': {'queue': 'default'},
    },
    'nightly-encrypted-backup-and-drill': {
        'task': 'security_ops.tasks.run_scheduled_backup_task',
        'schedule': crontab(hour=2, minute=0),
        'options': {'queue': 'recovery'},
    },
    'hourly-vulnerability-posture-scan': {
        'task': 'security_ops.tasks.run_vulnerability_scan_task',
        'schedule': crontab(minute=15),
        'options': {'queue': 'security'},
    },
    'half-hourly-audit-chain-integrity-check': {
        'task': 'security_ops.tasks.verify_audit_chain_task',
        'schedule': crontab(minute='*/30'),
        'options': {'queue': 'security'},
    },
    'daily-access-expiry-and-ip-hygiene': {
        'task': 'security_ops.tasks.enforce_retention_and_access_hygiene_task',
        'schedule': crontab(hour=3, minute=30),
        'options': {'queue': 'security'},
    },
    'daily-reminders-and-deadline-housekeeping': {
        'task': 'reminders.tasks.send_daily_reminders_task',
        'schedule': crontab(hour=8, minute=0),
        'options': {'queue': 'default'},
    },
    'daily-retention-schedule-enforcement': {
        'task': 'security_ops.tasks.apply_retention_schedule_task',
        'schedule': crontab(hour=3, minute=45),
        'options': {'queue': 'security'},
    },
    'half-hourly-payment-reconciliation': {
        'task': 'payments.tasks.reconcile_pending_payments_task',
        'schedule': crontab(minute='*/30'),
        'options': {'queue': 'default'},
    },
    'monthly-deployment-billing-invoices': {
        'task': 'deployments.tasks.generate_monthly_deployment_invoices_task',
        'schedule': crontab(day_of_month='1', hour=4, minute=0),
        'options': {'queue': 'default'},
    },
    'ai-calls-upkeep': {
        'task': 'ai_cloud.tasks.look_after_calls',
        'schedule': crontab(),  # Each minute.
        'options': {'queue': 'default'},
    },
    'crossref-doi-deposit-results': {
        'task': 'publishing.tasks.check_crossref_deposits_task',
        'schedule': crontab(minute='*/10'),
        'options': {'queue': 'default'},
    },
}

# Crossref DOI deposits. The connection itself (test or live endpoint, role username, and the
# environment variable holding the role password) is configured in Admin > External Provider Configs.
CROSSREF_DEPOSITOR_NAME = os.environ.get('CROSSREF_DEPOSITOR_NAME', 'Multition Health Tech').strip()
CROSSREF_DEPOSITOR_EMAIL = os.environ.get('CROSSREF_DEPOSITOR_EMAIL', 'admin@multition.com').strip()

# Reading help from Gemini for peer reviewers (docs/READING_HELP.md). Off unless somebody turns it on here, and then
# also in Admin > External Provider Configs, in the journal, and by the author of the paper.
PUBLISHING_READING_HELP_ENABLED = os.environ.get('PUBLISHING_READING_HELP_ENABLED', 'false').lower() in {'1', 'true', 'yes', 'on'}
PUBLISHING_READING_HELP_MODEL = os.environ.get('PUBLISHING_READING_HELP_MODEL', 'gemini-3.8-flash').strip()
PUBLISHING_READING_HELP_PER_DAY = int(os.environ.get('PUBLISHING_READING_HELP_PER_DAY', '5'))  # for one reviewer
PUBLISHING_READING_HELP_PER_MONTH = int(os.environ.get('PUBLISHING_READING_HELP_PER_MONTH', '100'))  # for one journal
PUBLISHING_READING_HELP_DAYS_KEPT = int(os.environ.get('PUBLISHING_READING_HELP_DAYS_KEPT', '30'))
PUBLISHING_READING_HELP_MAX_CHARACTERS = int(os.environ.get('PUBLISHING_READING_HELP_MAX_CHARACTERS', '120000'))
PUBLISHING_READING_HELP_TIMEOUT_SECONDS = int(os.environ.get('PUBLISHING_READING_HELP_TIMEOUT_SECONDS', '100'))

# ------------------------------------------------------------------------------
# High-Traffic Publishing Downloads & Upload Offload Settings
# ------------------------------------------------------------------------------
# In production behind Nginx, set e.g. MULTITION_NGINX_MEDIA_INTERNAL_PREFIX=/internal-media
# so Django performs auth/ETag checks and offloads zero-copy file streaming to Nginx.
MULTITION_NGINX_MEDIA_INTERNAL_PREFIX = os.environ.get('MULTITION_NGINX_MEDIA_INTERNAL_PREFIX', '').strip()
MULTITION_ENABLE_XSENDFILE = os.environ.get('MULTITION_ENABLE_XSENDFILE', 'false').lower() in {'1', 'true', 'yes', 'on'}
PUBLISHING_RATE_LIMITS_DISABLED = os.environ.get('PUBLISHING_RATE_LIMITS_DISABLED', 'false').lower() in {'1', 'true', 'yes', 'on'}

# ------------------------------------------------------------------------------
# Multi-Layered Hospital Data Protection, Encryption & Recovery Settings
# ------------------------------------------------------------------------------
MULTITION_DATA_ENCRYPTION_KEY = os.environ.get('MULTITION_DATA_ENCRYPTION_KEY', '').strip()
MULTITION_BACKUP_ENCRYPTION_KEY = os.environ.get(
    'MULTITION_BACKUP_ENCRYPTION_KEY',
    MULTITION_DATA_ENCRYPTION_KEY,
).strip()
if not DEBUG:
    require_own_secret('DJANGO_SECRET_KEY', SECRET_KEY)
    require_own_secret('MULTITION_DATA_ENCRYPTION_KEY', MULTITION_DATA_ENCRYPTION_KEY, required=False)
    require_own_secret('MULTITION_BACKUP_ENCRYPTION_KEY', MULTITION_BACKUP_ENCRYPTION_KEY, required=False)
# Offline model licenses are signed with an Ed25519 private key that never leaves this server; clients get
# only the public key. Development derives a throwaway key. In production an empty value means licenses
# cannot be issued or checked until one is set (manage.py generate_license_keys).
MULTITION_LICENSE_PRIVATE_KEY = os.environ.get('MULTITION_LICENSE_PRIVATE_KEY', '').strip()
if DEBUG and not MULTITION_LICENSE_PRIVATE_KEY:
    MULTITION_LICENSE_PRIVATE_KEY = hashlib.sha256(f'multition-dev-license-key:{SECRET_KEY}'.encode()).hexdigest()
BACKUP_STORAGE_DIR = os.environ.get('BACKUP_STORAGE_DIR', str(BASE_DIR / 'backups'))
BACKUP_RETENTION_COUNT = int(os.environ.get('BACKUP_RETENTION_COUNT', '30'))
# Off-site disaster-recovery copies (any S3-compatible store: AWS S3, Cloudflare R2, Backblaze B2, Wasabi, MinIO).
OFFSITE_BACKUP_BUCKET = os.environ.get('OFFSITE_BACKUP_BUCKET', '').strip()
OFFSITE_BACKUP_PREFIX = os.environ.get('OFFSITE_BACKUP_PREFIX', 'multition').strip()
OFFSITE_BACKUP_ENDPOINT_URL = os.environ.get('OFFSITE_BACKUP_ENDPOINT_URL', '').strip()
OFFSITE_BACKUP_REGION = os.environ.get('OFFSITE_BACKUP_REGION', '').strip()
OFFSITE_BACKUP_ACCESS_KEY_ID = os.environ.get('OFFSITE_BACKUP_ACCESS_KEY_ID', '').strip()
OFFSITE_BACKUP_SECRET_ACCESS_KEY = os.environ.get('OFFSITE_BACKUP_SECRET_ACCESS_KEY', '').strip()
OFFSITE_BACKUP_RETENTION_COUNT = int(os.environ.get('OFFSITE_BACKUP_RETENTION_COUNT', '90'))
OFFSITE_MEDIA_SYNC_ENABLED = os.environ.get('OFFSITE_MEDIA_SYNC_ENABLED', 'true').lower() in {'1', 'true', 'yes', 'on'}

# Data protection: retention schedule (mirrors the published Privacy Policy) and data subject requests.
RETENTION_PURGE_ENABLED = os.environ.get('RETENTION_PURGE_ENABLED', 'true').lower() in {'1', 'true', 'yes', 'on'}
RETENTION_INQUIRY_MONTHS = int(os.environ.get('RETENTION_INQUIRY_MONTHS', '24'))
RETENTION_APPLICATION_MONTHS = int(os.environ.get('RETENTION_APPLICATION_MONTHS', '12'))
# Messages in the two portals are deleted when they are this old. 0 keeps them for good.
CHAT_RETENTION_DAYS = int(os.environ.get('CHAT_RETENTION_DAYS', '730'))
# How many messages one person can send in a minute.
CHAT_MESSAGES_PER_MINUTE = int(os.environ.get('CHAT_MESSAGES_PER_MINUTE', '20'))
DSR_RESPONSE_DAYS = int(os.environ.get('DSR_RESPONSE_DAYS', '7'))
DSR_EXPORT_TTL_DAYS = int(os.environ.get('DSR_EXPORT_TTL_DAYS', '14'))

SECURITY_WAF_ENABLED = os.environ.get('SECURITY_WAF_ENABLED', 'true').lower() in {'1', 'true', 'yes', 'on'}
SECURITY_DLP_ENABLED = os.environ.get('SECURITY_DLP_ENABLED', 'true').lower() in {'1', 'true', 'yes', 'on'}
SECURITY_DLP_MODE = os.environ.get('SECURITY_DLP_MODE', 'block').lower()  # 'block' or 'alert'
SECURITY_ENFORCE_PRIVILEGED_MFA = os.environ.get(
    'SECURITY_ENFORCE_PRIVILEGED_MFA',
    'false' if DEBUG else 'true',
).lower() in {'1', 'true', 'yes', 'on'}
# The hosted analysis of health readings. While it is off, no reading is analysed or stored. No clinician has
# confirmed the rules yet, so without DEBUG somebody must turn it on.
CLINICAL_ANALYSIS_ENABLED = os.environ.get(
    'CLINICAL_ANALYSIS_ENABLED',
    'true' if DEBUG else 'false',
).lower() in {'1', 'true', 'yes', 'on'}
SESSION_IDLE_TIMEOUT_SECONDS = int(os.environ.get('SESSION_IDLE_TIMEOUT_SECONDS', '1800'))
LOGIN_MAX_ATTEMPTS = int(os.environ.get('LOGIN_MAX_ATTEMPTS', '5'))
# Failed sign-ins from one address with any account. Higher, because an office shares one address.
LOGIN_MAX_ATTEMPTS_PER_ADDRESS = int(os.environ.get('LOGIN_MAX_ATTEMPTS_PER_ADDRESS', '50'))
# Failed sign-ins to one account from everywhere. A browser that signed in to it before has attempts of its own.
LOGIN_MAX_ATTEMPTS_PER_ACCOUNT = int(os.environ.get('LOGIN_MAX_ATTEMPTS_PER_ACCOUNT', '20'))
LOGIN_LOCKOUT_SECONDS = int(os.environ.get('LOGIN_LOCKOUT_SECONDS', '900'))
WAF_AUTO_BLOCK_STRIKES = int(os.environ.get('WAF_AUTO_BLOCK_STRIKES', '5'))
WAF_AUTO_BLOCK_MINUTES = int(os.environ.get('WAF_AUTO_BLOCK_MINUTES', '60'))

# ------------------------------------------------------------------------------
# Logging, Error Alerts & Privacy-Safe Error Reports
# ------------------------------------------------------------------------------
# DJANGO_ADMINS: comma-separated "Name <email>" or plain emails that receive server-error alerts.
def _parse_admins(raw: str) -> list[tuple[str, str]]:
    admins = []
    for item in (part.strip() for part in raw.split(',')):
        if not item:
            continue
        if '<' in item and item.endswith('>'):
            name, email = item[:-1].split('<', 1)
            admins.append((name.strip() or email.strip(), email.strip()))
        else:
            admins.append((item, item))
    return admins


ADMINS = _parse_admins(os.environ.get('DJANGO_ADMINS', ''))
MANAGERS = ADMINS
DEFAULT_EXCEPTION_REPORTER_FILTER = 'multition.logging_utils.PrivacySafeExceptionReporterFilter'
LOG_LEVEL = os.environ.get('DJANGO_LOG_LEVEL', 'INFO').upper()
LOG_FORMAT = os.environ.get('DJANGO_LOG_FORMAT', 'text' if DEBUG else 'json').lower()
ERROR_EMAIL_THROTTLE_SECONDS = int(os.environ.get('ERROR_EMAIL_THROTTLE_SECONDS', '600'))

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {
        'request_id': {'()': 'multition.logging_utils.RequestIDFilter'},
        'require_debug_false': {'()': 'django.utils.log.RequireDebugFalse'},
    },
    'formatters': {
        'text': {'format': '%(asctime)s %(levelname)s [%(name)s] [req:%(request_id)s] %(message)s'},
        'json': {'()': 'multition.logging_utils.JsonFormatter'},
    },
    'handlers': {
        'console': {
            'class': 'logging.StreamHandler',
            'filters': ['request_id'],
            'formatter': 'json' if LOG_FORMAT == 'json' else 'text',
        },
        'mail_admins': {
            'class': 'multition.logging_utils.ThrottledAdminEmailHandler',
            'level': 'ERROR',
            'filters': ['require_debug_false', 'request_id'],
            'include_html': False,
            'throttle_seconds': ERROR_EMAIL_THROTTLE_SECONDS,
        },
    },
    'root': {'handlers': ['console'], 'level': LOG_LEVEL},
    'loggers': {
        # Unhandled view exceptions (HTTP 500) and suspicious requests: log AND alert admins.
        'django.request': {'handlers': ['console', 'mail_admins'], 'level': 'ERROR', 'propagate': False},
        'django.security': {'handlers': ['console', 'mail_admins'], 'level': 'WARNING', 'propagate': False},
        'django.server': {'handlers': ['console'], 'level': 'INFO', 'propagate': False},
        'celery': {'handlers': ['console', 'mail_admins'], 'level': 'INFO', 'propagate': False},
        'payments': {'handlers': ['console', 'mail_admins'], 'level': 'INFO', 'propagate': False},
        'security_ops': {'handlers': ['console', 'mail_admins'], 'level': 'INFO', 'propagate': False},
        'reminders': {'handlers': ['console', 'mail_admins'], 'level': 'INFO', 'propagate': False},
    },
}

# Production & HTTP security settings
SESSION_COOKIE_HTTPONLY = True
# The publishing and internship portals each keep their own session (accounts/portals.py).
PORTAL_SESSION_COOKIE_NAMES = {
    'publishing': 'mlt_publishing_session',
    'internships': 'mlt_internships_session',
}
TEST_RUNNER = 'multition.test_runner.PortalAwareRunner'
SESSION_COOKIE_SAMESITE = 'Lax'
SESSION_COOKIE_AGE = int(os.environ.get('SESSION_COOKIE_AGE', '28800'))  # 8h clinical shift max
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = 'Lax'
SECURE_REFERRER_POLICY = 'same-origin'
X_FRAME_OPTIONS = 'DENY'
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024  # 10 MB non-file form payload cap
# Files of clients are checked by a ClamAV daemon. Without one, uploads stay closed (security_ops/malware.py).
MALWARE_SCANNER_HOST = os.environ.get('MALWARE_SCANNER_HOST', '').strip()
MALWARE_SCANNER_PORT = int(os.environ.get('MALWARE_SCANNER_PORT', '3310'))
MALWARE_SCAN_REQUIRED = not DEBUG
# Where the runtime for AI models listens, see docs/MODEL_RUNTIME.md. Empty: no release can be checked. "stand-in"
# opens no model file and only lets the pages be tried. No gate can be passed on it.
AI_RUNTIME = os.environ.get('AI_RUNTIME', '').strip()
# A developer's computer cannot shut the runtime in. Everywhere else a gate needs one that is.
AI_RUNTIME_MAY_BE_OPEN = DEBUG
# Lets clients call approved test releases under /api/v1/ai/ (docs/AI_CLIENT_API.md). Off, the addresses do not exist.
AI_GATEWAY_ENABLED = os.environ.get('AI_GATEWAY_ENABLED', 'false').lower() in {'1', 'true', 'yes', 'on'}
FILE_UPLOAD_MAX_MEMORY_SIZE = 2621440  # Stream uploads >2.5 MB to temp disk to keep worker RAM flat
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')

if not DEBUG:
    SECURE_SSL_REDIRECT = os.environ.get('DJANGO_SECURE_SSL_REDIRECT', 'true').lower() in {'1', 'true', 'yes', 'on'}
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
