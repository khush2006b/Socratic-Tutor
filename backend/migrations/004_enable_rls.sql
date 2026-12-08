-- ================================================================
-- Migration 004: Lock down all tables with Row Level Security
-- Run in Supabase Dashboard -> SQL Editor.
--
-- WHY: the frontend ships the anon key. With RLS off, anyone holding it can
-- read and modify every student's data through Supabase's REST API.
--
-- RLS is enabled with NO policies, so anon/authenticated clients get nothing.
-- The backend must use the service_role key (it bypasses RLS). Never put that
-- key in the frontend.
-- ================================================================

alter table sessions              enable row level security;
alter table messages              enable row level security;
alter table reflections           enable row level security;
alter table misconceptions        enable row level security;
alter table mastery_events        enable row level security;
alter table solved_problems       enable row level security;
alter table student_profiles      enable row level security;
alter table notes                 enable row level security;
alter table daily_recommendations enable row level security;

-- Verify: every row should show rowsecurity = true
select tablename, rowsecurity from pg_tables where schemaname = 'public' order by tablename;
