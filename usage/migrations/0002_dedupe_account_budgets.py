"""Before the conditional unique constraint (D9): keep one account-wide budget
per user. Every row was enforced, so the lowest limit was the binding one —
keep it (ties: lowest id)."""
from django.db import migrations
from django.db.models import Count


def dedupe(apps, schema_editor):
    BudgetLimit = apps.get_model("usage", "BudgetLimit")
    users = (BudgetLimit.objects.filter(workflow__isnull=True).values("user_id")
             .annotate(n=Count("id")).filter(n__gt=1).values_list("user_id", flat=True))
    for user_id in list(users):
        rows = BudgetLimit.objects.filter(workflow__isnull=True, user_id=user_id)
        keep = rows.order_by("monthly_limit_usd", "id").values_list("id", flat=True).first()
        rows.exclude(id=keep).delete()


class Migration(migrations.Migration):
    dependencies = [("usage", "0001_initial")]
    operations = [migrations.RunPython(dedupe, migrations.RunPython.noop)]
