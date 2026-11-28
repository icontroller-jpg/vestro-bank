from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from machineapi.auth import MAX_CLIENT_DAYS, SCOPES, new_client_id, new_secret, sha256_hex
from machineapi.models import MachineClient
from portal import services as portal_services


class Command(BaseCommand):
    help = "Create a machine API client. The secret is printed once and never stored."

    def add_arguments(self, parser):
        parser.add_argument("--name", required=True)
        parser.add_argument("--scopes", required=True, help="comma-separated, or 'all'. Available: " + ", ".join(SCOPES))
        parser.add_argument("--days", type=int, default=90, help=f"lifetime in days (1-{MAX_CLIENT_DAYS}, default 90)")

    def handle(self, *args, **opts):
        wanted = sorted(SCOPES) if opts["scopes"] == "all" else sorted({s.strip() for s in opts["scopes"].split(",") if s.strip()})
        unknown = [s for s in wanted if s not in SCOPES]
        if unknown or not wanted:
            raise CommandError(f"Unknown or empty scopes: {unknown or wanted}. Available: {', '.join(SCOPES)}")
        if not 1 <= opts["days"] <= MAX_CLIENT_DAYS:
            raise CommandError(f"--days must be between 1 and {MAX_CLIENT_DAYS}")

        secret = new_secret()
        client = MachineClient.objects.create(
            client_id=new_client_id(),
            name=opts["name"][:80],
            secret_hash=sha256_hex(secret),
            scopes=wanted,
            created_by="cli",
            expires_at=timezone.now() + timedelta(days=opts["days"]),
        )
        portal_services.audit(
            "machine_client_created", "info",
            {"client_id": client.client_id, "scopes": wanted, "expires": client.expires_at.isoformat()},
            actor="cli",
        )
        self.stdout.write(f"client_id:     {client.client_id}")
        self.stdout.write(f"client_secret: {secret}")
        self.stdout.write(f"scopes:        {' '.join(wanted)}")
        self.stdout.write(f"expires_at:    {client.expires_at.isoformat()}")
        self.stdout.write("Store the secret now. It cannot be shown again.")
