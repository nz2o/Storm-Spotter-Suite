"""Email/username + password sign-in form (separate module from forms.py, which allauth
imports while building its own forms)."""

from allauth.account.forms import LoginForm as AllauthLoginForm
from django import forms

from . import signin


class LoginForm(AllauthLoginForm):
    def clean(self):
        cleaned = super().clean()
        # With email + password switched off in Config -> Sign-in, only staff may still use
        # a password (break-glass, so the operator can't lock themselves out).
        if self.user is not None and not signin.password_enabled() and not self.user.is_staff:
            self.user = None
            raise forms.ValidationError(
                "Password sign-in is turned off here. Use one of the sign-in buttons above."
            )
        return cleaned
