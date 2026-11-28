"""Staff-facing management of machine API clients (regional head only).

These routes use the staff JWT, not machine credentials. The secret of a new
client is returned exactly once in the creation response and is never stored,
logged or audited; only its SHA-256 is kept.
"""
from datetime import timedelta

from django.db.models import Count
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.response import Response

from portal import services as portal_services
from portal.models import AuditEvent
from portal.services import Fail
from portal.views import StaffView

from .auth import MAX_CLIENT_DAYS, SCOPES, new_client_id, new_secret, sha256_hex
from .models import MachineClient

MAX_ACTIVE_CLIENTS = 10
ACTIVITY_LIMIT = 25
# Audit detail keys that may be shown on the console.
ACTIVITY_DETAIL_KEYS = ("client_id", "endpoint", "returned", "scopes")


def client_state(client, now):
    if client.revoked_at is not None:
        return "revoked"
    if client.expires_at <= now:
        return "expired"
    return "active"


def client_dict(client, now, pulls=None):
    return {
        "client_id": client.client_id,
        "name": client.name,
        "scopes": sorted(client.scopes),
        "state": client_state(client, now),
        "created_at": client.created_at.isoformat(),
        "created_by": client.created_by,
        "expires_at": client.expires_at.isoformat(),
        "revoked_at": client.revoked_at.isoformat() if client.revoked_at else None,
        "last_used_at": client.last_used_at.isoformat() if client.last_used_at else None,
        "pulls_24h": (pulls or {}).get(client.client_id, 0),
    }


class RegionHeadView(StaffView):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        if self.staff.role != "regionhead":
            raise PermissionDenied("Only a regional head can manage API access.")


def _no_store(response):
    response["Cache-Control"] = "no-store"
    response["Pragma"] = "no-cache"
    return response


class ApiAccess(RegionHeadView):
    def get(self, request):
        now = timezone.now()
        pulls = dict(
            AuditEvent.objects.filter(type="machine_data_pull", ts__gte=now - timedelta(hours=24))
            .values_list("actor")
            .annotate(n=Count("id"))
        )
        clients = [client_dict(c, now, pulls) for c in MachineClient.objects.order_by("-id")[:50]]
        activity = []
        for e in AuditEvent.objects.filter(type__startswith="machine_").order_by("-id")[:ACTIVITY_LIMIT]:
            detail = e.detail if isinstance(e.detail, dict) else {}
            activity.append({
                "ts": e.ts.isoformat(),
                "type": e.type,
                "severity": e.severity,
                "actor": e.actor,
                "detail": {k: detail[k] for k in ACTIVITY_DETAIL_KEYS if k in detail},
            })
        return _no_store(Response({
            "scopes": SCOPES,
            "max_days": MAX_CLIENT_DAYS,
            "max_active": MAX_ACTIVE_CLIENTS,
            "clients": clients,
            "activity": activity,
        }))

    def post(self, request):
        now = timezone.now()
        name = str(request.data.get("name", "")).strip()
        if not 3 <= len(name) <= 80:
            raise Fail("Name must be 3 to 80 characters.")

        scopes = request.data.get("scopes")
        if (
            not isinstance(scopes, list)
            or not scopes
            or any(not isinstance(s, str) for s in scopes)
            or not set(scopes) <= set(SCOPES)
        ):
            raise Fail("Choose at least one valid scope.")
        scopes = sorted(set(scopes))

        raw_days = request.data.get("days", 90)
        if isinstance(raw_days, bool):
            raise Fail("Enter a valid lifetime in days.")
        try:
            days = int(raw_days)
        except (TypeError, ValueError):
            raise Fail("Enter a valid lifetime in days.")
        if not 1 <= days <= MAX_CLIENT_DAYS:
            raise Fail(f"Lifetime must be between 1 and {MAX_CLIENT_DAYS} days.")

        active = sum(1 for c in MachineClient.objects.filter(revoked_at__isnull=True) if c.expires_at > now)
        if active >= MAX_ACTIVE_CLIENTS:
            raise Fail(f"At most {MAX_ACTIVE_CLIENTS} active API clients. Revoke one first.")

        secret = new_secret()
        client = MachineClient.objects.create(
            client_id=new_client_id(),
            name=name,
            secret_hash=sha256_hex(secret),
            scopes=scopes,
            created_by=self.staff.display_name,
            expires_at=now + timedelta(days=days),
        )
        portal_services.audit(
            "machine_client_created",
            "info",
            {"client_id": client.client_id, "scopes": scopes, "expires": client.expires_at.isoformat()},
            actor=self.staff.display_name,
        )
        return _no_store(Response(
            {"client": client_dict(client, now), "client_secret": secret},
            status=201,
        ))


class Revoke(RegionHeadView):
    def post(self, request, client_id):
        client = MachineClient.objects.filter(client_id=client_id).first()
        if client is None:
            raise NotFound("No such API client.")
        now = timezone.now()
        if client.revoked_at is None:
            client.revoked_at = now
            client.save(update_fields=["revoked_at"])
            portal_services.audit(
                "machine_client_revoked", "warn", {"client_id": client.client_id},
                actor=self.staff.display_name,
            )
        client.tokens.all().delete()
        return _no_store(Response({"client": client_dict(client, now)}))
