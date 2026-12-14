from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import Document, bump_index_version


@receiver(post_delete, sender=Document)
def document_deleted(sender, instance, **kwargs):
    bump_index_version(instance.kb_id)
