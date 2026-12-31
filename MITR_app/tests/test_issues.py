import json
from datetime import date, timedelta
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.utils import timezone
from MITR_app.models import Employee, Task, Subscription, TaskComment, Notification

User = get_user_model()

class BaseTestCase(TestCase):
    def setUp(self):
        self.client = Client()

        # Admin
        self.admin = User.objects.create_superuser(
            username='admin_t', email='admin@test.com',
            password='Admin@1234#', company='CompanyA'
        )

        # Coordinator
        self.coord_user = User.objects.create_user(
            username='coord_t', email='coord@test.com',
            password='Coord@1234#', company='CompanyA',
            is_superuser=False
        )
        self.coord_emp = Employee.objects.create(
            user=self.coord_user, name='Test Coordinator',
            email='coord@test.com', company='CompanyA',
            coordinator=True, phone_number='9000000001'
        )

        # Employee CompanyA
        self.emp_user = User.objects.create_user(
            username='emp_t', email='emp@test.com',
            password='Emp@1234#', company='CompanyA',
            is_superuser=False
        )
        self.employee = Employee.objects.create(
            user=self.emp_user, name='Test Employee',
            email='emp@test.com', company='CompanyA',
            coordinator=False, phone_number='9000000002'
        )

        # Employee CompanyB (different tenant)
        self.other_user = User.objects.create_user(
            username='other_t', email='other@test.com',
            password='Other@1234#', company='CompanyB',
            is_superuser=False
        )
        self.other_emp = Employee.objects.create(
            user=self.other_user, name='Other Employee',
            email='other@test.com', company='CompanyB',
            coordinator=False, phone_number='9000000003'
        )

        # Task CompanyA
        self.task_a = Task.objects.create(
            title='Task Alpha CompanyA',
            description='Test task A',
            email='client@a.com',
            employee=self.employee,
            remind_every=timedelta(hours=1),
            submission_date=date.today() + timedelta(days=7),
            client_company='Client A',
            client_phone_number='9000000004'
        )

        # Task CompanyB
        self.task_b = Task.objects.create(
            title='Task Beta CompanyB',
            description='Test task B',
            email='client@b.com',
            employee=self.other_emp,
            remind_every=timedelta(hours=1),
            submission_date=date.today() + timedelta(days=7),
            client_company='Client B',
            client_phone_number='9000000005'
        )

        # Subscription CompanyA
        self.sub_a = Subscription.objects.create(
            subscription_type='netflix',
            description='CompanyA Netflix',
            ending_reminder='1_week',
            customer_name='Customer Alpha',
            customer_email='alpha@a.com',
            customer_phone='9000000006',
            end_date=timezone.now() + timedelta(days=30),
            company='CompanyA'
        )

        # Subscription CompanyB
        self.sub_b = Subscription.objects.create(
            subscription_type='amazon_prime',
            description='CompanyB Prime',
            ending_reminder='1_week',
            customer_name='Customer Beta',
            customer_email='beta@b.com',
            customer_phone='9000000007',
            end_date=timezone.now() + timedelta(days=30),
            company='CompanyB'
        )


# Issue #1 — Report Download Security
class TestIssue1ReportSecurity(BaseTestCase):

    def test_download_requires_login(self):
        """ISSUE #1: Anonymous cannot download report"""
        r = self.client.get(reverse('download_summary_report'))
        self.assertNotEqual(r.status_code, 200,
            'FAIL #1: Anonymous can download report!')

    def test_download_filters_by_company(self):
        """ISSUE #1: Download must not expose other company data"""
        self.client.login(username='coord@test.com',
                          password='Coord@1234#')
        r = self.client.get(reverse('download_summary_report'))
        content = r.content.decode('utf-8', errors='ignore')
        self.assertNotIn('Task Beta CompanyB', content,
            'FAIL #1: CompanyB task in CompanyA download!')

    def test_summary_report_requires_login(self):
        """ISSUE #1: Summary report needs login"""
        r = self.client.get(reverse('summary_report'))
        self.assertNotEqual(r.status_code, 200,
            'FAIL #1: Summary report accessible without login!')


# Issue #2 — update_coordinator CSRF + Auth
class TestIssue2CoordinatorUpdate(BaseTestCase):

    def test_anonymous_cannot_update_coordinator(self):
        """ISSUE #2: Anonymous cannot change coordinator"""
        r = self.client.post(
            reverse('update_coordinator', args=[self.employee.id]),
            data=json.dumps({'coordinator': True}),
            content_type='application/json'
        )
        self.employee.refresh_from_db()
        self.assertFalse(self.employee.coordinator,
            'FAIL #2: Anonymous promoted employee to coordinator!')

    def test_employee_cannot_update_coordinator(self):
        """ISSUE #2: Regular employee cannot promote anyone"""
        self.client.login(username='emp@test.com',
                          password='Emp@1234#')
        self.client.post(
            reverse('update_coordinator', args=[self.employee.id]),
            data=json.dumps({'coordinator': True}),
            content_type='application/json',
            HTTP_X_CSRFTOKEN='dummy'
        )
        self.employee.refresh_from_db()
        self.assertFalse(self.employee.coordinator,
            'FAIL #2: Employee promoted themselves to coordinator!')


# Issue #3 — Subscription Tenant Isolation
class TestIssue3SubscriptionIsolation(BaseTestCase):

    def test_subscription_has_company_field(self):
        """ISSUE #3: Subscription model must have company field"""
        self.assertTrue(hasattr(Subscription, 'company'),
            'FAIL #3: Subscription has no company field!')

    def test_coordinator_sees_only_own_company(self):
        """ISSUE #3: Coordinator sees only their company subscriptions"""
        self.client.login(username='coord@test.com',
                          password='Coord@1234#')
        r = self.client.get(reverse('subscriptions'))
        self.assertEqual(r.status_code, 200)
        content = r.content.decode()
        self.assertNotIn('Customer Beta', content,
            'FAIL #3: CompanyB subscription visible to CompanyA!')
        self.assertIn('Customer Alpha', content,
            'FAIL #3: CompanyA subscription not visible!')

    def test_new_subscription_gets_company(self):
        """ISSUE #3: New subscription auto-assigns company"""
        self.client.login(username='coord@test.com',
                          password='Coord@1234#')
        self.client.post(reverse('add_subscription'), {
            'subscription_type': 'netflix',
            'description': 'Test new sub',
            'ending_reminder': '1_week',
            'customer_name': 'New Cust',
            'customer_email': 'newcust@test.com',
            'customer_phone': '9000000099',
            'end_date': (timezone.now() + timedelta(days=30))
                         .strftime('%Y-%m-%dT%H:%M'),
        })
        sub = Subscription.objects.filter(
            customer_email='newcust@test.com'
        ).first()
        self.assertIsNotNone(sub, 'FAIL #3: Subscription not created!')
        self.assertEqual(sub.company, 'CompanyA',
            f'FAIL #3: company={sub.company}, expected CompanyA!')


# Issue #8 — datetime.now() default bug
class TestIssue8DateDefault(BaseTestCase):

    def test_submission_date_default_callable(self):
        """ISSUE #8: submission_date default must be callable"""
        field = Task._meta.get_field('submission_date')
        self.assertTrue(callable(field.default),
            'FAIL #8: default=datetime.now() — evaluated once at startup!')


# Issue #9 — DB Level Filtering
class TestIssue9DBFiltering(BaseTestCase):

    def test_summary_excludes_other_company(self):
        """ISSUE #9: Summary report must not show other company tasks"""
        self.client.login(username='coord@test.com',
                          password='Coord@1234#')
        r = self.client.get(reverse('summary_report'), {
            'date': date.today().strftime('%Y-%m-%d'),
            'filter': 'monthly'
        })
        content = r.content.decode()
        self.assertNotIn('Task Beta CompanyB', content,
            'FAIL #9: CompanyB task in CompanyA summary report!')

    def test_get_filtered_tasks_helper_exists(self):
        """ISSUE #9: get_filtered_tasks helper must exist"""
        from MITR_app import views
        self.assertTrue(hasattr(views, 'get_filtered_tasks'),
            'FAIL #9: get_filtered_tasks not in views.py!')

    def test_tasks_ordered_newest_first(self):
        """ISSUE #9: Tasks must be ordered by date_added desc"""
        from MITR_app import views
        if not hasattr(views, 'get_filtered_tasks'):
            self.skipTest('get_filtered_tasks not implemented yet')
        tasks = list(views.get_filtered_tasks('CompanyA'))
        dates = [t.date_added for t in tasks]
        self.assertEqual(dates, sorted(dates, reverse=True),
            'FAIL #9: Tasks not ordered newest first!')


# Issue #10 — Matplotlib Disk Writes
class TestIssue10Charts(BaseTestCase):

    def test_progress_page_no_png_written(self):
        """ISSUE #10: Employee progress must not write PNG to disk"""
        from pathlib import Path
        self.client.login(username='admin@test.com',
                          password='Admin@1234#')
        media_dir = Path('media/progress')
        before = set(media_dir.glob('*.png')) if media_dir.exists() else set()
        self.client.get(
            reverse('employee_progress', args=[self.employee.id])
        )
        after = set(media_dir.glob('*.png')) if media_dir.exists() else set()
        new_files = after - before
        self.assertEqual(len(new_files), 0,
            f'FAIL #10: PNG written to disk: {new_files}')

    def test_progress_context_has_counts(self):
        """ISSUE #10: Context must have total/completed/overdue/pending"""
        self.client.login(username='admin@test.com',
                          password='Admin@1234#')
        r = self.client.get(
            reverse('employee_progress', args=[self.employee.id])
        )
        self.assertEqual(r.status_code, 200)
        for key in ['total', 'completed', 'overdue', 'pending']:
            self.assertIn(key, r.context,
                f'FAIL #10: "{key}" missing from template context!')


# RBAC Tests
class TestRBAC(BaseTestCase):

    def test_employee_sees_only_own_tasks(self):
        """RBAC: Employee sees only their own tasks"""
        self.client.login(username='emp@test.com',
                          password='Emp@1234#')
        r = self.client.get(reverse('dashboard'))
        self.assertEqual(r.status_code, 200)
        for task in r.context.get('tasks', []):
            self.assertEqual(task.employee, self.employee,
                f'FAIL RBAC: Employee sees task of {task.employee}!')

    def test_employee_blocked_from_employee_list(self):
        """RBAC: Employee cannot access employee management"""
        self.client.login(username='emp@test.com',
                          password='Emp@1234#')
        r = self.client.get(reverse('employee_list'))
        self.assertNotEqual(r.status_code, 200,
            'FAIL RBAC: Employee can access Employee Management!')

    def test_employee_blocked_from_summary_report(self):
        """RBAC: Employee cannot access summary report"""
        self.client.login(username='emp@test.com',
                          password='Emp@1234#')
        r = self.client.get(reverse('summary_report'))
        self.assertNotEqual(r.status_code, 200,
            'FAIL RBAC: Employee can access Summary Report!')

    def test_employee_blocked_from_subscriptions(self):
        """RBAC: Employee cannot access subscriptions"""
        self.client.login(username='emp@test.com',
                          password='Emp@1234#')
        r = self.client.get(reverse('subscriptions'))
        self.assertNotEqual(r.status_code, 200,
            'FAIL RBAC: Employee can access Subscriptions!')

    def test_coordinator_cannot_add_employee(self):
        """RBAC: Coordinator cannot add employees"""
        self.client.login(username='coord@test.com',
                          password='Coord@1234#')
        r = self.client.get(reverse('add_employee'))
        self.assertNotEqual(r.status_code, 200,
            'FAIL RBAC: Coordinator can access Add Employee!')

    def test_admin_full_access(self):
        """RBAC: Admin can access everything"""
        self.client.login(username='admin@test.com',
                          password='Admin@1234#')
        pages = ['dashboard', 'employee_list',
                 'summary_report', 'subscriptions']
        for page in pages:
            r = self.client.get(reverse(page))
            self.assertEqual(r.status_code, 200,
                f'FAIL RBAC: Admin blocked from {page}!')



# Client Address & Task Query Comments Tests
class TestClientAddressAndTaskComments(BaseTestCase):

    def test_client_address_field_order_and_creation(self):
        """New Task section renders client_address below client_phone_number and saves it"""
        self.client.login(username='coord@test.com', password='Coord@1234#')
        r = self.client.get(reverse('dashboard'))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        phone_pos = html.find('name="client_phone_number"')
        addr_pos = html.find('name="client_address"')
        emp_pos = html.find('name="employee"')
        self.assertGreater(phone_pos, 0)
        self.assertGreater(addr_pos, phone_pos,
            'client_address must appear below client_phone_number!')
        self.assertGreater(emp_pos, addr_pos,
            'client_address must appear above employee select!')

        post_resp = self.client.post(reverse('dashboard'), {
            'taskForm': 'Submit',
            'title': 'Address Verification Task',
            'description': 'Onsite router setup',
            'email': 'siteclient@a.com',
            'client_company': 'Site Client Pvt Ltd',
            'client_phone_number': '9876543210',
            'client_address': 'SD-135, Indirapuram, Ghaziabad - 201014',
            'employee': self.employee.id,
            'remind_every': str(timedelta(hours=2)),
            'submission_date': (date.today() + timedelta(days=3)).strftime('%Y-%m-%d'),
        })
        self.assertEqual(post_resp.status_code, 302)
        created = Task.objects.get(title='Address Verification Task')
        self.assertEqual(
            created.client_address,
            'SD-135, Indirapuram, Ghaziabad - 201014'
        )

        # Employee sees Client Address on Task Details
        self.client.login(username='emp@test.com', password='Emp@1234#')
        detail_resp = self.client.get(reverse('task_view', args=[created.id]))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertIn('SD-135, Indirapuram, Ghaziabad - 201014', detail_resp.content.decode())

    def test_employee_can_post_query_and_coordinator_can_reply(self):
        """Employee can send query comments linked to their task and Coordinator can reply"""
        self.client.login(username='emp@test.com', password='Emp@1234#')
        r1 = self.client.post(reverse('task_view', args=[self.task_a.id]), {
            'add_comment': 'true',
            'comment_message': 'Need clarification on client port config.',
        })
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(TaskComment.objects.filter(task=self.task_a).count(), 1)
        c1 = TaskComment.objects.get(task=self.task_a)
        self.assertEqual(c1.author_role, 'Employee')
        self.assertEqual(c1.author_name, 'Test Employee')

        # Coordinator sees query and replies
        self.client.login(username='coord@test.com', password='Coord@1234#')
        r2 = self.client.post(reverse('task_view', args=[self.task_a.id]), {
            'add_comment': 'true',
            'comment_message': 'Use port 8443 as confirmed by client.',
        })
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(TaskComment.objects.filter(task=self.task_a).count(), 2)

        # Employee sees both messages on task detail page, while task_b has 0 comments
        self.client.login(username='emp@test.com', password='Emp@1234#')
        detail_html = self.client.get(reverse('task_view', args=[self.task_a.id])).content.decode()
        self.assertIn('Need clarification on client port config.', detail_html)
        self.assertIn('Use port 8443 as confirmed by client.', detail_html)
        self.assertEqual(TaskComment.objects.filter(task=self.task_b).count(), 0)

    def test_other_company_cannot_comment_on_task(self):
        """Cross-tenant user cannot post comments on another company's task"""
        self.client.login(username='other@test.com', password='Other@1234#')
        r = self.client.post(reverse('task_view', args=[self.task_a.id]), {
            'add_comment': 'true',
            'comment_message': 'Unauthorized cross-company comment',
        })
        self.assertNotEqual(r.status_code, 200)
        self.assertEqual(TaskComment.objects.filter(task=self.task_a).count(), 0)



# Password Visibility Toggle & Mail Scheduling Reliability Tests
class TestPasswordToggleAndMailScheduler(BaseTestCase):

    def test_login_and_register_have_password_visibility_toggle(self):
        """Login form renders show/hide password toggle and self-registration is removed"""
        r = self.client.get(reverse('login_register'))
        self.assertEqual(r.status_code, 200)
        html = r.content.decode()
        self.assertIn("toggle('login-password'", html)
        self.assertIn('aria-label="Show password"', html)
        self.assertNotIn('name="register"', html)

    def test_scanner_sends_due_reminder_and_rolls_back_on_smtp_error(self):
        """scan_and_send_reminders advances next_reminder_date on success and rolls back on failure"""
        from unittest.mock import patch
        from django.core import mail
        from MITR_app.tasks import scan_and_send_reminders

        due_time = timezone.now() - timedelta(minutes=5)
        Task.objects.filter(id=self.task_a.id).update(next_reminder_date=due_time)

        # 1. Simulate send_mail raising an SMTP error -> next_reminder_date must NOT advance
        with patch('MITR_app.tasks.send_mail', side_effect=RuntimeError('SMTP auth failed')):
            scan_and_send_reminders()
        self.task_a.refresh_from_db()
        self.assertEqual(
            self.task_a.next_reminder_date,
            due_time,
            'next_reminder_date must roll back when send_mail fails!'
        )

        # 2. Normal delivery -> sends 1 email and advances next_reminder_date
        mail.outbox.clear()
        scan_and_send_reminders()
        self.assertEqual(len(mail.outbox), 1)
        self.task_a.refresh_from_db()
        self.assertGreater(self.task_a.next_reminder_date, timezone.now())


    def test_all_four_mail_flows_end_to_end(self):
        """
        Verifies:
        1. Assignment mail when task is assigned
        2. Automatic recurring reminder mail again and again at selected duration until completed
        3. Overdue mail when task is past submission_date
        4. Subscription pre-expiry mail according to selected ending_reminder ('1 Day'/'1 Week'/'1 Month')
        """
        from django.core import mail
        from MITR_app.tasks import (
            send_initial_email,
            scan_and_send_reminders,
            check_subscription_reminders,
        )

        # 1. Task Assignment Mail
        mail.outbox.clear()
        t = Task.objects.create(
            title='Recurring Flow Task',
            description='Verify router firewall rules',
            email='c@company.com',
            employee=self.employee,
            remind_every=timedelta(hours=2),
            submission_date=timezone.localdate() + timedelta(days=3),
            client_company='Client Corp',
            client_phone_number='9876543210',
            client_address='Sector 62, Noida',
        )
        send_initial_email(t.id)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('NEW TASK ASSIGNED: Recurring Flow Task', mail.outbox[0].subject)
        self.assertIn('Sector 62, Noida', mail.outbox[0].body)

        # 2. Automatic Recurring Duration Mail (Cycle 1 -> Cycle 2 -> Stops when completed)
        mail.outbox.clear()
        # Simulate first 2-hour duration elapsed
        Task.objects.filter(id=t.id).update(next_reminder_date=timezone.now() - timedelta(minutes=1))
        scan_and_send_reminders()
        mine = [m for m in mail.outbox if 'Recurring Flow Task' in m.subject]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0].subject, 'Task Reminder: Recurring Flow Task')
        self.assertIn('Verify router firewall rules', mine[0].body)

        # Simulate second 2-hour duration elapsed -> sends AGAIN automatically
        mail.outbox.clear()
        Task.objects.filter(id=t.id).update(next_reminder_date=timezone.now() - timedelta(minutes=1))
        scan_and_send_reminders()
        mine = [m for m in mail.outbox if 'Recurring Flow Task' in m.subject]
        self.assertEqual(len(mine), 1, 'Must send recurring reminder again on next interval!')

        # 3. Overdue Task Mail when deadline passes
        mail.outbox.clear()
        Task.objects.filter(id=t.id).update(
            submission_date=timezone.localdate() - timedelta(days=1),
            next_reminder_date=timezone.now() + timedelta(hours=2),
            last_overdue_reminder=None,
        )
        scan_and_send_reminders()
        overdue_mails = [m for m in mail.outbox if m.subject == 'OVERDUE: Recurring Flow Task']
        self.assertEqual(len(overdue_mails), 1)
        self.assertIn('OVERDUE', overdue_mails[0].body)

        # Once task is completed -> stops sending any further reminders or overdue mails
        mail.outbox.clear()
        Task.objects.filter(id=t.id).update(
            completed=True,
            next_reminder_date=timezone.now() - timedelta(minutes=1),
            last_overdue_reminder=None,
        )
        scan_and_send_reminders()
        mine = [m for m in mail.outbox if 'Recurring Flow Task' in m.subject]
        self.assertEqual(len(mine), 0, 'Completed task must stop receiving reminders!')

        # 4. Subscription Pre-Expiry Mail according to selected time ('1 Week' = 7 days before end_date)
        mail.outbox.clear()
        end_in_7_days = timezone.localtime(timezone.now()).replace(
            hour=23, minute=59, second=59
        ) + timedelta(days=7)
        due_sub = Subscription.objects.create(
            subscription_type='netflix',
            description='Due in 1 week',
            ending_reminder='1 Week',
            customer_name='Due Sub Customer',
            customer_email='duesub@test.com',
            customer_phone='9123456789',
            end_date=end_in_7_days,
            company='CompanyA',
        )
        check_subscription_reminders()
        sub_mails = [m for m in mail.outbox if 'duesub@test.com' in m.to]
        self.assertEqual(len(sub_mails), 1, '1 Week pre-expiry mail must fire 7 days before end_date!')
        self.assertEqual(sub_mails[0].subject, 'Subscription Ending Soon')
        due_sub.refresh_from_db()
        self.assertTrue(due_sub.reminder_sent)
        # Meanwhile self.sub_a (ending in 30 days with '1_week' reminder) must NOT have fired early
        self.sub_a.refresh_from_db()
        self.assertFalse(self.sub_a.reminder_sent)


    def test_scanners_handle_smtp_connection_failure_without_retry_storm(self):
        """Periodic scanners log SMTP connection failures and return cleanly without raising"""
        from unittest.mock import patch, MagicMock
        from MITR_app.tasks import scan_and_send_reminders, check_subscription_reminders

        Task.objects.filter(id=self.task_a.id).update(
            next_reminder_date=timezone.now() - timedelta(minutes=1)
        )
        broken_conn = MagicMock()
        broken_conn.open.side_effect = ConnectionError('SMTP auth rejected')

        with patch('MITR_app.tasks.get_connection', return_value=broken_conn):
            scan_and_send_reminders()
            check_subscription_reminders()

        self.task_a.refresh_from_db()
        self.assertLessEqual(self.task_a.next_reminder_date, timezone.now())



# In-App Notification Bell & Blue Dot Tests
class TestInAppNotifications(BaseTestCase):

    def test_comment_triggers_notifications_for_all_roles_and_isolated_by_company(self):
        """Employee query notifies Coordinator & Admin; reply notifies Employee; CompanyB gets nothing"""
        # 1. Employee posts query -> Coordinator & Admin of CompanyA get unread notifications
        self.client.login(username='emp@test.com', password='Emp@1234#')
        self.client.post(reverse('task_view', args=[self.task_a.id]), {
            'add_comment': 'true',
            'comment_message': 'Where is the router key?',
        })

        self.assertEqual(Notification.objects.filter(recipient=self.coord_user, is_read=False).count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=self.admin, is_read=False).count(), 1)
        self.assertEqual(Notification.objects.filter(recipient=self.other_user).count(), 0)

        # Coordinator sees blue dot (not hidden) on Dashboard & /notifications/poll/
        self.client.login(username='coord@test.com', password='Coord@1234#')
        dash_html = self.client.get(reverse('dashboard')).content.decode()
        self.assertIn('id="mitrNotifBlueDot"', dash_html)
        self.assertNotIn('class="mitr-notif-blue-dot hidden"', dash_html)

        poll = self.client.get(reverse('notifications_poll')).json()
        self.assertEqual(poll['unread_count'], 1)
        self.assertIn('Where is the router key?', poll['notifications'][0]['message'])

        # 2. Coordinator replies -> Employee gets unread notification
        self.client.post(reverse('task_view', args=[self.task_a.id]), {
            'add_comment': 'true',
            'comment_message': 'Check cabinet B2.',
        })
        self.assertEqual(Notification.objects.filter(recipient=self.emp_user, is_read=False).count(), 1)

        # 3. Employee opens task_view -> unread notification is marked read & blue dot hides
        self.client.login(username='emp@test.com', password='Emp@1234#')
        poll_before = self.client.get(reverse('notifications_poll')).json()
        self.assertEqual(poll_before['unread_count'], 1)

        self.client.get(reverse('task_view', args=[self.task_a.id]))
        poll_after = self.client.get(reverse('notifications_poll')).json()
        self.assertEqual(poll_after['unread_count'], 0)

    def test_mark_single_and_mark_all_read_endpoints(self):
        """Users can mark individual or all notifications read"""
        n1 = Notification.objects.create(
            recipient=self.emp_user,
            sender_name='Test Coordinator',
            sender_role='Coordinator',
            task=self.task_a,
            title='Msg 1',
            message='First message',
            link=reverse('task_view', args=[self.task_a.id]),
        )
        n2 = Notification.objects.create(
            recipient=self.emp_user,
            sender_name='Test Coordinator',
            sender_role='Coordinator',
            task=self.task_a,
            title='Msg 2',
            message='Second message',
            link=reverse('task_view', args=[self.task_a.id]),
        )
        self.client.login(username='emp@test.com', password='Emp@1234#')
        r1 = self.client.post(reverse('mark_notification_read', args=[n1.id]))
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.json()['unread_count'], 1)

        r2 = self.client.post(reverse('mark_all_notifications_read'))
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.json()['unread_count'], 0)
        self.assertFalse(Notification.objects.filter(recipient=self.emp_user, is_read=False).exists())


# ---------------------------------------------------------------------------
# Production bug-fix round: idempotency, admin company isolation,
# admin-only employee edit, assignment e-mail outbox, page preservation.
# ---------------------------------------------------------------------------
class TestProductionBugFixes(BaseTestCase):

    def _task_payload(self, title, key=None):
        data = {
            'taskForm': 'Submit',
            'title': title,
            'description': 'Idempotency check',
            'email': 'client@x.com',
            'client_company': 'Client X',
            'client_phone_number': '9876543210',
            'client_address': 'Somewhere',
            'employee': self.employee.id,
            'remind_every': str(timedelta(hours=2)),
            'submission_date': (date.today() + timedelta(days=3)).strftime('%Y-%m-%d'),
        }
        if key:
            data['idempotency_key'] = key
        return data

    # ---- 1. idempotency -----------------------------------------------------
    def test_forms_render_idempotency_key(self):
        self.client.login(username='coord@test.com', password='Coord@1234#')
        html = self.client.get(reverse('dashboard')).content.decode()
        self.assertIn('name="idempotency_key"', html)
        self.assertIn('mitr-single-submit.js', html)

    def test_double_submit_creates_only_one_task(self):
        self.client.login(username='coord@test.com', password='Coord@1234#')
        payload = self._task_payload('Double Click Task', key='abc123unique')
        r1 = self.client.post(reverse('dashboard'), payload)
        r2 = self.client.post(reverse('dashboard'), payload)
        self.assertEqual(r1.status_code, 302)
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(Task.objects.filter(title='Double Click Task').count(), 1)

    def test_different_keys_still_create_separate_tasks(self):
        self.client.login(username='coord@test.com', password='Coord@1234#')
        self.client.post(reverse('dashboard'), self._task_payload('Legit Task One', key='key-one'))
        self.client.post(reverse('dashboard'), self._task_payload('Legit Task Two', key='key-two'))
        self.assertEqual(Task.objects.filter(title__startswith='Legit Task').count(), 2)

    def test_double_comment_submit_creates_one_comment(self):
        self.client.login(username='emp@test.com', password='Emp@1234#')
        url = reverse('task_view', args=[self.task_a.id])
        payload = {'add_comment': 'true', 'comment_message': 'Need help once', 'idempotency_key': 'comment-key-1'}
        self.client.post(url, payload)
        self.client.post(url, payload)
        self.assertEqual(TaskComment.objects.filter(task=self.task_a, message='Need help once').count(), 1)

    def test_double_subscription_submit_creates_one_subscription(self):
        self.client.login(username='coord@test.com', password='Coord@1234#')
        payload = {
            'subscription_type': 'netflix', 'description': 'Dup sub', 'ending_reminder': '1 Week',
            'customer_name': 'Dup Customer', 'customer_email': 'dup@a.com', 'customer_phone': '9000000009',
            'end_date': (date.today() + timedelta(days=40)).strftime('%Y-%m-%d'),
            'idempotency_key': 'sub-key-1',
        }
        self.client.post(reverse('add_subscription'), payload)
        self.client.post(reverse('add_subscription'), payload)
        self.assertEqual(Subscription.objects.filter(customer_name='Dup Customer').count(), 1)

    # ---- 2. admin is locked to own company ---------------------------------
    def test_admin_cannot_switch_company_or_see_other_company_data(self):
        self.client.login(username='admin@test.com', password='Admin@1234#')
        html = self.client.get(reverse('dashboard') + '?company=CompanyB').content.decode()
        self.assertIn('Task Alpha', html)
        self.assertNotIn('Task Beta', html)
        subs = self.client.get(reverse('subscriptions') + '?company=CompanyB').content.decode()
        self.assertNotIn('Customer Beta', subs)
        self.assertIn('Customer Alpha', subs)
        emps = self.client.get(reverse('employee_list') + '?company=CompanyB').content.decode()
        self.assertNotIn('Other Employee', emps)
        report = self.client.get(reverse('summary_report') + '?company=CompanyB').content.decode()
        self.assertNotIn('Task Beta', report)

    def test_admin_cannot_open_or_modify_other_company_records(self):
        self.client.login(username='admin@test.com', password='Admin@1234#')
        r = self.client.get(reverse('task_view', args=[self.task_b.id]))
        self.assertEqual(r.status_code, 302)  # access denied -> dashboard
        r = self.client.post(reverse('task_view', args=[self.task_b.id]),
                             {'complete_task': 'true'})
        self.task_b.refresh_from_db()
        self.assertFalse(self.task_b.completed)
        r = self.client.post(reverse('delete_task', args=[self.task_b.id]))
        self.assertEqual(r.status_code, 404)
        self.assertTrue(Task.objects.filter(id=self.task_b.id).exists())
        r = self.client.post(reverse('set_incomplete', args=[self.task_b.id]))
        self.assertEqual(r.status_code, 404)
        r = self.client.get(reverse('employee_progress', args=[self.other_emp.id]))
        self.assertEqual(r.status_code, 404)
        r = self.client.post(reverse('confirm_remove_employee', args=[self.other_emp.id]))
        self.assertEqual(r.status_code, 404)
        self.assertTrue(Employee.objects.filter(id=self.other_emp.id).exists())
        r = self.client.post(reverse('update_coordinator', args=[self.other_emp.id]),
                             {'coordinator': 'true'})
        self.assertFalse(r.json()['success'])
        self.other_emp.refresh_from_db()
        self.assertFalse(self.other_emp.coordinator)

    # ---- 3. only Admin edits employee details ---------------------------------------
    def test_admin_can_edit_employee_details_and_login_email_follows(self):
        self.client.login(username='admin@test.com', password='Admin@1234#')
        url = reverse('edit_employee', args=[self.employee.id])
        self.assertEqual(self.client.get(url).status_code, 200)
        r = self.client.post(url, {
            'name': 'Renamed Employee', 'email': 'emp.new@test.com',
            'phone_number': '9111111111', 'address': '12 New Street, Noida',
            'idempotency_key': 'edit-emp-1',
        })
        self.assertEqual(r.status_code, 302)
        self.employee.refresh_from_db()
        self.emp_user.refresh_from_db()
        self.assertEqual(self.employee.name, 'Renamed Employee')
        self.assertEqual(self.employee.phone_number, '9111111111')
        self.assertEqual(self.employee.address, '12 New Street, Noida')
        self.assertEqual(self.employee.email, 'emp.new@test.com')
        self.assertEqual(self.emp_user.email, 'emp.new@test.com')
        self.assertEqual(self.employee.company, 'CompanyA')  # company can never be changed

    def test_edit_employee_rejects_email_used_by_another_account(self):
        self.client.login(username='admin@test.com', password='Admin@1234#')
        r = self.client.post(reverse('edit_employee', args=[self.employee.id]), {
            'name': 'Test Employee', 'email': 'coord@test.com',
            'phone_number': '9000000002', 'address': '',
        })
        self.assertEqual(r.status_code, 200)  # form re-rendered with error
        self.employee.refresh_from_db()
        self.assertEqual(self.employee.email, 'emp@test.com')

    def test_coordinator_and_employee_cannot_edit_employee(self):
        for username, password in (('coord@test.com', 'Coord@1234#'), ('emp@test.com', 'Emp@1234#')):
            self.client.logout()
            self.client.login(username=username, password=password)
            url = reverse('edit_employee', args=[self.employee.id])
            self.assertNotEqual(self.client.get(url).status_code, 200)
            self.client.post(url, {'name': 'Hacked', 'email': 'emp@test.com', 'phone_number': '1', 'address': 'x'})
            self.employee.refresh_from_db()
            self.assertEqual(self.employee.name, 'Test Employee')

    def test_admin_cannot_edit_other_company_employee(self):
        self.client.login(username='admin@test.com', password='Admin@1234#')
        r = self.client.post(reverse('edit_employee', args=[self.other_emp.id]), {
            'name': 'Hijacked', 'email': 'other@test.com', 'phone_number': '1', 'address': '',
        })
        self.assertEqual(r.status_code, 404)
        self.other_emp.refresh_from_db()
        self.assertEqual(self.other_emp.name, 'Other Employee')

    # ---- 4. assignment e-mail always reaches the employee --------------------------
    def test_assignment_mail_goes_to_employee_once_and_scanner_retries_failures(self):
        from django.core import mail
        from unittest.mock import patch
        from MITR_app.tasks import send_initial_email, scan_and_send_reminders

        t = Task.objects.create(
            title='Assign Mail Task', description='d', email='c@x.com', employee=self.employee,
            remind_every=timedelta(hours=5), submission_date=date.today() + timedelta(days=5),
            client_company='X', client_phone_number='9000000010',
        )
        self.assertFalse(t.assignment_email_sent)

        # Queue path fails (SMTP down) -> flag must stay False so it can be retried
        with patch('MITR_app.tasks.send_mail', side_effect=ConnectionError('smtp down')):
            with self.assertRaises(ConnectionError):
                send_initial_email(t.id)
        t.refresh_from_db()
        self.assertFalse(t.assignment_email_sent)

        # Scanner picks it up once it is older than the 60s grace period
        Task.objects.filter(id=t.id).update(date_added=timezone.now() - timedelta(minutes=5))
        mail.outbox.clear()
        scan_and_send_reminders()
        mine = [m for m in mail.outbox if m.subject == 'NEW TASK ASSIGNED: Assign Mail Task']
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0].to, ['emp@test.com'])
        t.refresh_from_db()
        self.assertTrue(t.assignment_email_sent)

        # Never delivered twice (queue + scanner)
        mail.outbox.clear()
        send_initial_email(t.id)
        scan_and_send_reminders()
        self.assertEqual([m for m in mail.outbox if 'NEW TASK ASSIGNED' in m.subject], [])

    # ---- 5. editing on page N must not bounce the user back to page 1 ----------------
    def test_back_and_redirects_keep_dashboard_page(self):
        for i in range(22):
            Task.objects.create(
                title=f'Bulk Task {i}', description='d', email='c@x.com', employee=self.employee,
                remind_every=timedelta(hours=5), submission_date=date.today() + timedelta(days=5),
                client_company='X', client_phone_number='9000000011',
            )
        self.client.login(username='admin@test.com', password='Admin@1234#')
        self.assertEqual(self.client.get(reverse('dashboard') + '?page=2').status_code, 200)

        detail = self.client.get(reverse('task_view', args=[self.task_a.id]))
        self.assertEqual(detail.context['dashboard_url'], '/dashboard/?page=2')
        self.assertIn('href="/dashboard/?page=2"', detail.content.decode())

        # Editing the task keeps the user on the task; back button still returns to page 2
        r = self.client.post(reverse('task_view', args=[self.task_a.id]), {'complete_task': 'true'})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.url, reverse('task_view', args=[self.task_a.id]))
        detail = self.client.get(reverse('task_view', args=[self.task_a.id]))
        self.assertEqual(detail.context['dashboard_url'], '/dashboard/?page=2')

        # Deleting a task returns to the same dashboard page
        r = self.client.post(reverse('delete_task', args=[self.task_a.id]))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.url, '/dashboard/?page=2')

    def test_double_login_or_stale_csrf_on_login_redirects_cleanly_while_other_routes_403(self):
        csrf_client = Client(enforce_csrf_checks=True)
        get_resp = csrf_client.get(reverse('login_register'))
        self.assertEqual(get_resp.status_code, 200)
        self.assertIn('mitr-single-submit.js', get_resp.content.decode())
        csrf_token = get_resp.cookies['csrftoken'].value

        # First click logs in and rotates csrftoken
        r1 = csrf_client.post(reverse('login_register'), {
            'login': '',
            'email': 'coord@test.com',
            'password': 'Coord@1234#',
            'csrfmiddlewaretoken': csrf_token,
        })
        self.assertEqual(r1.status_code, 302)

        # Second in-flight click still carries the OLD pre-login csrf_token -> redirects to dashboard, NOT 403!
        r2 = csrf_client.post(reverse('login_register'), {
            'login': '',
            'email': 'coord@test.com',
            'password': 'Coord@1234#',
            'csrfmiddlewaretoken': csrf_token,
        })
        self.assertEqual(r2.status_code, 302)
        self.assertEqual(r2.url, reverse('dashboard'))

        # Meanwhile, bad CSRF on protected endpoints still strictly returns 403
        r3 = csrf_client.post(reverse('update_coordinator', args=[self.employee.id]), {
            'coordinator': 'true',
            'csrfmiddlewaretoken': 'forged-bad-token',
        })
        self.assertEqual(r3.status_code, 403)

    def test_ipv4_email_backend_skips_ipv6_and_falls_back_to_465(self):
        import socket
        from unittest.mock import patch, MagicMock
        from MITR_app.mail_backend import _connect_ipv4, IPv4EmailBackend

        # 1. _connect_ipv4 queries AF_INET only and fails over across multiple A records
        calls = []
        fake_addrs = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('142.250.1.108', 587)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('142.250.1.109', 587)),
        ]
        good_sock = MagicMock()
        bad_sock = MagicMock()
        bad_sock.connect.side_effect = OSError('first IPv4 timed out')

        def fake_getaddrinfo(host, port, family, socktype):
            self.assertEqual(family, socket.AF_INET, 'Must request AF_INET only!')
            return fake_addrs

        with patch('MITR_app.mail_backend.socket.getaddrinfo', side_effect=fake_getaddrinfo), \
             patch('MITR_app.mail_backend.socket.socket', side_effect=[bad_sock, good_sock]):
            s = _connect_ipv4('smtp.gmail.com', 587, timeout=10)
            self.assertIs(s, good_sock)
            bad_sock.close.assert_called_once()

        # 2. IPv4EmailBackend falls back to port 465 SSL when port 587 cannot connect
        backend = IPv4EmailBackend(
            host='smtp.gmail.com', port=587, username='u@gmail.com',
            password='abcdefghijklmnop', use_tls=True, use_ssl=False, fail_silently=False,
        )
        fake_ssl_conn = MagicMock()
        with patch('django.core.mail.backends.smtp.EmailBackend.open', side_effect=OSError(101, 'Network is unreachable')), \
             patch('MITR_app.mail_backend.IPv4SMTP_SSL', return_value=fake_ssl_conn) as ssl_cls:
            opened = backend.open()
            self.assertTrue(opened)
            self.assertEqual(ssl_cls.call_args[0][1], 465)
            fake_ssl_conn.login.assert_called_once_with('u@gmail.com', 'abcdefghijklmnop')

    def test_brevo_https_email_backend_sends_over_port_443(self):
        from django.test import override_settings
        from django.core.mail import send_mail
        from unittest.mock import patch, MagicMock
        from MITR_app.mail_backend import BREVO_API_URL

        fake_resp = MagicMock(status_code=201, text='{"messageId":"<ok>"}')
        with override_settings(
            EMAIL_BACKEND='MITR_app.mail_backend.BrevoHTTPSEmailBackend',
            BREVO_API_KEY='xkeysib-test-key',
            DEFAULT_FROM_EMAIL='mitr.taskreminder@gmail.com',
        ), patch('MITR_app.mail_backend.requests.Session.post', return_value=fake_resp) as post_mock:
            sent = send_mail(
                subject='NEW TASK ASSIGNED: Test',
                message='Task body',
                from_email='mitr.taskreminder@gmail.com',
                recipient_list=['emp@test.com'],
                fail_silently=False,
            )
            self.assertEqual(sent, 1)
            post_mock.assert_called_once()
            self.assertEqual(post_mock.call_args[0][0], BREVO_API_URL)
            payload = post_mock.call_args[1]['json']
            self.assertEqual(payload['sender']['email'], 'mitr.taskreminder@gmail.com')
            self.assertEqual(payload['to'], [{'email': 'emp@test.com'}])
            self.assertEqual(payload['subject'], 'NEW TASK ASSIGNED: Test')
            self.assertEqual(payload['textContent'], 'Task body')


class TestFourTierSuperAdminAndCredentials(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.superadmin = User.objects.create_superuser(
            username='boss_sa',
            email='boss@platform.com',
            password='SuperBoss@1234#',
            company='NTPL',
        )
        self.superadmin.is_superadmin = True
        self.superadmin.save()

    def test_public_self_registration_is_completely_disabled(self):
        before_users = User.objects.count()
        before_emps = Employee.objects.count()
        r = self.client.post(reverse('login_register'), {
            'register': '1',
            'email': 'attacker@evil.com',
            'role': 'coordinator',
            'company': 'CompanyA',
            'password1': 'StrongPass@123',
            'password2': 'StrongPass@123',
        }, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(User.objects.count(), before_users)
        self.assertEqual(Employee.objects.count(), before_emps)
        self.assertIn('Self-registration is disabled', r.content.decode())

    def test_company_admin_blocked_from_superadmin_while_superadmin_onboards_company(self):
        from django.core import mail
        import re

        # Company Admin cannot access /superadmin/
        self.client.login(username='admin@test.com', password='Admin@1234#')
        r_blocked = self.client.get(reverse('superadmin_panel'))
        self.assertEqual(r_blocked.status_code, 302)

        # SuperAdmin has NO company (even if one was passed before setting is_superadmin=True)
        self.assertEqual(self.superadmin.company, '')

        # SuperAdmin login goes directly to /superadmin/, defaults to ALL companies, and can filter
        self.client.logout()
        sa_login = self.client.post(reverse('login_register'), {
            'login': '1',
            'email': 'boss@platform.com',
            'password': 'SuperBoss@1234#',
        })
        self.assertEqual(sa_login.status_code, 302)
        self.assertEqual(sa_login.url, reverse('superadmin_panel'))

        r_ok = self.client.get(reverse('superadmin_panel'))
        self.assertEqual(r_ok.status_code, 200)

        # Default dashboard view for company-less SuperAdmin shows ALL companies
        dash_all = self.client.get(reverse('dashboard')).content.decode()
        self.assertIn('Task Alpha', dash_all)
        self.assertIn('Task Beta', dash_all)

        # SuperAdmin can also filter dashboard to a single company
        dash_b = self.client.get(reverse('dashboard') + '?company=CompanyB').content.decode()
        self.assertNotIn('Task Alpha', dash_b)
        self.assertIn('Task Beta', dash_b)

        # SuperAdmin creates CompanyC + Company Admin -> shows popup + sends email
        mail.outbox.clear()
        create_resp = self.client.post(reverse('superadmin_panel'), {
            'create_company_admin': '1',
            'company_name': 'CompanyC',
            'admin_name': 'Charlie Admin',
            'admin_email': 'charlie@companyc.com',
        }, follow=True)
        self.assertEqual(create_resp.status_code, 200)
        page_html = create_resp.content.decode()
        self.assertIn('id="mitrCredentialsModal"', page_html)
        self.assertIn('charlie@companyc.com', page_html)

        m = re.search(r'id="mitrCredPassword"[^>]*>([^<]+)</code>', page_html)
        self.assertIsNotNone(m, 'Auto-generated password must be displayed in popup!')
        temp_pw = m.group(1).strip()

        c_admin = User.objects.get(email='charlie@companyc.com')
        self.assertEqual(c_admin.company, 'CompanyC')
        self.assertTrue(c_admin.is_superuser)
        self.assertFalse(c_admin.is_superadmin)
        self.assertTrue(c_admin.must_change_password)
        self.assertTrue(c_admin.check_password(temp_pw))
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(temp_pw, mail.outbox[0].body)

    def test_company_admin_creates_employee_shows_popup_and_forces_first_login_password_change(self):
        from django.core import mail
        import re

        self.client.login(username='admin@test.com', password='Admin@1234#')
        mail.outbox.clear()
        resp = self.client.post(reverse('add_employee'), {
            'name': 'Fresh Hire',
            'email': 'fresh.hire@a.com',
            'phone_number': '9888877776',
            'role': 'employee',
            'address': 'Plot 10, Ghaziabad',
        }, follow=True)
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        self.assertIn('id="mitrCredentialsModal"', html)
        self.assertIn('fresh.hire@a.com', html)

        m = re.search(r'id="mitrCredPassword"[^>]*>([^<]+)</code>', html)
        self.assertIsNotNone(m)
        temp_pw = m.group(1).strip()

        # Refreshing the page clears the one-time credentials popup from session
        refresh_html = self.client.get(reverse('employee_list')).content.decode()
        self.assertNotIn('id="mitrCredentialsModal"', refresh_html)

        # Credentials email was sent to the employee
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['fresh.hire@a.com'])
        self.assertIn(temp_pw, mail.outbox[0].body)

        # New employee logs in for the first time with temp_pw -> redirected to change_password
        self.client.logout()
        login_resp = self.client.post(reverse('login_register'), {
            'login': '1',
            'email': 'fresh.hire@a.com',
            'password': temp_pw,
        })
        self.assertEqual(login_resp.status_code, 302)
        self.assertEqual(login_resp.url, reverse('change_password'))

        # Trying to skip change_password and open /dashboard/ is blocked by ForcePasswordChangeMiddleware
        bypass_resp = self.client.get(reverse('dashboard'))
        self.assertEqual(bypass_resp.status_code, 302)
        self.assertEqual(bypass_resp.url, reverse('change_password'))

        # Employee sets their own personal password
        change_resp = self.client.post(reverse('change_password'), {
            'old_password': temp_pw,
            'new_password1': 'MyNewPersonal@2026!',
            'new_password2': 'MyNewPersonal@2026!',
        })
        self.assertEqual(change_resp.status_code, 302)
        self.assertEqual(change_resp.url, reverse('dashboard'))

        # Now dashboard opens cleanly and must_change_password is False
        new_user = User.objects.get(email='fresh.hire@a.com')
        self.assertFalse(new_user.must_change_password)
        self.assertEqual(self.client.get(reverse('dashboard')).status_code, 200)

    def test_ensure_superadmin_command_creates_and_promotes_with_no_company(self):
        from django.core.management import call_command

        call_command('ensure_superadmin', email='owner@mitr.io', password='OwnerPass@2026#')
        owner = User.objects.get(email='owner@mitr.io')
        self.assertTrue(owner.is_superadmin)
        self.assertTrue(owner.is_superuser)
        self.assertEqual(owner.company, '')
        self.assertFalse(owner.must_change_password)

        # Promoting an existing company user also clears their company to ''
        call_command('ensure_superadmin', email='admin@test.com')
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_superadmin)
        self.assertEqual(self.admin.company, '')


class TestClientAutofillAndSubscriptionReactivate(BaseTestCase):

    def test_client_lookup_merges_tasks_and_subscriptions_with_strict_tenant_isolation(self):
        # Add address to task_a so we verify full details (email + phone + address)
        self.task_a.client_address = 'SD-135, Indirapuram, Ghaziabad'
        self.task_a.save()

        # Regular employee is blocked
        self.client.login(username='emp@test.com', password='Emp@1234#')
        r_emp = self.client.get(reverse('client_lookup_api'))
        self.assertNotEqual(r_emp.status_code, 200)

        # CompanyA Coordinator gets CompanyA clients from BOTH tasks & subscriptions, NEVER CompanyB
        self.client.logout()
        self.client.login(username='coord@test.com', password='Coord@1234#')
        r = self.client.get(reverse('client_lookup_api'))
        self.assertEqual(r.status_code, 200)
        clients = r.json()['clients']
        names = {c['name'] for c in clients}
        self.assertIn('Client A', names)
        self.assertIn('Customer Alpha', names)
        self.assertNotIn('Client B', names)
        self.assertNotIn('Customer Beta', names)

        client_a_entry = next(c for c in clients if c['name'] == 'Client A')
        self.assertEqual(client_a_entry['email'], 'client@a.com')
        self.assertEqual(client_a_entry['phone'], '9000000004')
        self.assertEqual(client_a_entry['address'], 'SD-135, Indirapuram, Ghaziabad')

        # Prefix search query
        rq = self.client.get(reverse('client_lookup_api') + '?q=customer')
        q_names = [c['name'] for c in rq.json()['clients']]
        self.assertEqual(q_names, ['Customer Alpha'])

        # Both dashboard and subscriptions templates include mitr-client-autofill.js
        self.assertIn('mitr-client-autofill.js', self.client.get(reverse('dashboard')).content.decode())
        self.assertIn('mitr-client-autofill.js', self.client.get(reverse('subscriptions')).content.decode())

    def test_expired_subscription_reactivates_in_place_without_creating_duplicate(self):
        expired_sub = Subscription.objects.create(
            subscription_type='TALLY ON CLOUD',
            description='Old cycle 2025',
            ending_reminder='1 Day',
            customer_name='Country Holiday',
            customer_email='ch@a.com',
            customer_phone='9811122233',
            end_date=timezone.now() - timedelta(days=15),
            company='CompanyA',
            reminder_sent=True,
            end_notification_sent=True,
        )
        self.assertEqual(expired_sub.status, 'Expired')
        total_before = Subscription.objects.count()

        self.client.login(username='coord@test.com', password='Coord@1234#')
        sub_page = self.client.get(reverse('subscriptions')).content.decode()
        self.assertIn(f'data-sub-id="{expired_sub.id}"', sub_page)
        self.assertIn('Reactivate', sub_page)

        # Past date must be rejected without reactivating
        past_date = (date.today() - timedelta(days=2)).strftime('%Y-%m-%d')
        self.client.post(reverse('reactivate_subscription', args=[expired_sub.id]), {
            'end_date': past_date,
            'ending_reminder': '1 Week',
        })
        expired_sub.refresh_from_db()
        self.assertEqual(expired_sub.status, 'Expired')
        self.assertTrue(expired_sub.end_notification_sent)

        # Valid future date reactivates the SAME subscription row in-place
        new_end = (date.today() + timedelta(days=365)).strftime('%Y-%m-%d')
        r_ok = self.client.post(reverse('reactivate_subscription', args=[expired_sub.id]), {
            'end_date': new_end,
            'ending_reminder': '1 Week',
            'description': 'Renewed cycle 2027',
            'return_page': '2',
            'idempotency_key': 'reactivate-sub-1',
        })
        self.assertEqual(r_ok.status_code, 302)
        self.assertEqual(r_ok.url, f"{reverse('subscriptions')}?page=2")
        self.assertEqual(Subscription.objects.count(), total_before, 'Must NOT create a new subscription row!')

        expired_sub.refresh_from_db()
        self.assertEqual(expired_sub.status, 'Active')
        self.assertEqual(expired_sub.ending_reminder, '1 Week')
        self.assertEqual(expired_sub.description, 'Renewed cycle 2027')
        self.assertFalse(expired_sub.reminder_sent, 'reminder_sent must reset to False for new cycle!')
        self.assertFalse(expired_sub.end_notification_sent, 'end_notification_sent must reset to False for new cycle!')

        # Cross-tenant reactivation is strictly blocked (404)
        r_cross = self.client.post(reverse('reactivate_subscription', args=[self.sub_b.id]), {
            'end_date': new_end,
            'ending_reminder': '1 Week',
        })
        self.assertEqual(r_cross.status_code, 404)


class TestRBACEncryptedSideChat(BaseTestCase):

    def setUp(self):
        super().setUp()
        self.superadmin = User.objects.create_superuser(
            username='SuperAdmin',
            email='superboss@mitr.io',
            password='SuperBoss@1234#',
            company='',
        )
        self.superadmin.is_superadmin = True
        self.superadmin.save()

        self.admin_b = User.objects.create_superuser(
            username='admin_b',
            email='admin@companyb.com',
            password='AdminB@1234#',
            company='CompanyB',
        )

        self.emp2_user = User.objects.create_user(
            username='emp2_a',
            email='emp2@test.com',
            password='Emp2@1234#',
            company='CompanyA',
            is_superuser=False,
        )
        self.emp2 = Employee.objects.create(
            user=self.emp2_user,
            name='Second Employee',
            email='emp2@test.com',
            company='CompanyA',
            coordinator=False,
            phone_number='9000000099',
        )

    def test_superadmin_can_only_chat_with_company_admins_never_coordinators_or_employees(self):
        from MITR_app.models import DirectMessage

        self.client.login(username='superboss@mitr.io', password='SuperBoss@1234#')
        contacts = self.client.get(reverse('chat_contacts_api')).json()['contacts']
        contact_ids = {c['id'] for c in contacts}

        # SuperAdmin sees CompanyA Admin and CompanyB Admin ONLY
        self.assertIn(self.admin.id, contact_ids)
        self.assertIn(self.admin_b.id, contact_ids)
        self.assertNotIn(self.coord_user.id, contact_ids)
        self.assertNotIn(self.emp_user.id, contact_ids)
        self.assertNotIn(self.other_user.id, contact_ids)

        # SuperAdmin is strictly 403-blocked from messaging or viewing Coordinator / Employee threads
        for forbidden_u in (self.coord_user, self.emp_user, self.other_user):
            r_send = self.client.post(
                reverse('chat_send_api', args=[forbidden_u.id]),
                data=json.dumps({'message': 'Should fail'}),
                content_type='application/json',
            )
            self.assertEqual(r_send.status_code, 403)
            r_thread = self.client.get(reverse('chat_thread_api', args=[forbidden_u.id]))
            self.assertEqual(r_thread.status_code, 403)
        self.assertEqual(DirectMessage.objects.count(), 0)

        # 2-way SuperAdmin <-> Company Admin chat works in both directions
        r_sa_to_adm = self.client.post(
            reverse('chat_send_api', args=[self.admin.id]),
            data=json.dumps({'message': 'Hello CompanyA Admin', 'idempotency_key': 'sa-msg-1'}),
            content_type='application/json',
        )
        self.assertEqual(r_sa_to_adm.status_code, 200)

        self.client.logout()
        self.client.login(username='admin@test.com', password='Admin@1234#')
        r_adm_to_sa = self.client.post(
            reverse('chat_send_api', args=[self.superadmin.id]),
            data=json.dumps({'message': 'Hello Boss!', 'idempotency_key': 'adm-msg-1'}),
            content_type='application/json',
        )
        self.assertEqual(r_adm_to_sa.status_code, 200)

        thread = self.client.get(reverse('chat_thread_api', args=[self.superadmin.id])).json()['messages']
        self.assertEqual([m['text'] for m in thread], ['Hello CompanyA Admin', 'Hello Boss!'])

    def test_company_admin_coordinator_and_employee_two_way_chat_with_strict_tenant_isolation(self):
        # 1. CompanyA Admin sees SuperAdmin + CompanyA Coordinator + CompanyA Employees, NEVER CompanyB
        self.client.login(username='admin@test.com', password='Admin@1234#')
        adm_contacts = {c['id'] for c in self.client.get(reverse('chat_contacts_api')).json()['contacts']}
        self.assertIn(self.superadmin.id, adm_contacts)
        self.assertIn(self.coord_user.id, adm_contacts)
        self.assertIn(self.emp_user.id, adm_contacts)
        self.assertNotIn(self.other_user.id, adm_contacts)
        self.assertNotIn(self.admin_b.id, adm_contacts)

        # Cross-company message is 403-blocked
        self.assertEqual(
            self.client.post(reverse('chat_send_api', args=[self.other_user.id]), {'message': 'Leak'}).status_code,
            403,
        )

        # 2. Employee sees own Coordinator & own Company Admin ONLY (not SuperAdmin, not other Employee, not CompanyB)
        self.client.logout()
        self.client.login(username='emp@test.com', password='Emp@1234#')
        emp_contacts = {c['id'] for c in self.client.get(reverse('chat_contacts_api')).json()['contacts']}
        self.assertIn(self.coord_user.id, emp_contacts)
        self.assertIn(self.admin.id, emp_contacts)
        self.assertNotIn(self.superadmin.id, emp_contacts)
        self.assertNotIn(self.emp2_user.id, emp_contacts)
        self.assertNotIn(self.other_user.id, emp_contacts)

        self.assertEqual(
            self.client.post(reverse('chat_send_api', args=[self.superadmin.id]), {'message': 'Hi boss'}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('chat_send_api', args=[self.emp2_user.id]), {'message': 'Peer chat'}).status_code,
            403,
        )

    def test_messages_are_encrypted_at_rest_per_pair_isolated_and_notify_recipient(self):
        from MITR_app.models import DirectMessage
        from MITR_app.chat import decrypt_chat_text

        secret_text = 'Confidential-Hardware-Serial-X9981'

        # Employee sends message to Coordinator
        self.client.login(username='emp@test.com', password='Emp@1234#')
        r = self.client.post(
            reverse('chat_send_api', args=[self.coord_user.id]),
            data=json.dumps({'message': secret_text, 'idempotency_key': 'enc-msg-1'}),
            content_type='application/json',
        )
        self.assertEqual(r.status_code, 200)
        # Double click with same idempotency_key does not create a second message
        self.client.post(
            reverse('chat_send_api', args=[self.coord_user.id]),
            data=json.dumps({'message': secret_text, 'idempotency_key': 'enc-msg-1'}),
            content_type='application/json',
        )
        self.assertEqual(DirectMessage.objects.count(), 1)

        dm = DirectMessage.objects.first()
        self.assertNotIn('Confidential', dm.ciphertext)
        self.assertNotEqual(dm.ciphertext, secret_text)
        # Another conversation pair's key cannot decrypt this ciphertext
        self.assertEqual(
            decrypt_chat_text(self.emp_user.id, self.admin.id, dm.ciphertext),
            '[Unable to decrypt message]',
        )

        # Notification created for Coordinator without leaking plaintext in DB
        notif = Notification.objects.filter(recipient=self.coord_user).latest('id')
        self.assertNotIn('Confidential', notif.message)
        self.assertIn(f'open_chat={self.emp_user.id}', notif.link)

        # Coordinator reads thread -> decrypts cleanly & marks both DM and notification read
        self.client.logout()
        self.client.login(username='coord@test.com', password='Coord@1234#')
        poll_before = self.client.get(reverse('notifications_poll')).json()
        self.assertEqual(poll_before['unread_chat_count'], 1)

        thread_resp = self.client.get(reverse('chat_thread_api', args=[self.emp_user.id])).json()
        self.assertEqual(len(thread_resp['messages']), 1)
        self.assertEqual(thread_resp['messages'][0]['text'], secret_text)

        dm.refresh_from_db()
        notif.refresh_from_db()
        self.assertTrue(dm.is_read)
        self.assertTrue(notif.is_read)

        # Company Admin opening their own thread with Coordinator NEVER sees Employee<->Coordinator private messages
        self.client.logout()
        self.client.login(username='admin@test.com', password='Admin@1234#')
        adm_coord_thread = self.client.get(reverse('chat_thread_api', args=[self.coord_user.id])).json()
        self.assertEqual(adm_coord_thread['messages'], [])


from unittest.mock import patch


class TestTaskAndSubscriptionEdit(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin = User.objects.create_superuser(
            username='edit_admin@ntpl.com',
            email='edit_admin@ntpl.com',
            password='Admin@1234#',
            company='NTPL',
        )
        self.other_admin = User.objects.create_superuser(
            username='edit_admin@acme.com',
            email='edit_admin@acme.com',
            password='Admin@1234#',
            company='ACME',
        )
        self.coord_user = User.objects.create_user(
            username='edit_coord@ntpl.com',
            email='edit_coord@ntpl.com',
            password='Coord@1234#',
            company='NTPL',
        )
        self.coord_emp = Employee.objects.create(
            name='Coord NTPL',
            email='edit_coord@ntpl.com',
            phone_number='9000000001',
            company='NTPL',
            coordinator=True,
        )
        self.emp1_user = User.objects.create_user(
            username='edit_emp1@ntpl.com',
            email='edit_emp1@ntpl.com',
            password='Emp@1234#',
            company='NTPL',
        )
        self.emp1 = Employee.objects.create(
            name='Emp One',
            email='edit_emp1@ntpl.com',
            phone_number='9000000002',
            company='NTPL',
        )
        self.emp2 = Employee.objects.create(
            name='Emp Two',
            email='edit_emp2@ntpl.com',
            phone_number='9000000003',
            company='NTPL',
        )
        self.acme_emp = Employee.objects.create(
            name='Acme Emp',
            email='acme_emp@acme.com',
            phone_number='9000000004',
            company='ACME',
        )
        self.sub = Subscription.objects.create(
            customer_name='Nescube Technology Private Limited',
            customer_email='typo@gmail.com',
            customer_phone='9711617104',
            subscription_type='MITRA HOSTING',
            description='',
            company='NTPL',
            start_date=timezone.now() - timedelta(days=5),
            end_date=timezone.now() + timedelta(days=1),
            ending_reminder='1 Day',
            reminder_sent=True,
            end_notification_sent=True,
        )
        self.task = Task.objects.create(
            title='Old Task Title',
            description='Old description',
            client_company='Client A',
            email='clienta@example.com',
            client_phone_number='1112223333',
            client_address='Old Address',
            employee=self.emp1,
            remind_every=timedelta(hours=1),
            submission_date=date.today() - timedelta(days=1),
            assignment_email_sent=True,
        )

    def test_edit_subscription_rbac_isolation_idempotency(self):
        future_date = (date.today() + timedelta(days=30)).isoformat()

        # Employee is blocked
        self.client.login(username='edit_emp1@ntpl.com', password='Emp@1234#')
        resp_emp = self.client.post(reverse('edit_subscription', args=[self.sub.id]), {
            'customer_name': 'Hacked',
            'customer_email': 'hack@example.com',
            'subscription_type': 'Hacked',
            'end_date': future_date,
            'ending_reminder': '1 Week',
        })
        self.assertIn(resp_emp.status_code, (302, 403))
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.customer_email, 'typo@gmail.com')

        # Cross-tenant Admin gets 404
        self.client.logout()
        self.client.login(username='edit_admin@acme.com', password='Admin@1234#')
        resp_other = self.client.post(reverse('edit_subscription', args=[self.sub.id]), {
            'customer_name': 'Cross',
            'customer_email': 'cross@example.com',
            'subscription_type': 'Cross',
            'end_date': future_date,
            'ending_reminder': '1 Week',
        })
        self.assertEqual(resp_other.status_code, 404)

        # Own-company Admin can edit and preserves return_page/search; idempotency prevents replay
        self.client.logout()
        self.client.login(username='edit_admin@ntpl.com', password='Admin@1234#')
        resp_ok = self.client.post(reverse('edit_subscription', args=[self.sub.id]), {
            'idempotency_key': 'sub-edit-tok-1',
            'return_page': '2',
            'return_search': 'Nescube',
            'customer_name': 'Nescube Technology Pvt Ltd',
            'customer_email': 'fixed@gmail.com',
            'customer_phone': '9999999999',
            'subscription_type': 'MITRA HOSTING PRO',
            'description': 'Annual cloud hosting plan',
            'end_date': future_date,
            'ending_reminder': '1 Week',
        })
        self.assertEqual(resp_ok.status_code, 302)
        self.assertIn('page=2', resp_ok['Location'])
        self.assertIn('search=Nescube', resp_ok['Location'])

        self.sub.refresh_from_db()
        self.assertEqual(self.sub.customer_email, 'fixed@gmail.com')
        self.assertEqual(self.sub.description, 'Annual cloud hosting plan')
        self.assertEqual(self.sub.ending_reminder, '1 Week')
        self.assertFalse(self.sub.reminder_sent)
        self.assertFalse(self.sub.end_notification_sent)

        # Replay with same idempotency key does not overwrite
        self.client.post(reverse('edit_subscription', args=[self.sub.id]), {
            'idempotency_key': 'sub-edit-tok-1',
            'customer_name': 'Should Not Apply',
            'customer_email': 'no@example.com',
            'subscription_type': 'No',
            'end_date': future_date,
            'ending_reminder': '1 Day',
        })
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.customer_email, 'fixed@gmail.com')

        # Coordinator can also edit
        self.client.logout()
        self.client.login(username='edit_coord@ntpl.com', password='Coord@1234#')
        self.client.post(reverse('edit_subscription', args=[self.sub.id]), {
            'idempotency_key': 'sub-edit-tok-2',
            'customer_name': 'Nescube Updated By Coord',
            'customer_email': 'coord_fixed@gmail.com',
            'subscription_type': 'MITRA HOSTING PRO',
            'description': 'Updated by coordinator',
            'end_date': future_date,
            'ending_reminder': '1 Week',
        })
        self.sub.refresh_from_db()
        self.assertEqual(self.sub.customer_email, 'coord_fixed@gmail.com')

    @patch('MITR_app.tasks.dispatch_initial_email_immediately')
    def test_edit_task_rbac_isolation_reassignment(self, mock_dispatch):
        # Employee cannot edit
        self.client.login(username='edit_emp1@ntpl.com', password='Emp@1234#')
        resp_emp = self.client.post(reverse('edit_task', args=[self.task.id]), {
            'title': 'Hacked Title',
            'client_company': 'Client A',
            'email': 'clienta@example.com',
            'employee': str(self.emp1.id),
            'submission_date': date.today().isoformat(),
            'remind_every': '1:00:00',
        })
        self.assertIn(resp_emp.status_code, (302, 403))
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, 'Old Task Title')

        # Cross-tenant Admin gets 404
        self.client.logout()
        self.client.login(username='edit_admin@acme.com', password='Admin@1234#')
        resp_other = self.client.post(reverse('edit_task', args=[self.task.id]), {
            'title': 'Cross Title',
            'client_company': 'Client A',
            'email': 'clienta@example.com',
            'employee': str(self.acme_emp.id),
            'submission_date': date.today().isoformat(),
            'remind_every': '1:00:00',
        })
        self.assertEqual(resp_other.status_code, 404)

        # Own-company Admin edits task (including reassigning to emp2 & changing remind_every)
        self.client.logout()
        self.client.login(username='edit_admin@ntpl.com', password='Admin@1234#')
        resp_ok = self.client.post(reverse('edit_task', args=[self.task.id]), {
            'idempotency_key': 'task-edit-tok-1',
            'title': 'Updated Task Title',
            'description': 'Updated description',
            'client_company': 'Client A Updated',
            'email': 'updated_client@example.com',
            'client_phone_number': '8888888888',
            'client_address': 'New Office Address',
            'employee': str(self.emp2.id),
            'submission_date': self.task.submission_date.isoformat(),
            'remind_every': '1 day, 0:00:00',
        })
        self.assertEqual(resp_ok.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.title, 'Updated Task Title')
        self.assertEqual(self.task.client_company, 'Client A Updated')
        self.assertEqual(self.task.employee_id, self.emp2.id)
        self.assertEqual(self.task.remind_every, timedelta(days=1))
        self.assertFalse(self.task.assignment_email_sent)
        mock_dispatch.assert_called_once_with(self.task.id)

        # Cross-company employee assignment is rejected
        resp_bad_emp = self.client.post(reverse('edit_task', args=[self.task.id]), {
            'idempotency_key': 'task-edit-tok-2',
            'title': 'Should Not Change',
            'client_company': 'Client A',
            'email': 'updated_client@example.com',
            'employee': str(self.acme_emp.id),
            'submission_date': self.task.submission_date.isoformat(),
            'remind_every': '1:00:00',
        })
        self.assertEqual(resp_bad_emp.status_code, 302)
        self.task.refresh_from_db()
        self.assertEqual(self.task.employee_id, self.emp2.id)
        self.assertEqual(self.task.title, 'Updated Task Title')
