"""Re-encrypt every stored credential secret with the primary key.

1. Set CREDENTIAL_ENCRYPTION_KEY="new-key,old-key" and restart.
2. Run ``python manage.py rotate_credentials``.
3. Set CREDENTIAL_ENCRYPTION_KEY="new-key" and restart.
"""
from django.core.management.base import BaseCommand
from django.db import transaction

from connectors.fields import encrypt
from connectors.models import Credential


class Command(BaseCommand):
    help = "Re-encrypt all credential secrets with the first CREDENTIAL_ENCRYPTION_KEY."

    def handle(self, *args, **options):
        count = 0
        with transaction.atomic():
            for cred in Credential.objects.select_for_update().all():
                if not cred.secret:
                    continue
                # from_db_value decrypted with any key; store fresh ciphertext
                Credential.objects.filter(pk=cred.pk).update(secret=encrypt(cred.secret))
                count += 1
        self.stdout.write(self.style.SUCCESS(f"Re-encrypted {count} credential(s)."))
