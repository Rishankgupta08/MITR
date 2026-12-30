from MITR_app.models import DirectMessage, Notification


def notifications_context(request):
    if not getattr(request, 'user', None) or not request.user.is_authenticated:
        return {
            'unread_notifications_count': 0,
            'recent_notifications': [],
            'unread_chat_count': 0,
        }

    qs = Notification.objects.filter(recipient=request.user)
    unread_chat = DirectMessage.objects.filter(
        recipient=request.user, is_read=False
    ).count()
    return {
        'unread_notifications_count': qs.filter(is_read=False).count(),
        'recent_notifications': list(qs[:15]),
        'unread_chat_count': unread_chat,
    }
