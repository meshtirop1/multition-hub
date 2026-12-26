from django.core.exceptions import ValidationError


class BlindingRefused(ValidationError):
    """This file cannot be given to a blinded reviewer. The message is written for the author."""
