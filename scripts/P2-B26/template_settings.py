"""Čistá předloha testovací DB; připravit jen v postgres kontejneru jrc-p2b26."""
from config.settings.jrc_test import *  # noqa

DATABASES["default"]["NAME"] = "brightbean_p2b26_template"  # noqa: F405
