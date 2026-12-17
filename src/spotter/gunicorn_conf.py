"""Gunicorn settings for the web and admin services (passed with --config).

Gunicorn's own log ("gunicorn.error": worker timeouts, workers killed, boot failures) doesn't
pass through Django's logging, so the Status error log handler is attached to it here, in
the main process. Workers inherit it.
"""

import logging


def on_starting(server):
    from apps.core import errorlog

    errorlog.attach(logging.getLogger("gunicorn.error"))
