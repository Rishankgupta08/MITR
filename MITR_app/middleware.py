from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse


class ForcePasswordChangeMiddleware:
    """Force users with a temporary auto-generated password to set a personal
    password on their first login before accessing any part of the app.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, 'user', None)
        if (
            user is not None
            and user.is_authenticated
            and getattr(user, 'must_change_password', False)
        ):
            path = request.path
            if path.startswith('/static/') or path.startswith('/media/'):
                return self.get_response(request)
            if path == reverse('notifications_poll'):
                return JsonResponse({'unread_count': 0, 'notifications': []})
            allowed = {reverse('change_password'), reverse('logout')}
            if path not in allowed:
                return redirect('change_password')
        return self.get_response(request)
