# Clear metrics_dirty_at on jobs shorter than update_metrics' minimum runtime.
#
# update_metrics never lists a job with runtime below
# cache_utils.METRICS_MIN_RUNTIME_S, so a dirty stamp on one was never
# consumed; the ingest stamps now skip those jobs. The value is a literal
# here: a migration must not change when the app constant does.
# Bounded: the predicate hits the partial job_data_metrics_dirty_idx (stamped
# rows only; tens to hundreds of rows on production sites). No reverse: the
# stamps carried no work update_metrics would do.

from django.db import migrations


class Migration(migrations.Migration):
  dependencies = [
    ("machine", "0048_job_data_performance_sort_rank"),
  ]

  operations = [
    migrations.RunSQL(
      sql=(
        "UPDATE job_data SET metrics_dirty_at = NULL"
        " WHERE metrics_dirty_at IS NOT NULL"
        " AND runtime < 300"
      ),
      reverse_sql=migrations.RunSQL.noop,
    ),
  ]
