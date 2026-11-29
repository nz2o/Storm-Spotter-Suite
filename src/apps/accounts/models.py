from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Custom user model, in place from the first migration so it never has to be swapped.

    Deliberately empty for now: profile fields (callsigns, training dates, phones,
    emails, etc. — see "User Profile Data" in docs/requirements.md) are added only
    after the DBA schema review.
    """

    class Meta:
        db_table = "accounts_user"
