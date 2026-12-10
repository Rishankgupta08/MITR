from django.core.management.base import BaseCommand
from django.utils import timezone
from django_q.models import Schedule


class Command(BaseCommand):
    help = 'Create or update django-q2 Schedule entries for MITR background tasks.'

    def handle(self, *args, **options):
        now = timezone.localtime(timezone.now())

        schedules = [
            {
                'name': 'scan_and_send_reminders',
                'func': 'MITR_app.tasks.scan_and_send_reminders',
                'schedule_type': Schedule.MINUTES,
                'minutes': 1,
                'repeats': -1,
                'next_run': now,
            },
            {
                'name': 'check_subscription_reminders',
                'func': 'MITR_app.tasks.check_subscription_reminders',
                'schedule_type': Schedule.MINUTES,
                'minutes': 5,
                'repeats': -1,
                'next_run': now,
            },
            {
                'name': 'check_ended_subscriptions',
                'func': 'MITR_app.tasks.check_ended_subscriptions',
                'schedule_type': Schedule.MINUTES,
                'minutes': 15,
                'repeats': -1,
                'next_run': now,
            },
        ]

        for spec in schedules:
            obj, created = Schedule.objects.update_or_create(
                name=spec['name'],
                defaults={k: v for k, v in spec.items() if k != 'name'},
            )
            action = 'Created' if created else 'Updated'
            self.stdout.write(
                self.style.SUCCESS(f"{action} schedule: {obj.name}")
            )

        deleted = Schedule.objects.filter(name__startswith='reminder_task_').delete()
        self.stdout.write(f"Deleted {deleted[0]} old per-task schedules")
        deleted = Schedule.objects.filter(name='check_overdue_tasks').delete()
        self.stdout.write(f"Deleted {deleted[0]} obsolete check_overdue_tasks schedule")
