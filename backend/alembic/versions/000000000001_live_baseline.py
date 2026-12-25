"""Bootstrap the complete production shape captured on 2026-12-24.

The existing head stays unchanged for rollback compatibility. The table comment
is a durable bootstrap marker, allowing upgrades stopped at an intermediate
revision to resume without replaying historical DDL over the complete schema.
Historical upgrades still run normally on databases built before this root.
This migration is frozen: it never reads the mutable schema capture files.
"""
from alembic import op

revision = "000000000001"
down_revision = None
branch_labels = None
depends_on = None

BASELINE_SQL = r"""
DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace WHERE n.nspname='public' AND t.typname='question_status_enum') THEN
    CREATE TYPE public."question_status_enum" AS ENUM ('generating', 'ready', 'answered', 'failed');
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace WHERE n.nspname='public' AND t.typname='question_type_enum') THEN
    CREATE TYPE public."question_type_enum" AS ENUM ('text_free', 'text_mcq', 'text_tf', 'rendered');
  END IF;
END $baseline$;

CREATE TABLE IF NOT EXISTS public."alembic_version" (
  "version_num" character varying(32) NOT NULL
);

CREATE TABLE IF NOT EXISTS public."chunks" (
  "chunk_index" integer NOT NULL,
  "content" text NOT NULL,
  "created_at" timestamp with time zone DEFAULT now() NOT NULL,
  "document_id" uuid NOT NULL,
  "embedding_id" text,
  "id" uuid DEFAULT gen_random_uuid() NOT NULL,
  "metadata" jsonb DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS public."concepts" (
  "chunk_ids" uuid[],
  "concept_description" text,
  "concept_name" text NOT NULL,
  "created_at" timestamp with time zone DEFAULT now() NOT NULL,
  "document_id" uuid NOT NULL,
  "id" uuid DEFAULT gen_random_uuid() NOT NULL,
  "importance" text DEFAULT 'core'::text NOT NULL,
  "importance_score" numeric(3,2) DEFAULT 0.80 NOT NULL,
  "parent_concept_id" uuid
);

CREATE TABLE IF NOT EXISTS public."documents" (
  "ai_title" text,
  "chunk_count" integer DEFAULT 0,
  "created_at" timestamp with time zone DEFAULT now() NOT NULL,
  "error_message" text,
  "file_path" text NOT NULL,
  "file_size" integer NOT NULL,
  "file_type" text NOT NULL,
  "filename" text NOT NULL,
  "id" uuid DEFAULT gen_random_uuid() NOT NULL,
  "page_count" integer,
  "progress_core" numeric(5,2),
  "status" text DEFAULT 'pending'::text NOT NULL,
  "updated_at" timestamp with time zone DEFAULT now() NOT NULL,
  "user_id" uuid NOT NULL
);

CREATE TABLE IF NOT EXISTS public."questions" (
  "answered_at" timestamp with time zone,
  "concept_ids" uuid[],
  "correct_answer" text NOT NULL,
  "created_at" timestamp with time zone DEFAULT now() NOT NULL,
  "eval_result" jsonb,
  "explanation" text,
  "generation_attempts" smallint DEFAULT '0'::smallint NOT NULL,
  "id" uuid DEFAULT gen_random_uuid() NOT NULL,
  "input_method" text,
  "is_correct" boolean,
  "options" jsonb,
  "question_embedding" jsonb,
  "question_number" integer,
  "question_text" text NOT NULL,
  "question_type" question_type_enum NOT NULL,
  "ready_at" timestamp with time zone,
  "render_kind" text,
  "render_payload" jsonb,
  "session_id" uuid NOT NULL,
  "source_chunks" jsonb,
  "status" question_status_enum DEFAULT 'ready'::question_status_enum NOT NULL,
  "user_answer" text
);

CREATE TABLE IF NOT EXISTS public."quiz_sessions" (
  "answered_questions" integer DEFAULT 0,
  "completed_at" timestamp with time zone,
  "correct_answers" integer DEFAULT 0,
  "created_at" timestamp with time zone DEFAULT now() NOT NULL,
  "difficulty" text DEFAULT 'medium'::text NOT NULL,
  "document_id" uuid NOT NULL,
  "id" uuid DEFAULT gen_random_uuid() NOT NULL,
  "session_type" text DEFAULT 'standard'::text NOT NULL,
  "started_at" timestamp with time zone DEFAULT now() NOT NULL,
  "status" text DEFAULT 'active'::text NOT NULL,
  "total_questions" integer DEFAULT 0,
  "updated_at" timestamp with time zone DEFAULT now() NOT NULL,
  "user_id" uuid NOT NULL
);

CREATE TABLE IF NOT EXISTS public."user_concept_mastery" (
  "concept_id" uuid NOT NULL,
  "created_at" timestamp with time zone DEFAULT now() NOT NULL,
  "id" uuid DEFAULT gen_random_uuid() NOT NULL,
  "last_tested_at" timestamp with time zone,
  "mastered_at" timestamp with time zone,
  "mastery_score" numeric(5,2) DEFAULT '0'::numeric NOT NULL,
  "times_correct" integer DEFAULT 0 NOT NULL,
  "times_tested" integer DEFAULT 0 NOT NULL,
  "updated_at" timestamp with time zone DEFAULT now() NOT NULL,
  "user_id" uuid NOT NULL
);

CREATE TABLE IF NOT EXISTS public."user_daily_usage" (
  "date" date NOT NULL,
  "extra_quizzes" integer DEFAULT 0 NOT NULL,
  "quizzes_used" integer DEFAULT 0 NOT NULL,
  "sprints_used" integer DEFAULT 0 NOT NULL,
  "updated_at" timestamp with time zone DEFAULT now() NOT NULL,
  "user_id" uuid NOT NULL
);

CREATE TABLE IF NOT EXISTS public."user_onboarding" (
  "completed_at" timestamp with time zone DEFAULT now() NOT NULL,
  "experience_level" text,
  "goal" text,
  "learning_topics" jsonb,
  "study_frequency" text,
  "updated_at" timestamp with time zone DEFAULT now() NOT NULL,
  "user_id" uuid NOT NULL
);

CREATE TABLE IF NOT EXISTS public."users" (
  "avatar_url" text,
  "created_at" timestamp with time zone DEFAULT now() NOT NULL,
  "email" text,
  "full_name" text,
  "id" uuid NOT NULL,
  "plan_type" text DEFAULT 'free'::text,
  "total_xp" integer DEFAULT 0 NOT NULL,
  "updated_at" timestamp with time zone DEFAULT now() NOT NULL
);

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."alembic_version"'::regclass AND conname='alembic_version_pkc') THEN
    ALTER TABLE public."alembic_version" ADD CONSTRAINT "alembic_version_pkc" PRIMARY KEY (version_num);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."chunks"'::regclass AND conname='chunks_pkey') THEN
    ALTER TABLE public."chunks" ADD CONSTRAINT "chunks_pkey" PRIMARY KEY (id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."concepts"'::regclass AND conname='concepts_pkey') THEN
    ALTER TABLE public."concepts" ADD CONSTRAINT "concepts_pkey" PRIMARY KEY (id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."documents"'::regclass AND conname='documents_file_type_check') THEN
    ALTER TABLE public."documents" ADD CONSTRAINT "documents_file_type_check" CHECK ((file_type = ANY (ARRAY['pdf'::text, 'pptx'::text])));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."documents"'::regclass AND conname='documents_pkey') THEN
    ALTER TABLE public."documents" ADD CONSTRAINT "documents_pkey" PRIMARY KEY (id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."documents"'::regclass AND conname='documents_status_check') THEN
    ALTER TABLE public."documents" ADD CONSTRAINT "documents_status_check" CHECK ((status = ANY (ARRAY['pending'::text, 'processing'::text, 'ready'::text, 'failed'::text])));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."questions"'::regclass AND conname='questions_input_method_check') THEN
    ALTER TABLE public."questions" ADD CONSTRAINT "questions_input_method_check" CHECK ((input_method = ANY (ARRAY['typed'::text, 'click'::text, 'voice'::text])));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."questions"'::regclass AND conname='questions_pkey') THEN
    ALTER TABLE public."questions" ADD CONSTRAINT "questions_pkey" PRIMARY KEY (id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."quiz_sessions"'::regclass AND conname='quiz_sessions_difficulty_check') THEN
    ALTER TABLE public."quiz_sessions" ADD CONSTRAINT "quiz_sessions_difficulty_check" CHECK ((difficulty = ANY (ARRAY['easy'::text, 'medium'::text, 'hard'::text])));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."quiz_sessions"'::regclass AND conname='quiz_sessions_pkey') THEN
    ALTER TABLE public."quiz_sessions" ADD CONSTRAINT "quiz_sessions_pkey" PRIMARY KEY (id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."quiz_sessions"'::regclass AND conname='quiz_sessions_status_check') THEN
    ALTER TABLE public."quiz_sessions" ADD CONSTRAINT "quiz_sessions_status_check" CHECK ((status = ANY (ARRAY['active'::text, 'completed'::text, 'abandoned'::text])));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."user_concept_mastery"'::regclass AND conname='user_concept_mastery_pkey') THEN
    ALTER TABLE public."user_concept_mastery" ADD CONSTRAINT "user_concept_mastery_pkey" PRIMARY KEY (id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."user_daily_usage"'::regclass AND conname='user_daily_usage_pkey') THEN
    ALTER TABLE public."user_daily_usage" ADD CONSTRAINT "user_daily_usage_pkey" PRIMARY KEY (user_id, date);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."user_daily_usage"'::regclass AND conname='user_daily_usage_user_id_date_key') THEN
    ALTER TABLE public."user_daily_usage" ADD CONSTRAINT "user_daily_usage_user_id_date_key" UNIQUE (user_id, date);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."user_onboarding"'::regclass AND conname='user_onboarding_pkey') THEN
    ALTER TABLE public."user_onboarding" ADD CONSTRAINT "user_onboarding_pkey" PRIMARY KEY (user_id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."user_onboarding"'::regclass AND conname='user_onboarding_user_id_key') THEN
    ALTER TABLE public."user_onboarding" ADD CONSTRAINT "user_onboarding_user_id_key" UNIQUE (user_id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."users"'::regclass AND conname='users_pkey') THEN
    ALTER TABLE public."users" ADD CONSTRAINT "users_pkey" PRIMARY KEY (id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."chunks"'::regclass AND conname='chunks_document_id_fkey') THEN
    ALTER TABLE public."chunks" ADD CONSTRAINT "chunks_document_id_fkey" FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."concepts"'::regclass AND conname='concepts_document_id_fkey') THEN
    ALTER TABLE public."concepts" ADD CONSTRAINT "concepts_document_id_fkey" FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."concepts"'::regclass AND conname='concepts_parent_concept_id_fkey') THEN
    ALTER TABLE public."concepts" ADD CONSTRAINT "concepts_parent_concept_id_fkey" FOREIGN KEY (parent_concept_id) REFERENCES concepts(id);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."documents"'::regclass AND conname='documents_user_id_fkey') THEN
    ALTER TABLE public."documents" ADD CONSTRAINT "documents_user_id_fkey" FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."questions"'::regclass AND conname='questions_session_id_fkey') THEN
    ALTER TABLE public."questions" ADD CONSTRAINT "questions_session_id_fkey" FOREIGN KEY (session_id) REFERENCES quiz_sessions(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."quiz_sessions"'::regclass AND conname='quiz_sessions_document_id_fkey') THEN
    ALTER TABLE public."quiz_sessions" ADD CONSTRAINT "quiz_sessions_document_id_fkey" FOREIGN KEY (document_id) REFERENCES documents(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."quiz_sessions"'::regclass AND conname='quiz_sessions_user_id_fkey') THEN
    ALTER TABLE public."quiz_sessions" ADD CONSTRAINT "quiz_sessions_user_id_fkey" FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."user_concept_mastery"'::regclass AND conname='user_concept_mastery_concept_id_fkey') THEN
    ALTER TABLE public."user_concept_mastery" ADD CONSTRAINT "user_concept_mastery_concept_id_fkey" FOREIGN KEY (concept_id) REFERENCES concepts(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."user_daily_usage"'::regclass AND conname='user_daily_usage_user_id_fkey') THEN
    ALTER TABLE public."user_daily_usage" ADD CONSTRAINT "user_daily_usage_user_id_fkey" FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."user_onboarding"'::regclass AND conname='user_onboarding_user_id_fkey') THEN
    ALTER TABLE public."user_onboarding" ADD CONSTRAINT "user_onboarding_user_id_fkey" FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conrelid='public."users"'::regclass AND conname='users_id_fkey') THEN
    ALTER TABLE public."users" ADD CONSTRAINT "users_id_fkey" FOREIGN KEY (id) REFERENCES auth.users(id) ON DELETE CASCADE;
  END IF;
END $baseline$;

CREATE INDEX IF NOT EXISTS idx_chunks_document_id ON public.chunks USING btree (document_id);

CREATE INDEX IF NOT EXISTS ix_concepts_document_id ON public.concepts USING btree (document_id);

CREATE INDEX IF NOT EXISTS ix_concepts_parent_concept_id ON public.concepts USING btree (parent_concept_id);

CREATE INDEX IF NOT EXISTS idx_documents_status ON public.documents USING btree (status);

CREATE INDEX IF NOT EXISTS idx_documents_user_id ON public.documents USING btree (user_id);

CREATE INDEX IF NOT EXISTS idx_questions_session_id ON public.questions USING btree (session_id);

CREATE INDEX IF NOT EXISTS idx_questions_session_status_qnum ON public.questions USING btree (session_id, status, question_number);

CREATE INDEX IF NOT EXISTS idx_quiz_sessions_document_id ON public.quiz_sessions USING btree (document_id);

CREATE INDEX IF NOT EXISTS idx_quiz_sessions_user_id ON public.quiz_sessions USING btree (user_id);

CREATE INDEX IF NOT EXISTS ix_user_concept_mastery_concept_id ON public.user_concept_mastery USING btree (concept_id);

CREATE INDEX IF NOT EXISTS ix_user_concept_mastery_user_id ON public.user_concept_mastery USING btree (user_id);

CREATE INDEX IF NOT EXISTS idx_user_onboarding_user_id ON public.user_onboarding USING btree (user_id);

CREATE OR REPLACE FUNCTION public.set_updated_at()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'public'
AS $function$
begin
  new.updated_at = now();
  return new;
end;
$function$;

CREATE OR REPLACE FUNCTION public.update_updated_at()
 RETURNS trigger
 LANGUAGE plpgsql
 SET search_path TO 'public'
AS $function$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$function$;

CREATE OR REPLACE TRIGGER documents_updated_at BEFORE UPDATE ON public.documents FOR EACH ROW EXECUTE FUNCTION update_updated_at();

CREATE OR REPLACE TRIGGER trg_user_onboarding_updated_at BEFORE UPDATE ON public.user_onboarding FOR EACH ROW EXECUTE FUNCTION set_updated_at();

ALTER TABLE public."alembic_version" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."chunks" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."concepts" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."documents" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."questions" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."quiz_sessions" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."user_concept_mastery" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."user_daily_usage" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."user_onboarding" ENABLE ROW LEVEL SECURITY;

ALTER TABLE public."users" ENABLE ROW LEVEL SECURITY;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."alembic_version"'::regclass AND polname = 'no_access') THEN
    CREATE POLICY "no_access" ON "public"."alembic_version" AS RESTRICTIVE FOR ALL TO "public" USING (false);
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."chunks"'::regclass AND polname = 'Users can insert chunks for own documents') THEN
    CREATE POLICY "Users can insert chunks for own documents" ON "public"."chunks" AS PERMISSIVE FOR INSERT TO "public" WITH CHECK ((EXISTS ( SELECT 1
   FROM documents
  WHERE ((documents.id = chunks.document_id) AND (documents.user_id = auth.uid())))));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."chunks"'::regclass AND polname = 'Users can view chunks of own documents') THEN
    CREATE POLICY "Users can view chunks of own documents" ON "public"."chunks" AS PERMISSIVE FOR SELECT TO "public" USING ((EXISTS ( SELECT 1
   FROM documents
  WHERE ((documents.id = chunks.document_id) AND (documents.user_id = auth.uid())))));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."concepts"'::regclass AND polname = 'concepts_select_authenticated') THEN
    CREATE POLICY "concepts_select_authenticated" ON "public"."concepts" AS PERMISSIVE FOR SELECT TO "public" USING ((auth.role() = 'authenticated'::text));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."documents"'::regclass AND polname = 'Users can delete own documents') THEN
    CREATE POLICY "Users can delete own documents" ON "public"."documents" AS PERMISSIVE FOR DELETE TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."documents"'::regclass AND polname = 'Users can insert own documents') THEN
    CREATE POLICY "Users can insert own documents" ON "public"."documents" AS PERMISSIVE FOR INSERT TO "public" WITH CHECK ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."documents"'::regclass AND polname = 'Users can update own documents') THEN
    CREATE POLICY "Users can update own documents" ON "public"."documents" AS PERMISSIVE FOR UPDATE TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."documents"'::regclass AND polname = 'Users can view own documents') THEN
    CREATE POLICY "Users can view own documents" ON "public"."documents" AS PERMISSIVE FOR SELECT TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."questions"'::regclass AND polname = 'Users can insert questions in own sessions') THEN
    CREATE POLICY "Users can insert questions in own sessions" ON "public"."questions" AS PERMISSIVE FOR INSERT TO "public" WITH CHECK ((EXISTS ( SELECT 1
   FROM quiz_sessions
  WHERE ((quiz_sessions.id = questions.session_id) AND (quiz_sessions.user_id = auth.uid())))));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."questions"'::regclass AND polname = 'Users can update questions in own sessions') THEN
    CREATE POLICY "Users can update questions in own sessions" ON "public"."questions" AS PERMISSIVE FOR UPDATE TO "public" USING ((EXISTS ( SELECT 1
   FROM quiz_sessions
  WHERE ((quiz_sessions.id = questions.session_id) AND (quiz_sessions.user_id = auth.uid())))));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."questions"'::regclass AND polname = 'Users can view questions from own sessions') THEN
    CREATE POLICY "Users can view questions from own sessions" ON "public"."questions" AS PERMISSIVE FOR SELECT TO "public" USING ((EXISTS ( SELECT 1
   FROM quiz_sessions
  WHERE ((quiz_sessions.id = questions.session_id) AND (quiz_sessions.user_id = auth.uid())))));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."quiz_sessions"'::regclass AND polname = 'Users can insert own quiz sessions') THEN
    CREATE POLICY "Users can insert own quiz sessions" ON "public"."quiz_sessions" AS PERMISSIVE FOR INSERT TO "public" WITH CHECK ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."quiz_sessions"'::regclass AND polname = 'Users can update own quiz sessions') THEN
    CREATE POLICY "Users can update own quiz sessions" ON "public"."quiz_sessions" AS PERMISSIVE FOR UPDATE TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."quiz_sessions"'::regclass AND polname = 'Users can view own quiz sessions') THEN
    CREATE POLICY "Users can view own quiz sessions" ON "public"."quiz_sessions" AS PERMISSIVE FOR SELECT TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."user_concept_mastery"'::regclass AND polname = 'mastery_all_own') THEN
    CREATE POLICY "mastery_all_own" ON "public"."user_concept_mastery" AS PERMISSIVE FOR ALL TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."user_concept_mastery"'::regclass AND polname = 'mastery_select_own') THEN
    CREATE POLICY "mastery_select_own" ON "public"."user_concept_mastery" AS PERMISSIVE FOR SELECT TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."user_daily_usage"'::regclass AND polname = 'usage_all_own') THEN
    CREATE POLICY "usage_all_own" ON "public"."user_daily_usage" AS PERMISSIVE FOR ALL TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."user_daily_usage"'::regclass AND polname = 'usage_select_own') THEN
    CREATE POLICY "usage_select_own" ON "public"."user_daily_usage" AS PERMISSIVE FOR SELECT TO "public" USING ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."user_onboarding"'::regclass AND polname = 'Users can manage own onboarding') THEN
    CREATE POLICY "Users can manage own onboarding" ON "public"."user_onboarding" AS PERMISSIVE FOR ALL TO "public" USING ((auth.uid() = user_id)) WITH CHECK ((auth.uid() = user_id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."users"'::regclass AND polname = 'users_select_own') THEN
    CREATE POLICY "users_select_own" ON "public"."users" AS PERMISSIVE FOR SELECT TO "public" USING ((auth.uid() = id));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"public"."users"'::regclass AND polname = 'users_update_own') THEN
    CREATE POLICY "users_update_own" ON "public"."users" AS PERMISSIVE FOR UPDATE TO "public" USING ((auth.uid() = id));
  END IF;
END $baseline$;

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."alembic_version" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."alembic_version" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."alembic_version" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."chunks" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."chunks" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."chunks" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."concepts" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."concepts" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."concepts" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."documents" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."documents" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."documents" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."questions" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."questions" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."questions" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."quiz_sessions" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."quiz_sessions" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."quiz_sessions" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_concept_mastery" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_concept_mastery" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_concept_mastery" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_daily_usage" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_daily_usage" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_daily_usage" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_onboarding" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_onboarding" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."user_onboarding" TO "service_role";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."users" TO "anon";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."users" TO "authenticated";

GRANT DELETE, INSERT, MAINTAIN, REFERENCES, SELECT, TRIGGER, TRUNCATE, UPDATE ON TABLE public."users" TO "service_role";

COMMENT ON TABLE public.alembic_version IS 'autocoach:live-baseline-20261224';
"""

STORAGE_SQL = r"""
INSERT INTO storage.buckets (id, name, public, file_size_limit, allowed_mime_types) VALUES ('documents', 'documents', false, 52428800, ARRAY['application/pdf', 'application/vnd.openxmlformats-officedocument.presentationml.presentation']::text[]) ON CONFLICT (id) DO NOTHING;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"storage"."objects"'::regclass AND polname = 'delete_own_avatar') THEN
    CREATE POLICY "delete_own_avatar" ON "storage"."objects" AS PERMISSIVE FOR DELETE TO "public" USING (((bucket_id = 'avatars'::text) AND ((auth.uid())::text = (storage.foldername(name))[1])));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"storage"."objects"'::regclass AND polname = 'documents_delete_own_folder flreew_0') THEN
    CREATE POLICY "documents_delete_own_folder flreew_0" ON "storage"."objects" AS PERMISSIVE FOR DELETE TO "authenticated" USING (((bucket_id = 'documents'::text) AND ((storage.foldername(name))[1] = (auth.uid())::text)));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"storage"."objects"'::regclass AND polname = 'documents_delete_own_folder flreew_1') THEN
    CREATE POLICY "documents_delete_own_folder flreew_1" ON "storage"."objects" AS PERMISSIVE FOR SELECT TO "authenticated" USING (((bucket_id = 'documents'::text) AND ((storage.foldername(name))[1] = (auth.uid())::text)));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"storage"."objects"'::regclass AND polname = 'documents_read_own_folder flreew_0') THEN
    CREATE POLICY "documents_read_own_folder flreew_0" ON "storage"."objects" AS PERMISSIVE FOR SELECT TO "authenticated" USING (((bucket_id = 'documents'::text) AND ((storage.foldername(name))[1] = (auth.uid())::text)));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"storage"."objects"'::regclass AND polname = 'documents_upload_own_folder flreew_0') THEN
    CREATE POLICY "documents_upload_own_folder flreew_0" ON "storage"."objects" AS PERMISSIVE FOR INSERT TO "authenticated" WITH CHECK (((bucket_id = 'documents'::text) AND ((storage.foldername(name))[1] = (auth.uid())::text)));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"storage"."objects"'::regclass AND polname = 'public_read') THEN
    CREATE POLICY "public_read" ON "storage"."objects" AS PERMISSIVE FOR SELECT TO "public" USING ((bucket_id = 'avatars'::text));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"storage"."objects"'::regclass AND polname = 'update_own_avatar') THEN
    CREATE POLICY "update_own_avatar" ON "storage"."objects" AS PERMISSIVE FOR UPDATE TO "public" USING (((bucket_id = 'avatars'::text) AND ((auth.uid())::text = (storage.foldername(name))[1])));
  END IF;
END $baseline$;

DO $baseline$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_policy WHERE polrelid = '"storage"."objects"'::regclass AND polname = 'upload_own_avatar') THEN
    CREATE POLICY "upload_own_avatar" ON "storage"."objects" AS PERMISSIVE FOR INSERT TO "public" WITH CHECK (((bucket_id = 'avatars'::text) AND ((auth.uid())::text = (storage.foldername(name))[1])));
  END IF;
END $baseline$;
"""


def upgrade() -> None:
    connection = op.get_bind()
    connection.exec_driver_sql(BASELINE_SQL)
    columns = set(connection.exec_driver_sql(
        "SELECT a.attname FROM pg_attribute a "
        "JOIN pg_class c ON c.oid = a.attrelid "
        "JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'storage' AND c.relname = 'buckets' "
        "AND a.attnum > 0 AND NOT a.attisdropped"
    ).scalars())
    if {"id", "public", "file_size_limit", "allowed_mime_types"} <= columns:
        connection.exec_driver_sql(STORAGE_SQL)
    connection.info["autocoach_live_baseline"] = True


def downgrade() -> None:
    raise RuntimeError("The live baseline is retained; rollback by deploying the previous build")
