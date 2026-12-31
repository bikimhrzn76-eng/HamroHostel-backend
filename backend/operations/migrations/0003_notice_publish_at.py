from django.db import migrations
from django.db.models import F


def publish_when_posted(apps, schema_editor):
    """Old notices were published the moment they were written, not when this upgrade ran."""
    apps.get_model("operations", "Notice").objects.update(publish_at=F("created_at"))


class Migration(migrations.Migration):
    dependencies = [("operations", "0002_alter_notice_options_complaint_assigned_to_and_more")]
    operations = [migrations.RunPython(publish_when_posted, migrations.RunPython.noop)]
