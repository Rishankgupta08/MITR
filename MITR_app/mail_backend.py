"""Email backends for MITR:
1. `BrevoHTTPSEmailBackend`: Sends emails over HTTPS (port 443) via Brevo REST
   API v3 (`https://api.brevo.com/v3/smtp/email`). Works on cloud free tiers
   (such as Render Free Web Services) that block outbound SMTP ports 25/465/587.
2. `IPv4EmailBackend`: IPv4-only SMTP backend with fast per-IP failover and
   port 465 SSL fallback for environments where outbound SMTP is permitted.
"""

from email.utils import parseaddr
import logging
import smtplib
import socket

import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend
from django.core.mail.backends.smtp import EmailBackend
from django.core.mail.utils import DNS_NAME

logger = logging.getLogger(__name__)

BREVO_API_URL = "https://api.brevo.com/v3/smtp/email"


class BrevoHTTPSEmailBackend(BaseEmailBackend):
    """Django email backend that delivers mail over HTTPS port 443 via Brevo."""

    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently)
        self.api_key = getattr(settings, "BREVO_API_KEY", "").strip()
        self.default_sender_name = getattr(
            settings, "BREVO_SENDER_NAME", "MITR Task Management"
        ).strip() or "MITR Task Management"
        self.timeout = getattr(settings, "EMAIL_TIMEOUT", 10) or 10
        self.session = None

    def open(self):
        if self.session is not None:
            return False
        if not self.api_key:
            err = RuntimeError("BREVO_API_KEY is not configured")
            if not self.fail_silently:
                raise err
            return None
        self.session = requests.Session()
        return True

    def close(self):
        if self.session is not None:
            try:
                self.session.close()
            finally:
                self.session = None

    def send_messages(self, email_messages):
        if not email_messages:
            return 0

        created_session = self.open()
        if self.session is None:
            return 0

        sent_count = 0
        headers = {
            "accept": "application/json",
            "content-type": "application/json",
            "api-key": self.api_key,
        }
        try:
            for msg in email_messages:
                recipients = [addr.strip() for addr in (msg.to or []) if addr and addr.strip()]
                if not recipients:
                    continue

                raw_from = msg.from_email or settings.DEFAULT_FROM_EMAIL
                parsed_name, parsed_email = parseaddr(raw_from)
                sender_email = (parsed_email or raw_from).strip()
                sender_name = (parsed_name or self.default_sender_name).strip()

                payload = {
                    "sender": {"name": sender_name, "email": sender_email},
                    "to": [{"email": r} for r in recipients],
                    "subject": msg.subject or "(No Subject)",
                    "textContent": msg.body or " ",
                }
                cc = [addr.strip() for addr in (getattr(msg, "cc", None) or []) if addr and addr.strip()]
                if cc:
                    payload["cc"] = [{"email": r} for r in cc]
                bcc = [addr.strip() for addr in (getattr(msg, "bcc", None) or []) if addr and addr.strip()]
                if bcc:
                    payload["bcc"] = [{"email": r} for r in bcc]

                for content, mimetype in getattr(msg, "alternatives", []) or []:
                    if mimetype == "text/html" and content:
                        payload["htmlContent"] = content

                try:
                    resp = self.session.post(
                        BREVO_API_URL,
                        json=payload,
                        headers=headers,
                        timeout=self.timeout,
                    )
                    if resp.status_code not in (200, 201, 202):
                        raise RuntimeError(
                            f"Brevo HTTPS API returned {resp.status_code}: {resp.text[:250]}"
                        )
                    sent_count += 1
                except Exception:
                    if not self.fail_silently:
                        raise
        finally:
            if created_session:
                self.close()

        return sent_count


def _connect_ipv4(host, port, timeout, source_address=None):
    """Connect to `host:port` using IPv4 (`AF_INET`) addresses only."""
    addrs = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    if not addrs:
        raise OSError(f"No IPv4 address resolved for {host}:{port}")

    per_ip_timeout = min(timeout, 4.0) if timeout else 4.0
    last_err = None
    seen = set()

    for af, socktype, proto, _canon, sa in addrs:
        if sa in seen:
            continue
        seen.add(sa)
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            sock.settimeout(per_ip_timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            if timeout is not None:
                sock.settimeout(timeout)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    raise last_err or OSError(f"Could not connect to {host}:{port} over IPv4")


class IPv4SMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        return _connect_ipv4(host, port, timeout, self.source_address)


class IPv4SMTP_SSL(smtplib.SMTP_SSL):
    def _get_socket(self, host, port, timeout):
        if timeout is not None and not timeout:
            raise ValueError("Non-blocking socket (timeout=0) is not supported")
        raw_sock = _connect_ipv4(host, port, timeout, self.source_address)
        return self.context.wrap_socket(raw_sock, server_hostname=self._host)


class IPv4EmailBackend(EmailBackend):
    """Django SMTP backend forced onto IPv4 with port-465 SSL fallback."""

    @property
    def connection_class(self):
        return IPv4SMTP_SSL if self.use_ssl else IPv4SMTP

    def open(self):
        if self.connection:
            return False

        try:
            return super().open()
        except OSError as primary_exc:
            if not self.use_ssl and self.port == 587 and self.host:
                logger.warning(
                    "SMTP %s:587 failed (%s); falling back to IPv4 SMTPS on port 465",
                    self.host,
                    primary_exc,
                )
                if self._partial_connection is not None:
                    self._close_connection(self._partial_connection)
                    self._partial_connection = None
                try:
                    params = {"local_hostname": DNS_NAME.get_fqdn(), "context": self.ssl_context}
                    if self.timeout is not None:
                        params["timeout"] = self.timeout
                    conn = IPv4SMTP_SSL(self.host, 465, **params)
                    if self.username and self.password:
                        conn.login(self.username, self.password)
                    self.connection = conn
                    return True
                except OSError:
                    if not self.fail_silently:
                        raise
            if not self.fail_silently:
                raise
            return None
