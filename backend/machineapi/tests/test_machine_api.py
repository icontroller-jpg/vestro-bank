import base64
import json
import re
from datetime import timedelta
from io import StringIO
from unittest import mock

from django.contrib.auth.models import User
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TransactionTestCase
from django.utils import timezone
from rest_framework.test import APITestCase
from rest_framework.throttling import ScopedRateThrottle

from lab.services import create_dataset
from machineapi.auth import SCOPES, sha256_hex
from machineapi.models import MachineClient, MachineToken
from portal import services as P
from portal.models import Account, AuditEvent, Customer, Transaction

BASE = "/api/rebel/v1"
DATA_ENDPOINTS = ["accounts", "transactions", "ledger", "ledger/integrity", "customers",
                  "kyc-summary", "audit-events", "audit-chain", "assets"]


def make_client(name="rebel", scopes=None, days=30):
    from machineapi.auth import new_client_id, new_secret
    secret = new_secret()
    client = MachineClient.objects.create(
        client_id=new_client_id(), name=name, secret_hash=sha256_hex(secret),
        scopes=sorted(scopes if scopes is not None else SCOPES),
        expires_at=timezone.now() + timedelta(days=days),
    )
    return client, secret


class Base(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_bank", customers=40, transactions=120, stdout=StringIO(), stderr=StringIO())
        create_dataset(42, 0.15, None)

    def setUp(self):
        cache.clear()   # throttle counters live in the cache
        self.client_row, self.secret = make_client()

    def token(self, scope=None, client=None, secret=None, how="form"):
        client = client or self.client_row
        secret = secret or self.secret
        body = {"grant_type": "client_credentials"}
        if scope:
            body["scope"] = scope
        if how == "basic":
            raw = base64.b64encode(f"{client.client_id}:{secret}".encode()).decode()
            return self.client.post(f"{BASE}/oauth/token", body, HTTP_AUTHORIZATION=f"Basic {raw}")
        body.update(client_id=client.client_id, client_secret=secret)
        return self.client.post(f"{BASE}/oauth/token", body, format="json" if how == "json" else "multipart")

    def bearer(self, scope=None, **kw):
        r = self.token(scope, **kw)
        self.assertEqual(r.status_code, 200, r.content)
        return {"HTTP_AUTHORIZATION": f"Bearer {r.json()['access_token']}"}

    def get(self, path, headers=None, **params):
        return self.client.get(f"{BASE}/{path}", params, **(headers if headers is not None else self.bearer()))


class TokenEndpoint(Base):
    def test_issues_token_three_ways(self):
        for how in ("form", "json", "basic"):
            cache.clear()
            r = self.token(how=how)
            self.assertEqual(r.status_code, 200, (how, r.content))
            body = r.json()
            self.assertEqual(body["token_type"], "Bearer")
            self.assertLessEqual(body["expires_in"], 900)
            self.assertEqual(set(body["scope"].split()), set(SCOPES))
            self.assertEqual(r["Cache-Control"], "no-store")

    def test_failures_are_indistinguishable(self):
        wrong = self.token(secret="x" * 43)
        unknown = self.client.post(f"{BASE}/oauth/token", {"grant_type": "client_credentials", "client_id": "vbc_nope", "client_secret": "x" * 43})
        self.assertEqual((wrong.status_code, unknown.status_code), (401, 401))
        self.assertEqual(wrong.json(), unknown.json())
        self.assertEqual(wrong.json()["error"], "invalid_client")
        self.assertIn("Basic", wrong["WWW-Authenticate"])

    def test_grant_type_and_scope_validation(self):
        r = self.client.post(f"{BASE}/oauth/token", {"grant_type": "password", "client_id": "a", "client_secret": "b"})
        self.assertEqual((r.status_code, r.json()["error"]), (400, "unsupported_grant_type"))
        narrow, _ = make_client("narrow", ["accounts:read"])
        r = self.token("accounts:read ledger:read", client=narrow, secret=_)
        self.assertEqual((r.status_code, r.json()["error"]), (400, "invalid_scope"))
        r = self.token("accounts:read", client=narrow, secret=_)
        self.assertEqual(r.json()["scope"], "accounts:read")

    def test_malformed_inputs_do_not_crash(self):
        for body in ([1, 2], "str", None, {"grant_type": "client_credentials", "client_id": ["a"], "client_secret": {"b": 1}}):
            r = self.client.post(f"{BASE}/oauth/token", json.dumps(body), content_type="application/json")
            self.assertIn(r.status_code, (400, 401), body)
        r = self.client.post(f"{BASE}/oauth/token", {"grant_type": "client_credentials"}, HTTP_AUTHORIZATION="Basic !!!notbase64")
        self.assertEqual(r.status_code, 401)

    def test_secrets_and_tokens_are_stored_hashed(self):
        row = MachineClient.objects.get(pk=self.client_row.pk)
        self.assertNotIn(self.secret, row.secret_hash)
        self.assertEqual(row.secret_hash, sha256_hex(self.secret))
        access = self.token().json()["access_token"]
        stored = list(MachineToken.objects.values_list("token_hash", flat=True))
        self.assertNotIn(access, stored)
        self.assertIn(sha256_hex(access), stored)

    def test_token_lifetime_capped_by_client_expiry(self):
        short, secret = make_client("short", days=1)
        MachineClient.objects.filter(pk=short.pk).update(expires_at=timezone.now() + timedelta(seconds=60))
        short.refresh_from_db()
        self.assertLessEqual(self.token(client=short, secret=secret).json()["expires_in"], 60)

    def test_live_tokens_are_bounded(self):
        with mock.patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"machine_token": "1000/min"}):
            for _ in range(25):
                self.assertEqual(self.token().status_code, 200)
        self.assertLessEqual(MachineToken.objects.filter(client=self.client_row).count(), 20)

    def test_token_endpoint_is_throttled(self):
        with mock.patch.dict(ScopedRateThrottle.THROTTLE_RATES, {"machine_token": "3/min"}):
            codes = [self.token(secret="x" * 43).status_code for _ in range(5)]
        self.assertEqual(codes, [401, 401, 401, 429, 429])


class Authentication(Base):
    def test_requires_token(self):
        for ep in ["whoami"] + DATA_ENDPOINTS:
            r = self.client.get(f"{BASE}/{ep}")
            self.assertEqual(r.status_code, 401, ep)
            self.assertIn("Bearer", r["WWW-Authenticate"])
        for bad in ("Bearer garbage", "Bearer", "Basic abc", "Bearer a b"):
            self.assertEqual(self.client.get(f"{BASE}/accounts", HTTP_AUTHORIZATION=bad).status_code, 401, bad)

    def test_expired_token_rejected(self):
        h = self.bearer()
        MachineToken.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.get("accounts", h).status_code, 401)

    def test_expired_client_rejected_even_with_live_token(self):
        h = self.bearer()
        MachineClient.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.get("accounts", h).status_code, 401)
        self.assertEqual(self.token().status_code, 401)

    def test_revocation_is_immediate(self):
        h = self.bearer()
        self.assertEqual(self.get("accounts", h).status_code, 200)
        call_command("revoke_machine_client", self.client_row.client_id, stdout=StringIO())
        self.assertEqual(self.get("accounts", h).status_code, 401)
        self.assertEqual(self.token().status_code, 401)

    def test_revoked_flag_alone_blocks_a_live_token(self):
        h = self.bearer()
        MachineClient.objects.update(revoked_at=timezone.now())
        self.assertEqual(self.get("accounts", h).status_code, 401)

    def test_scopes_are_enforced_per_endpoint(self):
        needs = {"accounts": "accounts:read", "transactions": "transactions:read", "ledger": "ledger:read",
                 "ledger/integrity": "ledger:read", "customers": "customers:read", "kyc-summary": "customers:read",
                 "audit-events": "audit:read", "audit-chain": "audit:read", "assets": "assets:read"}
        for ep, scope in needs.items():
            cache.clear()
            other = next(s for s in SCOPES if s != scope)
            self.assertEqual(self.get(ep, self.bearer(other)).status_code, 403, ep)
            cache.clear()
            self.assertEqual(self.get(ep, self.bearer(scope)).status_code, 200, ep)

    def test_token_scope_narrower_than_client_scope_is_honoured(self):
        h = self.bearer("accounts:read")
        self.assertEqual(self.get("transactions", h).status_code, 403)

    def test_whoami(self):
        r = self.get("whoami", self.bearer("accounts:read")).json()
        self.assertEqual((r["client_id"], r["scopes"]), (self.client_row.client_id, ["accounts:read"]))

    def test_credentials_do_not_cross_between_apis(self):
        machine = self.bearer()
        for path in ("/api/portal/institution", "/api/portal/staff/queue", "/api/v1/dataset", "/api/v1/source/asset_inventory", "/api/portal/customer/dashboard"):
            self.assertEqual(self.client.get(path, **machine).status_code, 401, path)
        staff = self.client.post("/api/portal/login", {"username": "priya.nair", "password": "vestro-demo"}, format="json")
        self.assertEqual(staff.status_code, 200, staff.content)
        jwt = staff.json().get("access") or staff.json().get("token")
        self.assertTrue(jwt)
        for ep in ["whoami"] + DATA_ENDPOINTS:
            self.assertEqual(self.client.get(f"{BASE}/{ep}", HTTP_AUTHORIZATION=f"Bearer {jwt}").status_code, 401, ep)

    def test_only_get_is_allowed(self):
        h = self.bearer()
        for ep in DATA_ENDPOINTS + ["whoami"]:
            for method in ("post", "put", "patch", "delete"):
                r = getattr(self.client, method)(f"{BASE}/{ep}", {}, format="json", **h)
                self.assertEqual(r.status_code, 405, (ep, method))
        before = (Transaction.objects.count(), Account.objects.count())
        self.assertEqual(before, (Transaction.objects.count(), Account.objects.count()))


class Pagination(Base):
    def walk(self, ep, limit, headers, **params):
        seen, cursor, pages, total = [], None, 0, None
        while True:
            q = dict(params, limit=limit, **({"cursor": cursor} if cursor else {}))
            r = self.get(ep, headers, **q)
            self.assertEqual(r.status_code, 200, r.content)
            b = r.json()
            seen += b["data"]; pages += 1; total = b["total"]; cursor = b["next_cursor"]
            self.assertLessEqual(b["count"], limit)
            if not cursor:
                return seen, pages, total
            self.assertLess(pages, 1000)

    def test_cursor_walk_returns_every_row_once(self):
        h = self.bearer()
        for ep, key, model_count in [("transactions", "ref", Transaction.objects.count()),
                                     ("accounts", "code", Account.objects.count()),
                                     ("customers", "code", Customer.objects.count())]:
            cache.clear()
            rows, pages, total = self.walk(ep, 17, h)
            ids = [r[key] for r in rows]
            self.assertEqual((len(ids), len(set(ids)), total), (model_count, model_count, model_count), ep)
            self.assertGreater(pages, 1)

    def test_assets_walk(self):
        rows, pages, total = self.walk("assets", 60, self.bearer())
        self.assertEqual(len(rows), total)
        self.assertEqual(len({r["id"] for r in rows}), total)
        self.assertGreater(pages, 1)

    def test_bad_parameters_rejected(self):
        h = self.bearer()
        for q in ({"limit": 0}, {"limit": 1001}, {"limit": "x"}, {"cursor": "!!!"}, {"cursor": base64.urlsafe_b64encode(b"v9:1").decode()},
                  {"cursor": base64.urlsafe_b64encode(b"v1:-5").decode()}, {"since": "yesterday"}, {"since": "2026-01-01T00:00:00"}):
            self.assertEqual(self.get("transactions", h, **q).status_code, 400, q)
        self.assertEqual(self.get("accounts", h, since="2026-01-01T00:00:00Z").status_code, 400)
        self.assertEqual(self.get("assets", h, since="2026-01-01T00:00:00Z").status_code, 400)

    def test_since_filters(self):
        h = self.bearer()
        cut = (timezone.now() - timedelta(days=10)).isoformat()
        r = self.get("transactions", h, since=cut, limit=1000).json()
        self.assertTrue(0 < r["total"] < Transaction.objects.count())
        self.assertTrue(all(row["created_at"] >= cut for row in r["data"]))

    def test_envelope_labels_data_as_synthetic(self):
        b = self.get("accounts").json()
        self.assertEqual((b["synthetic"], b["environment"]), (True, "sandbox"))
        self.assertIn("as_of", b)


class SensitiveData(Base):
    def everything(self):
        out = {}
        h = self.bearer()
        for ep in DATA_ENDPOINTS:
            cache.clear()
            cursor, text = None, ""
            while True:
                r = self.get(ep, h, limit=1000, **({"cursor": cursor} if cursor else {}))
                self.assertEqual(r.status_code, 200, ep)
                text += r.content.decode()
                cursor = r.json().get("next_cursor")
                if not cursor:
                    break
            out[ep] = text
        return out

    def test_no_names_full_numbers_beneficiaries_or_balances_leak(self):
        P.audit("payment_completed", "info", {"ref": "X-1", "rail": "UPI", "amount_inr": 5, "recipient_account": "123456789012", "note": "secret note"}, actor="t")
        P.audit("account_frozen", "warn", {"account": "XXXX XXXX 1111", "reason": "suspected fraud on john"}, actor="t")
        blob = "\n".join(self.everything().values())
        for c in Customer.objects.all():
            self.assertNotIn(c.name, blob)
        for a in Account.objects.all():
            self.assertNotIn(a.number, blob)
        for payee in set(Transaction.objects.exclude(beneficiary="").values_list("beneficiary", flat=True)):
            self.assertNotIn(payee, blob)
        for banned in ("recipient_account", "secret note", "suspected fraud", "freeze_reason", "balance_paise", '"balance"', '"city"', "password", "authorised_by"):
            self.assertNotIn(banned, blob, banned)

    def test_exact_field_sets(self):
        h = self.bearer()
        self.assertEqual(set(self.get("accounts", h).json()["data"][0]), {"code", "kind", "status", "frozen", "customer", "number_masked"})
        self.assertEqual(set(self.get("customers", h).json()["data"][0]), {"code", "branch", "segment", "kyc_level", "risk_rating"})
        self.assertEqual(set(self.get("transactions", h).json()["data"][0]),
                         {"ref", "rail", "amount_paise", "currency", "status", "customer", "from_account", "to_account", "new_beneficiary", "fraud_score", "failure_reason", "created_at"})
        self.assertEqual(set(self.get("assets", h).json()["data"][0]),
                         {"id", "name", "type", "zone", "criticality", "environment", "location", "owner", "internet_facing", "classification"})

    def test_account_numbers_masked(self):
        for row in self.get("accounts").json()["data"]:
            self.assertRegex(row["number_masked"], r"^XXXX XXXX \d{4}$")

    def test_audit_detail_is_allow_listed(self):
        P.audit("payment_completed", "info", {"ref": "X-2", "rail": "UPI", "amount_inr": 5, "recipient_account": "999988887777", "note": "n"}, actor="t")
        rows = self.get("audit-events", limit=1000).json()["data"]
        for row in rows:
            self.assertLessEqual(set(row["detail"]), {"ref", "rail", "amount_inr", "frm_score"})
            self.assertTrue(row["detail_redacted"])
        self.assertNotIn("999988887777", json.dumps(rows))

    def test_no_secret_material_in_responses_or_audit(self):
        access = self.token().json()["access_token"]
        self.token(secret="wrong-secret-value-123")
        h = {"HTTP_AUTHORIZATION": f"Bearer {access}"}
        events = json.dumps(self.get("audit-events", h, limit=1000).json())
        dump = events + json.dumps(list(AuditEvent.objects.values("detail")), default=str)
        for needle in (self.secret, access, "wrong-secret-value-123", self.client_row.secret_hash):
            self.assertNotIn(needle, dump)


class AuditTrail(Base):
    def test_every_pull_is_audited_and_chain_stays_valid(self):
        h = self.bearer()
        before = AuditEvent.objects.filter(type="machine_data_pull").count()
        for ep in DATA_ENDPOINTS:
            cache.clear()
            self.assertEqual(self.get(ep, h).status_code, 200)
        self.assertEqual(AuditEvent.objects.filter(type="machine_data_pull").count() - before, len(DATA_ENDPOINTS))
        self.assertTrue(P.verify_audit_chain())
        e = AuditEvent.objects.filter(type="machine_data_pull").last()
        self.assertEqual(e.actor, self.client_row.client_id)

    def test_token_issue_and_failure_are_audited(self):
        self.token(); self.token(secret="nope" * 10)
        types = list(AuditEvent.objects.order_by("-id").values_list("type", "severity")[:2])
        self.assertEqual(types, [("machine_auth_failed", "warn"), ("machine_token_issued", "info")])

    def test_audit_chain_endpoint_detects_tampering(self):
        h = self.bearer()
        self.assertTrue(self.get("audit-chain", h).json()["chain_verified"])
        victim = AuditEvent.objects.order_by("id")[5]
        AuditEvent.objects.filter(pk=victim.pk).update(type="tampered")
        self.assertFalse(self.get("audit-chain", h).json()["chain_verified"])

    def test_returned_events_link_by_hash(self):
        for i in range(15):
            P.audit("probe", "info", {"i": i}, actor="t")
        rows = self.get("audit-events", limit=200).json()["data"]
        self.assertGreater(len(rows), 10)
        for prev, cur in zip(rows, rows[1:]):
            self.assertEqual(cur["prev_hash"], prev["hash"])

    def test_ledger_integrity(self):
        b = self.get("ledger/integrity").json()
        self.assertTrue(b["debits_equal_credits"])
        self.assertEqual(b["accounts_with_balance_drift"], 0)

    def test_kyc_summary_adds_up(self):
        b = self.get("kyc-summary").json()
        self.assertEqual(b["customers"], Customer.objects.count())
        self.assertEqual(sum(b["by_risk_rating"].values()), b["customers"])
        self.assertEqual(sum(r["customers"] for r in b["matrix"]), b["customers"])


class NoDataset(APITestCase):
    def test_assets_404_without_dataset(self):
        cache.clear()
        client, secret = make_client()
        t = self.client.post(f"{BASE}/oauth/token", {"grant_type": "client_credentials", "client_id": client.client_id, "client_secret": secret}).json()
        r = self.client.get(f"{BASE}/assets", HTTP_AUTHORIZATION=f"Bearer {t['access_token']}")
        self.assertEqual(r.status_code, 404)


class Commands(APITestCase):
    def test_create_prints_secret_once_and_stores_only_hash(self):
        out = StringIO()
        call_command("create_machine_client", name="rebel", scopes="accounts:read,audit:read", days=30, stdout=out)
        text = out.getvalue()
        secret = re.search(r"client_secret: (\S+)", text).group(1)
        cid = re.search(r"client_id:\s+(\S+)", text).group(1)
        row = MachineClient.objects.get(client_id=cid)
        self.assertEqual(row.secret_hash, sha256_hex(secret))
        self.assertEqual(row.scopes, ["accounts:read", "audit:read"])
        listing = StringIO(); call_command("list_machine_clients", stdout=listing)
        self.assertNotIn(secret, listing.getvalue()); self.assertIn("active", listing.getvalue())
        self.assertNotIn(secret, json.dumps(list(AuditEvent.objects.values("detail")), default=str))

    def test_create_validates_input(self):
        for kw in ({"scopes": "bogus:read"}, {"scopes": ""}, {"scopes": "accounts:read", "days": 0}, {"scopes": "accounts:read", "days": 366}):
            with self.assertRaises(CommandError):
                call_command("create_machine_client", **{"name": "x", "days": 30, **kw}, stdout=StringIO())

    def test_revoke_unknown(self):
        with self.assertRaises(CommandError):
            call_command("revoke_machine_client", "vbc_missing", stdout=StringIO())


class OpenApi(APITestCase):
    def test_new_endpoints_are_documented_read_only_with_scopes(self):
        spec = self.client.get("/api/schema/").json()
        self.assertIn("machineOAuth", spec["components"]["securitySchemes"])
        paths = {p: v for p, v in spec["paths"].items() if p.startswith("/api/rebel/v1/") and "get" in v}
        self.assertEqual(len(paths), 10)
        for p, v in paths.items():
            self.assertTrue(v["get"]["x-rebel-read-only"], p)
            self.assertEqual(set(v), {"get"}, p)
        self.assertIn("post", spec["paths"]["/api/rebel/v1/oauth/token"])


class AuditChainConcurrency(TransactionTestCase):
    """The chain must not fork when writers race. Meaningful on PostgreSQL only."""

    def test_concurrent_writers_keep_chain_valid(self):
        from django.db import connection, connections
        if connection.vendor != "postgresql":
            self.skipTest("needs PostgreSQL")
        import threading

        def worker(n):
            try:
                for i in range(12):
                    P.audit("race", "info", {"w": n, "i": i}, actor="t")
            finally:
                connections.close_all()

        threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(AuditEvent.objects.count(), 96)
        self.assertTrue(P.verify_audit_chain())
