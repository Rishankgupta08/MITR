"""RBAC rules and per-conversation authenticated encryption for MITR Direct Chat.

Allowed 2-way communication channels:
1. SuperAdmin <-> Company Admin ONLY (across any company; NEVER Coordinator or Employee).
2. Company Admin <-> SuperAdmin, and <-> own company's Coordinators & Employees.
3. Coordinator <-> own company's Company Admins, Coordinators, & Employees.
4. Employee <-> own company's Coordinators & Company Admins.

Every message body is encrypted at rest using Fernet (AES-128-CBC + HMAC-SHA256)
with a unique key derived per participant pair `(min_user_id, max_user_id)`.
"""

import base64
import hashlib
import hmac

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db.models import Count, Max, Q

from .models import DirectMessage, Employee

User = get_user_model()


def _derive_pair_fernet(user_id_a, user_id_b):
    low, high = sorted((int(user_id_a), int(user_id_b)))
    master = (
        getattr(settings, "CHAT_ENCRYPTION_KEY", "") or settings.SECRET_KEY
    ).encode("utf-8")
    digest = hmac.new(
        master,
        f"mitr-direct-chat-v1:{low}:{high}".encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_chat_text(sender_id, recipient_id, plaintext):
    f = _derive_pair_fernet(sender_id, recipient_id)
    return f.encrypt((plaintext or "").encode("utf-8")).decode("ascii")


def decrypt_chat_text(sender_id, recipient_id, ciphertext):
    f = _derive_pair_fernet(sender_id, recipient_id)
    try:
        return f.decrypt((ciphertext or "").encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        return "[Unable to decrypt message]"


def get_chat_identity(user, emp_by_uid=None, emp_by_email=None):
    """Return `(role_code, role_label, company, display_name)` for `user`."""
    if getattr(user, "is_superadmin", False):
        uname = (user.username or "").strip()
        disp = "SuperAdmin" if (not uname or "@" in uname) else uname
        return "superadmin", "SuperAdmin", "", disp

    emp = None
    if emp_by_uid is not None and user.id in emp_by_uid:
        emp = emp_by_uid[user.id]
    elif emp_by_email is not None and (user.email or "").lower() in emp_by_email:
        emp = emp_by_email[(user.email or "").lower()]
    else:
        emp = (
            Employee.objects.filter(user=user).first()
            or Employee.objects.filter(email__iexact=user.email).first()
        )

    if user.is_superuser:
        comp = (user.company or (emp.company if emp else "") or "NTPL").strip()
        uname = (user.username or "").strip()
        if emp and emp.name:
            disp = emp.name
        elif uname and "@" not in uname and len(uname) < 32:
            disp = uname
        else:
            disp = (user.email or "Admin").split("@")[0]
        return "admin", "Company Admin", comp, disp

    comp = ((emp.company if emp else "") or user.company or "NTPL").strip()
    disp = (
        (emp.name if emp and emp.name else None)
        or (user.username if user.username and len(user.username) < 32 else None)
        or (user.email or "User").split("@")[0]
    )
    if emp and emp.coordinator:
        return "coordinator", "Coordinator", comp, disp
    return "employee", "Employee", comp, disp


def can_users_chat(user_a, user_b, emp_by_uid=None, emp_by_email=None):
    """Strict symmetric 2-way RBAC check between two users."""
    if not user_a or not user_b or user_a.pk == user_b.pk:
        return False
    if not user_a.is_active or not user_b.is_active:
        return False

    role_a, _, comp_a, _ = get_chat_identity(user_a, emp_by_uid, emp_by_email)
    role_b, _, comp_b, _ = get_chat_identity(user_b, emp_by_uid, emp_by_email)

    # Rule 1: SuperAdmin ONLY chats with Company Admins (never Coordinator or Employee)
    if role_a == "superadmin" or role_b == "superadmin":
        return {role_a, role_b} == {"superadmin", "admin"}

    # Rule 2: All non-SuperAdmin chats MUST be within the exact same company
    if not comp_a or comp_a != comp_b:
        return False

    # Rule 3: Within the same company:
    # - Admin <-> Admin, Coordinator, Employee
    # - Coordinator <-> Admin, Coordinator, Employee
    # - Employee <-> Coordinator, Admin (not Employee <-> Employee)
    if role_a == "employee" and role_b == "employee":
        return False

    return True


def list_allowed_contacts(current_user):
    """Return all allowed chat contacts for `current_user` with unread counts."""
    all_emps = list(Employee.objects.all())
    emp_by_uid = {e.user_id: e for e in all_emps if e.user_id}
    emp_by_email = {(e.email or "").lower(): e for e in all_emps if e.email}

    my_role, _, my_comp, _ = get_chat_identity(current_user, emp_by_uid, emp_by_email)

    if my_role == "superadmin":
        candidates = list(
            User.objects.filter(is_active=True, is_superuser=True, is_superadmin=False)
            .exclude(pk=current_user.pk)
            .order_by("company", "email")
        )
    else:
        # Candidates can only be SuperAdmins (if I am Company Admin) + users in my company
        company_emails = [
            e.email for e in all_emps if e.company == my_comp and e.email
        ]
        q = Q(company=my_comp) | Q(email__in=company_emails)
        if my_role == "admin":
            q = q | Q(is_superadmin=True)
        candidates = list(
            User.objects.filter(is_active=True)
            .filter(q)
            .exclude(pk=current_user.pk)
            .distinct()
        )

    unread_by_sender = dict(
        DirectMessage.objects.filter(recipient=current_user, is_read=False)
        .values("sender_id")
        .annotate(cnt=Count("id"))
        .values_list("sender_id", "cnt")
    )

    last_sent = dict(
        DirectMessage.objects.filter(sender=current_user)
        .values("recipient_id")
        .annotate(ts=Max("created_at"))
        .values_list("recipient_id", "ts")
    )
    last_recv = dict(
        DirectMessage.objects.filter(recipient=current_user)
        .values("sender_id")
        .annotate(ts=Max("created_at"))
        .values_list("sender_id", "ts")
    )

    role_order = {"superadmin": 0, "admin": 1, "coordinator": 2, "employee": 3}
    contacts = []
    for u in candidates:
        if not can_users_chat(current_user, u, emp_by_uid, emp_by_email):
            continue
        r_code, r_label, comp, disp = get_chat_identity(u, emp_by_uid, emp_by_email)
        t1 = last_sent.get(u.id)
        t2 = last_recv.get(u.id)
        last_ts = max([t for t in (t1, t2) if t is not None], default=None)
        contacts.append({
            "id": u.id,
            "name": disp,
            "email": u.email,
            "role": r_code,
            "role_label": r_label,
            "company": comp,
            "unread_count": unread_by_sender.get(u.id, 0),
            "_last_ts": last_ts,
            "_role_rank": role_order.get(r_code, 9),
        })

    contacts.sort(
        key=lambda c: (
            0 if c["unread_count"] > 0 else 1,
            -(c["_last_ts"].timestamp() if c["_last_ts"] else 0),
            c["_role_rank"],
            (c["company"] or "").lower(),
            c["name"].lower(),
        )
    )
    for c in contacts:
        c.pop("_last_ts", None)
        c.pop("_role_rank", None)
    return contacts
