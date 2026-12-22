"""IPv4-preferring SMTP backend with fast per-IP failover and port 465 SSL fallback.

In Docker/cloud containers without IPv6 routing (e.g. Render), `smtp.gmail.com`
resolves to both IPv6 (`AAAA`) and IPv4 (`A`) records. Python's default
`socket.create_connection` tries IPv6 first (failing with `[Errno 101] Network
is unreachable`) and can stall or raise `exceptions[0]` (`Errno 101`) when an
IPv4 address times out, delaying queued emails by minutes.

This backend:
1. Resolves only IPv4 (`AF_INET`) addresses so dead IPv6 routes are never tried.
2. Tries each IPv4 `A` record with a short connect timeout for instant failover.
3. Falls back to implicit SSL on port 465 if STARTTLS on port 587 cannot connect.
"""

import logging
import smtplib
import socket

from django.core.mail.backends.smtp import EmailBackend
from django.core.mail.utils import DNS_NAME

logger = logging.getLogger(__name__)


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
            # If STARTTLS on 587 cannot connect on this host/network, try implicit
            # TLS on 465 over IPv4 once before failing.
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
