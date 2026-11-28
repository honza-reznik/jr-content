"""Short-lived, user-bound references to a change that can be undone."""

from django.core import signing
from django.core.exceptions import ValidationError


def undo_token(scope, user, data):
    return signing.dumps({"user": str(user.pk), "data": data}, salt=f"jrc.undo.{scope}", compress=True)


def read_undo_token(scope, user, token):
    try:
        if not isinstance(token, str):
            raise signing.BadSignature
        signed = signing.loads(token, salt=f"jrc.undo.{scope}", max_age=300)
        if signed["user"] != str(user.pk):
            raise signing.BadSignature
    except signing.BadSignature as exc:
        raise ValidationError("This Undo is no longer available. Refresh the page to see the current state.") from exc
    return signed["data"]
