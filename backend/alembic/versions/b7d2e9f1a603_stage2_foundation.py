"""Deny client access by default and add atomic limits, money and upload grants.

Rollback is the previous service-role build on this additive schema. The security
boundary is intentionally not downgraded: restoring client writes needs review.
"""
from alembic import op

revision = "b7d2e9f1a603"
down_revision = "a1c7f4d2e8b9"
branch_labels = None
depends_on = None

SQL = r"""
LOCK TABLE public.questions, public.chunks, public.user_concept_mastery, public.concepts, public.quiz_sessions, public.documents, public.user_daily_usage, public.user_onboarding, public.users IN ACCESS EXCLUSIVE MODE;
CREATE TABLE IF NOT EXISTS public.plan_limits (
  plan text NOT NULL CHECK (plan IN ('free','pro','admin','service')),
  key text NOT NULL, value numeric NOT NULL CHECK (value >= 0),
  PRIMARY KEY (plan,key)
);
CREATE TABLE IF NOT EXISTS public.usage_counters (
  user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  key text NOT NULL, day date NOT NULL, used bigint NOT NULL DEFAULT 0 CHECK (used >= 0),
  PRIMARY KEY (user_id,key,day)
);
CREATE TABLE IF NOT EXISTS public.model_months (
  month date PRIMARY KEY, budget numeric NOT NULL CHECK (budget >= 0),
  spent numeric NOT NULL DEFAULT 0, reserved numeric NOT NULL DEFAULT 0,
  alert50_at timestamptz, alert80_at timestamptz, stopped_at timestamptz,
  CHECK (0 <= spent AND spent <= reserved AND reserved <= budget)
);
CREATE TABLE IF NOT EXISTS public.spend_reservations (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL,
  feature text NOT NULL, ref text NOT NULL, month date NOT NULL REFERENCES public.model_months(month),
  reserved numeric NOT NULL CHECK (reserved > 0), spent numeric NOT NULL DEFAULT 0,
  drawn numeric NOT NULL DEFAULT 0, status text NOT NULL DEFAULT 'open' CHECK (status IN ('open','closed')),
  expires_at timestamptz NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (spent >= 0 AND drawn >= 0 AND spent + drawn <= reserved)
);
CREATE TABLE IF NOT EXISTS public.spend_draws (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), reservation_id uuid NOT NULL REFERENCES public.spend_reservations(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(),
  maximum numeric NOT NULL CHECK (maximum >= 0), actual numeric,
  CHECK (actual >= 0 AND actual <= maximum)
);
CREATE TABLE IF NOT EXISTS public.shared_rate_windows (
  key text PRIMARY KEY, started_at timestamptz NOT NULL, hits bigint NOT NULL CHECK (hits >= 0),
  window_seconds integer NOT NULL CHECK (window_seconds > 0)
);
CREATE TABLE IF NOT EXISTS public.upload_consents (
  user_id uuid PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
  consented_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS public.upload_grants (
  id uuid PRIMARY KEY, user_id uuid NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
  file_path text NOT NULL UNIQUE, declared_bytes bigint NOT NULL CHECK (declared_bytes > 0),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','used','expired')),
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL DEFAULT now()+interval '2 hours',
  document_id uuid
);
CREATE INDEX IF NOT EXISTS upload_grants_active ON public.upload_grants(user_id,expires_at) WHERE status <> 'expired';
CREATE UNIQUE INDEX IF NOT EXISTS spend_reservations_open_ref ON public.spend_reservations(user_id,feature,ref) WHERE status='open';
CREATE INDEX IF NOT EXISTS spend_reservations_expiry ON public.spend_reservations(expires_at) WHERE status='open';
CREATE TABLE IF NOT EXISTS public.account_deletions (
  user_id uuid PRIMARY KEY, requested_at timestamptz NOT NULL DEFAULT now(), completed_at timestamptz,
  attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0), last_error text,
  parts_done jsonb NOT NULL DEFAULT '{}'::jsonb
);
INSERT INTO public.plan_limits(plan,key,value)
SELECT p.plan, k.key, (k.values)[p.i] FROM
  (VALUES ('free',1),('pro',2),('admin',3)) p(plan,i)
  CROSS JOIN (VALUES
    ('quiz',ARRAY[5,50,200]::numeric[]),('review',ARRAY[5,50,200]::numeric[]),
    ('upload',ARRAY[5,30,100]::numeric[]),('search',ARRAY[50,300,1000]::numeric[]),
    ('documents',ARRAY[2,60,200]::numeric[]),('questions_per_session',ARRAY[10,10,20]::numeric[]),
    ('stored_bytes',ARRAY[262144000,2147483648,2147483648]::numeric[]),
    ('stored_chunks',ARRAY[10000,60000,60000]::numeric[])
  ) k(key,values)
ON CONFLICT(plan,key) DO NOTHING;
INSERT INTO public.plan_limits(plan,key,value) VALUES
 ('service','stored_bytes',838860800),('service','stored_chunks',100000),
 ('service','model_budget_usd_month',15),('service','file_bytes',20971520),
 ('service','pdf_pages',1500),('service','pptx_slides',500),('service','unzipped_bytes',209715200),
 ('service','extract_seconds',120),('service','extract_memory_bytes',805306368),
 ('service','rate_writes_per_minute',30)
ON CONFLICT(plan,key) DO NOTHING;

CREATE OR REPLACE FUNCTION public.stage2_plan(p_user uuid, p_admin text DEFAULT NULL)
RETURNS text LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
 IF p_admin IS NOT NULL AND p_admin <> 'admin' THEN RAISE EXCEPTION 'only admin override is accepted'; END IF;
 IF p_admin='admin' THEN RETURN 'admin'; END IF;
 RETURN coalesce((SELECT CASE WHEN lower(btrim(plan_type))='pro' THEN 'pro' ELSE 'free' END FROM public.users WHERE id=p_user),'free');
END $$;

CREATE OR REPLACE FUNCTION public.stage2_identity(p_user uuid)
RETURNS jsonb LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
 SELECT jsonb_build_object('plan',public.stage2_plan(p_user,NULL),'email',(SELECT email FROM auth.users WHERE id=p_user),
   'email_confirmed',coalesce((SELECT email_confirmed_at IS NOT NULL FROM auth.users WHERE id=p_user),false))
$$;

CREATE OR REPLACE FUNCTION public.stage2_count(p_user uuid,p_key text,p_amount bigint,p_day date,p_admin text DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE cap bigint; taken bigint; actual_cap bigint;
BEGIN
 IF EXISTS(SELECT 1 FROM public.account_deletions WHERE user_id=p_user) THEN
   RETURN jsonb_build_object('allowed',false,'error','account_deleted');
 END IF;
 IF p_amount <= 0 OR p_day IS NULL THEN RAISE EXCEPTION 'positive amount and day required'; END IF;
 SELECT value INTO STRICT cap FROM public.plan_limits WHERE plan=public.stage2_plan(p_user,p_admin) AND key=p_key;
 IF p_key='quiz' THEN
   INSERT INTO public.user_daily_usage AS u(user_id,date,quizzes_used)
   SELECT p_user,p_day,p_amount WHERE p_amount <= cap+coalesce((SELECT extra_quizzes FROM public.user_daily_usage WHERE user_id=p_user AND date=p_day),0)
   ON CONFLICT(user_id,date) DO UPDATE SET quizzes_used=u.quizzes_used+p_amount,updated_at=now()
   WHERE u.quizzes_used+p_amount <= cap+u.extra_quizzes
   RETURNING quizzes_used,cap+extra_quizzes INTO taken,actual_cap;
   IF taken IS NULL THEN
     SELECT quizzes_used,cap+extra_quizzes INTO taken,actual_cap FROM public.user_daily_usage WHERE user_id=p_user AND date=p_day;
     RETURN jsonb_build_object('allowed',false,'count',coalesce(taken,0),'limit',coalesce(actual_cap,cap));
   END IF;
 ELSE
   INSERT INTO public.usage_counters AS u(user_id,key,day,used)
   SELECT p_user,p_key,p_day,p_amount WHERE p_amount <= cap
   ON CONFLICT(user_id,key,day) DO UPDATE SET used=u.used+p_amount WHERE u.used+p_amount <= cap
   RETURNING used INTO taken;
   IF taken IS NULL THEN
     SELECT used INTO taken FROM public.usage_counters WHERE user_id=p_user AND key=p_key AND day=p_day;
     RETURN jsonb_build_object('allowed',false,'count',coalesce(taken,0),'limit',cap);
   END IF;
   actual_cap := cap;
 END IF;
 RETURN jsonb_build_object('allowed',true,'count',taken,'limit',actual_cap);
END $$;
CREATE OR REPLACE FUNCTION public.stage2_give_back(p_user uuid,p_key text,p_amount bigint,p_day date)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
 IF p_amount <= 0 THEN RETURN; END IF;
 IF p_key='quiz' THEN
   UPDATE public.user_daily_usage SET quizzes_used=greatest(0,quizzes_used-p_amount),updated_at=now() WHERE user_id=p_user AND date=p_day;
 ELSE
   UPDATE public.usage_counters SET used=greatest(0,used-p_amount) WHERE user_id=p_user AND key=p_key AND day=p_day;
 END IF;
END $$;

CREATE OR REPLACE FUNCTION public.stage2_spend_reserve(p_user uuid,p_feature text,p_ref text,p_amount numeric,p_ttl integer DEFAULT 7200)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE m public.model_months; r public.spend_reservations; mon date := date_trunc('month',now() AT TIME ZONE 'UTC')::date; a50 boolean; a80 boolean; cap numeric;
  held integer; idle integer; freed numeric;
BEGIN
 IF EXISTS(SELECT 1 FROM public.account_deletions WHERE user_id=p_user) THEN
   RETURN jsonb_build_object('allowed',false,'error','account_deleted');
 END IF;
 IF p_amount <= 0 OR p_ttl <= 0 THEN RAISE EXCEPTION 'positive amount and expiry required'; END IF;
 -- Around the turn of the month reserving, expiring and forgetting each lock more than one month row.
 -- Reserving and expiring take this lock first, one at a time (a new month's row is also created
 -- under it). All three then lock month rows oldest first, so none of them can deadlock another.
 PERFORM pg_advisory_xact_lock(20261225,3);
 PERFORM 1 FROM public.model_months WHERE month<mon AND month IN (SELECT o.month FROM public.spend_reservations o
   WHERE o.status='open') ORDER BY month FOR UPDATE;
 PERFORM public.stage2_spend_expire();
 SELECT value INTO STRICT cap FROM public.plan_limits WHERE plan='service' AND key='model_budget_usd_month';
 INSERT INTO public.model_months(month,budget) VALUES(mon,cap) ON CONFLICT DO NOTHING;
 SELECT * INTO m FROM public.model_months WHERE month=mon FOR UPDATE;
 -- A lowered budget stops new work without invalidating work already promised.
 UPDATE public.model_months SET budget=greatest(cap,reserved) WHERE month=mon;
 SELECT * INTO r FROM public.spend_reservations WHERE user_id=p_user AND feature=p_feature AND ref=p_ref AND status='open';
 IF FOUND THEN RETURN jsonb_build_object('allowed',r.status='open' AND r.expires_at>now(),'id',r.id,'reserved',r.reserved); END IF;
 IF p_feature='quiz' THEN
   -- A started quiz keeps its reserved money while it is one of the account's five most recently used
   -- quiz reservations, whatever month they were made in. A further start closes the least recently used
   -- beyond those, at what they spent, when they are idle (no call in flight) and older than two minutes
   -- (a newer one is still being started); a resumed quiz reserves again. If five are still open the
   -- new one is refused, so one account never holds more than five.
   -- A start that will be refused closes nothing: first see whether closing the idle ones leaves a
   -- free place and room in the month for this one.
   SELECT count(*), count(*) FILTER (WHERE place>4 AND drawn=0 AND created_at<now()-interval '2 minutes'),
          coalesce(sum(reserved-spent) FILTER (WHERE place>4 AND drawn=0 AND created_at<now()-interval '2 minutes' AND month=mon),0)
     INTO held, idle, freed
     FROM (SELECT o.*, row_number() OVER (ORDER BY o.expires_at DESC, o.id DESC) AS place
       FROM public.spend_reservations o WHERE o.user_id=p_user AND o.feature='quiz' AND o.status='open') ranked;
   IF held-idle >= 5 THEN
     RETURN jsonb_build_object('allowed',false);
   END IF;
   IF m.reserved-freed+p_amount <= cap THEN
     FOR r IN SELECT * FROM (SELECT o.*, row_number() OVER (ORDER BY o.expires_at DESC, o.id DESC) AS place
         FROM public.spend_reservations o WHERE o.user_id=p_user AND o.feature='quiz' AND o.status='open') ranked
       WHERE place>4 AND drawn=0 AND created_at<now()-interval '2 minutes' ORDER BY month, id LOOP
       PERFORM public.stage2_spend_close(r.id);
     END LOOP;
     -- One from last month can start a call between the count and the close.
     IF (SELECT count(*) FROM public.spend_reservations o WHERE o.user_id=p_user AND o.feature='quiz'
          AND o.status='open') >= 5 THEN
       RETURN jsonb_build_object('allowed',false);
     END IF;
     SELECT * INTO m FROM public.model_months WHERE month=mon;
   END IF;
 END IF;
 IF m.reserved+p_amount > cap THEN
   UPDATE public.model_months SET stopped_at=coalesce(stopped_at,now()) WHERE month=mon;
   RETURN jsonb_build_object('allowed',false);
 END IF;
 a50 := m.alert50_at IS NULL AND m.reserved+p_amount >= cap*0.5;
 a80 := m.alert80_at IS NULL AND m.reserved+p_amount >= cap*0.8;
 UPDATE public.model_months SET reserved=reserved+p_amount,
   alert50_at=CASE WHEN a50 THEN now() ELSE alert50_at END,
   alert80_at=CASE WHEN a80 THEN now() ELSE alert80_at END WHERE month=mon;
 INSERT INTO public.spend_reservations(user_id,feature,ref,month,reserved,expires_at)
 VALUES(p_user,p_feature,p_ref,mon,p_amount,now()+make_interval(secs=>p_ttl)) RETURNING * INTO r;
 RETURN jsonb_build_object('allowed',true,'id',r.id,'reserved',r.reserved,'alert50',a50,'alert80',a80);
END $$;
CREATE OR REPLACE FUNCTION public.stage2_spend_draw(p_id uuid,p_maximum numeric)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE r public.spend_reservations; d uuid;
BEGIN
 IF p_maximum < 0 THEN RAISE EXCEPTION 'negative draw'; END IF;
 SELECT * INTO r FROM public.spend_reservations WHERE id=p_id FOR UPDATE;
 IF NOT FOUND OR r.status <> 'open' OR r.expires_at <= now() OR r.spent+r.drawn+p_maximum>r.reserved THEN RETURN jsonb_build_object('allowed',false); END IF;
 UPDATE public.spend_reservations SET drawn=drawn+p_maximum,expires_at=greatest(expires_at,now()+interval '2 hours') WHERE id=p_id;
 INSERT INTO public.spend_draws(reservation_id,maximum) VALUES(p_id,p_maximum) RETURNING id INTO d;
 RETURN jsonb_build_object('allowed',true,'draw_id',d);
END $$;
CREATE OR REPLACE FUNCTION public.stage2_spend_settle(p_id uuid,p_draw uuid,p_actual numeric)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE r public.spend_reservations; d public.spend_draws; m public.model_months; a50 boolean; a80 boolean;
BEGIN
 -- Lock order is month, reservation, draw everywhere that touches both ledgers.
 PERFORM 1 FROM public.model_months WHERE month=(SELECT month FROM public.spend_reservations WHERE id=p_id) FOR UPDATE;
 SELECT * INTO r FROM public.spend_reservations WHERE id=p_id FOR UPDATE;
 SELECT * INTO d FROM public.spend_draws WHERE id=p_draw AND reservation_id=p_id FOR UPDATE;
 IF NOT FOUND OR r.status <> 'open' OR d.actual IS NOT NULL OR p_actual<0 THEN RETURN jsonb_build_object('allowed',false); END IF;
 UPDATE public.spend_draws SET actual=least(p_actual,d.maximum) WHERE id=p_draw;
 UPDATE public.spend_reservations SET spent=spent+least(p_actual,d.maximum),drawn=drawn-d.maximum WHERE id=p_id;
 SELECT * INTO m FROM public.model_months WHERE month=r.month;
 a50 := m.alert50_at IS NULL AND m.spent+least(p_actual,d.maximum) >= m.budget*0.5;
 a80 := m.alert80_at IS NULL AND m.spent+least(p_actual,d.maximum) >= m.budget*0.8;
 UPDATE public.model_months SET spent=spent+least(p_actual,d.maximum),
   alert50_at=CASE WHEN a50 THEN now() ELSE alert50_at END,
   alert80_at=CASE WHEN a80 THEN now() ELSE alert80_at END WHERE month=r.month;
 RETURN jsonb_build_object('allowed',true,'alert50',a50,'alert80',a80,'over',p_actual>d.maximum);
END $$;
CREATE OR REPLACE FUNCTION public.stage2_spend_close(p_id uuid)
RETURNS boolean LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE r public.spend_reservations;
BEGIN
 PERFORM 1 FROM public.model_months WHERE month=(SELECT month FROM public.spend_reservations WHERE id=p_id) FOR UPDATE;
 SELECT * INTO r FROM public.spend_reservations WHERE id=p_id FOR UPDATE;
 IF NOT FOUND OR r.status='closed' THEN RETURN true; END IF;
 IF r.drawn>0 THEN RETURN false; END IF;
 UPDATE public.model_months SET reserved=reserved-(r.reserved-r.spent) WHERE month=r.month;
 UPDATE public.spend_reservations SET status='closed' WHERE id=p_id;
 RETURN true;
END $$;
CREATE OR REPLACE FUNCTION public.stage2_spend_finalize(p_id uuid,p_expired_only boolean DEFAULT false)
RETURNS boolean LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE r public.spend_reservations; charged numeric;
BEGIN
 PERFORM 1 FROM public.model_months WHERE month=(SELECT month FROM public.spend_reservations WHERE id=p_id) FOR UPDATE;
 SELECT * INTO r FROM public.spend_reservations WHERE id=p_id FOR UPDATE;
 IF NOT FOUND OR r.status='closed' OR (p_expired_only AND r.expires_at>now()) THEN RETURN false; END IF;
 -- An unknown vendor result consumes its ceiling; it must not strand the rest.
 SELECT coalesce(sum(maximum),0) INTO charged FROM public.spend_draws WHERE reservation_id=p_id AND actual IS NULL;
 UPDATE public.spend_draws SET actual=maximum WHERE reservation_id=p_id AND actual IS NULL;
 UPDATE public.model_months SET spent=spent+charged,reserved=reserved-r.reserved+r.spent+charged WHERE month=r.month;
 UPDATE public.spend_reservations SET spent=spent+charged,drawn=0,status='closed' WHERE id=p_id;
 RETURN true;
END $$;
CREATE OR REPLACE FUNCTION public.stage2_spend_expire()
RETURNS integer LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE r record; released integer := 0;
BEGIN
 PERFORM pg_advisory_xact_lock(20261225,3);
 FOR r IN SELECT id FROM public.spend_reservations WHERE status='open' AND expires_at<=now() ORDER BY month,id LOOP
   IF public.stage2_spend_finalize(r.id,true) THEN released := released+1; END IF;
 END LOOP;
 RETURN released;
END $$;
CREATE OR REPLACE FUNCTION public.stage2_spend_forget(p_user uuid)
RETURNS bigint LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE r record; remaining bigint;
BEGIN
 FOR r IN SELECT id FROM public.spend_reservations WHERE user_id=p_user AND status='open' ORDER BY month,id LOOP
   PERFORM public.stage2_spend_finalize(r.id,false);
 END LOOP;
 DELETE FROM public.spend_reservations WHERE user_id=p_user AND status='closed';
 SELECT count(*) INTO remaining FROM public.spend_reservations WHERE user_id=p_user;
 RETURN remaining;
END $$;

CREATE OR REPLACE FUNCTION public.stage2_rate_check(p_key text,p_limit integer,p_window integer)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE n bigint; t timestamptz := clock_timestamp();
BEGIN
 IF p_limit<=0 OR p_window<=0 THEN RETURN jsonb_build_object('allowed',false); END IF;
 INSERT INTO public.shared_rate_windows AS w(key,started_at,hits,window_seconds) VALUES(p_key,t,1,p_window)
 ON CONFLICT(key) DO UPDATE SET
 hits=CASE WHEN w.started_at+make_interval(secs=>greatest(w.window_seconds,p_window))<=t THEN 1 ELSE w.hits+1 END,
 started_at=CASE WHEN w.started_at+make_interval(secs=>greatest(w.window_seconds,p_window))<=t THEN t ELSE w.started_at END,
 window_seconds=p_window
 WHERE w.started_at+make_interval(secs=>greatest(w.window_seconds,p_window))<=t OR w.hits<p_limit
 RETURNING hits INTO n;
 RETURN jsonb_build_object('allowed',n IS NOT NULL);
END $$;
CREATE OR REPLACE FUNCTION public.stage2_rate_cleanup()
RETURNS bigint LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE n bigint;
BEGIN
 DELETE FROM public.shared_rate_windows WHERE started_at+make_interval(secs=>window_seconds)<now();
 GET DIAGNOSTICS n=ROW_COUNT; RETURN n;
END $$;

CREATE OR REPLACE FUNCTION public.stage2_upload_authorize(p_user uuid,p_id uuid,p_path text,p_bytes bigint,p_consent boolean,p_admin text DEFAULT NULL,p_ingestion_cost numeric DEFAULT 0.05)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE v_plan text; cap bigint; ubytes bigint; allbytes bigint; docs bigint; result jsonb; mon date; budget numeric;
BEGIN
 IF EXISTS(SELECT 1 FROM public.account_deletions WHERE user_id=p_user) THEN
   RETURN jsonb_build_object('allowed',false,'error','account_deleted');
 END IF;
 -- Serialize budget snapshots across every authorizer and grant completion/expiry.
 PERFORM pg_advisory_xact_lock(20261225,2);
 v_plan := public.stage2_plan(p_user,p_admin);
 IF p_ingestion_cost IS NULL OR p_ingestion_cost<=0 OR p_ingestion_cost>='Infinity'::numeric THEN RAISE EXCEPTION 'positive finite ingestion cost required'; END IF;
 IF NOT EXISTS(SELECT 1 FROM public.upload_consents WHERE user_id=p_user) THEN
   IF p_consent IS NOT TRUE THEN RETURN jsonb_build_object('allowed',false,'error','consent_required'); END IF;
   INSERT INTO public.upload_consents(user_id) VALUES(p_user) ON CONFLICT DO NOTHING;
 END IF;
 IF split_part(p_path,'/',1)<>p_user::text OR split_part(p_path,'/',2)<>p_id::text OR p_bytes<=0 OR p_bytes>(SELECT value FROM public.plan_limits WHERE plan='service' AND key='file_bytes') THEN
   RETURN jsonb_build_object('allowed',false,'error','upload_not_authorised');
 END IF;
 SELECT value INTO STRICT cap FROM public.plan_limits l WHERE l.plan=v_plan AND key='documents';
 -- One statement, one snapshot: registration cannot disappear between sums.
 WITH existing AS MATERIALIZED (SELECT user_id,file_path,file_size FROM public.documents),
 outstanding AS (
   SELECT g.user_id,g.declared_bytes FROM public.upload_grants g
   WHERE (g.status='pending' OR (g.status='used' AND g.document_id IS NULL)) AND g.expires_at>now()
   AND NOT EXISTS(SELECT 1 FROM existing d WHERE d.file_path=g.file_path AND d.user_id=g.user_id)
 ), objects AS (
   SELECT user_id,file_size::bigint AS bytes FROM existing
   UNION ALL SELECT user_id,declared_bytes FROM outstanding
 ) SELECT count(*) FILTER(WHERE user_id=p_user),
   coalesce(sum(bytes) FILTER(WHERE user_id=p_user),0),coalesce(sum(bytes),0)
 INTO docs,ubytes,allbytes FROM objects;
 IF docs>=cap THEN RETURN jsonb_build_object('allowed',false,'error','documents','limit',cap); END IF;
 -- Count only after consent and document count, refund all later refusals.
 result := public.stage2_count(p_user,'upload',1,(now() AT TIME ZONE 'UTC')::date,p_admin);
 IF result ? 'error' THEN RETURN result; END IF;
 IF NOT (result->>'allowed')::boolean THEN RETURN result || jsonb_build_object('error','upload'); END IF;
 SELECT value INTO STRICT cap FROM public.plan_limits l WHERE l.plan=v_plan AND key='stored_bytes';
 IF ubytes+p_bytes>cap THEN
   PERFORM public.stage2_give_back(p_user,'upload',1,(now() AT TIME ZONE 'UTC')::date);
   RETURN jsonb_build_object('allowed',false,'error','storage_full','scope','user','limit',cap);
 END IF;
 SELECT value INTO STRICT cap FROM public.plan_limits WHERE plan='service' AND key='stored_bytes';
 IF allbytes+p_bytes>cap THEN
   PERFORM public.stage2_give_back(p_user,'upload',1,(now() AT TIME ZONE 'UTC')::date);
   RETURN jsonb_build_object('allowed',false,'error','storage_full','scope','service','limit',cap);
 END IF;
 mon := date_trunc('month',now() AT TIME ZONE 'UTC')::date;
 SELECT value INTO STRICT budget FROM public.plan_limits WHERE plan='service' AND key='model_budget_usd_month';
 IF coalesce((SELECT reserved FROM public.model_months WHERE month=mon),0)+p_ingestion_cost>budget THEN
   PERFORM public.stage2_give_back(p_user,'upload',1,(now() AT TIME ZONE 'UTC')::date);
   RETURN jsonb_build_object('allowed',false,'error','spend_cap_reached');
 END IF;
 INSERT INTO public.upload_grants(id,user_id,file_path,declared_bytes) VALUES(p_id,p_user,p_path,p_bytes);
 RETURN jsonb_build_object('allowed',true,'id',p_id,'user_id',p_user,'file_path',p_path,'declared_bytes',p_bytes,'status','pending','expires_at',now()+interval '2 hours');
END $$;
CREATE OR REPLACE FUNCTION public.stage2_upload_complete(p_user uuid,p_id uuid,p_path text,p_document uuid DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE g public.upload_grants;
BEGIN
 PERFORM pg_advisory_xact_lock(20261225,2);
 IF p_document IS NOT NULL AND NOT EXISTS(SELECT 1 FROM public.documents WHERE id=p_document AND user_id=p_user AND file_path=p_path) THEN RETURN jsonb_build_object('allowed',false); END IF;
 UPDATE public.upload_grants SET status='used',document_id=coalesce(p_document,document_id)
 WHERE id=p_id AND user_id=p_user AND file_path=p_path AND (
   (status='pending' AND expires_at>now()) OR
   (status='used' AND document_id IS NULL AND p_document IS NOT NULL)
 ) RETURNING * INTO g;
 IF NOT FOUND THEN RETURN jsonb_build_object('allowed',false); END IF;
 RETURN to_jsonb(g) || jsonb_build_object('allowed',true);
END $$;
CREATE OR REPLACE FUNCTION public.stage2_upload_cancel(p_user uuid,p_id uuid)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE g public.upload_grants;
BEGIN
 PERFORM pg_advisory_xact_lock(20261225,2);
 UPDATE public.upload_grants SET status='expired' WHERE id=p_id AND user_id=p_user AND status='pending' RETURNING * INTO g;
 IF NOT FOUND THEN RETURN jsonb_build_object('allowed',false); END IF;
 PERFORM public.stage2_give_back(p_user,'upload',1,(g.created_at AT TIME ZONE 'UTC')::date);
 RETURN jsonb_build_object('allowed',true);
END $$;
CREATE OR REPLACE FUNCTION public.stage2_upload_reject(p_user uuid,p_id uuid)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
BEGIN
 -- The backend refused and removed the file. The document slot and its bytes are free at once;
 -- the daily upload stays counted, so refused files cannot be repeated without end.
 PERFORM pg_advisory_xact_lock(20261225,2);
 UPDATE public.upload_grants SET status='expired' WHERE id=p_id AND user_id=p_user
 AND (status='pending' OR (status='used' AND document_id IS NULL));
 RETURN jsonb_build_object('allowed',FOUND);
END $$;
CREATE OR REPLACE FUNCTION public.stage2_upload_document_deleted()
RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public AS $$
BEGIN
 -- Also covers registration followed by deletion before the caller linked it.
 UPDATE public.upload_grants SET status='expired',document_id=coalesce(document_id,OLD.id)
 WHERE user_id=OLD.user_id AND file_path=OLD.file_path AND status='used';
 RETURN OLD;
END $$;
DROP TRIGGER IF EXISTS stage2_upload_document_deleted ON public.documents;
CREATE TRIGGER stage2_upload_document_deleted AFTER DELETE ON public.documents FOR EACH ROW EXECUTE FUNCTION public.stage2_upload_document_deleted();
CREATE OR REPLACE FUNCTION public.stage2_upload_expire()
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE paths jsonb;
BEGIN
 PERFORM pg_advisory_xact_lock(20261225,2);
 WITH expired AS (
   UPDATE public.upload_grants g SET status='expired' WHERE status<>'expired' AND expires_at<=now()
   AND NOT EXISTS(SELECT 1 FROM public.documents d WHERE d.file_path=g.file_path AND d.user_id=g.user_id) RETURNING file_path
 ) SELECT coalesce(jsonb_agg(file_path),'[]'::jsonb) INTO paths FROM expired;
 RETURN paths;
END $$;
CREATE OR REPLACE FUNCTION public.stage2_chunks_room(p_user uuid,p_chunks bigint,p_admin text DEFAULT NULL)
RETURNS jsonb LANGUAGE plpgsql SET search_path = pg_catalog, public AS $$
DECLARE cap bigint; used bigint;
BEGIN
 IF p_chunks<0 THEN RAISE EXCEPTION 'negative chunk count'; END IF;
 SELECT value INTO STRICT cap FROM public.plan_limits WHERE plan=public.stage2_plan(p_user,p_admin) AND key='stored_chunks';
 SELECT coalesce(sum(chunk_count),0) INTO used FROM public.documents WHERE user_id=p_user;
 IF used+p_chunks>cap THEN RETURN jsonb_build_object('allowed',false,'scope','user','limit',cap); END IF;
 SELECT value INTO STRICT cap FROM public.plan_limits WHERE plan='service' AND key='stored_chunks';
 SELECT coalesce(sum(chunk_count),0) INTO used FROM public.documents;
 RETURN jsonb_build_object('allowed',used+p_chunks<=cap,'scope','service','limit',cap);
END $$;

-- Strip inherited public access too: revoking only explicit client grants is insufficient.
DO $deny$ DECLARE p record; t record; BEGIN
 FOR p IN SELECT tablename,policyname FROM pg_policies WHERE schemaname='public' LOOP
   EXECUTE format('DROP POLICY IF EXISTS %I ON public.%I',p.policyname,p.tablename);
 END LOOP;
 FOR t IN SELECT tablename FROM pg_tables WHERE schemaname='public' LOOP
   EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY',t.tablename);
 END LOOP;
END $deny$;
DROP POLICY IF EXISTS users_select_own ON public.users;
CREATE POLICY users_select_own ON public.users FOR SELECT TO authenticated USING (id=(SELECT auth.uid()));
DROP POLICY IF EXISTS usage_select_own ON public.user_daily_usage;
CREATE POLICY usage_select_own ON public.user_daily_usage FOR SELECT TO authenticated USING (user_id=(SELECT auth.uid()));
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC,anon,authenticated;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC,anon,authenticated;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC,anon,authenticated;
GRANT SELECT ON public.users,public.user_daily_usage TO authenticated;
GRANT ALL ON ALL TABLES IN SCHEMA public TO service_role;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO service_role;
GRANT ALL ON ALL FUNCTIONS IN SCHEMA public TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM PUBLIC,anon,authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON SEQUENCES FROM PUBLIC,anon,authenticated;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC,anon,authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON FUNCTIONS FROM PUBLIC,anon,authenticated;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON SEQUENCES TO service_role;
ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON FUNCTIONS TO service_role;
"""

STORAGE_SQL = r"""
DO $storage$ DECLARE p record; BEGIN
 FOR p IN SELECT policyname FROM pg_policies WHERE schemaname='storage' AND tablename='objects'  LOOP
   EXECUTE format('DROP POLICY IF EXISTS %I ON storage.objects',p.policyname);
 END LOOP;
END $storage$;
UPDATE storage.buckets SET file_size_limit=20971520,allowed_mime_types=ARRAY['application/pdf','application/vnd.openxmlformats-officedocument.presentationml.presentation']::text[] WHERE id='documents';
INSERT INTO storage.buckets(id,name,public,file_size_limit,allowed_mime_types)
VALUES('avatars','avatars',true,2097152,ARRAY['image/png','image/jpeg','image/webp']::text[])
ON CONFLICT(id) DO UPDATE SET public=true,file_size_limit=excluded.file_size_limit,allowed_mime_types=excluded.allowed_mime_types;
-- The bucket is public, so a picture is served by its public address without this table.
-- Reading rows here is listing: each account may list only its own folder.
CREATE POLICY read_own_avatar ON storage.objects FOR SELECT TO authenticated USING(bucket_id='avatars' AND (storage.foldername(name))[1]=(SELECT auth.uid())::text);
CREATE POLICY upload_own_avatar ON storage.objects FOR INSERT TO authenticated WITH CHECK(bucket_id='avatars' AND name=(SELECT auth.uid())::text || '/avatar.png');
CREATE POLICY update_own_avatar ON storage.objects FOR UPDATE TO authenticated USING(bucket_id='avatars' AND name=(SELECT auth.uid())::text || '/avatar.png') WITH CHECK(bucket_id='avatars' AND name=(SELECT auth.uid())::text || '/avatar.png');
CREATE POLICY delete_own_avatar ON storage.objects FOR DELETE TO authenticated USING(bucket_id='avatars' AND (storage.foldername(name))[1]=(SELECT auth.uid())::text);
"""


def upgrade():
    connection = op.get_bind()
    connection.exec_driver_sql(SQL, execution_options={"no_parameters": True})
    if connection.exec_driver_sql("SELECT to_regclass('storage.buckets')").scalar():
        connection.exec_driver_sql(STORAGE_SQL, execution_options={"no_parameters": True})


def downgrade():
    raise RuntimeError("Stage 2 is additive; redeploy the previous service-role build to roll back")
