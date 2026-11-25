"""Each BB batch starts with its own data migrations in the block's PostgreSQL."""
import os

from config.settings.jrc_test import *  # noqa: F403

_batch = os.environ["JRC_BB_TEST_BATCH"]
assert _batch.isdigit() or _batch == "template"
DATABASES["default"]["NAME"] = "brightbean_p2b22_" + _batch  # noqa: F405

if _batch != "template":
    DATABASES["default"]["TEST"] = {"TEMPLATE": "brightbean_p2b22_template"}  # noqa: F405
