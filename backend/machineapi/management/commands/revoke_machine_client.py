from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from machineapi.models import MachineClient
from portal import services as portal_services


class Command(BaseCommand):
    help = "Revoke a machine client and delete its live tokens (takes effect immediately)."

    def add_arguments(self, parser):
        parser.add_argument("client_id")

    def handle(self, *args, **opts):
        client = MachineClient.objects.filter(client_id=opts["client_id"]).first()
        if client is None:
            raise CommandError("No such client.")
        if client.revoked_at is None:
            client.revoked_at = timezone.now()
            client.save(update_fields=["revoked_at"])
        client.tokens.all().delete()
        portal_services.audit("machine_client_revoked", "warn", {"client_id": client.client_id}, actor="cli")
        self.stdout.write(f"Revoked {client.client_id}.")
