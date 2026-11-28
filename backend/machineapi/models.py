from django.db import models


class MachineClient(models.Model):
    """A non-human API identity (for example Rebel). The secret is shown once at
    creation and only its SHA-256 is stored; secrets are 256-bit random values,
    so a plain hash is sufficient and lookups stay constant-time."""

    client_id = models.CharField(max_length=40, unique=True)
    name = models.CharField(max_length=80)
    secret_hash = models.CharField(max_length=64)
    scopes = models.JSONField(default=list)
    created_by = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.name} ({self.client_id})"


class MachineToken(models.Model):
    """Short-lived opaque access token. Only its SHA-256 is stored."""

    token_hash = models.CharField(max_length=64, unique=True)
    client = models.ForeignKey(MachineClient, on_delete=models.CASCADE, related_name="tokens")
    scopes = models.JSONField(default=list)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(db_index=True)
