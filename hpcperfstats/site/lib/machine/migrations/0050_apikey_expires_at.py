"""Optional expiry on API keys.

``api_keys.expires_at`` is nullable with no default, so PostgreSQL adds it
without a table rewrite (bounded at startup; ``api_keys`` is a small table).
Null means the key never expires, so every existing key keeps working.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
  dependencies = [
    ("machine", "0049_clear_short_job_metrics_dirty"),
  ]

  operations = [
    migrations.AddField(
      model_name="apikey",
      name="expires_at",
      field=models.DateTimeField(blank=True, null=True),
    ),
  ]
