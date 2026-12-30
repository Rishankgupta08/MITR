from django.contrib.auth.models import AbstractUser
from django.db import models
from django.conf import settings
from datetime import timedelta, datetime
from django.core.mail import send_mail
from django.utils import timezone
import logging
import subprocess

logger = logging.getLogger(__name__)


settings.AUTH_USER_MODEL


class CustomUser(AbstractUser):
    company = models.CharField(max_length=100, blank=True, default='')
    email = models.EmailField(unique=True)
    # `is_superuser=True` (with `is_superadmin=False`) represents a Company Admin
    # scoped strictly to `self.company`. `is_superadmin=True` is the Platform
    # Boss who belongs to NO company (`company=''`) and oversees all tenants.
    is_superuser = models.BooleanField(default=False)
    is_superadmin = models.BooleanField(default=False)
    must_change_password = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        if self.is_superadmin:
            self.is_superuser = True
            self.company = ''
        super().save(*args, **kwargs)


    def __str__(self):
        return self.username  # You can choose any field as a string representation
    
    def is_employee(self):
        return hasattr(self, 'employee')


class Task(models.Model):
    REMIND_CHOICES = (
        ('', '---------'),
        (timedelta(hours=1), '1 Hour'),
        (timedelta(hours=2), '2 Hours'),
        (timedelta(hours=3), '3 Hours'),
        (timedelta(hours=4), '4 Hours'),
        (timedelta(hours=5), '5 Hours'),
        (timedelta(hours=6), '6 Hours'),
        (timedelta(hours=12), '12 Hours'),
        (timedelta(days=1), '1 Day'),
        (timedelta(days=2), '2 Days'),
        (timedelta(days=3), '3 Days'),
        (timedelta(days=7), '1 Week'),
        (timedelta(weeks=2), '2 Weeks'),
        (timedelta(weeks=3), '3 Weeks'),
        (timedelta(weeks=4), '1 Month'),
    )
    task_id = models.CharField(
        max_length=50,
        unique=True,
        editable=False,  # Prevent manual editing in forms/admin
        default=None,
        null=True,  # Allow null initially for pre-save generation
        blank=True
    )
    title = models.CharField(max_length=100)
    description = models.TextField()
    email = models.EmailField()
    employee = models.ForeignKey('Employee', on_delete=models.CASCADE, null=True, blank=True)
    remind_every = models.DurationField()
    submission_date = models.DateField(default=timezone.now)
    date_added = models.DateTimeField(default=timezone.now)
    completed = models.BooleanField(default=False)
    client_company = models.CharField(max_length=100,null=True)
    client_phone_number = models.CharField(max_length=15)
    client_address = models.TextField(blank=True, default="")
    employee_marked_completed = models.BooleanField(default=False)
    next_reminder_date = models.DateTimeField(default=timezone.now)
    completed_date = models.DateTimeField(null=True, blank=True)
    overdue_reason = models.CharField(max_length=5000, null=True, default="")
    completed_by = models.ForeignKey(CustomUser, null=True, blank=True, on_delete=models.SET_NULL, related_name='completed_tasks')
    completed_at = models.DateTimeField(null=True, blank=True)
    rework_by = models.ForeignKey(CustomUser, null=True, blank=True, on_delete=models.SET_NULL, related_name='reworked_tasks')
    rework_date = models.DateTimeField(null=True, blank=True)
    last_overdue_reminder = models.DateTimeField(null=True, blank=True)
    # Outbox flag: True once the "you have been assigned" email was delivered.
    assignment_email_sent = models.BooleanField(default=False, db_index=True)

    def save(self, *args, **kwargs):
        if self._state.adding:
            # First reminder is due one interval after creation
            # (the initial "new task" email is sent separately).
            self.next_reminder_date = (self.date_added or timezone.now()) + self.remind_every
        if self.completed and not self.completed_date:
            self.completed_date = timezone.now()

        super().save(*args, **kwargs)
        # No scheduling here: scan_and_send_reminders() handles all reminders.

    def complete_task(self, user):
        self.completed = True
        self.completed_by = user
        self.completed_at = timezone.now()
        self.save()

    def __str__(self):
        return self.title

    
    def send_task_email(self):
        subject = self.title
        message = f"""
        Task Title: {self.title}
        Description: {self.description}
        Submission Date: {self.submission_date}
        """
        send_mail(
            subject,
            message,
            settings.DEFAULT_FROM_EMAIL,
            [self.employee.email],
            fail_silently=False,
        )

class Employee(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, null=True, blank=True)
    name = models.CharField(max_length=100)
    email = models.EmailField(unique=True)
    phone_number = models.CharField(max_length=15)
    company = models.CharField(max_length=100, default='TO_BE_ASSIGNED')
    coordinator = models.BooleanField(default=False)
    address = models.TextField(blank=True, default='')

    def __str__(self):
        return self.name

class Subscription(models.Model):
    SUBSCRIPTION_TYPES = [
        ('amazon_prime', 'Amazon Prime'),
        ('netflix', 'Netflix'),
        ('disney_hotstar', 'Disney+ Hotstar'),
    ]
    
    REMINDER_CHOICES = [
        ('1 Day', '1 Day'),
        ('1 Week', '1 Week'),
        ('1 Month', '1 Month'),
    ]
    
    subscription_type = models.CharField(max_length=50)
    description = models.TextField()
    ending_reminder = models.CharField(max_length=20, choices=REMINDER_CHOICES)
    customer_name = models.CharField(max_length=100)
    customer_email = models.EmailField()
    customer_phone = models.CharField(max_length=15)
    start_date = models.DateTimeField(auto_now_add=True)
    end_date = models.DateTimeField()
    company = models.CharField(
        max_length=100,
        default='',
        db_index=True,  # faster filtering
    )
    reminder_sent = models.BooleanField(default=False)
    end_notification_sent = models.BooleanField(default=False)
    
    def __str__(self):
        return f"{self.customer_name} - {self.subscription_type}"
    
    def save(self, *args, **kwargs):
        if not self.pk and not self.end_date:  # Only on creation and if end_date not set
            self.end_date = timezone.now() + timedelta(days=30)  # Default to 30 days if no end_date provided
        super().save(*args, **kwargs)
        
    @property
    def status(self):
        now = timezone.now()
        if self.end_date >= now:
            return 'Active'
        else:
            return 'Expired'

class TaskComment(models.Model):
    task = models.ForeignKey(
        Task,
        on_delete=models.CASCADE,
        related_name='comments',
    )
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='task_comments',
    )
    author_name = models.CharField(max_length=150, blank=True, default='')
    author_role = models.CharField(max_length=30, blank=True, default='Employee')
    message = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        return f"{self.author_name or self.author} on {self.task}: {self.message[:30]}"

class Notification(models.Model):
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='notifications',
    )
    sender_name = models.CharField(max_length=150, blank=True, default='')
    sender_role = models.CharField(max_length=30, blank=True, default='')
    task = models.ForeignKey(
        Task,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='notifications',
    )
    title = models.CharField(max_length=200)
    message = models.TextField()
    link = models.CharField(max_length=255, blank=True, default='')
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f"To {self.recipient} - {self.title} ({'read' if self.is_read else 'unread'})"


class SubmissionToken(models.Model):
    """One-time key rendered into each POST form (idempotency).

    The unique key guarantees that a double click / double submit / replayed
    request is processed only once.
    """
    key = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='+',
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    def __str__(self):
        return self.key



class DirectMessage(models.Model):
    """Encrypted 1-to-1 RBAC-isolated direct chat message."""

    sender = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='sent_direct_messages',
    )
    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='received_direct_messages',
    )
    ciphertext = models.TextField()
    is_read = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ['created_at']
        indexes = [
            models.Index(fields=['recipient', 'is_read']),
            models.Index(fields=['sender', 'recipient', 'created_at']),
        ]

    def __str__(self):
        return f"Encrypted message #{self.pk} ({self.sender_id} -> {self.recipient_id})"
