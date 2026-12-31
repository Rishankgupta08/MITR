# Create your views here.
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth import authenticate, login, logout, get_backends, update_session_auth_hash
from django.contrib.auth.forms import PasswordChangeForm
import secrets
import string
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_duration
from .models import Task, Employee, Subscription, TaskComment, Notification, SubmissionToken, DirectMessage
from django.db import transaction, IntegrityError
from urllib.parse import urlencode
from .forms import TaskForm, RegistrationForm, LoginForm, EmployeeForm
from .decorators import superadmin_required, admin_required, coordinator_or_admin_required
from django.contrib import messages
from django.contrib.auth import get_user_model
from datetime import date, datetime, timedelta
from django.http import HttpResponse
from django.utils.timezone import now
import os
import xlsxwriter
from django.utils import timezone
from django.utils.dateparse import parse_duration
from django.db.models import F
import pytz
from django.core.paginator import Paginator
from django.http import JsonResponse
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.cache import never_cache
from django.views.csrf import csrf_failure as default_csrf_failure
from datetime import datetime, timedelta
from django.conf import settings
from django_q.tasks import async_task
from .tasks import (
    send_subscription_confirmation_email
)

import logging
logger = logging.getLogger(__name__)
User = get_user_model()


def get_user_company(user):
    """Company that scopes everything this user may see or change.
    SuperAdmin belongs to NO company (`''`).
    """
    if getattr(user, 'is_superadmin', False):
        return ''
    return getattr(user, 'company', '') or 'NTPL'


def is_superadmin_user(user):
    return bool(user and user.is_authenticated and getattr(user, 'is_superadmin', False))


def generate_temp_password(length=12):
    """Generate a clear, strong temporary password that satisfies all Django validators."""
    rng = secrets.SystemRandom()
    upper = 'ABCDEFGHJKLMNPQRSTUVWXYZ'
    lower = 'abcdefghijkmnopqrstuvwxyz'
    digits = '23456789'
    symbols = '@#$!%*'
    chars = (
        [rng.choice(upper) for _ in range(2)]
        + [rng.choice(lower) for _ in range(5)]
        + [rng.choice(digits) for _ in range(3)]
        + [rng.choice(symbols) for _ in range(2)]
    )
    while len(chars) < length:
        chars.append(rng.choice(lower + digits))
    rng.shuffle(chars)
    return ''.join(chars)


def _unique_username(base):
    clean = (base or 'user').strip()[:120] or 'user'
    candidate = clean
    idx = 1
    while User.objects.filter(username=candidate).exists():
        idx += 1
        candidate = f"{clean[:110]}_{idx}"
    return candidate


def provision_company_member(
    *, name, email, company, role='employee', phone_number='', address='', login_url=''
):
    """Create a login account (+ Employee profile for employee/coordinator) with an
    auto-generated temporary password and `must_change_password=True`.
    """
    from .tasks import dispatch_credentials_email_immediately

    clean_email = (email or '').strip()
    clean_company = (company or '').strip() or 'NTPL'
    clean_name = (name or '').strip() or clean_email.split('@')[0]

    if not clean_email:
        raise ValueError('Email is required.')
    if User.objects.filter(email__iexact=clean_email).exists():
        raise ValueError(f'An account with email "{clean_email}" already exists.')

    existing_emp = Employee.objects.filter(email__iexact=clean_email).first()
    if existing_emp and existing_emp.company and existing_emp.company != clean_company:
        raise ValueError(f'Email "{clean_email}" is already registered under another company.')
    if existing_emp and existing_emp.user_id:
        raise ValueError(f'An employee account with email "{clean_email}" already exists.')

    temp_password = generate_temp_password()
    is_comp_admin = (role == 'company_admin')
    is_coord = (role == 'coordinator')
    role_label = (
        'Company Admin' if is_comp_admin else ('Coordinator' if is_coord else 'Employee')
    )

    with transaction.atomic():
        user = User(
            username=_unique_username(clean_name),
            email=clean_email,
            company=clean_company,
            is_superadmin=False,
            is_superuser=is_comp_admin,
            is_staff=is_comp_admin,
            must_change_password=True,
        )
        user.set_password(temp_password)
        user.save()

        emp_obj = None
        if not is_comp_admin:
            if existing_emp:
                existing_emp.user = user
                existing_emp.name = clean_name
                existing_emp.email = clean_email
                existing_emp.phone_number = phone_number or existing_emp.phone_number
                existing_emp.address = address or existing_emp.address
                existing_emp.company = clean_company
                existing_emp.coordinator = is_coord
                existing_emp.save()
                emp_obj = existing_emp
            else:
                emp_obj = Employee.objects.create(
                    user=user,
                    name=clean_name,
                    email=clean_email,
                    phone_number=phone_number or '',
                    address=address or '',
                    company=clean_company,
                    coordinator=is_coord,
                )

    dispatch_credentials_email_immediately(
        email=clean_email,
        name=clean_name,
        temp_password=temp_password,
        company=clean_company,
        role_label=role_label,
        login_url=login_url,
    )
    return user, emp_obj, temp_password, role_label


def reset_member_temp_password(*, target_user, display_name, company, role_label, login_url=''):
    """Generate a new temporary password for an existing user and require change on next login."""
    from .tasks import dispatch_credentials_email_immediately

    temp_password = generate_temp_password()
    target_user.set_password(temp_password)
    target_user.must_change_password = True
    target_user.save(update_fields=['password', 'must_change_password'])
    dispatch_credentials_email_immediately(
        email=target_user.email,
        name=display_name or target_user.username or target_user.email,
        temp_password=temp_password,
        company=company,
        role_label=role_label,
        login_url=login_url,
    )
    return temp_password


def claim_submission(request):
    """Idempotency guard for POST forms.

    Every form renders a unique `idempotency_key`. The first request with a key
    wins; a double click / replayed request with the same key returns False so
    the caller can skip the duplicate work. Requests without a key are allowed
    (API clients, old pages).
    """
    key = (request.POST.get('idempotency_key') or '').strip()[:64]
    if not key:
        return True
    try:
        with transaction.atomic():
            SubmissionToken.objects.create(
                key=key,
                user=request.user if request.user.is_authenticated else None,
            )
    except IntegrityError:
        logger.info("Duplicate submission ignored (key=%s)", key)
        return False
    return True


def generate_task_id():
    """Human readable task id (ddmmYYYYHHMMSS) that is guaranteed unique.

    Two tasks created within the same second used to collide on the unique
    column and crash with a 500 error; a numeric suffix resolves the clash.
    """
    base = timezone.now().astimezone(pytz.timezone('Asia/Kolkata')).strftime('%d%m%Y%H%M%S')
    candidate, n = base, 1
    while Task.objects.filter(task_id=candidate).exists():
        n += 1
        candidate = f"{base}{n:02d}"
    return candidate


def get_company_task_or_404(request, task_id):
    """A task scoped to the user's company (SuperAdmin may access any company)."""
    if is_superadmin_user(request.user):
        return get_object_or_404(Task, id=task_id)
    return get_object_or_404(
        Task, id=task_id, employee__company=get_user_company(request.user)
    )


def get_company_employee_or_404(request, employee_id):
    """An employee scoped to the user's company (SuperAdmin may access any company)."""
    if is_superadmin_user(request.user):
        return get_object_or_404(Employee, id=employee_id)
    return get_object_or_404(
        Employee, id=employee_id, company=get_user_company(request.user)
    )


def remember_dashboard_page(request):
    """Remember which dashboard page/search the user was on (for 'Back')."""
    params = {}
    page = request.GET.get('page', '')
    if page.isdigit() and int(page) > 1:
        params['page'] = page
    search = request.GET.get('search', '').strip()
    if search:
        params['search'] = search
    url = reverse('dashboard')
    if params:
        url = f"{url}?{urlencode(params)}"
    request.session['dashboard_return_url'] = url


def get_dashboard_return_url(request):
    return request.session.get('dashboard_return_url') or reverse('dashboard')


def csrf_failure_view(request, reason=""):
    """Graceful handling for double-clicked or stale-tab login/register POSTs.

    When a user double-clicks Login, the first POST succeeds and rotates the
    CSRF cookie; the second in-flight POST carries the pre-login token. Instead
    of showing a raw 403 error page, send already-authenticated users to the
    dashboard and unauthenticated users back to a fresh login page.
    """
    if request.path in ('/', '/login_register/'):
        if getattr(request, 'user', None) is not None and request.user.is_authenticated:
            return redirect('dashboard')
        request.session['login_error'] = 'Your page session refreshed. Please sign in again.'
        return redirect('login_register')
    return default_csrf_failure(request, reason=reason)


@never_cache
@ensure_csrf_cookie
def login_register_view(request):
    active_form = None
    if request.method == 'POST':
        if 'login' in request.POST:  # Distinguish between login and register forms
            active_form = 'login'
            login_form = LoginForm(request.POST)
            register_form = RegistrationForm()

            if login_form.is_valid():
                email = login_form.cleaned_data['email']
                password = login_form.cleaned_data['password']
                user = authenticate(request, email=email, password=password)
                if user is not None:
                    login(request, user)
                    is_employee = Employee.objects.filter(email__iexact=user.email).exists()
                    request.session['is_employee'] = is_employee
                    if getattr(user, 'must_change_password', False):
                        return redirect('change_password')
                    if is_superadmin_user(user):
                        return redirect('superadmin_panel')
                    return redirect('dashboard')

            request.session['login_error'] = 'Invalid email or password.'
            return redirect('login_register')

        elif 'register' in request.POST:
            # Public self-registration is disabled: SuperAdmin provisions Company Admins
            # and Company Admins provision Employees / Coordinators.
            request.session['login_error'] = (
                'Self-registration is disabled. Please contact your Company Administrator for login credentials.'
            )
            return redirect('login_register')

    # Retrieve session errors if any (GET request)
    login_session_error = request.session.pop('login_error', None)

    context = {
        'login_form': LoginForm(),
        'active_form': 'login',
        'login_error': login_session_error or '',
    }
    return render(request, 'login_register.html', context)

def logout_view(request):
    logout(request)
    return redirect('login_register')

def _resolve_user_for_employee(emp):
    if not emp:
        return None
    if emp.user_id:
        return emp.user
    if emp.email:
        return User.objects.filter(email__iexact=emp.email).first()
    return None


def create_task_notifications(task, actor_user, sender_name, sender_role, title, message, notify_target='employee'):
    recipients = {}
    if notify_target in ('employee', 'all'):
        emp_user = _resolve_user_for_employee(task.employee)
        if emp_user and emp_user.id != actor_user.id:
            recipients[emp_user.id] = emp_user

    if notify_target in ('managers', 'all'):
        company = task.employee.company if task.employee else getattr(actor_user, 'company', '')
        for coord_emp in Employee.objects.filter(company=company, coordinator=True).select_related('user'):
            u = _resolve_user_for_employee(coord_emp)
            if u and u.id != actor_user.id:
                recipients[u.id] = u
        for admin_u in User.objects.filter(is_superuser=True, is_superadmin=False):
            if get_user_company(admin_u) == (company or get_user_company(actor_user)) and admin_u.id != actor_user.id:
                recipients[admin_u.id] = admin_u

    if not recipients:
        return

    task_link = reverse('task_view', args=[task.id])
    Notification.objects.bulk_create([
        Notification(
            recipient=u,
            sender_name=sender_name,
            sender_role=sender_role,
            task=task,
            title=title[:200],
            message=message,
            link=task_link,
        )
        for u in recipients.values()
    ])


def get_available_companies(default_company=''):
    companies = set()
    if default_company and default_company != 'ALL':
        companies.add(default_company)
    for c in User.objects.filter(is_superadmin=False).exclude(company='').values_list('company', flat=True).distinct():
        if c:
            companies.add(c)
    for c in Employee.objects.exclude(company='').exclude(company='TO_BE_ASSIGNED').values_list('company', flat=True).distinct():
        if c:
            companies.add(c)
    for c in Subscription.objects.exclude(company='').values_list('company', flat=True).distinct():
        if c:
            companies.add(c)
    return sorted(companies)


def get_active_company(request):
    """Company Admin, Coordinator, and Employee are strictly locked to their own company.
    Platform SuperAdmin (`is_superadmin=True`) has NO company and views `'ALL'` by default,
    with the ability to filter by any specific company.
    """
    if not is_superadmin_user(request.user):
        user_company = get_user_company(request.user)
        return user_company, [user_company]

    companies = ['ALL'] + get_available_companies('')
    req_company = (request.GET.get('company') or '').strip()
    if req_company and req_company in companies:
        request.session['superadmin_selected_company'] = req_company
        return req_company, companies
    saved = request.session.get('superadmin_selected_company')
    if saved and saved in companies:
        return saved, companies
    return 'ALL', companies


@admin_required
def update_coordinator(request, employee_id):
    if request.method == "POST":
        try:
            employee = get_company_employee_or_404(request, employee_id)
            
            # Try to get data from POST first
            coordinator_status = request.POST.get("coordinator", None)
            
            # If not in POST, try to parse from body
            if coordinator_status is None and request.body:
                import json
                try:
                    data = json.loads(request.body)
                    coordinator_status = data.get("coordinator", "false")
                except json.JSONDecodeError:
                    # If not JSON, try to parse URL-encoded data
                    from urllib.parse import parse_qs
                    body_data = parse_qs(request.body.decode('utf-8'))
                    coordinator_status = body_data.get("coordinator", ["false"])[0]
            
            # Convert string to boolean
            if isinstance(coordinator_status, str):
                coordinator_status = coordinator_status.lower() == "true"
            
            employee.coordinator = coordinator_status
            employee.save()
            print(f"{employee.name} {'Set as' if employee.coordinator else 'Removed as'} Coordinator")
            return JsonResponse({"success": True, "coordinator": employee.coordinator})
        except Exception as e:
            return JsonResponse({"success": False, "error": str(e)})
    return JsonResponse({"success": False, "error": "Invalid request"})

@login_required
def dashboard_view(request):
    from .tasks import dispatch_initial_email_immediately

    user = request.user
    company, available_companies = get_active_company(request)

    if request.method == 'GET':
        remember_dashboard_page(request)

    # Determine role
    is_admin = user.is_superuser
    employee = (
        Employee.objects.filter(user=user).first()
        or Employee.objects.filter(email__iexact=user.email).first()
    )

    if is_admin:
        # SuperAdmin with 'ALL' sees platform-wide tasks; Company Admin sees only their company
        tasks_qs = Task.objects.all() if (is_superadmin_user(user) and company == 'ALL') else Task.objects.filter(employee__company=company)
        tasks = tasks_qs.select_related('employee').order_by('-date_added')
        is_coordinator = True
        is_employee = False
    elif employee and employee.coordinator:
        # Coordinator sees all tasks in their company
        tasks = Task.objects.filter(
            employee__company=company
        ).select_related('employee').order_by('-date_added')
        is_coordinator = True
        is_employee = False
    elif employee:
        # Regular employee sees ONLY their own tasks
        tasks = Task.objects.filter(
            employee=employee
        ).select_related('employee').order_by('-date_added')
        is_coordinator = False
        is_employee = True
    else:
        tasks = Task.objects.none()
        is_coordinator = False
        is_employee = True

    # HANDLE TASK FORM & EMPLOYEE FORM
    form = TaskForm(user=request.user)
    if is_admin:
        form.fields['employee'].queryset = (
            Employee.objects.all() if (is_superadmin_user(user) and company == 'ALL')
            else Employee.objects.filter(company=company)
        )
    form_has_errors = False
    employee_form = EmployeeForm()

    if request.method == 'POST':
        if 'taskForm' in request.POST and (is_admin or is_coordinator):
            form = TaskForm(user=request.user, data=request.POST)
            if is_admin:
                form.fields['employee'].queryset = (
                    Employee.objects.all() if (is_superadmin_user(user) and company == 'ALL')
                    else Employee.objects.filter(company=company)
                )
            if form.is_valid():
                if not claim_submission(request):
                    # Double click / replayed request: the task was already created.
                    return redirect(f'{reverse("dashboard")}?task_added=true')
                task = form.save(commit=False)
                task.date_added = timezone.now()
                task.task_id = generate_task_id()
                task.save()
                dispatch_initial_email_immediately(task.id)
                sender_role = 'Admin' if is_admin else 'Coordinator'
                sender_name = employee.name if employee else (user.username or user.email)
                create_task_notifications(
                    task=task,
                    actor_user=user,
                    sender_name=sender_name,
                    sender_role=sender_role,
                    title=f"New Task Assigned: {task.title}",
                    message=f"{sender_name} assigned you a new task (Deadline: {task.submission_date}).",
                    notify_target='employee',
                )
                return redirect(f'{reverse("dashboard")}?task_added=true')
            else:
                form_has_errors = True
        elif 'addEmployeeForm' in request.POST and is_admin:
            if not claim_submission(request):
                return redirect(f'{reverse("dashboard")}?employee_added=true')
            emp_name = (request.POST.get('name') or '').strip()
            emp_email = (request.POST.get('email') or '').strip()
            emp_phone = (request.POST.get('phone_number') or '').strip()
            emp_addr = (request.POST.get('address') or '').strip()
            emp_role = request.POST.get('role') if request.POST.get('role') in ('employee', 'coordinator') else 'employee'
            target_company = (
                (request.POST.get('target_company') or '').strip()
                if (is_superadmin_user(user) and company == 'ALL')
                else company
            )
            if not target_company or target_company == 'ALL':
                messages.error(request, 'Please select a company for the new employee.')
                return redirect('dashboard')
            try:
                login_url = request.build_absolute_uri(reverse('login_register'))
                _, new_emp, temp_pw, role_label = provision_company_member(
                    name=emp_name,
                    email=emp_email,
                    company=target_company,
                    role=emp_role,
                    phone_number=emp_phone,
                    address=emp_addr,
                    login_url=login_url,
                )
                request.session['provisioned_credentials'] = {
                    'name': new_emp.name,
                    'email': new_emp.email,
                    'password': temp_pw,
                    'role': role_label,
                    'company': target_company,
                }
                return redirect(f'{reverse("dashboard")}?employee_added=true')
            except ValueError as err:
                messages.error(request, str(err))

    # SEARCH
    search_query = request.GET.get('search', '')
    if search_query:
        tasks = tasks.filter(title__icontains=search_query)

    # Pagination
    paginator = Paginator(tasks, 10)  # Show 10 tasks per page
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    context = {
        'tasks': page_obj,
        'is_admin': is_admin,
        'is_superuser': is_admin,
        'is_coordinator': is_coordinator,
        'is_employee': is_employee,
        'employee': employee,
        'today': date.today(),
        'search_query': search_query,
        'form': form,
        'form_has_errors': form_has_errors,
        'employee_form': employee_form,
        'selected_company': company,
        'available_companies': available_companies,
        'provisioned_credentials': (
            request.session.pop('provisioned_credentials', None)
            if request.method == 'GET' else None
        ),
    }
    return render(request, 'dashboard.html', context)
     
@admin_required
def add_employee_view(request):
    company, available_companies = get_active_company(request)
    real_companies = [c for c in available_companies if c != 'ALL']
    error_message = ''

    if request.method == 'POST':
        if not claim_submission(request):
            return redirect('employee_list')
        emp_name = (request.POST.get('name') or '').strip()
        emp_email = (request.POST.get('email') or '').strip()
        emp_phone = (request.POST.get('phone_number') or '').strip()
        emp_addr = (request.POST.get('address') or '').strip()
        emp_role = request.POST.get('role') if request.POST.get('role') in ('employee', 'coordinator') else 'employee'
        target_company = (
            (request.POST.get('target_company') or '').strip()
            if (is_superadmin_user(request.user) and company == 'ALL')
            else company
        )
        if not emp_name or not emp_email or not emp_phone:
            error_message = 'Name, Email, and Phone Number are required.'
        elif not target_company or target_company == 'ALL':
            error_message = 'Please select which company this employee belongs to.'
        else:
            try:
                login_url = request.build_absolute_uri(reverse('login_register'))
                _, employee, temp_pw, role_label = provision_company_member(
                    name=emp_name,
                    email=emp_email,
                    company=target_company,
                    role=emp_role,
                    phone_number=emp_phone,
                    address=emp_addr,
                    login_url=login_url,
                )
                request.session['provisioned_credentials'] = {
                    'name': employee.name,
                    'email': employee.email,
                    'password': temp_pw,
                    'role': role_label,
                    'company': target_company,
                }
                return redirect('employee_list')
            except ValueError as err:
                error_message = str(err)

    form = EmployeeForm()
    return render(request, 'add_employee.html', {
        'form': form,
        'selected_company': company,
        'real_companies': real_companies,
        'error_message': error_message,
    })

 
@admin_required
def edit_employee_view(request, employee_id):
    """Only an Admin can change an employee's details (own company only)."""
    employee = get_company_employee_or_404(request, employee_id)
    # Resolve the linked login account BEFORE the form mutates the instance.
    linked_user = _resolve_user_for_employee(employee)

    if request.method == 'POST':
        if 'reset_password' in request.POST:
            if not claim_submission(request):
                return redirect('employee_list')
            login_url = request.build_absolute_uri(reverse('login_register'))
            role_label = 'Coordinator' if employee.coordinator else 'Employee'
            if linked_user is None:
                temp_pw = generate_temp_password()
                linked_user = User(
                    username=_unique_username(employee.name),
                    email=employee.email,
                    company=employee.company,
                    is_superadmin=False,
                    is_superuser=False,
                    must_change_password=True,
                )
                linked_user.set_password(temp_pw)
                linked_user.save()
                employee.user = linked_user
                employee.save(update_fields=['user'])
                from .tasks import dispatch_credentials_email_immediately
                dispatch_credentials_email_immediately(
                    email=employee.email,
                    name=employee.name,
                    temp_password=temp_pw,
                    company=employee.company,
                    role_label=role_label,
                    login_url=login_url,
                )
            else:
                temp_pw = reset_member_temp_password(
                    target_user=linked_user,
                    display_name=employee.name,
                    company=employee.company,
                    role_label=role_label,
                    login_url=login_url,
                )
            request.session['provisioned_credentials'] = {
                'name': employee.name,
                'email': employee.email,
                'password': temp_pw,
                'role': f'{role_label} (Password Reset)',
                'company': employee.company,
            }
            return redirect('employee_list')

        form = EmployeeForm(request.POST, instance=employee)
        if form.is_valid():
            new_email = form.cleaned_data['email']
            if linked_user and new_email.lower() != (linked_user.email or '').lower():
                if User.objects.filter(email__iexact=new_email).exclude(pk=linked_user.pk).exists():
                    form.add_error('email', 'Another account already uses this email.')
            if not form.errors:
                if not claim_submission(request):
                    return redirect('employee_list')
                with transaction.atomic():
                    saved = form.save()
                    if linked_user and linked_user.email != saved.email:
                        linked_user.email = saved.email
                        linked_user.save(update_fields=['email'])
                messages.success(request, f'{saved.name} updated successfully.')
                return redirect('employee_list')
    else:
        form = EmployeeForm(instance=employee)

    return render(request, 'edit_employee.html', {
        'form': form,
        'employee': employee,
        'selected_company': employee.company,
    })


@login_required
def task_view(request, task_id):
    task = get_object_or_404(Task, id=task_id)
    user = request.user
    is_admin = user.is_superuser
    employee = (
        Employee.objects.filter(user=user).first()
        or Employee.objects.filter(email__iexact=user.email).first()
    )
    is_coordinator = bool(is_admin or (employee and employee.coordinator))
    is_employee = bool(not is_admin and not is_coordinator)

    # Strict tenant & role isolation on task details/actions.
    # Company Admin and Coordinator are limited to their OWN company; SuperAdmin can oversee all.
    if is_superadmin_user(user):
        pass
    elif is_coordinator:
        if not task.employee or task.employee.company != get_user_company(user):
            messages.error(request, 'Access denied. You cannot access another company\'s task.')
            return redirect('dashboard')
    else:
        if not employee or task.employee_id != employee.id:
            messages.error(request, 'Access denied. You can only view your own tasks.')
            return redirect('dashboard')

    if request.method == 'GET':
        Notification.objects.filter(
            recipient=user,
            task=task,
            is_read=False,
        ).update(is_read=True)

    form = TaskForm(instance=task)
    comment_error = ''

    if request.method == 'POST':
        if 'add_comment' in request.POST:
            comment_message = request.POST.get('comment_message', '').strip()
            if not comment_message:
                comment_error = 'Please enter a message before sending.'
            else:
                if not claim_submission(request):
                    return redirect('task_view', task_id=task.id)
                if is_admin:
                    role_label = 'Admin'
                elif is_coordinator:
                    role_label = 'Coordinator'
                else:
                    role_label = 'Employee'
                display_name = employee.name if employee else (user.username or user.email)
                TaskComment.objects.create(
                    task=task,
                    author=user,
                    author_name=display_name,
                    author_role=role_label,
                    message=comment_message,
                )
                target = 'managers' if is_employee else 'employee'
                notif_title = f"New Query on {task.title}" if is_employee else f"New Reply on {task.title}"
                create_task_notifications(
                    task=task,
                    actor_user=user,
                    sender_name=display_name,
                    sender_role=role_label,
                    title=notif_title,
                    message=comment_message[:140],
                    notify_target=target,
                )
                return redirect('task_view', task_id=task.id)
        elif is_employee and 'mark_as_completed' in request.POST:
            overdue_reason = request.POST.get('overdue_reason', '').strip()
            if not overdue_reason and task.submission_date <= datetime.now().date():
                form.add_error('overdue_reason', 'Reason for overdue is required if you mark the task as completed.')
            else:
                if not claim_submission(request):
                    return redirect('task_view', task_id=task.id)
                task.employee_marked_completed = True
                task.rework_date = None
                task.completed_date = timezone.now()
                task.overdue_reason = overdue_reason
                task.save()
                display_name = employee.name if employee else (user.username or user.email)
                create_task_notifications(
                    task=task,
                    actor_user=user,
                    sender_name=display_name,
                    sender_role='Employee',
                    title=f"Task Ready for Verification: {task.title}",
                    message=f"{display_name} marked this task as completed.",
                    notify_target='managers',
                )
                return redirect('task_view', task_id=task.id)
        elif (is_admin or is_coordinator) and 'complete_task' in request.POST:
            if task.completed or not claim_submission(request):
                return redirect('task_view', task_id=task.id)
            task.completed = True
            task.completed_at = timezone.now()
            task.completed_by = user
            task.save()
            role_label = 'Admin' if is_admin else 'Coordinator'
            display_name = employee.name if employee else (user.username or user.email)
            create_task_notifications(
                task=task,
                actor_user=user,
                sender_name=display_name,
                sender_role=role_label,
                title=f"Task Verified Complete: {task.title}",
                message=f"{display_name} verified and completed this task.",
                notify_target='employee',
            )
            return redirect('task_view', task_id=task.id)
        elif (is_admin or is_coordinator) and 'rework_task' in request.POST:
            if not claim_submission(request):
                return redirect('task_view', task_id=task.id)
            task.rework_by = user
            task.rework_date = timezone.now()
            task.next_reminder_date = timezone.now() + task.remind_every
            task.save()
            role_label = 'Admin' if is_admin else 'Coordinator'
            display_name = employee.name if employee else (user.username or user.email)
            create_task_notifications(
                task=task,
                actor_user=user,
                sender_name=display_name,
                sender_role=role_label,
                title=f"Rework Requested: {task.title}",
                message=f"{display_name} requested rework on this task.",
                notify_target='employee',
            )
            return redirect('task_view', task_id=task.id)

    comments = task.comments.select_related('author').all()

    company_scope = task.employee.company if task.employee_id else get_user_company(user)
    company_employees = Employee.objects.filter(company=company_scope).order_by('name') if company_scope else Employee.objects.all().order_by('name')

    context = {
        'task': task,
        'comments': comments,
        'comment_error': comment_error,
        'today': now().astimezone(pytz.timezone('Asia/Kolkata')).date(),
        'is_admin': is_admin,
        'is_coordinator': is_coordinator,
        'is_employee': is_employee,
        'form': form,
        'employee': employee,
        'company_employees': company_employees,
        'remind_choices': Task.REMIND_CHOICES,
        'dashboard_url': get_dashboard_return_url(request),
    }
    return render(request, 'task_view.html', context)

 
@admin_required
def delete_task_view(request, task_id):
    # Only tasks of the admin's own company can be touched (404 otherwise)
    task = get_company_task_or_404(request, task_id)

    # Check if the user is authorized to delete the task (e.g., only employers)
    if not request.user.is_superuser:
        return HttpResponse("Unauthorized", status=401)  # Return an unauthorized response

    # Delete the task
    task.delete()

    # Go back to the same dashboard page/search the admin was on
    return redirect(get_dashboard_return_url(request))

 
@admin_required
def set_incomplete_view(request, task_id):
    # Only tasks of the admin's own company can be touched (404 otherwise)
    task = get_company_task_or_404(request, task_id)

    # Check if the user is authorized to set the task as incomplete
    # For example, only employers or users with specific permissions can do this
    if not request.user.is_superuser:
        return HttpResponse("Unauthorized", status=401)  # Return an unauthorized response

    # Set the task as incomplete and resume recurring reminders
    task.completed = False
    task.employee_marked_completed = False
    task.rework_date = None
    task.next_reminder_date = timezone.now() + task.remind_every
    task.save()

    # Redirect to the task view or any other appropriate page after updating
    return redirect('task_view', task_id=task.id)

 
@coordinator_or_admin_required
def employee_list_view(request):
    from django.db.models import Q
    company, available_companies = get_active_company(request)
    user_email = request.user
    is_superuser = user_email.is_superuser
    
    employee = None
    is_employee = False

    if not is_superuser:
        try:
            employee = (Employee.objects.filter(user=request.user).first() or Employee.objects.get(email__iexact=request.user.email))
            is_employee = True
            if not employee.coordinator:
                return redirect('dashboard')
        except Employee.DoesNotExist:
            employee = None
    
    employees = (
        Employee.objects.all() if (is_superadmin_user(request.user) and company == 'ALL')
        else Employee.objects.filter(company=company)
    )
    search_query = request.GET.get('search', '').strip()
    if search_query:
        employees = employees.filter(
            Q(name__icontains=search_query) | Q(email__icontains=search_query)
        )
    employees_list = list(employees)
    emails_lower = [(e.email or '').lower() for e in employees_list if e.email]
    uid_by_email = {
        (em or '').lower(): uid
        for uid, em in User.objects.filter(email__in=[e.email for e in employees_list if e.email]).values_list('id', 'email')
    }
    if len(uid_by_email) < len(emails_lower):
        for u_obj in User.objects.all().only('id', 'email'):
            if (u_obj.email or '').lower() in emails_lower:
                uid_by_email[(u_obj.email or '').lower()] = u_obj.id
    for emp_item in employees_list:
        emp_item.chat_user_id = emp_item.user_id or uid_by_email.get((emp_item.email or '').lower())

    return render(request, 'employee_list.html', {
        'employees': employees_list,
        'is_employee': is_employee,
        'is_superuser': is_superuser,
        'employee': employee,
        'search_query': search_query,
        'selected_company': company,
        'available_companies': available_companies,
        'provisioned_credentials': (
            request.session.pop('provisioned_credentials', None)
            if request.method == 'GET' else None
        ),
    })

 
@admin_required
def confirm_remove_employee(request, id):
    employee = get_company_employee_or_404(request, id)
    if request.method == 'POST':
        linked_user = _resolve_user_for_employee(employee)
        employee.delete()
        if (
            linked_user
            and linked_user.pk != request.user.pk
            and not getattr(linked_user, 'is_superadmin', False)
        ):
            linked_user.delete()
        messages.success(request, 'Employee removed successfully.')
        return redirect('employee_list')

    return render(request, 'confirm_remove_employee.html', {'employee': employee})

 
@coordinator_or_admin_required
def employee_progress(request, employee_id):
    from datetime import date

    # Tenant isolation: Admin and Coordinator can only view their own company's employees
    employee = get_company_employee_or_404(request, employee_id)
    today = date.today()

    tasks = Task.objects.filter(employee=employee).order_by('-date_added')

    # Simple DB counts - no matplotlib needed
    total = tasks.count()
    completed = tasks.filter(completed=True).count()
    overdue = tasks.filter(completed=False, submission_date__lt=today).count()
    pending = tasks.filter(completed=False, submission_date__gte=today).count()

    context = {
        'employee': employee,
        'tasks': tasks,
        'today': today,
        'total': total,
        'completed': completed,
        'overdue': overdue,
        'pending': pending,
        'is_superuser': request.user.is_superuser,
        'coordinator': employee.coordinator,
    }
    return render(request, 'employee_progress.html', context)

 
def generate_summary(summary_date):
    if isinstance(summary_date, str):
        summary_date = datetime.strptime(summary_date, '%Y-%m-%d').date()
    elif isinstance(summary_date, datetime):
        summary_date = summary_date.date()

    start_date = timezone.make_aware(datetime.combine(summary_date, datetime.min.time())) if timezone.is_aware(timezone.now()) else datetime.combine(summary_date, datetime.min.time())
    end_date = timezone.make_aware(datetime.combine(summary_date, datetime.max.time())) if timezone.is_aware(timezone.now()) else datetime.combine(summary_date, datetime.max.time())

    created_tasks = Task.objects.filter(date_added__range=(start_date, end_date))
    completed_tasks = Task.objects.filter(completed=True, completed_date__range=(start_date, end_date))
    overdue_tasks = Task.objects.filter(submission_date__lt=summary_date, completed=False)

    summary = {
        'date': summary_date,
        'created_tasks': created_tasks,
        'completed_tasks': completed_tasks,
        'overdue_tasks': overdue_tasks,
    }

    return summary

def get_filtered_tasks(company, start_date=None,
                       end_date=None, status_filter=None):
    """
    Single source of truth for report queries.
    Always filters by company at DB level.
    """
    from django.db.models import Q
    from datetime import date

    # Base query — scoped to company (unless SuperAdmin requests 'ALL' companies)
    queryset = (
        Task.objects.all() if company == 'ALL'
        else Task.objects.filter(employee__company=company)
    )

    # Date range filter
    if start_date:
        queryset = queryset.filter(
            Q(date_added__date__gte=start_date) |
            Q(completed_date__date__gte=start_date)
        )
    if end_date:
        queryset = queryset.filter(
            Q(date_added__date__lte=end_date) |
            Q(submission_date__lte=end_date)
        )

    # Status filter at DB level (not Python)
    today = date.today()
    if status_filter == 'completed':
        queryset = queryset.filter(completed=True)
    elif status_filter == 'pending':
        queryset = queryset.filter(
            completed=False,
            submission_date__gte=today
        )
    elif status_filter == 'overdue':
        queryset = queryset.filter(
            completed=False,
            submission_date__lt=today
        )
    elif status_filter == 'completed_overdue':
        queryset = queryset.filter(
            completed=True,
            completed_date__date__gt=F('submission_date')
        )

    # Always ordered — never random
    return queryset.order_by('-date_added').distinct()

@coordinator_or_admin_required
def summary_report(request):
    user_email = request.user
    is_superuser = user_email.is_superuser
    company, available_companies = get_active_company(request)
    employee = None
    is_employee = False

    if not is_superuser:
        try:
            employee = (Employee.objects.filter(user=request.user).first() or Employee.objects.get(email__iexact=request.user.email))
            is_employee = True
            if not employee.coordinator:
                return redirect('dashboard')
        except Employee.DoesNotExist:
            employee = None
            print(f"No employee record found for user: {user_email}")

    today = datetime.now().date()
    start_date_str = request.GET.get('start_date')
    end_date_str = request.GET.get('end_date')
    selected_date_str = request.GET.get('date') or today.strftime('%Y-%m-%d')
    report_type = request.GET.get('report_type') or request.GET.get('filter', 'daily')
    status_filter = request.GET.get('status_filter') or request.GET.get('status', 'all')

    selected_date = datetime.strptime(selected_date_str, '%Y-%m-%d').date()

    if start_date_str and end_date_str:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
    elif start_date_str:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = start_date
    elif end_date_str:
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
        start_date = end_date
    elif report_type == 'weekly':
        start_date = selected_date - timedelta(days=selected_date.weekday())
        end_date = start_date + timedelta(days=6)
    elif report_type == 'monthly':
        start_date = selected_date.replace(day=1)
        end_date = (start_date + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    else:  # Daily / default
        start_date = selected_date
        end_date = selected_date

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    tasks = get_filtered_tasks(
        company=company,
        start_date=start_date,
        end_date=end_date,
        status_filter=status_filter,
    )

    return render(request, 'summary_report.html', {
        'tasks': tasks,
        'all_tasks': tasks,
        'selected_date': selected_date,
        'start_date': start_date,
        'end_date': end_date,
        'report_type': report_type,
        'status_filter': status_filter,
        'is_employee': is_employee,
        'is_superuser': is_superuser,
        'employee': employee,
        'selected_company': company,
        'available_companies': available_companies,
    })

def remove_timezone_from_datetime(dt):
    """Remove timezone information from a datetime object."""
    if dt is not None:
        return dt.replace(tzinfo=None)
    return dt

@login_required
@coordinator_or_admin_required
def download_summary_report(request, date=None, report_type='daily', status_filter='all'):
    company, _ = get_active_company(request)
    start_date_str = request.POST.get('start_date') or request.GET.get('start_date')
    end_date_str = request.POST.get('end_date') or request.GET.get('end_date')
    date_str = date or request.POST.get('date') or request.GET.get('date') or datetime.now().strftime('%Y-%m-%d')
    report_type = request.POST.get('report_type') or request.GET.get('report_type') or request.GET.get('filter') or report_type
    status_filter = request.POST.get('status_filter') or request.GET.get('status_filter') or request.GET.get('status') or status_filter
    selected_date = datetime.strptime(date_str, '%Y-%m-%d').date()

    if start_date_str and end_date_str:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
    elif start_date_str:
        start_date = datetime.strptime(start_date_str, '%Y-%m-%d').date()
        end_date = start_date
    elif end_date_str:
        end_date = datetime.strptime(end_date_str, '%Y-%m-%d').date()
        start_date = end_date
    elif report_type == 'weekly':
        start_date = selected_date - timedelta(days=selected_date.weekday())
        end_date = start_date + timedelta(days=6)
    elif report_type == 'monthly':
        start_date = selected_date.replace(day=1)
        end_date = (start_date + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    else:  # Daily
        start_date = selected_date
        end_date = selected_date

    if start_date > end_date:
        start_date, end_date = end_date, start_date

    tasks = get_filtered_tasks(company, start_date, end_date, status_filter)

    # Create an in-memory output file for the new workbook.
    output = HttpResponse(content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    output['Content-Disposition'] = f'attachment; filename="summary_report_{start_date}_to_{end_date}_{status_filter}.xlsx"'

    # Create an Excel workbook and worksheet
    workbook = xlsxwriter.Workbook(output, {'in_memory': True})
    worksheet = workbook.add_worksheet()

    # Define the columns
    columns = [
        'Task ID','Task Title', 'Description', 'Client Company','Phone Number','Email',
        'Date Added', 'Submission Date', 'Completed Date', 'Status', 'Employee', 'Overdue_Reason'
    ]

    # Write the column headers
    for col_num, column_title in enumerate(columns):
        worksheet.write(0, col_num, column_title)

    # Write the data
    for row_num, task in enumerate(tasks, start=1):
        status = 'Pending'
        if task.completed:
            if task.completed_date and task.completed_date.date() and task.completed_date.date() > task.submission_date:
                status = 'Completed Overdue'
            else:
                status = 'Completed'
        elif task.submission_date < selected_date:
            status = 'Overdue'

        row = [
            task.task_id, task.title, task.description, task.client_company, task.client_phone_number, task.email,
            remove_timezone_from_datetime(task.date_added),
            task.submission_date.strftime('%Y-%m-%d') if task.submission_date else 'Missing Date',
            remove_timezone_from_datetime(task.completed_at) if task.completed_at else '',
            status, str(task.employee), task.overdue_reason
        ]

        for col_num, cell_value in enumerate(row):
            if isinstance(cell_value, datetime):
                cell_value = cell_value.strftime('%Y-%m-%d %H:%M:%S')  # Format datetime for Excel
            worksheet.write(row_num, col_num, cell_value)

    # Close the workbook
    workbook.close()
    
    return output

@coordinator_or_admin_required
def subscriptions(request):
                # Check if user is superuser first
    user_email = request.user
    is_superuser = user_email.is_superuser
    
    # Default values
    employee = None
    is_employee = False
    current_time = timezone.now()

    # Try to fetch the employee object if the user is not a superuser
    if not is_superuser:
        try:
            employee = (Employee.objects.filter(user=request.user).first() or Employee.objects.get(email__iexact=request.user.email))
            is_employee = True
        except Employee.DoesNotExist:
            # Handle the case where the user is not linked to an employee
            employee = None
            print(f"No employee record found for user: {user_email}")

    from django.db.models import Q
    company, available_companies = get_active_company(request)
    subscriptions_list = (
        Subscription.objects.all() if (is_superadmin_user(request.user) and company == 'ALL')
        else Subscription.objects.filter(company=company)
    ).order_by('-start_date')

    search_query = request.GET.get('search', '').strip()
    if search_query:
        subscriptions_list = subscriptions_list.filter(
            Q(customer_name__icontains=search_query) |
            Q(subscription_type__icontains=search_query) |
            Q(customer_email__icontains=search_query) |
            Q(description__icontains=search_query)
        )
    
    # Pagination
    paginator = Paginator(subscriptions_list, 10)  # Show 10 subscriptions per page
    page_number = request.GET.get('page')
    page_obj = paginator.get_page(page_number)

    if request.user.is_superuser:
        context = {
            'subscriptions': page_obj,
            'reminder_choices': Subscription.REMINDER_CHOICES,
            'now': current_time,
            'is_employee': is_employee,
            'is_superuser': is_superuser,
            'employee': employee,
            'search_query': search_query,
            'selected_company': company,
            'available_companies': available_companies,
        }
        return render(request, 'subscriptions.html', context)
    
    # For regular users, check employee status
    try:
        employee = Employee.objects.filter(user=request.user).first() or Employee.objects.get(email__iexact=request.user.email)
        if not employee.coordinator:
            return redirect('dashboard')
            
        context = {
            'employee': employee,
            'subscriptions': page_obj,
            'reminder_choices': Subscription.REMINDER_CHOICES,
            'now': current_time,
            'is_employee': is_employee,
            'is_superuser': is_superuser,
            'search_query': search_query,
            'selected_company': company,
        }
        return render(request, 'subscriptions.html', context)
    except Employee.DoesNotExist:
        if request.user.is_superuser:
            context = {
                'subscriptions': page_obj,
                'reminder_choices': Subscription.REMINDER_CHOICES,
                'now': current_time,
                'is_employee': is_employee,
                'is_superuser': is_superuser,
                'employee': employee
            }
            return render(request, 'subscriptions.html', context)

        else:
            return redirect('dashboard')

@coordinator_or_admin_required
def add_subscription(request):
    # Check if user is superuser first
    if request.user.is_superuser:
        if request.method == 'POST':
            if not claim_submission(request):
                return redirect('subscriptions')
            # Convert end_date string (YYYY-MM-DD or ISO YYYY-MM-DDTHH:MM) to aware datetime
            raw_end_date = request.POST['end_date']
            end_date = datetime.fromisoformat(raw_end_date)
            if 'T' not in raw_end_date and ' ' not in raw_end_date:
                end_date = end_date.replace(hour=23, minute=59, second=59)
            if timezone.is_naive(end_date):
                end_date = timezone.make_aware(end_date)
            
            target_sub_company = get_active_company(request)[0]
            if target_sub_company == 'ALL':
                target_sub_company = (request.POST.get('company') or '').strip() or 'NTPL'
            subscription = Subscription.objects.create(
                subscription_type=request.POST['subscription_type'],
                description=request.POST['description'],
                ending_reminder=request.POST['ending_reminder'],
                customer_name=request.POST['customer_name'],
                customer_email=request.POST['customer_email'],
                customer_phone=request.POST['customer_phone'],
                end_date=end_date,
                company=target_sub_company,
            )
            async_task(send_subscription_confirmation_email, subscription.id)
            return redirect('subscriptions')
        return redirect('subscriptions')

    # For non-superusers, check employee status
    try:
        employee = Employee.objects.filter(user=request.user).first() or Employee.objects.get(email__iexact=request.user.email)
        if not employee.coordinator:
            return redirect('dashboard')
            
        if request.method == 'POST':
            if not claim_submission(request):
                return redirect('subscriptions')
            # Convert end_date string (YYYY-MM-DD or ISO YYYY-MM-DDTHH:MM) to aware datetime
            raw_end_date = request.POST['end_date']
            end_date = datetime.fromisoformat(raw_end_date)
            if 'T' not in raw_end_date and ' ' not in raw_end_date:
                end_date = end_date.replace(hour=23, minute=59, second=59)
            if timezone.is_naive(end_date):
                end_date = timezone.make_aware(end_date)
            
            subscription = Subscription.objects.create(
                subscription_type=request.POST['subscription_type'],
                description=request.POST['description'],
                ending_reminder=request.POST['ending_reminder'],
                customer_name=request.POST['customer_name'],
                customer_email=request.POST['customer_email'],
                customer_phone=request.POST['customer_phone'],
                end_date=end_date,
                company=get_user_company(request.user),
            )
            async_task(send_subscription_confirmation_email, subscription.id)
            return redirect('subscriptions')
            
        return redirect('subscriptions')
    except Employee.DoesNotExist:
        return redirect('dashboard')

@login_required
def notifications_poll(request):
    qs = Notification.objects.filter(recipient=request.user)
    unread_count = qs.filter(is_read=False).count()
    items = [
        {
            'id': n.id,
            'title': n.title,
            'message': n.message,
            'sender_name': n.sender_name,
            'sender_role': n.sender_role,
            'link': n.link or reverse('dashboard'),
            'is_read': n.is_read,
            'created_at': timezone.localtime(n.created_at).strftime('%b %d, %I:%M %p'),
        }
        for n in qs[:15]
    ]
    unread_chat_count = DirectMessage.objects.filter(
        recipient=request.user, is_read=False
    ).count()
    return JsonResponse({
        'unread_count': unread_count,
        'unread_chat_count': unread_chat_count,
        'notifications': items,
    })


@login_required
def mark_notification_read(request, notification_id):
    notif = get_object_or_404(Notification, id=notification_id, recipient=request.user)
    if not notif.is_read:
        notif.is_read = True
        notif.save(update_fields=['is_read'])
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.method == 'POST':
        unread_count = Notification.objects.filter(recipient=request.user, is_read=False).count()
        return JsonResponse({'success': True, 'unread_count': unread_count, 'link': notif.link or reverse('dashboard')})
    return redirect(notif.link or 'dashboard')


@login_required
def mark_all_notifications_read(request):
    if request.method == 'POST':
        Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
        return JsonResponse({'success': True, 'unread_count': 0})
    return JsonResponse({'success': False}, status=405)


@never_cache
@login_required
def change_password_view(request):
    """First-login forced password change (and voluntary password update anytime)."""
    forced = bool(getattr(request.user, 'must_change_password', False))
    if request.method == 'POST':
        form = PasswordChangeForm(user=request.user, data=request.POST)
        if form.is_valid():
            if not claim_submission(request):
                return redirect('dashboard')
            user = form.save()
            if getattr(user, 'must_change_password', False):
                user.must_change_password = False
                user.save(update_fields=['must_change_password'])
            update_session_auth_hash(request, user)
            messages.success(request, 'Password updated successfully.')
            if is_superadmin_user(user):
                return redirect('superadmin_panel')
            return redirect('dashboard')
    else:
        form = PasswordChangeForm(user=request.user)

    return render(request, 'change_password.html', {
        'form': form,
        'forced': forced,
    })


@superadmin_required
def superadmin_panel_view(request):
    """Platform Boss view: create/manage companies and Company Admins."""
    error_message = ''
    login_url = request.build_absolute_uri(reverse('login_register'))

    if request.method == 'POST':
        if 'create_company_admin' in request.POST:
            if not claim_submission(request):
                return redirect('superadmin_panel')
            comp_name = (request.POST.get('company_name') or '').strip()
            admin_name = (request.POST.get('admin_name') or '').strip()
            admin_email = (request.POST.get('admin_email') or '').strip()
            if not comp_name or not admin_name or not admin_email:
                error_message = 'Company Name, Admin Name, and Admin Email are all required.'
            else:
                try:
                    admin_user, _, temp_pw, role_label = provision_company_member(
                        name=admin_name,
                        email=admin_email,
                        company=comp_name,
                        role='company_admin',
                        login_url=login_url,
                    )
                    request.session['provisioned_credentials'] = {
                        'name': admin_name,
                        'email': admin_user.email,
                        'password': temp_pw,
                        'role': role_label,
                        'company': comp_name,
                    }
                    return redirect('superadmin_panel')
                except ValueError as err:
                    error_message = str(err)

        elif 'reset_admin_password' in request.POST:
            if not claim_submission(request):
                return redirect('superadmin_panel')
            admin_id = request.POST.get('admin_user_id')
            target_admin = get_object_or_404(
                User, pk=admin_id, is_superuser=True, is_superadmin=False
            )
            temp_pw = reset_member_temp_password(
                target_user=target_admin,
                display_name=target_admin.username,
                company=target_admin.company or 'NTPL',
                role_label='Company Admin',
                login_url=login_url,
            )
            request.session['provisioned_credentials'] = {
                'name': target_admin.username,
                'email': target_admin.email,
                'password': temp_pw,
                'role': 'Company Admin (Password Reset)',
                'company': target_admin.company or 'NTPL',
            }
            return redirect('superadmin_panel')

    companies = get_available_companies('')
    search_query = (request.GET.get('search') or '').strip()
    company_cards = []
    total_admins = 0
    total_employees = 0
    total_tasks = 0
    total_subscriptions = 0

    for comp in companies:
        admins = list(
            User.objects.filter(company=comp, is_superuser=True, is_superadmin=False)
            .order_by('id')
        )
        emps = Employee.objects.filter(company=comp)
        emp_count = emps.count()
        coord_count = emps.filter(coordinator=True).count()
        t_count = Task.objects.filter(employee__company=comp).count()
        s_count = Subscription.objects.filter(company=comp).count()

        total_admins += len(admins)
        total_employees += emp_count
        total_tasks += t_count
        total_subscriptions += s_count

        if search_query:
            sq = search_query.lower()
            admin_match = any(sq in (a.email or '').lower() for a in admins)
            if sq not in comp.lower() and not admin_match:
                continue

        company_cards.append({
            'name': comp,
            'admins': admins,
            'coordinator_count': coord_count,
            'employee_count': emp_count,
            'task_count': t_count,
            'subscription_count': s_count,
        })

    # Proper rank order: active companies with admins/records first, empty ones last
    company_cards.sort(
        key=lambda c: (
            0 if len(c['admins']) > 0 else 1,
            -(c['task_count'] + c['subscription_count'] + c['employee_count']),
            -len(c['admins']),
            c['name'].lower(),
        )
    )

    return render(request, 'superadmin_panel.html', {
        'company_cards': company_cards,
        'total_companies': len(companies),
        'total_admins': total_admins,
        'total_employees': total_employees,
        'total_tasks': total_tasks,
        'total_subscriptions': total_subscriptions,
        'search_query': search_query,
        'available_companies': companies,
        'selected_company': get_active_company(request)[0],
        'is_admin': True,
        'is_superuser': True,
        'error_message': error_message,
        'provisioned_credentials': (
            request.session.pop('provisioned_credentials', None)
            if request.method == 'GET' else None
        ),
    })


@coordinator_or_admin_required
def client_lookup_api(request):
    """Return distinct saved client/customer profiles for instant autofill in
    both Add Task and Add Subscription, strictly scoped to the active tenant.
    """
    company, _ = get_active_company(request)
    is_all = is_superadmin_user(request.user) and company == 'ALL'
    q = (request.GET.get('q') or '').strip().lower()

    task_qs = Task.objects.all() if is_all else Task.objects.filter(employee__company=company)
    sub_qs = Subscription.objects.all() if is_all else Subscription.objects.filter(company=company)

    directory = {}

    for row in (
        task_qs.exclude(client_company__isnull=True)
        .exclude(client_company='')
        .order_by('-date_added')
        .values('client_company', 'email', 'client_phone_number', 'client_address')[:500]
    ):
        name = (row['client_company'] or '').strip()
        if not name or name.upper() == 'N/A':
            continue
        key = name.lower()
        email = (row['email'] or '').strip()
        phone = (row['client_phone_number'] or '').strip()
        address = (row['client_address'] or '').strip()
        if key not in directory:
            directory[key] = {
                'name': name,
                'email': email,
                'phone': phone,
                'address': address,
            }
        else:
            entry = directory[key]
            if not entry['email'] and email:
                entry['email'] = email
            if not entry['phone'] and phone:
                entry['phone'] = phone
            if not entry['address'] and address:
                entry['address'] = address

    for row in (
        sub_qs.exclude(customer_name='')
        .order_by('-start_date')
        .values('customer_name', 'customer_email', 'customer_phone')[:500]
    ):
        name = (row['customer_name'] or '').strip()
        if not name or name.upper() == 'N/A':
            continue
        key = name.lower()
        email = (row['customer_email'] or '').strip()
        phone = (row['customer_phone'] or '').strip()
        if key not in directory:
            directory[key] = {
                'name': name,
                'email': email,
                'phone': phone,
                'address': '',
            }
        else:
            entry = directory[key]
            if not entry['email'] and email:
                entry['email'] = email
            if not entry['phone'] and phone:
                entry['phone'] = phone

    items = list(directory.values())
    if q:
        prefix = [c for c in items if c['name'].lower().startswith(q)]
        substr = [c for c in items if q in c['name'].lower() and not c['name'].lower().startswith(q)]
        items = prefix + substr

    return JsonResponse({'clients': items[:100]})


@coordinator_or_admin_required
def reactivate_subscription(request, subscription_id):
    """Reactivate an expired subscription in-place without creating a duplicate record."""
    if is_superadmin_user(request.user):
        subscription = get_object_or_404(Subscription, id=subscription_id)
    else:
        subscription = get_object_or_404(
            Subscription,
            id=subscription_id,
            company=get_user_company(request.user),
        )

    return_params = {}
    ret_page = (request.POST.get('return_page') or '').strip()
    if ret_page.isdigit() and int(ret_page) > 1:
        return_params['page'] = ret_page
    ret_search = (request.POST.get('return_search') or '').strip()
    if ret_search:
        return_params['search'] = ret_search
    return_url = reverse('subscriptions')
    if return_params:
        return_url = f"{return_url}?{urlencode(return_params)}"

    if request.method != 'POST':
        return redirect(return_url)

    raw_end_date = (request.POST.get('end_date') or '').strip()
    if not raw_end_date:
        messages.error(request, 'Please choose a new end date to reactivate the subscription.')
        return redirect(return_url)

    try:
        end_date = datetime.fromisoformat(raw_end_date)
        if 'T' not in raw_end_date and ' ' not in raw_end_date:
            end_date = end_date.replace(hour=23, minute=59, second=59)
        if timezone.is_naive(end_date):
            end_date = timezone.make_aware(end_date)
    except ValueError:
        messages.error(request, 'Invalid end date format.')
        return redirect(return_url)

    if end_date <= timezone.now():
        messages.error(request, 'New end date must be in the future to reactivate the subscription.')
        return redirect(return_url)

    if not claim_submission(request):
        return redirect(return_url)

    new_reminder = (request.POST.get('ending_reminder') or '').strip()
    valid_reminders = {choice[0] for choice in Subscription.REMINDER_CHOICES}
    if new_reminder in valid_reminders:
        subscription.ending_reminder = new_reminder

    if 'description' in request.POST and request.POST.get('description', '').strip():
        subscription.description = request.POST['description'].strip()

    subscription.start_date = timezone.now()
    subscription.end_date = end_date
    subscription.reminder_sent = False
    subscription.end_notification_sent = False
    subscription.save()

    async_task(send_subscription_confirmation_email, subscription.id)
    messages.success(
        request,
        f'Subscription for {subscription.customer_name} reactivated until {timezone.localtime(end_date).strftime("%Y-%m-%d")}.',
    )
    return redirect(return_url)


@coordinator_or_admin_required
def edit_subscription(request, subscription_id):
    """Edit an existing subscription's details in-place (Admin / Coordinator only)."""
    if is_superadmin_user(request.user):
        subscription = get_object_or_404(Subscription, id=subscription_id)
    else:
        subscription = get_object_or_404(
            Subscription,
            id=subscription_id,
            company=get_user_company(request.user),
        )

    return_params = {}
    ret_page = (request.POST.get('return_page') or '').strip()
    if ret_page.isdigit() and int(ret_page) > 1:
        return_params['page'] = ret_page
    ret_search = (request.POST.get('return_search') or '').strip()
    if ret_search:
        return_params['search'] = ret_search
    return_url = reverse('subscriptions')
    if return_params:
        return_url = f"{return_url}?{urlencode(return_params)}"

    if request.method != 'POST':
        return redirect(return_url)

    customer_name = (request.POST.get('customer_name') or '').strip()
    customer_email = (request.POST.get('customer_email') or '').strip()
    customer_phone = (request.POST.get('customer_phone') or '').strip()
    subscription_type = (request.POST.get('subscription_type') or '').strip()
    description = (request.POST.get('description') or '').strip()
    raw_end_date = (request.POST.get('end_date') or '').strip()
    ending_reminder = (request.POST.get('ending_reminder') or '').strip()

    if not customer_name or not customer_email or not subscription_type or not raw_end_date:
        messages.error(request, 'Customer name, email, subscription name, and end date are required.')
        return redirect(return_url)

    try:
        end_date = datetime.fromisoformat(raw_end_date)
        if 'T' not in raw_end_date and ' ' not in raw_end_date:
            end_date = end_date.replace(hour=23, minute=59, second=59)
        if timezone.is_naive(end_date):
            end_date = timezone.make_aware(end_date)
    except ValueError:
        messages.error(request, 'Invalid end date format.')
        return redirect(return_url)

    valid_reminders = {choice[0] for choice in Subscription.REMINDER_CHOICES}
    if ending_reminder not in valid_reminders:
        ending_reminder = subscription.ending_reminder

    if not claim_submission(request):
        return redirect(return_url)

    end_changed = (subscription.end_date != end_date) or (subscription.ending_reminder != ending_reminder)

    subscription.customer_name = customer_name
    subscription.customer_email = customer_email
    subscription.customer_phone = customer_phone
    subscription.subscription_type = subscription_type
    subscription.description = description
    subscription.end_date = end_date
    subscription.ending_reminder = ending_reminder

    if end_changed and end_date > timezone.now():
        subscription.reminder_sent = False
        subscription.end_notification_sent = False

    subscription.save()
    messages.success(request, f'Subscription for {subscription.customer_name} updated successfully.')
    return redirect(return_url)


@coordinator_or_admin_required
def edit_task_view(request, task_id):
    """Edit an existing task's details in-place (Admin / Coordinator only)."""
    task = get_company_task_or_404(request, task_id)

    if request.method != 'POST':
        return redirect('task_view', task_id=task.id)

    title = (request.POST.get('title') or '').strip()
    description = (request.POST.get('description') or '').strip()
    client_company = (request.POST.get('client_company') or '').strip()
    email = (request.POST.get('email') or '').strip()
    client_phone_number = (request.POST.get('client_phone_number') or '').strip()
    client_address = (request.POST.get('client_address') or '').strip()
    raw_employee_id = (request.POST.get('employee') or '').strip()
    raw_submission_date = (request.POST.get('submission_date') or '').strip()
    raw_remind_every = (request.POST.get('remind_every') or '').strip()

    if not title or not client_company or not email or not raw_employee_id or not raw_submission_date:
        messages.error(request, 'Task title, client company, client email, assigned employee, and deadline are required.')
        return redirect('task_view', task_id=task.id)

    try:
        new_submission_date = date.fromisoformat(raw_submission_date)
    except ValueError:
        messages.error(request, 'Invalid deadline date format.')
        return redirect('task_view', task_id=task.id)

    company_scope = task.employee.company if task.employee_id else get_user_company(request.user)
    if company_scope:
        new_employee = Employee.objects.filter(id=raw_employee_id, company=company_scope).first()
    else:
        new_employee = Employee.objects.filter(id=raw_employee_id).first()

    if not new_employee:
        messages.error(request, 'Selected employee is invalid or belongs to another company.')
        return redirect('task_view', task_id=task.id)

    parsed_remind = parse_duration(raw_remind_every) if raw_remind_every else None
    if not parsed_remind or parsed_remind <= timedelta(0):
        parsed_remind = task.remind_every

    if not claim_submission(request):
        return redirect('task_view', task_id=task.id)

    old_employee_id = task.employee_id
    old_remind_every = task.remind_every

    task.title = title
    task.description = description
    task.client_company = client_company
    task.email = email
    task.client_phone_number = client_phone_number
    task.client_address = client_address
    task.employee = new_employee
    task.submission_date = new_submission_date
    task.remind_every = parsed_remind

    if parsed_remind != old_remind_every:
        task.next_reminder_date = timezone.now() + parsed_remind

    employee_changed = (old_employee_id != new_employee.id)
    if employee_changed:
        task.assignment_email_sent = False

    task.save()

    if employee_changed:
        from .tasks import dispatch_initial_email_immediately
        dispatch_initial_email_immediately(task.id)
        actor_emp = Employee.objects.filter(email=request.user.email).first()
        display_name = actor_emp.name if actor_emp else (request.user.username or request.user.email)
        role_label = 'SuperAdmin' if is_superadmin_user(request.user) else ('Admin' if request.user.is_superuser else 'Coordinator')
        create_task_notifications(
            task=task,
            actor_user=request.user,
            sender_name=display_name,
            sender_role=role_label,
            title=f"Task Assigned: {task.title}",
            message=f"{display_name} assigned this task to you.",
            notify_target='employee',
        )

    messages.success(request, f'Task "{task.title}" updated successfully.')
    return redirect('task_view', task_id=task.id)


@login_required
def chat_contacts_api(request):
    """Return allowed 2-way chat contacts for the current user (strictly RBAC & tenant isolated)."""
    from .chat import list_allowed_contacts

    contacts = list_allowed_contacts(request.user)
    total_unread = sum(c['unread_count'] for c in contacts)
    return JsonResponse({
        'contacts': contacts,
        'total_unread': total_unread,
    })


@login_required
def chat_thread_api(request, user_id):
    """Fetch and decrypt the 1-to-1 private conversation with `user_id`."""
    from django.db.models import Q
    from .chat import can_users_chat, decrypt_chat_text, get_chat_identity

    peer = get_object_or_404(User, pk=user_id, is_active=True)
    if not can_users_chat(request.user, peer):
        return JsonResponse({'error': 'Access denied by role/company policy.'}, status=403)

    # Mark incoming unread direct messages (and matching chat notifications) read
    DirectMessage.objects.filter(
        sender=peer, recipient=request.user, is_read=False
    ).update(is_read=True)
    Notification.objects.filter(
        recipient=request.user,
        is_read=False,
        link__endswith=f"open_chat={peer.id}",
    ).update(is_read=True)

    qs = DirectMessage.objects.filter(
        Q(sender=request.user, recipient=peer) | Q(sender=peer, recipient=request.user)
    )
    after_raw = (request.GET.get('after') or '').strip()
    if after_raw.isdigit():
        qs = qs.filter(id__gt=int(after_raw))

    messages_data = [
        {
            'id': m.id,
            'mine': m.sender_id == request.user.id,
            'text': decrypt_chat_text(m.sender_id, m.recipient_id, m.ciphertext),
            'created_at': timezone.localtime(m.created_at).strftime('%b %d, %I:%M %p'),
        }
        for m in qs.order_by('created_at')[:200]
    ]

    p_role, p_label, p_comp, p_name = get_chat_identity(peer)
    unread_chat_total = DirectMessage.objects.filter(
        recipient=request.user, is_read=False
    ).count()

    return JsonResponse({
        'peer': {
            'id': peer.id,
            'name': p_name,
            'email': peer.email,
            'role': p_role,
            'role_label': p_label,
            'company': p_comp,
        },
        'messages': messages_data,
        'unread_chat_count': unread_chat_total,
    })


@login_required
def chat_send_api(request, user_id):
    """Encrypt and store a 1-to-1 chat message and trigger an in-app notification."""
    import json
    from .chat import can_users_chat, encrypt_chat_text, get_chat_identity

    if request.method != 'POST':
        return JsonResponse({'error': 'POST required.'}, status=405)

    peer = get_object_or_404(User, pk=user_id, is_active=True)
    if not can_users_chat(request.user, peer):
        return JsonResponse({'error': 'Access denied by role/company policy.'}, status=403)

    payload = {}
    if request.content_type and 'application/json' in request.content_type and request.body:
        try:
            payload = json.loads(request.body.decode('utf-8'))
        except ValueError:
            payload = {}

    raw_text = payload.get('message') if 'message' in payload else request.POST.get('message', '')
    text = (raw_text or '').strip()
    if not text:
        return JsonResponse({'error': 'Message cannot be empty.'}, status=400)
    text = text[:4000]

    idem_key = (
        payload.get('idempotency_key')
        if 'idempotency_key' in payload
        else request.POST.get('idempotency_key', '')
    )
    idem_key = (idem_key or '').strip()[:64]
    if idem_key:
        try:
            with transaction.atomic():
                SubmissionToken.objects.create(key=idem_key, user=request.user)
        except IntegrityError:
            return JsonResponse({'duplicate': True}, status=200)

    ciphertext = encrypt_chat_text(request.user.id, peer.id, text)
    dm = DirectMessage.objects.create(
        sender=request.user,
        recipient=peer,
        ciphertext=ciphertext,
    )

    _, sender_role_label, sender_comp, sender_disp = get_chat_identity(request.user)
    role_badge = (
        f"{sender_role_label} ({sender_comp})"
        if (sender_comp and getattr(peer, 'is_superadmin', False))
        else sender_role_label
    )
    base_dest = reverse('superadmin_panel') if getattr(peer, 'is_superadmin', False) else reverse('dashboard')
    Notification.objects.create(
        recipient=peer,
        sender_name=sender_disp,
        sender_role=role_badge,
        title=f"New Message from {sender_disp}",
        message="You have a new message — click to open chat",
        link=f"{base_dest}?open_chat={request.user.id}",
    )

    return JsonResponse({
        'success': True,
        'message': {
            'id': dm.id,
            'mine': True,
            'text': text,
            'created_at': timezone.localtime(dm.created_at).strftime('%b %d, %I:%M %p'),
        },
    })

