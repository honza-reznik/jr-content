# JR Content: přidáno 2026-10-22 (blok F2-B01), AGPL-3.0.
import os

from .jrc_offline import JRC_APPS

# isort: split
from .test import *  # noqa: F401, F403, E402

INSTALLED_APPS = [*INSTALLED_APPS, *JRC_APPS]  # noqa: F405
JRC_SOCIAL_PROVIDERS_ENABLED = False
# Testy nepřebírají invite režim z prostředí běžící aplikace.
SIGNUP_MODE = "open"
# Existing budget tests cover production behavior; test-copy tests override this explicitly.
JRC_PROJECT = "jrc"
JRC_TEST_EMAIL_ALLOW = ()

# JR Content: upraveno 2026-10-23 (blok F2-B10), AGPL-3.0.
from apps.jrc_ui.features import configure_ui  # noqa: E402

configure_ui(globals())
# Upstream regresní sada ověřuje i skryté funkce; naše testy zapínají MVP_FEATURES.
JRC_FEATURES = {}
JRC_FF_SYNC_ENABLED = False
JRC_FF_API_URL = "http://jrc-ff-api:8000"
JRC_FF_SYNC_EMAIL = "jrc-sync@example.com"
JRC_FF_SYNC_PASSWORD = "unit-test-only"
JRC_FF_SSO_SECRET = "unit-test-only-sso-secret-0123456789abcdef"
JRC_S3_PUBLIC_URL = os.environ["JRC_S3_PUBLIC_URL"].rstrip("/")

# P2-B32: testy nesmějí sahat na sdílenou Redis cache běžícího prostředí (v dlouhém běhu otevírala nové spojení,
# které přísná fixtura _no_network správně zablokovala). Izolovaná cache v paměti procesu; filmstrip jako v upstreamu.
CACHES = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"},
    "filmstrip": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "filmstrip",
        "OPTIONS": {"MAX_ENTRIES": 32, "CULL_FREQUENCY": 2},
    },
}
