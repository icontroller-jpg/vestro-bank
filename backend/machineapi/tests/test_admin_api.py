import json
from datetime import timedelta
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.utils import timezone
from rest_framework.test import APITestCase

from machineapi.admin_views import MAX_ACTIVE_CLIENTS
from machineapi.auth import SCOPES, sha256_hex
from machineapi.models import MachineClient, MachineToken
from portal import services as P
from portal.models import AuditEvent

URL = "/api/portal/staff/api-access"
TOKEN = "/api/rebel/v1/oauth/token"


class Base(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_bank", customers=20, transactions=40, stdout=StringIO(), stderr=StringIO())

    def setUp(self):
        cache.clear()

    def login(self, username):
        r = self.client.post("/api/portal/login", {"username": username, "password": "vestro-demo"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        return {"HTTP_AUTHORIZATION": f"Bearer {r.json()['token']}"}

    @property
    def head(self):
        return self.login("meera.kapoor")        # regional head

    @property
    def manager(self):
        return self.login("priya.nair")          # branch manager

    def create(self, headers=None, **over):
        body = {"name": "Rebel production", "scopes": ["accounts:read", "audit:read"], "days": 30, **over}
        return self.client.post(URL, body, format="json", **(headers if headers is not None else self.head))


class Authorisation(Base):
    def test_only_regional_head_can_use_it(self):
        self.assertEqual(self.client.get(URL).status_code, 401)
        self.assertEqual(self.client.post(URL, {}, format="json").status_code, 401)
        mgr = self.manager
        self.assertEqual(self.client.get(URL, **mgr).status_code, 403)
        self.assertEqual(self.create(mgr).status_code, 403)
        self.assertEqual(MachineClient.objects.count(), 0)
        self.assertEqual(self.client.post(f"{URL}/vbc_x/revoke", {}, format="json", **mgr).status_code, 403)
        self.assertEqual(self.client.get(URL, **self.head).status_code, 200)

    def test_machine_tokens_cannot_manage_clients(self):
        self.create()
        c = MachineClient.objects.get()
        secret = self.create().json()["client_secret"]
        cid = MachineClient.objects.order_by("-id").first().client_id
        t = self.client.post(TOKEN, {"grant_type": "client_credentials", "client_id": cid, "client_secret": secret}).json()
        h = {"HTTP_AUTHORIZATION": f"Bearer {t['access_token']}"}
        self.assertEqual(self.client.get(URL, **h).status_code, 401)
        self.assertEqual(self.client.post(URL, {}, format="json", **h).status_code, 401)
        self.assertTrue(c.pk)


class Create(Base):
    def test_secret_returned_once_and_works(self):
        r = self.create()
        self.assertEqual(r.status_code, 201)
        body = r.json()
        secret, cid = body["client_secret"], body["client"]["client_id"]
        self.assertEqual(r["Cache-Control"], "no-store")
        self.assertEqual(body["client"]["scopes"], ["accounts:read", "audit:read"])
        self.assertEqual(body["client"]["state"], "active")
        self.assertEqual(body["client"]["created_by"], "Meera Kapoor")
        row = MachineClient.objects.get(client_id=cid)
        self.assertEqual(row.secret_hash, sha256_hex(secret))
        self.assertNotIn(secret, json.dumps(row.secret_hash))
        # the secret authenticates against the machine API
        t = self.client.post(TOKEN, {"grant_type": "client_credentials", "client_id": cid, "client_secret": secret})
        self.assertEqual(t.status_code, 200)
        self.assertEqual(t.json()["scope"], "accounts:read audit:read")
        # and is never shown again
        listing = self.client.get(URL, **self.head)
        self.assertNotIn(secret, listing.content.decode())
        self.assertNotIn(row.secret_hash, listing.content.decode())
        self.assertNotIn("secret", json.dumps(listing.json()["clients"]))

    def test_creation_is_audited_without_secret(self):
        secret = self.create().json()["client_secret"]
        e = AuditEvent.objects.filter(type="machine_client_created").last()
        self.assertEqual(e.actor, "Meera Kapoor")
        dump = json.dumps(list(AuditEvent.objects.values("detail", "actor", "type")), default=str)
        self.assertNotIn(secret, dump)
        self.assertTrue(P.verify_audit_chain())

    def test_validation(self):
        for bad in ({"name": ""}, {"name": "ab"}, {"name": "x" * 81}, {"scopes": []}, {"scopes": ["bogus:read"]},
                    {"scopes": "accounts:read"}, {"scopes": [1]}, {"scopes": None}, {"days": 0}, {"days": 366},
                    {"days": "x"}, {"days": True}, {"days": None}):
            r = self.create(**bad)
            self.assertEqual(r.status_code, 400, (bad, r.content))
        self.assertEqual(MachineClient.objects.count(), 0)
        self.assertEqual(self.create(days=365).status_code, 201)
        self.assertEqual(self.create(scopes=sorted(SCOPES)).status_code, 201)

    def test_duplicate_scopes_collapse(self):
        r = self.create(scopes=["audit:read", "audit:read"])
        self.assertEqual(r.json()["client"]["scopes"], ["audit:read"])

    def test_active_client_limit_ignores_revoked_and_expired(self):
        for i in range(MAX_ACTIVE_CLIENTS):
            self.assertEqual(self.create(name=f"client {i}").status_code, 201)
        self.assertEqual(self.create().status_code, 400)
        first = MachineClient.objects.order_by("id").first()
        self.client.post(f"{URL}/{first.client_id}/revoke", {}, format="json", **self.head)
        self.assertEqual(self.create().status_code, 201)
        MachineClient.objects.filter(pk=MachineClient.objects.order_by("-id")[1].pk).update(expires_at=timezone.now() - timedelta(days=1))
        self.assertEqual(self.create().status_code, 201)

    def test_nothing_is_created_when_unauthorised_or_invalid(self):
        self.create(self.manager); self.create(name="")
        self.assertEqual(MachineClient.objects.count(), 0)


class Revoke(Base):
    def test_revoke_takes_effect_immediately_and_is_audited(self):
        body = self.create().json()
        cid, secret = body["client"]["client_id"], body["client_secret"]
        tok = self.client.post(TOKEN, {"grant_type": "client_credentials", "client_id": cid, "client_secret": secret}).json()["access_token"]
        h = {"HTTP_AUTHORIZATION": f"Bearer {tok}"}
        self.assertEqual(self.client.get("/api/rebel/v1/whoami", **h).status_code, 200)

        r = self.client.post(f"{URL}/{cid}/revoke", {}, format="json", **self.head)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["client"]["state"], "revoked")
        self.assertEqual(self.client.get("/api/rebel/v1/whoami", **h).status_code, 401)
        self.assertEqual(self.client.post(TOKEN, {"grant_type": "client_credentials", "client_id": cid, "client_secret": secret}).status_code, 401)
        self.assertEqual(MachineToken.objects.count(), 0)
        e = AuditEvent.objects.filter(type="machine_client_revoked").last()
        self.assertEqual((e.actor, e.severity), ("Meera Kapoor", "warn"))

    def test_revoke_is_idempotent_and_unknown_is_404(self):
        cid = self.create().json()["client"]["client_id"]
        h = self.head
        self.assertEqual(self.client.post(f"{URL}/{cid}/revoke", {}, format="json", **h).status_code, 200)
        n = AuditEvent.objects.filter(type="machine_client_revoked").count()
        self.assertEqual(self.client.post(f"{URL}/{cid}/revoke", {}, format="json", **h).status_code, 200)
        self.assertEqual(AuditEvent.objects.filter(type="machine_client_revoked").count(), n)
        self.assertEqual(self.client.post(f"{URL}/vbc_missing/revoke", {}, format="json", **h).status_code, 404)

    def test_get_is_not_allowed_on_revoke(self):
        cid = self.create().json()["client"]["client_id"]
        self.assertEqual(self.client.get(f"{URL}/{cid}/revoke", **self.head).status_code, 405)


class Listing(Base):
    def test_listing_shows_state_usage_and_safe_activity(self):
        body = self.create().json()
        cid, secret = body["client"]["client_id"], body["client_secret"]
        t = self.client.post(TOKEN, {"grant_type": "client_credentials", "client_id": cid, "client_secret": secret}).json()
        h = {"HTTP_AUTHORIZATION": f"Bearer {t['access_token']}"}
        for _ in range(3):
            self.assertEqual(self.client.get("/api/rebel/v1/accounts", **h).status_code, 200)
        self.client.post(TOKEN, {"grant_type": "client_credentials", "client_id": cid, "client_secret": "wrong-secret"})
        out = self.client.get(URL, **self.head).json()
        row = next(c for c in out["clients"] if c["client_id"] == cid)
        self.assertEqual(row["pulls_24h"], 3)
        self.assertIsNotNone(row["last_used_at"])
        types = {a["type"] for a in out["activity"]}
        self.assertTrue({"machine_client_created", "machine_token_issued", "machine_data_pull", "machine_auth_failed"} <= types)
        self.assertEqual(set(out["scopes"]), set(SCOPES))
        for a in out["activity"]:
            self.assertLessEqual(set(a["detail"]), {"client_id", "endpoint", "returned", "scopes"})
        blob = json.dumps(out)
        self.assertNotIn("wrong-secret", blob)
        self.assertNotIn(t["access_token"], blob)

    def test_expired_state(self):
        cid = self.create().json()["client"]["client_id"]
        MachineClient.objects.filter(client_id=cid).update(expires_at=timezone.now() - timedelta(seconds=1))
        row = next(c for c in self.client.get(URL, **self.head).json()["clients"] if c["client_id"] == cid)
        self.assertEqual(row["state"], "expired")

    def test_existing_portal_routes_still_work(self):
        h = self.head
        self.assertEqual(self.client.get("/api/portal/me", **h).status_code, 200)
        self.assertEqual(self.client.get("/api/portal/institution", **h).status_code, 200)
        self.assertEqual(self.client.get("/api/portal/staff/queue", **h).status_code, 200)
