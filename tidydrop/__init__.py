# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 walidriachy (https://github.com/walidriachy/tidydrop)
"""TidyDrop - keeps your Downloads folder tidy automatically."""

__version__ = "1.1.3"
APP_NAME = "TidyDrop"

# Licensing and provenance. These are used by the app itself (About screen,
# --version, the startup log line, page metadata and the built apps' file
# properties), so they survive packaging. They are never sent anywhere.
LICENSE_ID = "PolyForm-Noncommercial-1.0.0"
LICENSE_NAME = "PolyForm Noncommercial License 1.0.0"
COPYRIGHT = "Copyright (c) 2026 walidriachy"
PROJECT_URL = "https://github.com/walidriachy/tidydrop"
RELEASES_URL = PROJECT_URL + "/releases"
LICENSE_URL = PROJECT_URL + "/blob/main/LICENSE"
ORIGIN = "tidydrop-origin-09d0448a2332f369"


def about_line() -> str:
    return f"{APP_NAME} {__version__} ({ORIGIN}) - {LICENSE_ID} - {PROJECT_URL}"
