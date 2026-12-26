"""The values that keep accounts and stored data safe must be our own, never the examples in the repository."""

from django.core.exceptions import ImproperlyConfigured

# Parts of the example values in .env.example, docker-compose.yml and settings.py, now and before.
EXAMPLE_VALUES = ('django-insecure', 'replace-with', 'replace_me', 'change-me', 'change_me', 'changeme')


def is_example(value) -> bool:
    return any(part in str(value or '').lower() for part in EXAMPLE_VALUES)


def require_own_secret(name: str, value: str, *, required: bool = True) -> None:
    """Stop the start of a production server whose ``name`` is empty or still an example value."""
    if not value:
        if required:
            raise ImproperlyConfigured(f'{name} must be set when DJANGO_DEBUG is off.')
        return
    if is_example(value):
        raise ImproperlyConfigured(
            f'{name} still has its example value. Create real values with: python scripts/generate_prod_env.py'
        )
