import hashlib
import hmac
import secrets
from datetime import timedelta

from django.utils import timezone
from rest_framework.authentication import BaseAuthentication, get_authorization_header
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.permissions import BasePermission

from .models import MachineClient, MachineToken

SCOPES = {
    "accounts:read": "Accounts (masked numbers, no balances)",
    "transactions:read": "Transactions (no beneficiary names)",
    "ledger:read": "Double-entry ledger lines and integrity summary",
    "customers:read": "Customer and KYC summary (no names, no contact data)",
    "audit:read": "Hash-chained audit events (redacted) and chain verification",
    "assets:read": "Asset inventory from the active synthetic dataset",
}

MAX_CLIENT_DAYS = 365


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def new_client_id() -> str:
    return "vbc_" + secrets.token_hex(8)


def new_secret() -> str:
    return secrets.token_urlsafe(32)


def client_is_usable(client: MachineClient, now=None) -> bool:
    now = now or timezone.now()
    return client.revoked_at is None and client.expires_at > now


def secret_matches(client, presented: str) -> bool:
    """Constant-time check. A dummy hash is compared when the client is unknown
    so response timing does not reveal whether a client_id exists."""
    stored = client.secret_hash if client else "0" * 64
    ok = hmac.compare_digest(sha256_hex(presented or ""), stored)
    return bool(client) and ok


class MachinePrincipal:
    is_authenticated = True
    is_anonymous = False

    def __init__(self, client, token):
        self.client = client
        self.token = token
        self.scopes = set(token.scopes)
        self.pk = client.pk
        self.username = client.client_id


class MachineTokenAuthentication(BaseAuthentication):
    keyword = b"bearer"

    def authenticate_header(self, request):
        return 'Bearer realm="vestro-machine"'

    def authenticate(self, request):
        parts = get_authorization_header(request).split()
        if not parts or parts[0].lower() != self.keyword:
            return None
        if len(parts) != 2:
            raise AuthenticationFailed("Invalid authorization header.")
        try:
            presented = parts[1].decode("ascii")
        except UnicodeError:
            raise AuthenticationFailed("Invalid token.")

        now = timezone.now()
        token = (
            MachineToken.objects.select_related("client")
            .filter(token_hash=sha256_hex(presented))
            .first()
        )
        # One message for every failure, so callers learn nothing from it.
        if token is None or token.expires_at <= now or not client_is_usable(token.client, now):
            raise AuthenticationFailed("Invalid or expired token.")

        client = token.client
        if client.last_used_at is None or now - client.last_used_at > timedelta(minutes=1):
            MachineClient.objects.filter(pk=client.pk).update(last_used_at=now)
        return MachinePrincipal(client, token), token


def scope_required(scope):
    class HasScope(BasePermission):
        message = "The token does not carry the required scope."

        def has_permission(self, request, view):
            user = request.user
            return bool(getattr(user, "is_authenticated", False)) and scope in getattr(user, "scopes", ())

    HasScope.__name__ = "HasScope_" + scope.replace(":", "_")
    return HasScope
