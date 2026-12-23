from django_q.tasks import async_task
from django.core.mail import get_connection, send_mail
from django.conf import settings
from datetime import timedelta
import logging
from django.utils import timezone

logger = logging.getLogger(__name__)

EMAIL_SIGNATURE = """Regards,
Nescube Technology Private Limited
SD-135, Jaipuria Sunrise Plaza Indirapuram, Ghaziabad - 201014 U.P. India
M: +91-9213093891 | +91-9213093892 | +91-120-4286333
Web: www.nescubeonline.com | Support Partner: www.nestechindia.com"""


def _open_smtp_connection(context_label):
    connection = get_connection(fail_silently=False)
    try:
        connection.open()
        return connection
    except Exception as e:
        logger.error(
            f"[{context_label}] Could not connect/authenticate to SMTP "
            f"({type(e).__name__}: {e}). Check EMAIL_HOST_USER and EMAIL_HOST_PASSWORD in .env."
        )
        return None


def _format_task_details(task):
    return (
        f"Task Name: {task.title}\n"
        f"Task Description: {task.description}\n"
        f"Client Name: {task.client_company or 'N/A'}\n"
        f"Client Email: {task.email}\n"
        f"Client Phone: {task.client_phone_number or 'N/A'}\n"
        f"Client Address: {task.client_address or 'N/A'}\n"
        f"Due Date: {task.submission_date}"
    )


def _send_assignment_email(task, connection=None):
    """Email the employee that a task was assigned to them - exactly once.

    The `assignment_email_sent` flag is claimed atomically together with the
    send: if SMTP fails the claim is rolled back, so the periodic scanner (or a
    queue retry) delivers it later. If it succeeds no second mail is ever sent.
    Returns True when a mail was sent by this call.
    """
    from django.db import transaction
    from .models import Task

    if not task.employee or not task.employee.email:
        logger.warning(f"Assignment email skipped for task {task.id}: no employee email")
        return False

    with transaction.atomic():
        claimed = Task.objects.filter(
            id=task.id, assignment_email_sent=False
        ).update(assignment_email_sent=True)
        if claimed != 1:
            return False  # already delivered (queue + scanner never double send)

        message = f"""Dear {task.employee.name},

You have been assigned a new task. Details are listed below:

{_format_task_details(task)}

Please ensure it is completed before the due date.

Thank you.

{EMAIL_SIGNATURE}
"""
        sent = send_mail(
            subject=f"NEW TASK ASSIGNED: {task.title}",
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[task.employee.email],
            fail_silently=False,
            connection=connection,
        )
        if not sent:
            raise RuntimeError(f"send_mail returned 0 for assignment of task {task.id}")
    logger.info(f"Assignment email sent for task {task.id} to {task.employee.email}")
    return True


def send_initial_email(task_id=None):
    """Sent immediately via thread / django-q2 queue when a new task is assigned."""
    from .models import Task

    if task_id is None:
        logger.error("Initial Email not sent: task_id is None")
        return

    try:
        task = Task.objects.select_related('employee').get(id=task_id)
        _send_assignment_email(task)
    except Exception as e:
        logger.error(f"Error sending initial email for task {task_id}: {e}")
        raise


def _run_initial_email_thread(task_id):
    from django.db import close_old_connections

    try:
        close_old_connections()
        send_initial_email(task_id)
    except Exception:
        # Logged in send_initial_email; queued job / scanner will retry cleanly.
        pass
    finally:
        close_old_connections()


def dispatch_initial_email_immediately(task_id):
    """Send the assignment email immediately (0s queue delay) in a non-blocking
    background thread while keeping django-q2 as a durable retry fallback.

    `_send_assignment_email` claims `assignment_email_sent` atomically, so the
    employee never receives duplicate assignment emails.
    """
    import sys
    import threading
    from django.db import transaction

    async_task(send_initial_email, task_id)
    if 'test' not in sys.argv:
        transaction.on_commit(
            lambda: threading.Thread(
                target=_run_initial_email_thread,
                args=(task_id,),
                daemon=True,
            ).start()
        )


def scan_and_send_reminders():
    """
    Periodic scanner (runs every minute via django-q2 schedule):
    1. Recurring interval reminders: sends the task message automatically at every
       `task.remind_every` duration again and again until the task is completed.
    2. Overdue task alerts: sends an overdue alert whenever `submission_date < today`
       and the task is not completed (throttled every 12 hours).
    Reuses a single SMTP connection and rolls back timestamps if SMTP delivery fails.
    """
    from django.db import models, transaction
    from .models import Task

    now = timezone.now()
    today = timezone.localdate()
    twelve_hours_ago = now - timedelta(hours=12)

    active_incomplete_q = models.Q(completed=False, employee__isnull=False) & (
        models.Q(employee_marked_completed=False) | models.Q(rework_date__isnull=False)
    )
    overdue_throttle_q = (
        models.Q(last_overdue_reminder__isnull=True) |
        models.Q(last_overdue_reminder__lt=twelve_hours_ago)
    )

    due_tasks = list(
        Task.objects.filter(active_incomplete_q, next_reminder_date__lte=now)
        .select_related('employee')
    )
    overdue_tasks = list(
        Task.objects.filter(active_incomplete_q, submission_date__lt=today)
        .filter(overdue_throttle_q)
        .select_related('employee')
    )

    # Safety net for the "you have been assigned" mail: if the immediate queued
    # mail failed or was lost (SMTP hiccup, worker restart), retry for 24 hours.
    pending_assignments = list(
        Task.objects.filter(
            assignment_email_sent=False,
            employee__isnull=False,
            employee__email__gt='',
            date_added__gte=now - timedelta(hours=24),
            date_added__lte=now - timedelta(seconds=20),
        ).select_related('employee')
    )

    if not due_tasks and not overdue_tasks and not pending_assignments:
        return

    connection = _open_smtp_connection("scan_and_send_reminders")
    if connection is None:
        return
    try:
        # 0. Assignment mails that did not go out yet
        for task in pending_assignments:
            try:
                _send_assignment_email(task, connection=connection)
            except Exception as e:
                logger.error(f"Assignment email failed for task {task.id} (will retry): {e}")

        # 1. Recurring interval reminders (every `remind_every` until completed)
        for task in due_tasks:
            try:
                with transaction.atomic():
                    updated = Task.objects.filter(
                        id=task.id,
                        completed=False,
                        next_reminder_date=task.next_reminder_date,
                    ).update(next_reminder_date=now + task.remind_every)
                    if updated == 1:
                        message = f"""Dear {task.employee.name},

This is an automated reminder for your pending task:

{_format_task_details(task)}

Please complete this task at your earliest convenience. These reminders will continue at the scheduled interval until the task is completed.

{EMAIL_SIGNATURE}
"""
                        sent = send_mail(
                            subject=f"Task Reminder: {task.title}",
                            message=message,
                            from_email=settings.DEFAULT_FROM_EMAIL,
                            recipient_list=[task.employee.email],
                            fail_silently=False,
                            connection=connection,
                        )
                        if not sent:
                            raise RuntimeError(f"send_mail returned 0 for task {task.id}")
                        logger.info(f"Recurring reminder sent for task {task.id}")
            except Exception as e:
                logger.error(f"Reminder failed for task {task.id} (rolled back): {e}")

        # 2. Overdue task alerts
        for task in overdue_tasks:
            try:
                with transaction.atomic():
                    updated = (
                        Task.objects.filter(id=task.id, completed=False)
                        .filter(overdue_throttle_q)
                        .update(last_overdue_reminder=now)
                    )
                    if updated == 1:
                        message = f"""Dear {task.employee.name},

URGENT: The following task assigned to you is OVERDUE (Deadline was {task.submission_date}):

{_format_task_details(task)}

Please complete this task immediately or update your overdue reason on the portal.

{EMAIL_SIGNATURE}
"""
                        sent = send_mail(
                            subject=f"OVERDUE: {task.title}",
                            message=message,
                            from_email=settings.DEFAULT_FROM_EMAIL,
                            recipient_list=[task.employee.email],
                            fail_silently=False,
                            connection=connection,
                        )
                        if not sent:
                            raise RuntimeError(f"send_mail returned 0 for overdue task {task.id}")
                        logger.info(f"Overdue reminder sent for task {task.id}")
            except Exception as e:
                logger.error(f"Overdue reminder failed for task {task.id} (rolled back): {e}")
    finally:
        connection.close()


SUBSCRIPTION_REMINDER_DAYS = {
    '1 Day': 1,
    '1_day': 1,
    '1 Week': 7,
    '1_week': 7,
    '1 Month': 30,
    '1_month': 30,
}


def send_subscription_confirmation_email(subscription_id, email=None):
    from .models import Subscription
    try:
        subscription = Subscription.objects.get(id=subscription_id)
        send_mail(
            'Subscription Confirmation',
            f"""Dear {subscription.customer_name},

Thank you for subscribing to our {subscription.subscription_type} service.
Your subscription details are as follows:

Subscription Type: {subscription.subscription_type}
Description: {subscription.description}
Start Date: {subscription.start_date.strftime('%Y-%m-%d')}
End Date: {subscription.end_date.strftime('%Y-%m-%d')}

We will send you a reminder {subscription.get_ending_reminder_display()} before your subscription ends.

{EMAIL_SIGNATURE}
""",
            settings.DEFAULT_FROM_EMAIL,
            [email if email is not None else subscription.customer_email],
            fail_silently=False,
        )
        logger.info(f"Subscription confirmation email sent for subscription {subscription_id}")
        if email is None:
            send_subscription_confirmation_email(subscription_id, email='kk.dwivedi@nescubeonline.com')
    except Exception as e:
        logger.error(f"Error sending subscription confirmation email for subscription {subscription_id}: {e}")
        raise


def _build_subscription_reminder_body(subscription):
    return f"""Dear {subscription.customer_name},

We hope you're doing well.

This is a friendly reminder ({subscription.get_ending_reminder_display()} before expiry) that your {subscription.subscription_type} subscription is set to expire on {timezone.localtime(subscription.end_date).strftime('%Y-%m-%d')}.
To ensure uninterrupted access to our services, we encourage you to renew it before the expiration date.

Looking forward to continuing to serve you.

{EMAIL_SIGNATURE}
"""


def send_subscription_reminder_email(subscription_id, email=None, connection=None):
    from .models import Subscription
    subscription = Subscription.objects.get(id=subscription_id)
    recipients = [email] if email is not None else [subscription.customer_email, 'kk.dwivedi@nescubeonline.com']
    sent = send_mail(
        subject='Subscription Ending Soon',
        message=_build_subscription_reminder_body(subscription),
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=recipients,
        fail_silently=False,
        connection=connection,
    )
    if not sent:
        raise RuntimeError(f"send_mail returned 0 for subscription reminder {subscription_id}")
    if email is None:
        Subscription.objects.filter(id=subscription_id).update(reminder_sent=True)
    logger.info(f"Subscription reminder email sent for subscription {subscription_id}")


def check_subscription_reminders():
    """
    Checks active subscriptions and sends the pre-expiry notification email
    according to each subscription's selected `ending_reminder`
    ('1 Day' = 1 day before, '1 Week' = 7 days before, '1 Month' = 30 days before).
    """
    from django.db import transaction
    from .models import Subscription

    now = timezone.now()
    today_local = timezone.localdate()

    candidates = list(
        Subscription.objects.filter(end_date__gt=now, reminder_sent=False)
    )
    due_subscriptions = []
    for sub in candidates:
        days_before = SUBSCRIPTION_REMINDER_DAYS.get(sub.ending_reminder, 1)
        end_local_date = timezone.localtime(sub.end_date).date()
        notify_on_date = end_local_date - timedelta(days=days_before)
        notify_at_dt = sub.end_date - timedelta(days=days_before)
        if today_local >= notify_on_date or now >= notify_at_dt:
            due_subscriptions.append(sub)

    if not due_subscriptions:
        return

    connection = _open_smtp_connection("check_subscription_reminders")
    if connection is None:
        return
    try:
        for sub in due_subscriptions:
            try:
                with transaction.atomic():
                    claimed = Subscription.objects.filter(
                        id=sub.id,
                        reminder_sent=False,
                    ).update(reminder_sent=True)
                    if claimed == 1:
                        send_subscription_reminder_email(sub.id, connection=connection)
            except Exception as e:
                logger.error(f"Subscription reminder failed for {sub.id} (rolled back): {e}")
    finally:
        connection.close()


def send_subscription_ended_email(subscription_id, connection=None):
    from .models import Subscription
    subscription = Subscription.objects.get(id=subscription_id)
    sent = send_mail(
        subject='Subscription Ended',
        message=f"""Dear {subscription.customer_name},

We hope you're doing well.

We wanted to inform you that your {subscription.subscription_type} subscription ended on {timezone.localtime(subscription.end_date).strftime('%Y-%m-%d')}.
To continue enjoying uninterrupted access to our services, we invite you to renew your subscription at your earliest convenience.

{EMAIL_SIGNATURE}
""",
        from_email=settings.DEFAULT_FROM_EMAIL,
        recipient_list=[subscription.customer_email, 'kk.dwivedi@nescubeonline.com'],
        fail_silently=False,
        connection=connection,
    )
    if not sent:
        raise RuntimeError(f"send_mail returned 0 for ended subscription {subscription_id}")
    Subscription.objects.filter(id=subscription_id).update(end_notification_sent=True)
    logger.info(f"Subscription ended email sent for subscription {subscription_id}")


def check_ended_subscriptions():
    from django.db import transaction
    from .models import Subscription, SubmissionToken

    now = timezone.now()
    # Housekeeping: idempotency keys are only needed for a few minutes.
    SubmissionToken.objects.filter(created_at__lt=now - timedelta(days=7)).delete()
    ended_subscriptions = list(
        Subscription.objects.filter(end_date__lte=now, end_notification_sent=False)
    )
    if not ended_subscriptions:
        return

    connection = _open_smtp_connection("check_ended_subscriptions")
    if connection is None:
        return
    try:
        for sub in ended_subscriptions:
            try:
                with transaction.atomic():
                    claimed = Subscription.objects.filter(
                        id=sub.id,
                        end_notification_sent=False,
                    ).update(end_notification_sent=True)
                    if claimed == 1:
                        send_subscription_ended_email(sub.id, connection=connection)
            except Exception as e:
                logger.error(f"Ended subscription mail failed for {sub.id} (rolled back): {e}")
    finally:
        connection.close()


def send_account_credentials_email(
    *, email, name, temp_password, company, role_label="Employee", login_url=""
):
    """Send newly generated login credentials to an Employee, Coordinator, or Company Admin."""
    portal_line = f"Login Portal: {login_url}\n" if login_url else ""
    message = f"""Dear {name},

An account has been created for you on MITR ({role_label} — {company}).

Here are your login credentials:
{portal_line}Email: {email}
Temporary Password: {temp_password}

For your security, you will be asked to change this temporary password immediately when you sign in for the first time.

{EMAIL_SIGNATURE}
"""
    try:
        send_mail(
            subject=f"Your MITR Login Credentials ({company})",
            message=message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            fail_silently=False,
        )
        logger.info("Credentials email sent to %s (%s)", email, role_label)
    except Exception as e:
        logger.error("Error sending credentials email to %s: %s", email, e)


def dispatch_credentials_email_immediately(
    *, email, name, temp_password, company, role_label="Employee", login_url=""
):
    """Deliver temporary credentials immediately without storing plaintext passwords in the DB queue."""
    import sys
    import threading
    from django.db import close_old_connections, transaction

    kwargs = {
        "email": email,
        "name": name,
        "temp_password": temp_password,
        "company": company,
        "role_label": role_label,
        "login_url": login_url,
    }
    if "test" in sys.argv:
        send_account_credentials_email(**kwargs)
        return

    def _runner():
        try:
            close_old_connections()
            send_account_credentials_email(**kwargs)
        finally:
            close_old_connections()

    transaction.on_commit(lambda: threading.Thread(target=_runner, daemon=True).start())
