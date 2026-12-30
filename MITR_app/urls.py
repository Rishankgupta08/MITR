from django.urls import path
from . import views
from django.conf.urls.static import static
from django.conf import settings
urlpatterns = [
    path('', views.login_register_view, name='login_register'),
    path('login_register/', views.login_register_view, name='login_register'),
    path('change-password/', views.change_password_view, name='change_password'),
    path('superadmin/', views.superadmin_panel_view, name='superadmin_panel'),
    path('logout/', views.logout_view, name='logout'),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    path('add_employee/',views.add_employee_view, name='add_employee'),
    path('dashboard/task/<int:task_id>/', views.task_view, name='task_view'),
    path('task/<int:task_id>/delete/', views.delete_task_view, name='delete_task'),
    path('task/<int:task_id>/set_incomplete/', views.set_incomplete_view, name='set_incomplete'),
    path('employee_list/', views.employee_list_view, name='employee_list'),
    path('confirm-remove-employee/<int:id>/', views.confirm_remove_employee, name='confirm_remove_employee'),
    path('employee/<int:employee_id>/progress/', views.employee_progress, name='employee_progress'),
    path('employee/<int:employee_id>/edit/', views.edit_employee_view, name='edit_employee'),
    path('summary_report/', views.summary_report, name='summary_report'),
    path('download_summary_report/', views.download_summary_report, name='download_summary_report'),
    path('download_summary_report/<date>/<report_type>/<status_filter>/', views.download_summary_report, name='download_summary_report'),
    path('update-coordinator/<int:employee_id>/', views.update_coordinator, name='update_coordinator'),
    path('subscriptions/', views.subscriptions, name='subscriptions'),
    path('add_subscription/', views.add_subscription, name='add_subscription'),
    path('subscriptions/<int:subscription_id>/reactivate/', views.reactivate_subscription, name='reactivate_subscription'),
    path('api/client-lookup/', views.client_lookup_api, name='client_lookup_api'),
    path('notifications/poll/', views.notifications_poll, name='notifications_poll'),
    path('notifications/<int:notification_id>/read/', views.mark_notification_read, name='mark_notification_read'),
    path('notifications/read-all/', views.mark_all_notifications_read, name='mark_all_notifications_read'),
    path('chat/contacts/', views.chat_contacts_api, name='chat_contacts_api'),
    path('chat/thread/<int:user_id>/', views.chat_thread_api, name='chat_thread_api'),
    path('chat/send/<int:user_id>/', views.chat_send_api, name='chat_send_api'),
] + static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
