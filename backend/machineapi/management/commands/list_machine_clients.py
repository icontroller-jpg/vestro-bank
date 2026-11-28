from django.core.management.base import BaseCommand
from django.utils import timezone

from machineapi.models import MachineClient


class Command(BaseCommand):
    help = "List machine clients (never prints secrets)."

    def handle(self, *args, **opts):
        now = timezone.now()
        for c in MachineClient.objects.order_by("id"):
            state = "revoked" if c.revoked_at else "expired" if c.expires_at <= now else "active"
            self.stdout.write(
                f"{c.client_id}  {state:8}  {c.name}  scopes={' '.join(c.scopes)}  "
                f"expires={c.expires_at:%Y-%m-%d}  last_used={c.last_used_at:%Y-%m-%d %H:%M}" if c.last_used_at else
                f"{c.client_id}  {state:8}  {c.name}  scopes={' '.join(c.scopes)}  expires={c.expires_at:%Y-%m-%d}  last_used=never"
            )
