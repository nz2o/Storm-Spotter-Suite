import pytest


@pytest.fixture(scope="session")
def django_db_setup(django_db_setup, django_db_blocker):
    """Create monthly partitions in the test database, as every deploy does."""
    from apps.core.partitions import ensure_monthly_partitions

    with django_db_blocker.unblock():
        ensure_monthly_partitions()
