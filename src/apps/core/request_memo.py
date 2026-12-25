"""Answers remembered for the length of one web request, so a page that asks the same thing
many times (a site setting, someone's roles) asks the database once.

Only inside a request (RequestMemoMiddleware): Celery tasks, listeners and management
commands get no store, so they always read fresh. Anything that changes the underlying rows
forgets the namespace at once (signals in apps.core.apps and apps.accounts.apps), so a
change is seen by the rest of the same request too.
"""

from contextvars import ContextVar

_store = ContextVar("sss_request_memo", default=None)


def get(namespace, key, produce):
    store = _store.get()
    if store is None:
        return produce()
    bucket = store.setdefault(namespace, {})
    if key not in bucket:
        bucket[key] = produce()
    return bucket[key]


def forget(namespace):
    store = _store.get()
    if store is not None:
        store.pop(namespace, None)


class RequestMemoMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = _store.set({})
        try:
            return self.get_response(request)
        finally:
            _store.reset(token)
