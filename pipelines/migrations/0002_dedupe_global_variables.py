"""Before the conditional unique constraint (D9): drop duplicate global
variables (workflow IS NULL). The engine applied globals in id order, so the
last-written row was the one in effect — keep the highest id per (user, key)."""
from django.db import migrations
from django.db.models import Count, Max


def dedupe(apps, schema_editor):
    Variable = apps.get_model("pipelines", "Variable")
    dupes = (Variable.objects.filter(workflow__isnull=True).values("user_id", "key")
             .annotate(n=Count("id"), keep=Max("id")).filter(n__gt=1))
    for row in dupes:
        (Variable.objects.filter(workflow__isnull=True, user_id=row["user_id"], key=row["key"])
         .exclude(id=row["keep"]).delete())


class Migration(migrations.Migration):
    dependencies = [("pipelines", "0001_initial")]
    operations = [migrations.RunPython(dedupe, migrations.RunPython.noop)]
