import uuid

from django import template
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def idempotency_token():
    """Render a unique hidden input for a POST form.

    The server accepts each key exactly once (see views.claim_submission), so a
    double click, double tap or replayed request is processed only once.
    """
    return format_html(
        '<input type="hidden" name="idempotency_key" value="{}">',
        uuid.uuid4().hex,
    )
