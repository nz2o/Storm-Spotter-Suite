"""The setup wizard's guide steps show the real Config forms, in the wizard's own page: each
step renders the Config page its settings live on (the page's own view, as this user) and
takes the sections it needs. Nothing is copied, so the wizard and Config can't drift apart.

Forms keep posting to their own Config URLs. Each carries a hidden ``_wizard`` field naming
the step, and SetupReturnMiddleware sends the browser back to that step after the save (or,
if the form has a problem, shows Config's page with a way back).

base.html marks its head, content and scripts blocks with <!--sss:...--> comments, so a
page's own scripts and styles come along.
"""

import copy
import re
from html.parser import HTMLParser

from django.http import QueryDict
from django.urls import Resolver404, resolve

VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source",
    "track", "wbr",
}  # fmt: skip
FIELD = "_wizard"


def render_page(request, path, query=""):
    """The HTML of a Config page, rendered as this user (GET). "" if it doesn't render."""
    try:
        match = resolve(path)
    except Resolver404:
        return ""
    sub = copy.copy(request)
    sub.method = "GET"
    sub.GET = QueryDict(query)
    sub.POST = QueryDict()
    sub.path = sub.path_info = path
    sub.resolver_match = match
    sub._messages = []  # the wizard page shows this request's messages, not the sub-page
    sub.META = {**request.META, "REQUEST_METHOD": "GET", "QUERY_STRING": query}
    sub.META.pop("HTTP_HX_REQUEST", None)
    response = match.func(sub, *match.args, **match.kwargs)
    if getattr(response, "status_code", 500) != 200:
        return ""
    if hasattr(response, "render") and not getattr(response, "is_rendered", True):
        response.render()
    return response.content.decode()


def block(html, name):
    start, end = f"<!--sss:{name}-->", f"<!--/sss:{name}-->"
    i = html.find(start)
    j = html.find(end, i)
    return html[i + len(start) : j] if i >= 0 and j >= 0 else ""


class _Finder(HTMLParser):
    """Finds the source span of the element with a given id."""

    def __init__(self, html, wanted):
        super().__init__(convert_charrefs=False)
        self.html = html
        self.wanted = wanted
        self.lines = [0]
        for m in re.finditer("\n", html):
            self.lines.append(m.end())
        self.start = self.end = None
        self.tag = None
        self.depth = 0

    def _offset(self):
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def handle_starttag(self, tag, attrs):
        if self.end is not None or tag in VOID:
            return
        if self.start is None:
            if dict(attrs).get("id") == self.wanted:
                self.start, self.tag, self.depth = self._offset(), tag, 1
        elif tag == self.tag:
            self.depth += 1

    def handle_endtag(self, tag):
        if self.start is None or self.end is not None or tag != self.tag:
            return
        self.depth -= 1
        if self.depth == 0:
            at = self._offset()
            self.end = self.html.index(">", at) + 1


def element(html, wanted):
    finder = _Finder(html, wanted)
    finder.feed(html)
    finder.close()
    if finder.start is None or finder.end is None:
        return ""
    return html[finder.start : finder.end]


_FORM = re.compile(r"<form\b([^>]*)>", re.IGNORECASE)
_ACTION = re.compile(r"""\baction\s*=\s*(["'])(.*?)\1""", re.IGNORECASE | re.DOTALL)


def for_wizard(fragment, step, page_path):
    """Forms post to the Config page (not the wizard), and say which step to come back to.
    A collapsed section opens."""

    def form(m):
        attrs = m.group(1)
        action = _ACTION.search(attrs)
        if action is None:
            attrs += f' action="{page_path}"'
        elif not action.group(2).strip():
            attrs = attrs[: action.start()] + f'action="{page_path}"' + attrs[action.end() :]
        return f'<form{attrs}><input type="hidden" name="{FIELD}" value="{step}">'

    fragment = _FORM.sub(form, fragment)
    head = re.match(r"\s*<details\b([^>]*)>", fragment)
    if head and not re.search(r"\bopen\b", head.group(1)):
        fragment = fragment.replace("<details", "<details open", 1)
    return fragment


def sections(request, step_slug, items):
    """[(item, html)] for a guide step, plus the pages' own head and script tags."""
    pages = {}
    out = []
    extra_head, extra_scripts = [], []
    for item, path, query in items:
        key = (path, query)
        if key not in pages:
            html = render_page(request, path, query)
            pages[key] = html
            for name, bucket in (("head", extra_head), ("scripts", extra_scripts)):
                piece = block(html, name).strip()
                if piece and piece not in bucket:
                    bucket.append(piece)
        html = pages[key]
        content = block(html, "content")
        fragment = element(content, item.anchor) if item.anchor else content
        out.append((item, for_wizard(fragment, step_slug, path) if fragment else ""))
    return out, "\n".join(extra_head), "\n".join(extra_scripts)
