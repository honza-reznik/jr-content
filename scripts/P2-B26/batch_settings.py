"""Samostatná testovací DB pro nezávislou druhou dávku uvnitř jrc-p2b26."""
import os

from config.settings.jrc_test import *  # noqa

DATABASES["default"]["NAME"] = "brightbean_p2b26_" + os.environ.get("P2_BATCH_SLOT", "secondary")  # noqa: F405
if os.environ.get("P2_TEST_TEMPLATE"):
    DATABASES["default"].setdefault("TEST", {})["TEMPLATE"] = "brightbean_p2b26_template"  # noqa: F405
