"""Read-only machine-to-machine API for Rebel.

Every endpoint is GET, requires a scoped bearer token issued by the OAuth2
client-credentials endpoint, returns pseudonymous synthetic data, and writes one
entry to the hash-chained audit trail.
"""
import base64
import binascii
import re
from datetime import timedelta
from urllib.parse import unquote

from django.conf import settings
from django.db.models import Count
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from lab import services as lab_services
from portal import services as portal_services
from portal.models import Account, AuditEvent, Customer, LedgerEntry, Transaction

from .auth import (
    MachineClient,
    MachineToken,
    MachineTokenAuthentication,
    client_is_usable,
    new_secret,
    scope_required,
    secret_matches,
    sha256_hex,
)

MAX_LIVE_TOKENS = 20
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9_]{1,40}$")
# Audit detail keys that are safe to disclose. Everything else (recipient
# accounts, approver names, free-text notes, freeze reasons) is dropped.
AUDIT_DETAIL_ALLOWED = ("ref", "rail", "amount_inr", "frm_score")


def _no_store(response):
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


# ---------------------------------------------------------------- OAuth token

def _oauth_error(code, description, status):
    response = Response({"error": code, "error_description": description}, status=status)
    if status == 401:
        response["WWW-Authenticate"] = 'Basic realm="vestro-machine"'
    return _no_store(response)


def _client_credentials(request):
    header = request.META.get("HTTP_AUTHORIZATION", "")
    if header.lower().startswith("basic "):
        try:
            raw = base64.b64decode(header[6:].strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeError, ValueError):
            return None, None
        client_id, _, secret = raw.partition(":")
        return unquote(client_id), unquote(secret)

    data = request.data
    if not hasattr(data, "get"):
        return None, None
    return data.get("client_id"), data.get("client_secret")


class TokenView(APIView):
    """OAuth 2.0 client-credentials grant (RFC 6749 section 4.4)."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "machine_token"

    def post(self, request):
        data = request.data if hasattr(request.data, "get") else {}

        if data.get("grant_type") != "client_credentials":
            return _oauth_error("unsupported_grant_type", "Only client_credentials is supported.", 400)

        client_id, secret = _client_credentials(request)
        if not isinstance(client_id, str) or not isinstance(secret, str) or len(client_id) > 200 or len(secret) > 200:
            return _oauth_error("invalid_client", "Client authentication failed.", 401)

        client = MachineClient.objects.filter(client_id=client_id).first()
        secret_ok = secret_matches(client, secret)

        if not (client and secret_ok and client_is_usable(client)):
            portal_services.audit(
                "machine_auth_failed",
                "warn",
                {"client_id": client_id if CLIENT_ID_RE.match(client_id) else "-"},
                actor="machine",
            )
            return _oauth_error("invalid_client", "Client authentication failed.", 401)

        requested = data.get("scope")
        if requested is None or requested == "":
            granted = sorted(client.scopes)
        elif isinstance(requested, str):
            granted = sorted(set(requested.split()))
            if not granted or not set(granted) <= set(client.scopes):
                return _oauth_error("invalid_scope", "Requested scope is not permitted for this client.", 400)
        else:
            return _oauth_error("invalid_request", "scope must be a space-separated string.", 400)

        now = timezone.now()
        ttl = min(
            timedelta(seconds=int(getattr(settings, "MACHINE_TOKEN_TTL_SECONDS", 900))),
            client.expires_at - now,
        )
        access_token = new_secret()
        MachineToken.objects.filter(client=client, expires_at__lte=now).delete()
        MachineToken.objects.create(
            token_hash=sha256_hex(access_token),
            client=client,
            scopes=granted,
            expires_at=now + ttl,
        )
        stale = list(client.tokens.order_by("-id").values_list("id", flat=True)[MAX_LIVE_TOKENS:])
        if stale:
            MachineToken.objects.filter(id__in=stale).delete()

        portal_services.audit(
            "machine_token_issued",
            "info",
            {"client_id": client.client_id, "scopes": granted},
            actor=client.client_id,
        )
        return _no_store(Response({
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": int(ttl.total_seconds()),
            "scope": " ".join(granted),
        }))


# ------------------------------------------------------------------ data API

def _parse_limit(request, default, maximum):
    raw = request.query_params.get("limit")
    if raw is None:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ValidationError({"limit": "must be an integer"})
    if not 1 <= value <= maximum:
        raise ValidationError({"limit": f"must be between 1 and {maximum}"})
    return value


def _encode_cursor(value):
    return base64.urlsafe_b64encode(f"v1:{value}".encode()).decode().rstrip("=")


def _decode_cursor(request):
    raw = request.query_params.get("cursor")
    if not raw:
        return 0
    try:
        text = base64.urlsafe_b64decode(raw + "=" * (-len(raw) % 4)).decode()
        prefix, _, number = text.partition(":")
        value = int(number)
    except (binascii.Error, UnicodeError, ValueError):
        raise ValidationError({"cursor": "invalid cursor"})
    if prefix != "v1" or value < 0:
        raise ValidationError({"cursor": "invalid cursor"})
    return value


def _parse_since(request):
    raw = request.query_params.get("since")
    if not raw:
        return None
    value = parse_datetime(raw)
    if value is None or value.tzinfo is None:
        raise ValidationError({"since": "must be an ISO-8601 timestamp with a timezone"})
    return value


class MachineView(APIView):
    authentication_classes = [MachineTokenAuthentication]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "machine_read"
    endpoint = ""
    default_limit = 100
    max_limit = 1000

    def respond(self, request, rows, *, total, limit, next_cursor, extra=None):
        portal_services.audit(
            "machine_data_pull",
            "info",
            {"endpoint": self.endpoint, "returned": len(rows)},
            actor=request.user.username,
        )
        body = {
            "environment": "sandbox",
            "synthetic": True,
            "as_of": timezone.now().isoformat(),
            "total": total,
            "limit": limit,
            "count": len(rows),
            "next_cursor": next_cursor,
            "data": rows,
        }
        if extra:
            body.update(extra)
        return _no_store(Response(body))

    def paged_queryset(self, request, queryset, shape, since_field=None):
        limit = _parse_limit(request, self.default_limit, self.max_limit)
        after = _decode_cursor(request)
        since = _parse_since(request)
        if since is not None:
            if not since_field:
                raise ValidationError({"since": "not supported on this endpoint"})
            queryset = queryset.filter(**{f"{since_field}__gte": since})
        total = queryset.count()
        window = list(queryset.filter(pk__gt=after).order_by("pk")[: limit + 1])
        page, more = window[:limit], len(window) > limit
        return self.respond(
            request,
            [shape(item) for item in page],
            total=total,
            limit=limit,
            next_cursor=_encode_cursor(page[-1].pk) if more else None,
        )


class WhoAmI(APIView):
    authentication_classes = [MachineTokenAuthentication]
    permission_classes = [IsAuthenticated]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "machine_read"

    def get(self, request):
        principal = request.user
        return _no_store(Response({
            "client_id": principal.client.client_id,
            "name": principal.client.name,
            "scopes": sorted(principal.scopes),
            "token_expires_at": principal.token.expires_at.isoformat(),
            "client_expires_at": principal.client.expires_at.isoformat(),
            "environment": "sandbox",
            "synthetic": True,
        }))


def _account(a):
    return {
        "code": a.code,
        "kind": a.kind,
        "status": a.status,
        "frozen": a.bank_frozen,
        "customer": a.customer.code if a.customer else None,
        "number_masked": a.masked,
    }


class Accounts(MachineView):
    permission_classes = [scope_required("accounts:read")]
    endpoint = "accounts"

    def get(self, request):
        return self.paged_queryset(request, Account.objects.select_related("customer"), _account)


def _transaction(t):
    return {
        "ref": t.ref,
        "rail": t.rail,
        "amount_paise": t.amount_paise,
        "currency": "INR",
        "status": t.status,
        "customer": t.customer.code if t.customer else None,
        "from_account": t.from_account.code if t.from_account else None,
        "to_account": t.to_account.code if t.to_account else None,
        "new_beneficiary": t.new_beneficiary,
        "fraud_score": t.frm_score,
        "failure_reason": t.failure_reason,
        "created_at": t.created_at.isoformat(),
    }


class Transactions(MachineView):
    permission_classes = [scope_required("transactions:read")]
    endpoint = "transactions"

    def get(self, request):
        qs = Transaction.objects.select_related("customer", "from_account", "to_account")
        return self.paged_queryset(request, qs, _transaction, since_field="created_at")


def _ledger(e):
    return {
        "id": e.pk,
        "transaction": e.transaction.ref,
        "account": e.account.code,
        "direction": e.direction,
        "amount_paise": e.amount_paise,
        "currency": "INR",
        "created_at": e.created_at.isoformat(),
    }


class Ledger(MachineView):
    permission_classes = [scope_required("ledger:read")]
    endpoint = "ledger"

    def get(self, request):
        qs = LedgerEntry.objects.select_related("transaction", "account")
        return self.paged_queryset(request, qs, _ledger, since_field="created_at")


class LedgerIntegrity(MachineView):
    permission_classes = [scope_required("ledger:read")]
    endpoint = "ledger/integrity"

    def get(self, request):
        balanced, drift = portal_services.verify_ledger()
        portal_services.audit(
            "machine_data_pull", "info", {"endpoint": self.endpoint, "returned": 1},
            actor=request.user.username,
        )
        return _no_store(Response({
            "environment": "sandbox",
            "synthetic": True,
            "checked_at": timezone.now().isoformat(),
            "entries": LedgerEntry.objects.count(),
            "debits_equal_credits": balanced,
            "accounts_with_balance_drift": drift,
        }))


def _customer(c):
    return {
        "code": c.code,
        "branch": c.branch.code,
        "segment": c.segment,
        "kyc_level": c.kyc_level,
        "risk_rating": c.risk_rating,
    }


class Customers(MachineView):
    permission_classes = [scope_required("customers:read")]
    endpoint = "customers"

    def get(self, request):
        return self.paged_queryset(request, Customer.objects.select_related("branch"), _customer)


class KycSummary(MachineView):
    permission_classes = [scope_required("customers:read")]
    endpoint = "kyc-summary"

    def get(self, request):
        counts = Customer.objects.values("kyc_level", "risk_rating").annotate(n=Count("id"))
        by_kyc, by_risk, matrix = {}, {}, []
        for row in counts:
            by_kyc[row["kyc_level"]] = by_kyc.get(row["kyc_level"], 0) + row["n"]
            by_risk[row["risk_rating"]] = by_risk.get(row["risk_rating"], 0) + row["n"]
            matrix.append({"kyc_level": row["kyc_level"], "risk_rating": row["risk_rating"], "customers": row["n"]})
        portal_services.audit(
            "machine_data_pull", "info", {"endpoint": self.endpoint, "returned": 1},
            actor=request.user.username,
        )
        return _no_store(Response({
            "environment": "sandbox",
            "synthetic": True,
            "as_of": timezone.now().isoformat(),
            "customers": sum(by_kyc.values()),
            "by_kyc_level": by_kyc,
            "by_risk_rating": by_risk,
            "matrix": sorted(matrix, key=lambda r: (r["kyc_level"], r["risk_rating"])),
        }))


def _audit_event(e):
    detail = e.detail if isinstance(e.detail, dict) else {}
    return {
        "id": e.pk,
        "ts": e.ts.isoformat(),
        "actor": e.actor,
        "customer": e.customer_id,
        "type": e.type,
        "severity": e.severity,
        "detail": {k: detail[k] for k in AUDIT_DETAIL_ALLOWED if k in detail},
        "detail_redacted": True,
        "prev_hash": e.prev_hash,
        "hash": e.hash,
    }


class AuditEvents(MachineView):
    permission_classes = [scope_required("audit:read")]
    endpoint = "audit-events"

    def get(self, request):
        return self.paged_queryset(request, AuditEvent.objects.all(), _audit_event, since_field="ts")


class AuditChain(MachineView):
    permission_classes = [scope_required("audit:read")]
    endpoint = "audit-chain"

    def get(self, request):
        verified = portal_services.verify_audit_chain()
        head = AuditEvent.objects.order_by("-id").first()
        portal_services.audit(
            "machine_data_pull", "info", {"endpoint": self.endpoint, "returned": 1},
            actor=request.user.username,
        )
        return _no_store(Response({
            "environment": "sandbox",
            "synthetic": True,
            "checked_at": timezone.now().isoformat(),
            "algorithm": "sha256(prev_hash + canonical_json(event))",
            "chain_verified": verified,
            "events": AuditEvent.objects.count(),
            "head_id": head.pk if head else None,
            "head_hash": head.hash if head else None,
            "note": "Event details are redacted in /audit-events, so hashes can be checked "
                    "for linkage (each prev_hash equals the previous hash) but not recomputed "
                    "by the caller. Full recomputation is done server-side and reported here.",
        }))


def _asset(a):
    config = a.get("config") or {}
    return {
        "id": a["id"],
        "name": a["name"],
        "type": a["type"],
        "zone": a["zone"],
        "criticality": a["criticality"],
        "environment": a["environment"],
        "location": a["location"],
        "owner": a["owner_dept"],
        "internet_facing": a["internet_facing"],
        "classification": config.get("classification"),
    }


class Assets(MachineView):
    permission_classes = [scope_required("assets:read")]
    endpoint = "assets"
    default_limit = 1000

    def get(self, request):
        dataset = lab_services.active_dataset()
        if dataset is None:
            return Response({"detail": "No active synthetic dataset."}, status=404)
        assets = lab_services.blob(dataset)["assets"]
        limit = _parse_limit(request, self.default_limit, self.max_limit)
        offset = _decode_cursor(request)
        if request.query_params.get("since"):
            raise ValidationError({"since": "not supported on this endpoint"})
        page = assets[offset: offset + limit]
        more = offset + limit < len(assets)
        return self.respond(
            request,
            [_asset(a) for a in page],
            total=len(assets),
            limit=limit,
            next_cursor=_encode_cursor(offset + limit) if more else None,
            extra={"dataset_id": dataset.pk},
        )
