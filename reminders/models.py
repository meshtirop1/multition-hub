from django.db import models


class ReminderLog(models.Model):
    """
    One row per reminder ever sent. The unique ``key`` encodes the object and the reminder stage
    (e.g. ``review-due:<id>:overdue-1``), so the daily job is safe to run any number of times.
    """

    key = models.CharField(max_length=200, unique=True)
    kind = models.CharField(max_length=64, db_index=True)
    recipient_email = models.EmailField(blank=True)
    sent_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ['-sent_at']

    def __str__(self):
        return f'{self.kind} -> {self.recipient_email} ({self.sent_at:%Y-%m-%d})'
