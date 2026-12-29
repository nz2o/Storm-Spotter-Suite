"""Policy-agreement gate (FR-103) and last-seen presence (FR-64)."""

from datetime import timedelta

from django.conf import settings
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone

from .models import PolicyAcceptance, User

LAST_SEEN_EVERY = timedelta(minutes=5)
# Pages a signed-in user can reach before agreeing: sign-in/out, MFA, the policies
# themselves, the admin panel/console (staff tools, separate service) and the first-time
# setup wizard (the administrator it creates agrees on their first visit after it).
EXEMPT_PREFIXES = (
    "/accounts/", "/policies/", "/static/", "/healthz", "/relay-maps/", "/api/", "/csp-report/",
    "/setup/",
)  # fmt: skip
GATED_UNDER_ACCOUNTS = ("/accounts/profile/",)
EXEMPT_NAMESPACES = {"admin", "console"}


class PolicyGateMiddleware:
    """Signed-in users whose account isn't approved yet only reach their account pages
    (and are sent to the "waiting for approval" page otherwise).

    A signed-in user who has never agreed to the policies is sent to agree, once.
    Policy updates later don't re-gate anyone (they agreed to the version current then)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        user = getattr(request, "user", None)
        if user is None or not user.is_authenticated:
            return None
        match = request.resolver_match
        if match is not None and EXEMPT_NAMESPACES.intersection(match.namespaces):
            return None
        path = request.path_info
        # Waiting for an administrator: only account pages, policies and sign-out.
        if user.approval_status != User.Approval.APPROVED and not path.startswith(EXEMPT_PREFIXES):
            return redirect("account_pending")
        # Even signups that already accepted the policies have preferences to review.
        if user.is_approved and user.onboarding_step and settings.SERVICE_ROLE != "admin":
            if (
                path == reverse("account_agree")
                or path.startswith(GATED_UNDER_ACCOUNTS)
                or not path.startswith(EXEMPT_PREFIXES)
            ):
                query = None
                if request.method == "GET" and path not in ("/", reverse("account_agree")):
                    query = {"next": request.get_full_path()}
                return redirect(reverse("account_onboarding", query=query))
        if request.session.get("policies_ok"):
            return None
        if path.startswith(EXEMPT_PREFIXES) and not path.startswith(GATED_UNDER_ACCOUNTS):
            return None
        from .policies import current_documents

        if not current_documents() or PolicyAcceptance.objects.filter(user=user).exists():
            request.session["policies_ok"] = True
            return None
        return redirect(f"{reverse('account_agree')}?next={request.get_full_path()}")


class LastSeenMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            now = timezone.now()
            if user.last_seen_at is None or now - user.last_seen_at >= LAST_SEEN_EVERY:
                User.objects.filter(pk=user.pk).update(last_seen_at=now)
        return response
