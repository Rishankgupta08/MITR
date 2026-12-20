-- Enable Row Level Security (RLS) on all Django / MITR_app / django-q2 tables in public.
-- Django connects via the `postgres` role (which has BYPASSRLS), while Supabase's
-- public Data API (`anon` / `authenticated` roles) has no policies here and is
-- therefore denied access to tenant/company data by default.

ALTER TABLE IF EXISTS public."MITR_app_customuser" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."MITR_app_customuser_groups" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."MITR_app_customuser_user_permissions" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."MITR_app_employee" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."MITR_app_notification" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."MITR_app_subscription" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."MITR_app_task" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."MITR_app_taskcomment" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."auth_group" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."auth_group_permissions" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."auth_permission" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."django_admin_log" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."django_content_type" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."django_migrations" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."django_q_ormq" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."django_q_schedule" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."django_q_task" ENABLE ROW LEVEL SECURITY;
ALTER TABLE IF EXISTS public."django_session" ENABLE ROW LEVEL SECURITY;
