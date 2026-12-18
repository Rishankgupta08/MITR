from MITR_app.models import Notification


def notifications_context(request):
    if not getattr(request, 'user', None) or not request.user.is_authenticated:
        return {
            'unread_notifications_count': 0,
            'recent_notifications': [],
        }

    qs = Notification.objects.filter(recipient=request.user)
    return {
        'unread_notifications_count': qs.filter(is_read=False).count(),
        'recent_notifications': list(qs[:15]),
    }
