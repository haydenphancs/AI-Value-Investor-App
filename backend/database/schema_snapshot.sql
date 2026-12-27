--
-- PostgreSQL database dump
--

\restrict PKY16HrmLndW29IVirOILPhCDBgSijIxmr5eFVgGqzDL2dLXVjgotMn1TvIouPh

-- Dumped from database version 17.6
-- Dumped by pg_dump version 18.4

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: auth; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA auth;


--
-- Name: extensions; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA extensions;


--
-- Name: graphql; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA graphql;


--
-- Name: graphql_public; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA graphql_public;


--
-- Name: pgbouncer; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA pgbouncer;


--
-- Name: public; Type: SCHEMA; Schema: -; Owner: -
--

-- *not* creating schema, since initdb creates it


--
-- Name: SCHEMA public; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON SCHEMA public IS '';


--
-- Name: realtime; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA realtime;


--
-- Name: storage; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA storage;


--
-- Name: supabase_migrations; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA supabase_migrations;


--
-- Name: vault; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA vault;


--
-- Name: pg_stat_statements; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_stat_statements WITH SCHEMA extensions;


--
-- Name: EXTENSION pg_stat_statements; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pg_stat_statements IS 'track planning and execution statistics of all SQL statements executed';


--
-- Name: pgcrypto; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA extensions;


--
-- Name: EXTENSION pgcrypto; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pgcrypto IS 'cryptographic functions';


--
-- Name: supabase_vault; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS supabase_vault WITH SCHEMA vault;


--
-- Name: EXTENSION supabase_vault; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION supabase_vault IS 'Supabase Vault Extension';


--
-- Name: uuid-ossp; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA extensions;


--
-- Name: EXTENSION "uuid-ossp"; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION "uuid-ossp" IS 'generate universally unique identifiers (UUIDs)';


--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;


--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';


--
-- Name: aal_level; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.aal_level AS ENUM (
    'aal1',
    'aal2',
    'aal3'
);


--
-- Name: code_challenge_method; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.code_challenge_method AS ENUM (
    's256',
    'plain'
);


--
-- Name: factor_status; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.factor_status AS ENUM (
    'unverified',
    'verified'
);


--
-- Name: factor_type; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.factor_type AS ENUM (
    'totp',
    'webauthn',
    'phone',
    'recovery_code'
);


--
-- Name: oauth_authorization_status; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.oauth_authorization_status AS ENUM (
    'pending',
    'approved',
    'denied',
    'expired'
);


--
-- Name: oauth_client_type; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.oauth_client_type AS ENUM (
    'public',
    'confidential'
);


--
-- Name: oauth_registration_type; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.oauth_registration_type AS ENUM (
    'dynamic',
    'manual'
);


--
-- Name: oauth_response_type; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.oauth_response_type AS ENUM (
    'code'
);


--
-- Name: one_time_token_type; Type: TYPE; Schema: auth; Owner: -
--

CREATE TYPE auth.one_time_token_type AS ENUM (
    'confirmation_token',
    'reauthentication_token',
    'recovery_token',
    'email_change_token_new',
    'email_change_token_current',
    'phone_change_token'
);


--
-- Name: asset_type; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.asset_type AS ENUM (
    'etf',
    'index',
    'crypto',
    'commodity'
);


--
-- Name: book_level; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.book_level AS ENUM (
    'Starter',
    'Intermediate',
    'Advanced'
);


--
-- Name: bookmark_type; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.bookmark_type AS ENUM (
    'book',
    'lesson',
    'article',
    'report'
);


--
-- Name: chat_message_role; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.chat_message_role AS ENUM (
    'user',
    'assistant',
    'system'
);


--
-- Name: lesson_level; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.lesson_level AS ENUM (
    'foundation',
    'analysis',
    'strategies',
    'mastery'
);


--
-- Name: lesson_status; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.lesson_status AS ENUM (
    'completed',
    'upNext',
    'notStarted'
);


--
-- Name: money_move_category; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.money_move_category AS ENUM (
    'blueprints',
    'valueTraps',
    'battles'
);


--
-- Name: news_sentiment; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.news_sentiment AS ENUM (
    'bullish',
    'bearish',
    'neutral'
);


--
-- Name: report_status; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.report_status AS ENUM (
    'pending',
    'processing',
    'completed',
    'failed',
    'deleted'
);


--
-- Name: trade_action; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.trade_action AS ENUM (
    'BOUGHT',
    'SOLD'
);


--
-- Name: trade_type; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.trade_type AS ENUM (
    'New',
    'Increased',
    'Decreased',
    'Closed'
);


--
-- Name: user_tier; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.user_tier AS ENUM (
    'free',
    'pro',
    'premium'
);


--
-- Name: whale_category; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.whale_category AS ENUM (
    'investors',
    'institutions',
    'politicians',
    'crypto'
);


--
-- Name: whale_risk_profile; Type: TYPE; Schema: public; Owner: -
--

CREATE TYPE public.whale_risk_profile AS ENUM (
    'conservative',
    'moderate',
    'aggressive',
    'very_aggressive'
);


--
-- Name: action; Type: TYPE; Schema: realtime; Owner: -
--

CREATE TYPE realtime.action AS ENUM (
    'INSERT',
    'UPDATE',
    'DELETE',
    'TRUNCATE',
    'ERROR'
);


--
-- Name: equality_op; Type: TYPE; Schema: realtime; Owner: -
--

CREATE TYPE realtime.equality_op AS ENUM (
    'eq',
    'neq',
    'lt',
    'lte',
    'gt',
    'gte',
    'in',
    'like',
    'ilike',
    'is',
    'match',
    'imatch',
    'isdistinct'
);


--
-- Name: user_defined_filter; Type: TYPE; Schema: realtime; Owner: -
--

CREATE TYPE realtime.user_defined_filter AS (
	column_name text,
	op realtime.equality_op,
	value text,
	negate boolean
);


--
-- Name: wal_column; Type: TYPE; Schema: realtime; Owner: -
--

CREATE TYPE realtime.wal_column AS (
	name text,
	type_name text,
	type_oid oid,
	value jsonb,
	is_pkey boolean,
	is_selectable boolean
);


--
-- Name: wal_rls; Type: TYPE; Schema: realtime; Owner: -
--

CREATE TYPE realtime.wal_rls AS (
	wal jsonb,
	is_rls_enabled boolean,
	subscription_ids uuid[],
	errors text[]
);


--
-- Name: buckettype; Type: TYPE; Schema: storage; Owner: -
--

CREATE TYPE storage.buckettype AS ENUM (
    'STANDARD',
    'ANALYTICS',
    'VECTOR'
);


--
-- Name: email(); Type: FUNCTION; Schema: auth; Owner: -
--

CREATE FUNCTION auth.email() RETURNS text
    LANGUAGE sql STABLE
    AS $$
  select 
  coalesce(
    nullif(current_setting('request.jwt.claim.email', true), ''),
    (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'email')
  )::text
$$;


--
-- Name: FUNCTION email(); Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON FUNCTION auth.email() IS 'Deprecated. Use auth.jwt() -> ''email'' instead.';


--
-- Name: jwt(); Type: FUNCTION; Schema: auth; Owner: -
--

CREATE FUNCTION auth.jwt() RETURNS jsonb
    LANGUAGE sql STABLE
    AS $$
  select 
    coalesce(
        nullif(current_setting('request.jwt.claim', true), ''),
        nullif(current_setting('request.jwt.claims', true), '')
    )::jsonb
$$;


--
-- Name: role(); Type: FUNCTION; Schema: auth; Owner: -
--

CREATE FUNCTION auth.role() RETURNS text
    LANGUAGE sql STABLE
    AS $$
  select 
  coalesce(
    nullif(current_setting('request.jwt.claim.role', true), ''),
    (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'role')
  )::text
$$;


--
-- Name: FUNCTION role(); Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON FUNCTION auth.role() IS 'Deprecated. Use auth.jwt() -> ''role'' instead.';


--
-- Name: uid(); Type: FUNCTION; Schema: auth; Owner: -
--

CREATE FUNCTION auth.uid() RETURNS uuid
    LANGUAGE sql STABLE
    AS $$
  select 
  coalesce(
    nullif(current_setting('request.jwt.claim.sub', true), ''),
    (nullif(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub')
  )::uuid
$$;


--
-- Name: FUNCTION uid(); Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON FUNCTION auth.uid() IS 'Deprecated. Use auth.jwt() -> ''sub'' instead.';


--
-- Name: grant_pg_cron_access(); Type: FUNCTION; Schema: extensions; Owner: -
--

CREATE FUNCTION extensions.grant_pg_cron_access() RETURNS event_trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF EXISTS (
    SELECT
    FROM pg_event_trigger_ddl_commands() AS ev
    JOIN pg_extension AS ext
    ON ev.objid = ext.oid
    WHERE ext.extname = 'pg_cron'
  )
  THEN
    grant usage on schema cron to postgres with grant option;

    alter default privileges in schema cron grant all on tables to postgres with grant option;
    alter default privileges in schema cron grant all on functions to postgres with grant option;
    alter default privileges in schema cron grant all on sequences to postgres with grant option;

    alter default privileges for user supabase_admin in schema cron grant all
        on sequences to postgres with grant option;
    alter default privileges for user supabase_admin in schema cron grant all
        on tables to postgres with grant option;
    alter default privileges for user supabase_admin in schema cron grant all
        on functions to postgres with grant option;

    grant all privileges on all tables in schema cron to postgres with grant option;
    revoke all on table cron.job from postgres;
    grant select on table cron.job to postgres with grant option;
    revoke trigger on cron.job_run_details from postgres;
  END IF;
END;
$$;


--
-- Name: FUNCTION grant_pg_cron_access(); Type: COMMENT; Schema: extensions; Owner: -
--

COMMENT ON FUNCTION extensions.grant_pg_cron_access() IS 'Grants access to pg_cron';


--
-- Name: grant_pg_graphql_access(); Type: FUNCTION; Schema: extensions; Owner: -
--

CREATE FUNCTION extensions.grant_pg_graphql_access() RETURNS event_trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $_$
begin
    if not exists (
        select 1
        from pg_catalog.pg_event_trigger_ddl_commands() ev
        join pg_catalog.pg_extension e on ev.objid = e.oid
        where e.extname = 'pg_graphql'
    ) then
        return;
    end if;

    drop function if exists graphql_public.graphql;
    create or replace function graphql_public.graphql(
        "operationName" text default null,
        query text default null,
        variables jsonb default null,
        extensions jsonb default null
    )
        returns jsonb
        language sql
    as $$
        select graphql.resolve(
            query := query,
            variables := coalesce(variables, '{}'),
            "operationName" := "operationName",
            extensions := extensions
        );
    $$;

    -- Attach the wrapper to the extension so DROP EXTENSION cascades to it,
    -- which in turn triggers set_graphql_placeholder to reinstall the "not enabled" stub.
    alter extension pg_graphql add function graphql_public.graphql(text, text, jsonb, jsonb);

    grant usage on schema graphql to postgres, anon, authenticated, service_role;
    grant execute on function graphql.resolve to postgres, anon, authenticated, service_role;
    grant usage on schema graphql to postgres with grant option;
    grant usage on schema graphql_public to postgres with grant option;
end;
$_$;


--
-- Name: FUNCTION grant_pg_graphql_access(); Type: COMMENT; Schema: extensions; Owner: -
--

COMMENT ON FUNCTION extensions.grant_pg_graphql_access() IS 'Grants access to pg_graphql';


--
-- Name: grant_pg_net_access(); Type: FUNCTION; Schema: extensions; Owner: -
--

CREATE FUNCTION extensions.grant_pg_net_access() RETURNS event_trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
BEGIN
  IF EXISTS (
    SELECT 1
    FROM pg_event_trigger_ddl_commands() AS ev
    JOIN pg_extension AS ext
    ON ev.objid = ext.oid
    WHERE ext.extname = 'pg_net'
  )
  THEN
    IF NOT EXISTS (
      SELECT 1
      FROM pg_roles
      WHERE rolname = 'supabase_functions_admin'
    )
    THEN
      CREATE USER supabase_functions_admin NOINHERIT CREATEROLE LOGIN NOREPLICATION;
    END IF;

    GRANT USAGE ON SCHEMA net TO supabase_functions_admin, postgres, anon, authenticated, service_role;

    IF EXISTS (
      SELECT FROM pg_extension
      WHERE extname = 'pg_net'
      -- all versions in use on existing projects as of 2025-02-20
      -- version 0.12.0 onwards don't need these applied
      AND extversion IN ('0.2', '0.6', '0.7', '0.7.1', '0.8.0', '0.10.0', '0.11.0')
    ) THEN
      ALTER function net.http_get(url text, params jsonb, headers jsonb, timeout_milliseconds integer) SECURITY DEFINER;
      ALTER function net.http_post(url text, body jsonb, params jsonb, headers jsonb, timeout_milliseconds integer) SECURITY DEFINER;

      ALTER function net.http_get(url text, params jsonb, headers jsonb, timeout_milliseconds integer) SET search_path = net;
      ALTER function net.http_post(url text, body jsonb, params jsonb, headers jsonb, timeout_milliseconds integer) SET search_path = net;

      REVOKE ALL ON FUNCTION net.http_get(url text, params jsonb, headers jsonb, timeout_milliseconds integer) FROM PUBLIC;
      REVOKE ALL ON FUNCTION net.http_post(url text, body jsonb, params jsonb, headers jsonb, timeout_milliseconds integer) FROM PUBLIC;

      GRANT EXECUTE ON FUNCTION net.http_get(url text, params jsonb, headers jsonb, timeout_milliseconds integer) TO supabase_functions_admin, postgres, anon, authenticated, service_role;
      GRANT EXECUTE ON FUNCTION net.http_post(url text, body jsonb, params jsonb, headers jsonb, timeout_milliseconds integer) TO supabase_functions_admin, postgres, anon, authenticated, service_role;
    END IF;
  END IF;
END;
$$;


--
-- Name: FUNCTION grant_pg_net_access(); Type: COMMENT; Schema: extensions; Owner: -
--

COMMENT ON FUNCTION extensions.grant_pg_net_access() IS 'Grants access to pg_net';


--
-- Name: pgrst_ddl_watch(); Type: FUNCTION; Schema: extensions; Owner: -
--

CREATE FUNCTION extensions.pgrst_ddl_watch() RETURNS event_trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  cmd record;
  obj_schema text;
BEGIN
  FOR cmd IN SELECT * FROM pg_event_trigger_ddl_commands()
  LOOP
    -- triggers and rules have no schema of their own (schema_name is NULL),
    -- so use the schema of the table they belong to
    obj_schema := CASE
      WHEN cmd.object_type IN ('trigger', 'rule')
        THEN (pg_identify_object_as_address(cmd.classid, cmd.objid, cmd.objsubid)).object_names[1]
      ELSE cmd.schema_name
    END;

    IF cmd.command_tag IN (
      'CREATE SCHEMA', 'ALTER SCHEMA'
    , 'CREATE TABLE', 'CREATE TABLE AS', 'SELECT INTO', 'ALTER TABLE'
    , 'CREATE FOREIGN TABLE', 'ALTER FOREIGN TABLE'
    , 'CREATE VIEW', 'ALTER VIEW'
    , 'CREATE MATERIALIZED VIEW', 'ALTER MATERIALIZED VIEW'
    , 'CREATE FUNCTION', 'ALTER FUNCTION'
    , 'CREATE TRIGGER'
    , 'CREATE TYPE', 'ALTER TYPE'
    , 'CREATE RULE'
    , 'COMMENT'
    )
    -- don't notify in case of CREATE TEMP table or other objects created on pg_temp
    -- also exclude any objects inside Supabase schemas
    AND COALESCE(obj_schema, '') NOT IN ('pg_temp', 'auth', 'realtime', '_realtime', 'storage')
    THEN
      NOTIFY pgrst, 'reload schema';
    END IF;
  END LOOP;
END; $$;


--
-- Name: pgrst_drop_watch(); Type: FUNCTION; Schema: extensions; Owner: -
--

CREATE FUNCTION extensions.pgrst_drop_watch() RETURNS event_trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $$
DECLARE
  obj record;
  obj_schema text;
BEGIN
  FOR obj IN SELECT * FROM pg_event_trigger_dropped_objects()
  LOOP
    -- triggers and rules have no schema of their own (schema_name is NULL),
    -- so use the schema of the table they belonged to
    obj_schema := CASE
      WHEN obj.object_type IN ('trigger', 'rule') THEN obj.address_names[1]
      ELSE obj.schema_name
    END;

    IF obj.object_type IN (
      'schema'
    , 'table'
    , 'foreign table'
    , 'view'
    , 'materialized view'
    , 'function'
    , 'trigger'
    , 'type'
    , 'rule'
    )
    AND obj.is_temporary IS false -- no pg_temp objects
    -- also exclude any objects inside Supabase schemas
    AND COALESCE(obj_schema, '') NOT IN ('pg_temp', 'auth', 'realtime', '_realtime', 'storage')
    THEN
      NOTIFY pgrst, 'reload schema';
    END IF;
  END LOOP;
END; $$;


--
-- Name: set_graphql_placeholder(); Type: FUNCTION; Schema: extensions; Owner: -
--

CREATE FUNCTION extensions.set_graphql_placeholder() RETURNS event_trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog', 'pg_temp'
    AS $_$
    DECLARE
    graphql_is_dropped bool;
    BEGIN
    graphql_is_dropped = (
        SELECT ev.schema_name = 'graphql_public'
        FROM pg_event_trigger_dropped_objects() AS ev
        WHERE ev.schema_name = 'graphql_public'
    );

    IF graphql_is_dropped
    THEN
        create or replace function graphql_public.graphql(
            "operationName" text default null,
            query text default null,
            variables jsonb default null,
            extensions jsonb default null
        )
            returns jsonb
            language plpgsql
            set search_path to ''
        as $$
            DECLARE
                server_version float;
            BEGIN
                server_version = (SELECT (SPLIT_PART((select version()), ' ', 2))::float);

                IF server_version >= 14 THEN
                    RETURN jsonb_build_object(
                        'errors', jsonb_build_array(
                            jsonb_build_object(
                                'message', 'pg_graphql extension is not enabled.'
                            )
                        )
                    );
                ELSE
                    RETURN jsonb_build_object(
                        'errors', jsonb_build_array(
                            jsonb_build_object(
                                'message', 'pg_graphql is only available on projects running Postgres 14 onwards.'
                            )
                        )
                    );
                END IF;
            END;
        $$;
    END IF;

    END;
$_$;


--
-- Name: FUNCTION set_graphql_placeholder(); Type: COMMENT; Schema: extensions; Owner: -
--

COMMENT ON FUNCTION extensions.set_graphql_placeholder() IS 'Reintroduces placeholder function for graphql_public.graphql';


--
-- Name: graphql(text, text, jsonb, jsonb); Type: FUNCTION; Schema: graphql_public; Owner: -
--

CREATE FUNCTION graphql_public.graphql("operationName" text DEFAULT NULL::text, query text DEFAULT NULL::text, variables jsonb DEFAULT NULL::jsonb, extensions jsonb DEFAULT NULL::jsonb) RETURNS jsonb
    LANGUAGE plpgsql
    AS $$
            DECLARE
                server_version float;
            BEGIN
                server_version = (SELECT (SPLIT_PART((select version()), ' ', 2))::float);

                IF server_version >= 14 THEN
                    RETURN jsonb_build_object(
                        'errors', jsonb_build_array(
                            jsonb_build_object(
                                'message', 'pg_graphql extension is not enabled.'
                            )
                        )
                    );
                ELSE
                    RETURN jsonb_build_object(
                        'errors', jsonb_build_array(
                            jsonb_build_object(
                                'message', 'pg_graphql is only available on projects running Postgres 14 onwards.'
                            )
                        )
                    );
                END IF;
            END;
        $$;


--
-- Name: get_auth(text); Type: FUNCTION; Schema: pgbouncer; Owner: -
--

CREATE FUNCTION pgbouncer.get_auth(p_usename text) RETURNS TABLE(username text, password text)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO ''
    AS $_$
  BEGIN
      RAISE DEBUG 'PgBouncer auth request: %', p_usename;

      RETURN QUERY
      SELECT
          rolname::text,
          CASE WHEN rolvaliduntil < now()
              THEN null
              ELSE rolpassword::text
          END
      FROM pg_authid
      WHERE rolname=$1 and rolcanlogin;
  END;
  $_$;


--
-- Name: _account_fingerprint(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._account_fingerprint(p_kind text, p_value text) RETURNS text
    LANGUAGE plpgsql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_key bytea;
BEGIN
    IF p_kind IS NULL OR p_value IS NULL OR p_value = '' THEN
        RETURN NULL;
    END IF;
    SELECT decode(s.decrypted_secret, 'hex') INTO v_key
      FROM vault.decrypted_secrets s
     WHERE s.name = 'deleted_account_fingerprint_key';
    IF v_key IS NULL OR length(v_key) < 32 THEN
        RAISE EXCEPTION 'deleted_account_fingerprint_key is missing from Vault (migration 211)';
    END IF;
    RETURN encode(
        extensions.hmac(convert_to(p_kind || ':' || p_value, 'UTF8'), v_key, 'sha256'),
        'hex'
    );
END;
$$;


--
-- Name: _account_fingerprints(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._account_fingerprints(p_user_id uuid) RETURNS TABLE(kind text, fingerprint text)
    LANGUAGE sql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $_$
    WITH keys AS (
        SELECT 'email'::text AS kind, public.canonical_account_email(u.email) AS value
          FROM auth.users u
         WHERE u.id = p_user_id
        UNION
        SELECT 'email', public.canonical_account_email(i.identity_data ->> 'email')
          FROM auth.identities i
         WHERE i.user_id = p_user_id
        UNION
        SELECT lower(i.provider), i.provider_id
          FROM auth.identities i
         WHERE i.user_id = p_user_id
           AND lower(i.provider) NOT IN ('email', 'phone')
           AND lower(i.provider) ~ '^[a-z0-9_]{1,32}$'
           AND COALESCE(i.provider_id, '') <> ''
    )
    SELECT DISTINCT k.kind, public._account_fingerprint(k.kind, k.value)
      FROM keys k
     WHERE k.value IS NOT NULL AND k.value <> '';
$_$;


--
-- Name: _lock_refresh_sessions(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._lock_refresh_sessions(p_user_id uuid) RETURNS void
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT pg_advisory_xact_lock(hashtextextended('auth_refresh_sessions:' || p_user_id::text, 0));
$$;


--
-- Name: _prune_refresh_sessions(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._prune_refresh_sessions(p_user_id uuid) RETURNS void
    LANGUAGE sql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    DELETE FROM public.auth_refresh_tokens t
     WHERE t.user_id = p_user_id
       AND t.expires_at < now() - interval '1 day';
    DELETE FROM public.auth_refresh_families f
     WHERE f.user_id = p_user_id
       AND f.created_at < now() - interval '1 day'
       AND NOT EXISTS (
           SELECT 1 FROM public.auth_refresh_tokens t WHERE t.family_id = f.family_id
       );
$$;


--
-- Name: _revoke_widget_grants_for_session(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public._revoke_widget_grants_for_session() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    UPDATE public.widget_holdings_grants g
       SET revoked_at = now(),
           revoke_reason = CASE NEW.revoke_reason
                               WHEN 'logout' THEN 'logout'
                               WHEN 'reuse' THEN 'reuse'
                               WHEN 'signout_all' THEN 'signout_all'
                               ELSE 'session_ended'
                           END,
           push_token = NULL, push_environment = NULL, last_head_ticker = NULL
     WHERE g.sid = NEW.family_id
       AND g.user_id = NEW.user_id
       AND g.revoked_at IS NULL;
    RETURN NULL;
END;
$$;


--
-- Name: account_auth_methods(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.account_auth_methods(p_user_id uuid) RETURNS jsonb
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT CASE
        WHEN NOT EXISTS (SELECT 1 FROM auth.users u WHERE u.id = p_user_id) THEN NULL
        ELSE jsonb_build_object(
            'has_password', (
                SELECT (u.encrypted_password IS NOT NULL AND u.encrypted_password <> '')
                  FROM auth.users u
                 WHERE u.id = p_user_id
            ),
            'providers', COALESCE((
                SELECT array_agg(DISTINCT i.provider ORDER BY i.provider)
                  FROM auth.identities i
                 WHERE i.user_id = p_user_id
            ), ARRAY[]::text[])
        )
    END;
$$;


--
-- Name: FUNCTION account_auth_methods(p_user_id uuid); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.account_auth_methods(p_user_id uuid) IS 'Returns {has_password, providers} for an account, or NULL if no auth.users row matches. has_password reads auth.users.encrypted_password (authoritative: an admin password write does not necessarily create an email identity). service_role only — see the REVOKE below.';


--
-- Name: account_has_identity(uuid, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.account_has_identity(p_user_id uuid, p_provider text, p_subject text) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT EXISTS (
        SELECT 1
          FROM auth.identities i
         WHERE i.user_id = p_user_id
           AND i.provider = p_provider
           AND (i.provider_id = p_subject OR i.identity_data->>'sub' = p_subject)
    );
$$;


--
-- Name: add_chat_tokens(uuid, date, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.add_chat_tokens(p_user_id uuid, p_day date, p_tokens integer) RETURNS bigint
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_tokens BIGINT;
BEGIN
    IF p_tokens IS NULL OR p_tokens <= 0 THEN
        p_tokens := 0;
    END IF;

    INSERT INTO chat_usage_budget (user_id, budget_day, token_count, updated_at)
    VALUES (p_user_id, p_day, p_tokens, NOW())
    ON CONFLICT (user_id, budget_day) DO UPDATE
        SET token_count = chat_usage_budget.token_count + p_tokens,
            updated_at = NOW()
    RETURNING token_count INTO v_tokens;

    RETURN COALESCE(v_tokens, 0);
END;
$$;


--
-- Name: add_purchased_credits(text, uuid, text, integer, text, text, integer, uuid, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.add_purchased_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text DEFAULT 'Production'::text, p_original_transaction_id text DEFAULT NULL::text, p_price_cents integer DEFAULT NULL::integer, p_app_account_token uuid DEFAULT NULL::uuid, p_purchased_at timestamp with time zone DEFAULT NULL::timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST      CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_env       TEXT;
    v_inserted  INTEGER := 0;
    v_owner     UUID;
    v_credits   INTEGER;
    v_spendable INTEGER;
BEGIN
    -- Same guest guard as ensure_credit_period / spend_credits / grant_tier_upgrade. The
    -- endpoint already refuses guests, so reaching here means a bug or a stray call; refuse
    -- rather than crediting the shared sentinel every signed-out install uses.
    IF p_user_id IS NULL OR p_user_id = _GUEST THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'reason', 'guest_or_null_user');
    END IF;

    IF p_transaction_id IS NULL OR p_transaction_id = '' THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'reason', 'missing_transaction_id');
    END IF;

    -- NULL environment would defeat the unique index (NULLs are distinct), so the same
    -- purchase could be granted repeatedly. Never let it through.
    v_env := COALESCE(NULLIF(p_environment, ''), 'Production');

    -- A non-positive grant is a corrupt catalog row or a caller bug. Refuse BEFORE the dedup
    -- INSERT: writing a purchase row for a zero grant is unrecoverable, because every
    -- redelivery afterwards finds a duplicate and reports "replay" forever. The user paid, so
    -- a silent zero-grant is the worst outcome available.
    IF p_credits IS NULL OR p_credits <= 0 THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'reason', 'non_positive_credits');
    END IF;

    -- THE idempotency. Claim the transaction id first: if this INSERT does nothing, another
    -- delivery of the same purchase already granted it and no balance is touched below.
    -- Doing it before the balance work also makes the common (replay) case one statement.
    INSERT INTO public.credit_purchases (
        user_id, transaction_id, environment, original_transaction_id,
        product_id, credits, price_cents, app_account_token, purchased_at
    ) VALUES (
        p_user_id, p_transaction_id, v_env, p_original_transaction_id,
        p_product_id, p_credits, p_price_cents, p_app_account_token, p_purchased_at
    )
    ON CONFLICT (environment, transaction_id) DO NOTHING;

    GET DIAGNOSTICS v_inserted = ROW_COUNT;

    IF v_inserted = 0 THEN
        SELECT user_id, credits INTO v_owner, v_credits
          FROM public.credit_purchases
         WHERE environment = v_env AND transaction_id = p_transaction_id;

        -- Ownership of a transaction never moves. Answering "retry later" here would make the
        -- client leave the transaction unfinished and redeliver it on every launch forever —
        -- the exact failure PURCHASE_ALREADY_LINKED / 409 was added to end for subscriptions.
        IF v_owner IS DISTINCT FROM p_user_id THEN
            RETURN jsonb_build_object('outcome', 'conflict', 'owner_user_id', v_owner);
        END IF;

        SELECT spendable INTO v_spendable
          FROM public.user_credits WHERE user_id = p_user_id;

        RETURN jsonb_build_object(
            'outcome',   'replay',
            'credits',   v_credits,
            'spendable', COALESCE(v_spendable, 0)
        );
    END IF;

    -- Fresh grant. ensure_credit_period creates the balance row if this is the user's first
    -- touch, rolls a due month, and takes SELECT ... FOR UPDATE on the row — held for the rest
    -- of this transaction, so a concurrent grant or spend serialises behind us. Reused rather
    -- than re-implemented so the first-touch race handling stays in one place, and so we never
    -- hand-insert a row with a wrong `resets_at` that would skip the user's first allocation.
    PERFORM public.ensure_credit_period(p_user_id);

    UPDATE public.user_credits
       SET purchased_total = purchased_total + p_credits,
           updated_at      = NOW()
     WHERE user_id = p_user_id
    RETURNING spendable INTO v_spendable;

    IF v_spendable IS NULL THEN
        -- ensure_credit_period should have guaranteed a row. If it somehow did not, RAISE so
        -- the whole transaction — including the credit_purchases claim — rolls back. Otherwise
        -- the id is burned with no credits granted and every retry reports "replay".
        RAISE EXCEPTION
            'add_purchased_credits: no user_credits row for % after ensure_credit_period',
            p_user_id;
    END IF;

    INSERT INTO public.credit_transactions
        (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
    VALUES
        (p_user_id, p_credits, 0, p_credits, 'pack_purchase', p_transaction_id, v_spendable);

    RETURN jsonb_build_object(
        'outcome',   'granted',
        'credits',   p_credits,
        'spendable', v_spendable
    );
END;
$$;


--
-- Name: add_sandbox_pack_credits(text, uuid, text, integer, text, text, integer, uuid, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.add_sandbox_pack_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text DEFAULT 'Production'::text, p_original_transaction_id text DEFAULT NULL::text, p_price_cents integer DEFAULT NULL::integer, p_app_account_token uuid DEFAULT NULL::uuid, p_purchased_at timestamp with time zone DEFAULT NULL::timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST        CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    -- add_purchased_credits' own normalisation of the dedup key's environment.
    v_env         TEXT := COALESCE(NULLIF(p_environment, ''), 'Production');
    v_now_et      TIMESTAMP;
    v_month_start TIMESTAMPTZ;
    v_next_reset  TIMESTAMPTZ;
    v_used        INTEGER;
BEGIN
    -- Not a valid Sandbox grant: add_purchased_credits decides, unchanged. Its guards (guest,
    -- missing transaction id, non-positive credits) and its NOT NULL product column answer
    -- exactly as they do for a direct call.
    IF v_env <> 'Sandbox'
       OR p_user_id IS NULL OR p_user_id = _GUEST
       OR p_transaction_id IS NULL OR p_transaction_id = ''
       OR p_product_id IS NULL
       OR p_credits IS NULL OR p_credits <= 0 THEN
        RETURN public.add_purchased_credits(
            p_transaction_id, p_user_id, p_product_id, p_credits, p_environment,
            p_original_transaction_id, p_price_cents, p_app_account_token, p_purchased_at
        );
    END IF;

    -- One Sandbox grant of this pack for this account at a time, held to commit.
    PERFORM pg_advisory_xact_lock(
        hashtextextended('sandbox_pack_cap:' || p_user_id::text || ':' || p_product_id, 0)
    );

    -- A transaction already recorded keeps add_purchased_credits' answer: 'replay' for its
    -- owner (nothing granted, success, so the client finishes it), 'conflict' for anyone else.
    IF EXISTS (
        SELECT 1
          FROM public.credit_purchases
         WHERE environment = 'Sandbox'
           AND transaction_id = p_transaction_id
    ) THEN
        RETURN public.add_purchased_credits(
            p_transaction_id, p_user_id, p_product_id, p_credits, p_environment,
            p_original_transaction_id, p_price_cents, p_app_account_token, p_purchased_at
        );
    END IF;

    -- The current ET calendar month, the same idiom as ensure_credit_period.
    v_now_et      := (now() AT TIME ZONE 'America/New_York');
    v_month_start := date_trunc('month', v_now_et) AT TIME ZONE 'America/New_York';
    v_next_reset  := (date_trunc('month', v_now_et) + INTERVAL '1 month')
                         AT TIME ZONE 'America/New_York';

    -- Revoked rows and refund tombstones count: see the header.
    SELECT count(*) INTO v_used
      FROM public.credit_purchases
     WHERE user_id = p_user_id
       AND environment = 'Sandbox'
       AND product_id = p_product_id
       AND created_at >= v_month_start;

    IF v_used >= 1 THEN
        -- Refused, and nothing is written: no credit_purchases row, no balance change, no
        -- ledger line. Terminal for this transaction (the backend answers 409
        -- SANDBOX_PURCHASE_LIMIT and the client finishes it).
        RETURN jsonb_build_object(
            'outcome',    'sandbox_limit',
            'product_id', p_product_id,
            'resets_at',  v_next_reset
        );
    END IF;

    RETURN public.add_purchased_credits(
        p_transaction_id, p_user_id, p_product_id, p_credits, p_environment,
        p_original_transaction_id, p_price_cents, p_app_account_token, p_purchased_at
    );
END;
$$;


--
-- Name: FUNCTION add_sandbox_pack_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text, p_original_transaction_id text, p_price_cents integer, p_app_account_token uuid, p_purchased_at timestamp with time zone); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.add_sandbox_pack_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text, p_original_transaction_id text, p_price_cents integer, p_app_account_token uuid, p_purchased_at timestamp with time zone) IS 'Sandbox credit packs on a Production server (TestFlight / App Review, never charged by Apple): each pack product is granted at most once per account per America/New_York calendar month. Same parameters as add_purchased_credits, which it delegates to for every grant, replay, conflict and invalid input; over the limit it answers outcome ''sandbox_limit'' and writes nothing. Revoked rows count. Service-role-only (migration 224).';


--
-- Name: canonical_account_email(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.canonical_account_email(p_email text) RETURNS text
    LANGUAGE plpgsql IMMUTABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_email  text;
    v_at     integer;
    v_local  text;
    v_domain text;
    v_plus   integer;
BEGIN
    IF p_email IS NULL THEN
        RETURN NULL;
    END IF;
    v_email := lower(btrim(p_email, E' \t\r\n'));
    IF strpos(v_email, '@') = 0 THEN
        RETURN NULL;
    END IF;
    -- Split at the LAST '@' (a quoted local part may hold another one).
    v_at := length(v_email) - strpos(reverse(v_email), '@') + 1;
    v_local := left(v_email, v_at - 1);
    v_domain := substr(v_email, v_at + 1);
    IF v_local = '' OR v_domain = '' THEN
        RETURN NULL;
    END IF;
    v_plus := strpos(v_local, '+');
    IF v_plus > 1 THEN
        v_local := left(v_local, v_plus - 1);
    END IF;
    IF v_domain IN ('gmail.com', 'googlemail.com') THEN
        IF replace(v_local, '.', '') <> '' THEN
            v_local := replace(v_local, '.', '');
        END IF;
        v_domain := 'gmail.com';
    END IF;
    RETURN v_local || '@' || v_domain;
END;
$$;


--
-- Name: FUNCTION canonical_account_email(p_email text); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.canonical_account_email(p_email text) IS 'One address per inbox: lower(trim), local part cut at its first +, Gmail dots removed, googlemail.com -> gmail.com. NULL without a local part and a domain. IMMUTABLE (an index uses it). Migration 211.';


--
-- Name: charge_user_credits(uuid, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.charge_user_credits(p_user_id uuid, p_amount integer) RETURNS integer
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    new_remaining INT;
BEGIN
    UPDATE public.user_credits
       SET used       = used + p_amount,
           updated_at = now()
     WHERE user_id   = p_user_id
       AND (total - used) >= p_amount
    RETURNING (total - used) INTO new_remaining;

    RETURN new_remaining;  -- NULL when WHERE missed (insufficient balance)
END;
$$;


--
-- Name: FUNCTION charge_user_credits(p_user_id uuid, p_amount integer); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.charge_user_credits(p_user_id uuid, p_amount integer) IS 'DEPRECATED (migration 118). Pool-blind: tests and mutates user_credits.used against `total` only and cannot see the purchased pool, so it will refuse a spend the user can afford and bypass the granted-first ordering. Use spend_credits. Unused by application code as of migration 118.';


--
-- Name: check_widget_holdings_grant(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.check_widget_holdings_grant(p_key_hash text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $_$
DECLARE
    v       public.widget_holdings_grants%ROWTYPE;
    v_pw    timestamptz;
    v_sr    timestamptz;
    v_stamp timestamptz;
BEGIN
    IF p_key_hash IS NULL OR p_key_hash !~ '^[0-9a-f]{64}$' THEN
        RETURN jsonb_build_object('status', 'unknown');
    END IF;

    SELECT * INTO v FROM public.widget_holdings_grants g WHERE g.key_hash = p_key_hash;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'unknown');
    END IF;

    -- The predicate DECIDES; the branches below only name why a dead grant is dead.
    IF NOT public.widget_holdings_grant_is_live(v) THEN
        IF v.revoked_at IS NOT NULL THEN
            RETURN jsonb_build_object('status', 'revoked');
        END IF;
        IF v.expires_at <= now() THEN
            RETURN jsonb_build_object('status', 'expired');
        END IF;
        SELECT u.password_changed_at, u.sessions_revoked_at INTO v_pw, v_sr
          FROM public.users u WHERE u.id = v.user_id;
        IF NOT FOUND THEN
            RETURN jsonb_build_object('status', 'account_missing');
        END IF;
        v_stamp := GREATEST(v_pw, v_sr);
        IF v_stamp IS NOT NULL AND to_timestamp(v.minted_iat) < date_trunc('second', v_stamp) THEN
            -- An evicted grant is REVOKED the first time it is seen (D4: no holding left behind
            -- on a dead row). Nothing else would: the device's revoke-by-key is refused before
            -- the RPC runs (the key no longer authenticates), and the prune keys on revoked_at /
            -- expires_at. One row, keyed by grant_id: no lock is needed and none is held.
            UPDATE public.widget_holdings_grants g
               SET revoked_at = now(), revoke_reason = 'session_ended',
                   push_token = NULL, push_environment = NULL, last_head_ticker = NULL
             WHERE g.grant_id = v.grant_id
               AND g.revoked_at IS NULL;
            RETURN jsonb_build_object('status', 'evicted');
        END IF;
        -- Unreachable while the predicate and the branches agree; a refusal either way.
        RETURN jsonb_build_object('status', 'revoked');
    END IF;

    -- The successor's FIRST live use ends its predecessors (renewal overlap, ≤ 24 h).
    IF v.last_used_at IS NULL THEN
        UPDATE public.widget_holdings_grants g
           SET revoked_at = now(), revoke_reason = 'renewed',
               push_token = NULL, push_environment = NULL, last_head_ticker = NULL
         WHERE g.superseded_by = v.grant_id
           AND g.user_id = v.user_id
           AND g.revoked_at IS NULL;
    END IF;

    -- At most one write an hour per grant.
    UPDATE public.widget_holdings_grants g
       SET last_used_at = now()
     WHERE g.grant_id = v.grant_id
       AND g.revoked_at IS NULL
       AND (g.last_used_at IS NULL OR g.last_used_at < now() - interval '1 hour');

    RETURN jsonb_build_object(
        'status', 'live',
        'grant_id', v.grant_id,
        'user_id', v.user_id,
        'expires_at', to_char(v.expires_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
        'superseded', v.superseded_by IS NOT NULL
    );
END;
$_$;


--
-- Name: claim_chat_turn(uuid, date, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_chat_turn(p_user_id uuid, p_day date, p_turn_limit integer) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_count INTEGER;
BEGIN
    -- Guard the INSERT path: the cap only constrains the DO UPDATE branch, so without
    -- this a limit of 0 (intended kill switch) or NULL (missing env var) would still
    -- grant the day's FIRST turn — the one case the operator most wants blocked.
    IF p_turn_limit IS NULL OR p_turn_limit <= 0 THEN
        RETURN -1;
    END IF;

    INSERT INTO chat_usage_budget (user_id, budget_day, turn_count, updated_at)
    VALUES (p_user_id, p_day, 1, NOW())
    ON CONFLICT (user_id, budget_day) DO UPDATE
        SET turn_count = chat_usage_budget.turn_count + 1,
            updated_at = NOW()
        WHERE chat_usage_budget.turn_count < p_turn_limit
    RETURNING turn_count INTO v_count;

    -- No row returned => the WHERE on DO UPDATE failed => the cap is reached.
    IF v_count IS NULL THEN
        RETURN -1;
    END IF;
    RETURN v_count;
END;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: notification_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_events (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    dedup_key text NOT NULL,
    kind text NOT NULL,
    category text NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    route jsonb DEFAULT '{}'::jsonb NOT NULL,
    push_state text DEFAULT 'pending'::text NOT NULL,
    deliver_after timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text,
    claimed_at timestamp with time zone DEFAULT now() NOT NULL,
    sent_at timestamp with time zone,
    read_at timestamp with time zone,
    CONSTRAINT notification_events_attempts_check CHECK ((attempts >= 0)),
    CONSTRAINT notification_events_state_check CHECK ((push_state = ANY (ARRAY['pending'::text, 'deferred'::text, 'sent'::text, 'no_device'::text, 'dry_run'::text, 'failed'::text])))
);


--
-- Name: TABLE notification_events; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.notification_events IS 'One row per notification DECIDED (not merely delivered). UNIQUE(user_id, dedup_key) is the dedup claim: insert BEFORE sending, treat a conflict as "already handled". Doubles as the in-app inbox (title/body/route/read_at), the per-category cap ledger (category + sent_at), and the quiet-hours deferral queue (push_state/deliver_after). Swept on a retention window.';


--
-- Name: claim_due_notifications(timestamp with time zone, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_due_notifications(p_now timestamp with time zone, p_limit integer) RETURNS SETOF public.notification_events
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
BEGIN
    RETURN QUERY
    UPDATE notification_events e
       SET push_state = 'pending',
           attempts   = e.attempts + 1
     WHERE e.id IN (
        SELECT s.id
          FROM notification_events s
         WHERE s.push_state = 'deferred'
           AND s.deliver_after IS NOT NULL
           AND s.deliver_after <= p_now
         ORDER BY s.deliver_after
         FOR UPDATE SKIP LOCKED
         LIMIT GREATEST(p_limit, 0)
     )
    RETURNING e.*;
END;
$$;


--
-- Name: claim_free_followup(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_free_followup(p_session_id uuid) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_claimed BOOLEAN;
BEGIN
    IF p_session_id IS NULL THEN
        RETURN FALSE;
    END IF;

    UPDATE chat_sessions
       SET free_followup_until = NULL
     WHERE id = p_session_id
       AND free_followup_until IS NOT NULL
       AND free_followup_until > NOW()
    RETURNING TRUE INTO v_claimed;

    -- No row updated => no live allowance => NULL, not FALSE. Normalise it.
    RETURN COALESCE(v_claimed, FALSE);
END;
$$;


--
-- Name: claim_guest_report(uuid, date, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_guest_report(p_bucket_key uuid, p_period date, p_limit integer) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_count INTEGER;
BEGIN
    -- Guard the INSERT path: the cap only constrains the DO UPDATE branch, so without
    -- this a limit of 0 (intended kill switch) or NULL (missing env var) would still
    -- grant the month's FIRST report — the one case an operator most wants blocked.
    IF p_limit IS NULL OR p_limit <= 0 THEN
        RETURN -1;
    END IF;

    INSERT INTO guest_report_budget (bucket_key, period_month, report_count, updated_at)
    VALUES (p_bucket_key, p_period, 1, NOW())
    ON CONFLICT (bucket_key, period_month) DO UPDATE
        SET report_count = guest_report_budget.report_count + 1,
            updated_at = NOW()
        WHERE guest_report_budget.report_count < p_limit
    RETURNING report_count INTO v_count;

    -- No row returned => the WHERE on DO UPDATE failed => the cap is reached.
    IF v_count IS NULL THEN
        RETURN -1;
    END IF;
    RETURN v_count;
END;
$$;


--
-- Name: claim_notification_job(text, timestamp with time zone, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_notification_job(p_job text, p_now timestamp with time zone, p_stale_seconds integer) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_ok BOOLEAN;
    -- ET trading date, NOT UTC. See the header comment and migration 089.
    -- p_now arrives as an ISO-8601 string with offset into a TIMESTAMPTZ parameter, so
    -- AT TIME ZONE converts a real instant — it does not reinterpret a naive local time.
    v_today DATE := (p_now AT TIME ZONE 'America/New_York')::date;
BEGIN
    INSERT INTO notification_job_state (job, updated_at)
    VALUES (p_job, p_now)
    ON CONFLICT (job) DO NOTHING;

    UPDATE notification_job_state s
       SET claim_at   = p_now,
           runs_today = CASE WHEN s.run_day IS DISTINCT FROM v_today
                             THEN 1 ELSE s.runs_today + 1 END,
           updated_at = p_now
     WHERE s.job = p_job
       AND s.enabled                              -- the kill switch
       AND s.run_day IS DISTINCT FROM v_today     -- at most one successful run per ET day
       -- `claim_at <= p_now - interval`, NOT `>=`. An instance running ahead of us
       -- writes a FUTURE claim_at; this predicate leaves that alone rather than
       -- stealing the claim out from under a run that is genuinely in flight.
       AND (s.claim_at IS NULL
            OR s.claim_at <= p_now - make_interval(secs => GREATEST(p_stale_seconds, 0)))
    RETURNING TRUE INTO v_ok;

    RETURN COALESCE(v_ok, FALSE);
END;
$$;


--
-- Name: claim_portfolio_digest_attempt(uuid, uuid, text, integer, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_portfolio_digest_attempt(p_user_id uuid, p_portfolio_id uuid, p_week_label text, p_max_per_portfolio integer, p_max_per_user integer) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $_$
DECLARE
    v_user_used      integer;
    v_portfolio_used integer;
    v_id             bigint;
BEGIN
    IF p_user_id IS NULL OR p_portfolio_id IS NULL THEN
        RAISE EXCEPTION 'claim_portfolio_digest_attempt: user and portfolio are required'
            USING ERRCODE = '22023';
    END IF;
    IF p_week_label IS NULL OR p_week_label !~ '^\d{4}-W\d{2}$' THEN
        RAISE EXCEPTION 'claim_portfolio_digest_attempt: week_label must be YYYY-Www'
            USING ERRCODE = '22023';
    END IF;
    IF p_max_per_portfolio IS NULL OR p_max_per_portfolio < 1
       OR p_max_per_user IS NULL OR p_max_per_user < 1 THEN
        RAISE EXCEPTION 'claim_portfolio_digest_attempt: caps must be at least 1'
            USING ERRCODE = '22023';
    END IF;

    -- One claim at a time per account: two taps cannot both read "under the cap".
    PERFORM pg_advisory_xact_lock(hashtextextended('portfolio_digest_attempt:' || p_user_id::text, 0));

    SELECT count(*) INTO v_user_used
      FROM public.portfolio_digest_attempts
     WHERE user_id = p_user_id
       AND week_label = p_week_label
       AND outcome <> 'void';

    SELECT count(*) INTO v_portfolio_used
      FROM public.portfolio_digest_attempts
     WHERE user_id = p_user_id
       AND portfolio_id = p_portfolio_id
       AND week_label = p_week_label
       AND outcome <> 'void';

    IF v_user_used >= p_max_per_user OR v_portfolio_used >= p_max_per_portfolio THEN
        RETURN jsonb_build_object(
            'allowed', false,
            'user_used', v_user_used,
            'portfolio_used', v_portfolio_used
        );
    END IF;

    INSERT INTO public.portfolio_digest_attempts (user_id, portfolio_id, week_label)
    VALUES (p_user_id, p_portfolio_id, p_week_label)
    RETURNING id INTO v_id;

    RETURN jsonb_build_object(
        'allowed', true,
        'attempt_id', v_id,
        'user_used', v_user_used + 1,
        'portfolio_used', v_portfolio_used + 1
    );
END;
$_$;


--
-- Name: FUNCTION claim_portfolio_digest_attempt(p_user_id uuid, p_portfolio_id uuid, p_week_label text, p_max_per_portfolio integer, p_max_per_user integer); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.claim_portfolio_digest_attempt(p_user_id uuid, p_portfolio_id uuid, p_week_label text, p_max_per_portfolio integer, p_max_per_user integer) IS 'Atomically counts the week''s non-void digest attempts (per account and per portfolio) and claims one when both are under their caps. No EXCEPTION block: an error reaches the backend, which fails closed. Service-role-only.';


--
-- Name: claim_scheduled_job(text, timestamp with time zone, integer, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_scheduled_job(p_job text, p_now timestamp with time zone, p_stale_seconds integer, p_timezone text) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_ok BOOLEAN;
    v_today DATE := (p_now AT TIME ZONE p_timezone)::date;
BEGIN
    INSERT INTO notification_job_state (job, updated_at)
    VALUES (p_job, p_now)
    ON CONFLICT (job) DO NOTHING;

    UPDATE notification_job_state s
       SET claim_at   = p_now,
           runs_today = CASE WHEN s.run_day IS DISTINCT FROM v_today
                             THEN 1 ELSE s.runs_today + 1 END,
           updated_at = p_now
     WHERE s.job = p_job
       AND s.enabled                              -- the kill switch
       AND s.run_day IS DISTINCT FROM v_today     -- at most one successful run per day
       AND (s.claim_at IS NULL
            OR s.claim_at <= p_now - make_interval(secs => GREATEST(p_stale_seconds, 0)))
    RETURNING TRUE INTO v_ok;

    RETURN COALESCE(v_ok, FALSE);
END;
$$;


--
-- Name: news_sentiment_backfill; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.news_sentiment_backfill (
    scope text NOT NULL,
    status text DEFAULT 'queued'::text NOT NULL,
    requested_at timestamp with time zone DEFAULT now() NOT NULL,
    next_run_at timestamp with time zone DEFAULT now() NOT NULL,
    claim_token uuid,
    lease_until timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    covered_from date,
    covered_to date,
    articles integer DEFAULT 0 NOT NULL,
    labels integer DEFAULT 0 NOT NULL,
    last_run_at timestamp with time zone,
    last_error text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_failed_at timestamp with time zone,
    CONSTRAINT news_sentiment_backfill_articles_check CHECK ((articles >= 0)),
    CONSTRAINT news_sentiment_backfill_attempts_check CHECK ((attempts >= 0)),
    CONSTRAINT news_sentiment_backfill_labels_check CHECK ((labels >= 0)),
    CONSTRAINT news_sentiment_backfill_last_error_check CHECK (((last_error IS NULL) OR (char_length(last_error) <= 500))),
    CONSTRAINT news_sentiment_backfill_scope_check CHECK (((char_length(scope) >= 1) AND (char_length(scope) <= 32))),
    CONSTRAINT news_sentiment_backfill_status_check CHECK ((status = ANY (ARRAY['queued'::text, 'running'::text, 'done'::text, 'failed'::text, 'unsupported'::text])))
);


--
-- Name: TABLE news_sentiment_backfill; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.news_sentiment_backfill IS 'One row per watched ticker for the news-sentiment backfill: status, a fenced lease, the ET-day range already labelled into news_sentiment_log, and when it is next due (a nightly top-up). Worked by app/services/news_sentiment_backfill_service.py through the claim/renew/finish/enqueue/discover_sentiment_backfill functions. Per ticker, never per user.';


--
-- Name: COLUMN news_sentiment_backfill.last_failed_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.news_sentiment_backfill.last_failed_at IS 'When the scope last failed (a failed finish, or a lapsed lease taken over). A scope at the attempt cap is retried once this is 24 hours old. Cleared by done / unsupported; a deferral leaves it alone.';


--
-- Name: claim_sentiment_backfill(uuid, integer, integer, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_sentiment_backfill(p_token uuid, p_limit integer, p_lease_seconds integer, p_max_attempts integer) RETURNS SETOF public.news_sentiment_backfill
    LANGUAGE sql
    SET search_path TO 'public', 'pg_temp'
    AS $$
    UPDATE public.news_sentiment_backfill b
       SET status         = 'running',
           claim_token    = p_token,
           lease_until    = now() + make_interval(secs => GREATEST(COALESCE(p_lease_seconds, 300), 60)),
           attempts       = b.attempts + 1,
           -- Taking over a LAPSED lease means the last worker died without finishing: that
           -- counts as a failure for the cap's clock (a scope that kills the worker must not
           -- be retried every lease).
           last_failed_at = CASE WHEN b.status = 'running' THEN now() ELSE b.last_failed_at END,
           updated_at     = now()
     WHERE b.scope IN (
           SELECT s.scope
             FROM public.news_sentiment_backfill s
            WHERE s.next_run_at <= now()
              -- 'unsupported' too: its next_run_at is the 30-day re-check.
              AND s.status IN ('queued', 'done', 'failed', 'running', 'unsupported')
              -- A running row is claimable only once its lease has lapsed (a dead worker).
              AND (s.status <> 'running' OR s.lease_until IS NULL OR s.lease_until < now())
              -- A scope that keeps failing is tried at most once a day after its last
              -- failure, never dropped; a deferral does not move this clock.
              AND (s.attempts < GREATEST(COALESCE(p_max_attempts, 5), 1)
                   OR s.last_failed_at IS NULL
                   OR s.last_failed_at < now() - interval '24 hours')
              -- Only tickers someone still watches — normalized exactly like discover and
              -- enqueue store the scope, or a legacy 'nvda ' row is never claimable.
              AND EXISTS (SELECT 1 FROM public.watchlist_items w
                           WHERE upper(btrim(w.ticker)) = s.scope)
            ORDER BY s.next_run_at ASC
            LIMIT LEAST(GREATEST(COALESCE(p_limit, 1), 1), 10)
            FOR UPDATE SKIP LOCKED
           )
    RETURNING b.*;
$$;


--
-- Name: FUNCTION claim_sentiment_backfill(p_token uuid, p_limit integer, p_lease_seconds integer, p_max_attempts integer); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.claim_sentiment_backfill(p_token uuid, p_limit integer, p_lease_seconds integer, p_max_attempts integer) IS 'Claims up to p_limit (max 10) due, still-watched scopes (unsupported ones on their 30-day re-check) under token p_token with a lease of p_lease_seconds (min 60) on the database clock. INVOKER: its only caller is service_role.';


--
-- Name: claim_updates_insight_scope(text, timestamp with time zone, integer, integer, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.claim_updates_insight_scope(p_scope text, p_now timestamp with time zone, p_stale_seconds integer, p_attempt_cap integer, p_daily_cap integer) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_ok BOOLEAN;
    -- ET trading date, not UTC. See the header comment.
    v_today DATE := (p_now AT TIME ZONE 'America/New_York')::date;
BEGIN
    INSERT INTO updates_insight_state (scope, regen_day, updated_at)
    VALUES (p_scope, v_today, p_now)
    ON CONFLICT (scope) DO NOTHING;

    UPDATE updates_insight_state s
       SET regen_day = v_today,
           attempts_today    = CASE WHEN s.regen_day IS DISTINCT FROM v_today
                                    THEN 1 ELSE s.attempts_today + 1 END,
           regen_count_today = CASE WHEN s.regen_day IS DISTINCT FROM v_today
                                    THEN 0 ELSE s.regen_count_today END,
           claim_at = p_now,
           updated_at = p_now
     WHERE s.scope = p_scope
       AND (s.claim_at IS NULL
            OR s.claim_at <= p_now - make_interval(secs => p_stale_seconds))
       AND (s.regen_day IS DISTINCT FROM v_today
            OR (s.attempts_today < p_attempt_cap
                AND s.regen_count_today < p_daily_cap))
    RETURNING TRUE INTO v_ok;

    RETURN COALESCE(v_ok, FALSE);
END;
$$;


--
-- Name: cleanup_expired_news_cache(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cleanup_expired_news_cache() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    DELETE FROM ticker_news_cache WHERE expires_at < now();
END;
$$;


--
-- Name: cleanup_old_social_mentions(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cleanup_old_social_mentions() RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    DELETE FROM social_mentions_history
    WHERE snapshot_date < CURRENT_DATE - INTERVAL '30 days';
END;
$$;


--
-- Name: create_user_credits(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.create_user_credits() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST       CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_alloc      INTEGER;
    v_now_et     TIMESTAMP;
    v_next_reset TIMESTAMPTZ;
BEGIN
    -- Never touch the shared guest bucket's fixed balance.
    IF NEW.id = _GUEST THEN
        RETURN NEW;
    END IF;

    SELECT monthly_credits INTO v_alloc
      FROM public.plan_credits
     WHERE tier = NEW.tier;

    -- An unknown tier seeds 0 rather than NULL. `total` is NOT NULL, so the old CASE (no
    -- ELSE arm) would have raised here and taken the parent INSERT with it.
    IF v_alloc IS NULL THEN
        v_alloc := 0;
    END IF;

    v_now_et     := (now() AT TIME ZONE 'America/New_York');
    v_next_reset := (date_trunc('month', v_now_et) + INTERVAL '1 month')
                        AT TIME ZONE 'America/New_York';

    -- `tier_alloc` alongside `total`: this IS the allocation granted for this period, and
    -- it is what `grant_tier_upgrade`'s replay guard reads. Left at its 0 default, a fresh
    -- account's guard compares against a number that never described a grant.
    INSERT INTO public.user_credits (user_id, total, used, tier_alloc, resets_at, updated_at)
    VALUES (NEW.id, v_alloc, 0, v_alloc, v_next_reset, NOW())
    ON CONFLICT (user_id) DO NOTHING;

    -- Only log the opening grant if we are the writer that created the row, so a re-insert
    -- or a race cannot double-log. Mirrors ensure_credit_period's own grant row shape —
    -- including, now, the split: `delta = granted_delta + purchased_delta` is a documented
    -- invariant, and an unsplit row here is indistinguishable from a pre-117 one.
    IF FOUND THEN
        INSERT INTO public.credit_transactions
            (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
        VALUES (NEW.id, v_alloc, v_alloc, 0, 'grant',
                to_char(v_now_et, 'YYYY-MM'), v_alloc);
    END IF;

    RETURN NEW;
EXCEPTION WHEN OTHERS THEN
    -- Seeding credits must never block account creation (the 044 pattern). Without this,
    -- any failure here unwinds handle_new_auth_user's block and leaves an auth.users row
    -- with no public.users mirror. ensure_credit_period creates the row on first read, so
    -- a user who lands here is degraded, not broken.
    RAISE WARNING 'create_user_credits failed for user % (tier %): %', NEW.id, NEW.tier, SQLERRM;
    RETURN NEW;
END;
$$;


--
-- Name: FUNCTION create_user_credits(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.create_user_credits() IS 'AFTER INSERT on public.users: seeds user_credits from plan_credits (never a literal), stamps tier_alloc with the same allocation (140), sets resets_at to the ET month boundary so ensure_credit_period does not treat a fresh row as due, and logs the opening grant with an honest granted/purchased split. Skips the guest sentinel. Fails soft — see 135/140.';


--
-- Name: discover_sentiment_backfill(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.discover_sentiment_backfill() RETURNS integer
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_count INTEGER;
BEGIN
    INSERT INTO public.news_sentiment_backfill (scope, status, requested_at, next_run_at)
    SELECT DISTINCT upper(btrim(w.ticker)), 'queued', now(), now()
      FROM public.watchlist_items w
     WHERE w.ticker IS NOT NULL
       AND char_length(btrim(w.ticker)) BETWEEN 1 AND 32
    ON CONFLICT (scope) DO NOTHING;
    GET DIAGNOSTICS v_count = ROW_COUNT;
    RETURN v_count;
END;
$$;


--
-- Name: FUNCTION discover_sentiment_backfill(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.discover_sentiment_backfill() IS 'Queues every watched ticker that has no backfill row yet. Returns the number queued.';


--
-- Name: enqueue_sentiment_backfill(text[]); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.enqueue_sentiment_backfill(p_scopes text[]) RETURNS integer
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_count INTEGER;
    v_today DATE := (now() AT TIME ZONE 'America/New_York')::date;
BEGIN
    WITH wanted AS (
        SELECT DISTINCT upper(btrim(s)) AS scope
          FROM unnest(COALESCE(p_scopes, ARRAY[]::text[])) AS s
         WHERE s IS NOT NULL
           AND char_length(btrim(s)) BETWEEN 1 AND 32
           AND upper(btrim(s)) <> '__MARKET__'
         LIMIT 100
    ),
    upserted AS (
        INSERT INTO public.news_sentiment_backfill AS b (scope, status, requested_at, next_run_at)
        SELECT w.scope, 'queued', now(), now()
          FROM wanted w
        ON CONFLICT (scope) DO UPDATE
           -- Never the run timestamps or the cap's clock: a nudge is not a run.
           SET next_run_at  = LEAST(b.next_run_at, now()),
               requested_at = now(),
               -- A stale 'done' is not a finished history any more.
               status       = CASE WHEN b.status = 'done' THEN 'queued' ELSE b.status END
         -- Re-adding a covered ticker is a no-op; only a stale or never-finished one moves up.
         WHERE b.status IN ('queued', 'done', 'failed')
           AND (b.covered_to IS NULL OR b.covered_to < v_today - 1)
        RETURNING 1
    )
    SELECT count(*) INTO v_count FROM upserted;
    RETURN v_count;
END;
$$;


--
-- Name: FUNCTION enqueue_sentiment_backfill(p_scopes text[]); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.enqueue_sentiment_backfill(p_scopes text[]) IS 'Queues (or pulls forward) up to 100 scopes; a scope covered through yesterday is left alone, and a stale done row goes back to queued. Never touches updated_at or the attempt cap''s clock. Returns rows inserted or moved.';


--
-- Name: ensure_active_portfolio(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ensure_active_portfolio(p_user_id uuid) RETURNS uuid
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_id UUID;
BEGIN
    -- Same per-user advisory lock as set_active_portfolio, and it has to be the SAME key or
    -- the two functions do not exclude each other. A `NOT EXISTS (an active row)` re-check
    -- is NOT sufficient on its own: it reads committed state, so an in-flight uncommitted
    -- activation is invisible to it, this UPDATE proceeds, and the index insert then blocks
    -- and raises 23505 when the other transaction commits.
    PERFORM pg_advisory_xact_lock(hashtextextended(p_user_id::text, 0));

    SELECT id INTO v_id
      FROM public.portfolios
     WHERE user_id = p_user_id AND is_active
     LIMIT 1;

    IF FOUND THEN
        RETURN v_id;   -- already healthy; the common path is one indexed read
    END IF;

    -- Promote the user's first group, ordered the way the app lists them.
    --
    -- One statement with the pick as a sub-select, NOT `SELECT ... LIMIT 1 FOR UPDATE` into
    -- a variable: LIMIT is applied BEFORE the lock, so if the chosen row is deleted
    -- concurrently, EPQ drops it and the SELECT returns nothing rather than falling through
    -- to the next candidate — reporting "this user owns no groups" for a user who owns
    -- several. The documented caller is literally "after deleting the active group", so
    -- delete-versus-heal is the expected pair, not an exotic one.
    UPDATE public.portfolios
       SET is_active = TRUE, updated_at = NOW()
     WHERE id = (
             SELECT id
               FROM public.portfolios
              WHERE user_id = p_user_id
              ORDER BY sort_order, created_at, id
              LIMIT 1
           )
    RETURNING id INTO v_id;

    -- NULL here means the user genuinely owns no groups. `GET /portfolios` seeds one
    -- (`_seed_default_portfolio`, which inserts is_active = TRUE); every other caller
    -- treats NULL as "nothing to heal" and the surfaces fall back honestly.
    RETURN v_id;
END;
$$;


--
-- Name: ensure_credit_period(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ensure_credit_period(p_user_id uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST       CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_tier       public.user_tier;
    v_user_tier  public.user_tier;
    v_comp_tier  public.user_tier;
    v_alloc      INTEGER;
    v_now_et     TIMESTAMP;
    v_next_reset TIMESTAMPTZ;
    v_row        public.user_credits%ROWTYPE;
    v_remaining  INTEGER;
    v_expired    INTEGER;
    v_sub        public.subscriptions%ROWTYPE;
    v_has_sub    BOOLEAN := FALSE;
    v_prod_row   BOOLEAN := FALSE;
    v_sub_prod   BOOLEAN := FALSE;
    v_paid_row   BOOLEAN := FALSE;
    v_cur        public.subscription_credit_periods%ROWTYPE;
    v_has_cur    BOOLEAN := FALSE;
    v_cur_sub    public.subscriptions%ROWTYPE;
    v_has_cur_sub BOOLEAN := FALSE;
    v_cur_holds  BOOLEAN := FALSE;
    v_running    BOOLEAN := FALSE;
    v_new_key    BOOLEAN := FALSE;
    v_seen       BOOLEAN := FALSE;
    v_seen_row   public.subscription_credit_periods%ROWTYPE;
    v_reinstate  BOOLEAN := FALSE;
    v_start_paid BOOLEAN := FALSE;
    v_retarget   BOOLEAN := FALSE;
    v_plan_alloc INTEGER;
    v_carry      INTEGER := 0;
    v_cap        NUMERIC;
    v_dropped    INTEGER;
    v_restore    INTEGER;
    v_period_id  BIGINT;
    v_floor      INTEGER;
    v_writeoff   INTEGER;
    v_delta      INTEGER;
    v_mark       BIGINT;
    v_stop       BIGINT;
    v_window     INTEGER := 0;
    v_total      INTEGER;
    v_used       INTEGER;
    v_pre_back   INTEGER := 0;
    v_applied    BIGINT;
BEGIN
    IF p_user_id = _GUEST THEN
        SELECT (total - used) INTO v_remaining
          FROM public.user_credits WHERE user_id = p_user_id;
        RETURN COALESCE(v_remaining, 0);
    END IF;

    -- 198: one row per Apple LINEAGE. v_sub is the WINNING row: one that can carry a paid
    -- period now, then one that still entitles, Production, the higher tier, the later end. A
    -- one-row account reads exactly 196's row. NULL environment = written before 196: Production.
    SELECT * INTO v_sub
      FROM public.subscriptions s
     WHERE s.user_id = p_user_id
     ORDER BY (COALESCE(s.original_transaction_id, '') <> '') DESC,
              COALESCE(s.status = 'active' AND s.current_period_end > now(), FALSE) DESC,
              (s.status IN ('active', 'grace_period', 'billing_retry')) DESC,
              (COALESCE(s.environment, 'Production') = 'Production') DESC,
              (CASE s.tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END) DESC,
              s.current_period_end DESC NULLS LAST,
              s.updated_at DESC,
              s.id
     LIMIT 1;
    v_has_sub  := FOUND;
    v_sub_prod := v_has_sub AND COALESCE(v_sub.environment, 'Production') = 'Production';
    -- Calendar sizing: ANY Production row (any status) means users.tier mirrors a paid tier, so
    -- only the complimentary floor may size the calendar allowance (196's rule, kept on purpose:
    -- restricting it to entitling rows would let a stale paid mirror size it after an expiry).
    v_prod_row := EXISTS (SELECT 1 FROM public.subscriptions s2
                           WHERE s2.user_id = p_user_id
                             AND COALESCE(s2.environment, 'Production') = 'Production');

    -- The CALENDAR allowance. users.tier sizes it unless a PRODUCTION subscriptions row exists:
    -- then only the complimentary floor does, and a paid allocation comes only from a paid
    -- period below. (No row: hand-set testers. A Sandbox row: TestFlight / App Review, which
    -- renew every few minutes and keep the pre-196 sizing.)
    SELECT u.tier, u.comp_tier INTO v_user_tier, v_comp_tier FROM public.users u WHERE u.id = p_user_id;
    v_tier := CASE WHEN v_prod_row THEN COALESCE(v_comp_tier, 'free')
                   ELSE COALESCE(v_user_tier, v_comp_tier, 'free') END;
    SELECT monthly_credits INTO v_alloc FROM public.plan_credits WHERE tier = v_tier;
    IF v_alloc IS NULL THEN
        v_alloc := 0;
    END IF;

    -- A row that can carry a paid period for this account: Production, and a tier above the
    -- complimentary floor (a comp tier at or above the plan keeps the calendar allowance).
    v_paid_row := v_sub_prod
        AND (CASE v_sub.tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END)
          > (CASE v_tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END);

    v_now_et     := (now() AT TIME ZONE 'America/New_York');
    v_next_reset := (date_trunc('month', v_now_et) + INTERVAL '1 month')
                        AT TIME ZONE 'America/New_York';

    SELECT * INTO v_row FROM public.user_credits WHERE user_id = p_user_id FOR UPDATE;

    IF NOT FOUND THEN
        INSERT INTO public.user_credits (user_id, total, used, tier_alloc, resets_at, updated_at)
        VALUES (p_user_id, v_alloc, 0, v_alloc, v_next_reset, NOW())
        ON CONFLICT (user_id) DO NOTHING;
        IF FOUND THEN
            INSERT INTO public.credit_transactions
                (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
            VALUES (p_user_id, v_alloc, v_alloc, 0, 'grant',
                    to_char(v_now_et, 'YYYY-MM'), v_alloc);
        END IF;
        -- Fall through: a paying account's first touch still gets its paid period below.
        SELECT * INTO v_row FROM public.user_credits WHERE user_id = p_user_id FOR UPDATE;
        IF NOT FOUND THEN
            RETURN 0;
        END IF;
    END IF;

    -- Which paid period the pool is in, its lineage's own row, and whether the winning row
    -- brings a new one. Reads only; nothing is written before the branches below.
    IF v_row.paid_period_id IS NOT NULL THEN
        SELECT * INTO v_cur FROM public.subscription_credit_periods WHERE id = v_row.paid_period_id;
        v_has_cur := FOUND;
        v_running := v_has_cur AND v_cur.period_end > now();
        IF v_has_cur THEN
            SELECT * INTO v_cur_sub
              FROM public.subscriptions
             WHERE user_id = p_user_id
               AND original_transaction_id = v_cur.original_transaction_id;
            v_has_cur_sub := FOUND;
        END IF;
    END IF;

    -- 198: the in-force period has ended but its OWN lineage still entitles (Apple's billing
    -- grace or retry, or a renewal not recorded yet): it holds, as 196's HOLD did for its row.
    v_cur_holds := COALESCE(
        v_has_cur AND NOT v_running AND v_has_cur_sub
        AND COALESCE(v_cur_sub.environment, 'Production') = 'Production'
        AND v_cur_sub.status IN ('active', 'grace_period', 'billing_retry')
        AND (CASE v_cur_sub.tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END)
          > (CASE v_tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END),
        FALSE);

    -- The candidate key is the winner's — at most once more, the in-force lineage's own (below).
    -- 200 (IAP audit F11): a key is new when the winning row is active with a future end — OR,
    -- while the in-force period's own lineage holds, when that lineage's row records a LATER
    -- period than the one in force (a renewal no credit call saw while it was active, now in
    -- grace, in retry, or past its end), unless the register holds an unreversed refund of it.
    -- Before 200 such a renewal was never granted, and the next billing grace HELD the period
    -- before it (often 0 left) through the whole grace period.
    <<pick>>
    LOOP
        v_new_key := COALESCE(
            v_paid_row
            AND ((v_sub.status = 'active' AND v_sub.current_period_end > now())
                 OR (v_cur_holds
                     AND v_sub.original_transaction_id = v_cur.original_transaction_id
                     AND v_sub.current_period_end > v_cur.period_end
                     AND NOT EXISTS (SELECT 1 FROM public.subscription_transactions t
                                      WHERE t.original_transaction_id = v_sub.original_transaction_id
                                        AND t.period_end = v_sub.current_period_end
                                        AND t.revoked_signed_at IS NOT NULL
                                        AND (t.reversed_signed_at IS NULL
                                             OR t.reversed_signed_at < t.revoked_signed_at))))
            AND COALESCE(v_sub.original_transaction_id, '') <> ''
            AND NOT (v_has_cur
                     AND v_cur.original_transaction_id = v_sub.original_transaction_id
                     AND v_cur.period_end = v_sub.current_period_end),
            FALSE);
        IF v_new_key THEN
            SELECT * INTO v_seen_row
              FROM public.subscription_credit_periods p
             WHERE p.original_transaction_id = v_sub.original_transaction_id
               AND p.period_end = v_sub.current_period_end;
            v_seen := FOUND;
            IF v_seen AND v_seen_row.user_id <> p_user_id THEN
                RAISE WARNING 'ensure_credit_period: paid period %/% is already granted to user %; user % not granted',
                    v_sub.original_transaction_id, v_sub.current_period_end, v_seen_row.user_id, p_user_id;
            END IF;
        END IF;

        -- Granted before and not in force (an older JWS re-submitted, or a period an upgrade
        -- superseded): never again — UNLESS this account's period was refunded and Apple reversed
        -- the refund (the row entitles again under the same key), which reinstates it once. 198: never
        -- while the transaction register still holds a refund of that period.
        v_reinstate := COALESCE(
            v_new_key AND v_seen AND v_seen_row.user_id = p_user_id
            AND v_seen_row.revoked_at IS NOT NULL AND NOT v_running
            AND NOT EXISTS (SELECT 1 FROM public.subscription_transactions t
                             WHERE t.original_transaction_id = v_seen_row.original_transaction_id
                               AND t.period_end = v_seen_row.period_end
                               AND t.revoked_signed_at IS NOT NULL
                               AND (t.reversed_signed_at IS NULL
                                    OR t.reversed_signed_at < t.revoked_signed_at)),
            FALSE);

        -- A new period starts when nothing paid is running, or at once when it is a higher tier
        -- than the running period (an upgrade). 198: while the in-force period's own lineage holds,
        -- ANOTHER lineage's same-or-lower tier waits too; the lineage's own next key does not (the
        -- retarget below evaluates it when another lineage wins the ORDER BY).
        v_start_paid := COALESCE(
            v_new_key AND NOT v_seen
            AND ((NOT v_running
                  AND NOT (v_cur_holds
                           AND v_sub.original_transaction_id <> v_cur.original_transaction_id
                           AND (CASE v_sub.tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END)
                            <= (CASE v_cur.tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END)))
                 OR (CASE v_sub.tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END)
                  > (CASE v_cur.tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END)),
            FALSE);

        -- 198: the in-force lineage's OWN next key. When the winner neither starts nor reinstates
        -- while the in-force period's lineage holds (another lineage held back, a winner granted
        -- elsewhere, one at the floor), that lineage's own row is evaluated once instead — so its
        -- renewal starts once its period has ended, as in 196, even when another lineage outranks it
        -- (a later end: early renewals, a recovery in billing grace; a higher tier after its own
        -- downgrade, which then starts as an upgrade on the next call). Otherwise only a HOLD was left.
        -- 200 (IAP audit F11): retargeted when it records a LATER period than the one in force,
        -- whatever its status (v_cur_holds already requires an entitling Production row).
        v_retarget := COALESCE(
            NOT v_start_paid AND NOT v_reinstate AND v_cur_holds
            AND v_cur_sub.current_period_end > v_cur.period_end
            AND COALESCE(v_cur_sub.original_transaction_id, '') <> ''
            AND v_sub.original_transaction_id IS DISTINCT FROM v_cur_sub.original_transaction_id,
            FALSE);
        EXIT pick WHEN NOT v_retarget;
        v_sub      := v_cur_sub;
        v_sub_prod := COALESCE(v_sub.environment, 'Production') = 'Production';
        v_paid_row := v_sub_prod
            AND (CASE v_sub.tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END)
              > (CASE v_tier WHEN 'premium' THEN 2 WHEN 'pro' THEN 1 ELSE 0 END);
        v_seen     := FALSE;
    END LOOP pick;

    -- CALENDAR MODE: no paid period in force and none starting.
    IF NOT v_has_cur AND NOT v_start_paid AND NOT v_reinstate THEN
        IF v_row.resets_at IS NULL OR now() >= v_row.resets_at THEN
            -- 194: ledger what the old period still held BEFORE it is wiped. v_row is the
            -- pre-UPDATE row, read FOR UPDATE above. GRANTED pool only.
            v_expired := GREATEST(v_row.total - v_row.used, 0);
            IF v_expired > 0 THEN
                INSERT INTO public.credit_transactions
                    (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
                VALUES (p_user_id, -v_expired, -v_expired, 0, 'monthly_expired', NULL, 0);
            END IF;

            UPDATE public.user_credits
               SET total      = v_alloc,
                   used       = 0,
                   tier_alloc = v_alloc,
                   resets_at  = v_next_reset,
                   updated_at = NOW()
             WHERE user_id = p_user_id;
            INSERT INTO public.credit_transactions
                (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
            VALUES (p_user_id, v_alloc, v_alloc, 0, 'monthly_reset',
                    to_char(v_now_et, 'YYYY-MM'), v_alloc);
            RETURN v_alloc;
        END IF;

        -- A tier raised mid-month (scripts/set_comp_tier.py, or a Sandbox upgrade) is topped
        -- up at once, as grant_tier_upgrade did (139); a lowered one keeps what it has until
        -- the 1st.
        IF v_alloc > v_row.tier_alloc THEN
            v_delta := GREATEST(v_alloc - v_row.total, 0);
            UPDATE public.user_credits
               SET total      = GREATEST(v_alloc, v_row.total),
                   tier_alloc = v_alloc,
                   updated_at = NOW()
             WHERE user_id = p_user_id;
            IF v_delta > 0 THEN
                INSERT INTO public.credit_transactions
                    (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
                VALUES (p_user_id, v_delta, v_delta, 0, 'tier_upgrade',
                        to_char(v_now_et, 'YYYY-MM'), GREATEST(v_alloc, v_row.total) - v_row.used);
            END IF;
            RETURN (GREATEST(v_alloc, v_row.total) - v_row.used);
        END IF;

        RETURN (v_row.total - v_row.used);
    END IF;

    v_remaining := GREATEST(v_row.total - v_row.used, 0);

    -- REFUND of the period in force: the revoked transaction IS that period (its lineage's row
    -- is revoked with the same original transaction AND the same period end — a refund of an
    -- older renewal, or of a later one not yet started, leaves it alone), or 198's
    -- revoke_paid_period asked for exactly this period. Claw back exactly as revoke_tier_credits
    -- (139) does, floored at the calendar allowance; mark the period revoked so a reversal can
    -- reinstate it.
    IF v_has_cur AND (
           v_cur.revoke_requested_at IS NOT NULL
        OR (v_has_cur_sub AND v_cur_sub.status = 'revoked'
            AND v_cur_sub.original_transaction_id = v_cur.original_transaction_id
            AND v_cur_sub.current_period_end = v_cur.period_end)) THEN
        v_floor    := GREATEST(v_alloc, v_row.used);
        v_writeoff := GREATEST(v_row.used - v_alloc, 0);
        v_delta    := v_floor - v_row.total;
        -- 200 (IAP audit F15): what the refunded allocation paid for above the floor
        -- (revoked_cover) and the user's last ledger id at the clawback (revoked_ledger_id), read
        -- under the user_credits lock held above. refund_credits absorbs a later refund of a
        -- charge that cover paid for instead of paying it back out of the calendar floor, and a
        -- reversal deducts what was spent from the floor after the mark.
        SELECT COALESCE(max(t.id), 0) INTO v_mark
          FROM public.credit_transactions t WHERE t.user_id = p_user_id;
        UPDATE public.subscription_credit_periods
           SET revoked_at        = now(),
               revoked_remaining = v_remaining,
               revoked_cover     = v_writeoff,
               revoked_ledger_id = v_mark
         WHERE id = v_cur.id;
        UPDATE public.user_credits
           SET total          = v_floor - v_writeoff,
               used           = used - v_writeoff,
               tier_alloc     = LEAST(v_row.tier_alloc, v_alloc),
               resets_at      = v_next_reset,
               paid_period_id = NULL,
               updated_at     = NOW()
         WHERE user_id = p_user_id;
        IF v_delta <> 0 THEN
            INSERT INTO public.credit_transactions
                (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
            VALUES (p_user_id, v_delta, v_delta, 0, 'tier_revoked',
                    to_char(v_now_et, 'YYYY-MM'), v_floor - v_row.used);
        END IF;
        RETURN (v_floor - v_row.used);
    END IF;

    -- REFUND_REVERSED: reinstate the revoked period, once per clawback, with what the refund took
    -- (200: less the window's net spend, plus refunds of charges made before the clawback).
    -- The calendar leftovers since the refund expire, as on any start of a paid period.
    IF v_reinstate THEN
        v_restore := COALESCE(v_seen_row.revoked_remaining, 0);
        v_total   := v_restore;
        v_used    := 0;
        -- 200 (IAP audit F15): what the user spent from the calendar floor while the period stood
        -- refunded — the granted-pool debits and refunds after the clawback's mark, up to the next
        -- paid period's start — is deducted, or the floor's spends were never paid for. A period
        -- clawed back before 200 has no mark and is reinstated exactly as before.
        IF v_seen_row.revoked_ledger_id IS NOT NULL THEN
            SELECT min(t.id) INTO v_stop
              FROM public.credit_transactions t
             WHERE t.user_id = p_user_id
               AND t.id > v_seen_row.revoked_ledger_id
               AND t.reason IN ('plan_period', 'plan_reinstated');
            -- Refunds of charges made before the clawback (reverses_id at or below the mark) go
            -- back into the period's total, as they would have into a never-refunded pool; the
            -- window's own charges and their refunds stay netted into `used`, so a window charge
            -- refunded after the reversal still pairs against it (final review, 2026-10-21).
            SELECT COALESCE(SUM(t.granted_delta) FILTER (
                       WHERE t.reverses_id IS NOT NULL
                         AND t.reverses_id <= v_seen_row.revoked_ledger_id), 0),
                   COALESCE(-SUM(t.granted_delta) FILTER (
                       WHERE t.reverses_id IS NULL
                          OR t.reverses_id > v_seen_row.revoked_ledger_id), 0)
              INTO v_pre_back, v_window
              FROM public.credit_transactions t
             WHERE t.user_id = p_user_id
               AND t.id > v_seen_row.revoked_ledger_id
               AND (v_stop IS NULL OR t.id < v_stop)
               AND t.reason NOT IN ('grant', 'monthly_reset', 'monthly_expired', 'tier_upgrade',
                                    'tier_revoked', 'plan_period', 'plan_reinstated',
                                    'tester_grant');
            v_total := v_restore + v_pre_back + GREATEST(-v_window, 0);
            v_used  := LEAST(GREATEST(v_window, 0), v_total);
        END IF;
        IF v_remaining > 0 THEN
            INSERT INTO public.credit_transactions
                (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
            VALUES (p_user_id, -v_remaining, -v_remaining, 0, 'monthly_expired', NULL, 0);
        END IF;
        UPDATE public.subscription_credit_periods
           SET revoked_at          = NULL,
               revoked_remaining   = NULL,
               revoke_requested_at = NULL,
               revoked_cover       = NULL,
               revoked_ledger_id   = NULL,
               reinstated_at       = now()
         WHERE id = v_seen_row.id;
        v_restore := v_total - v_used;
        UPDATE public.user_credits
           SET total          = v_total,
               used           = v_used,
               tier_alloc     = v_seen_row.allocation,
               resets_at      = v_seen_row.period_end,
               paid_period_id = v_seen_row.id,
               updated_at     = NOW()
         WHERE user_id = p_user_id;
        IF v_restore > 0 THEN
            INSERT INTO public.credit_transactions
                (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
            VALUES (p_user_id, v_restore, v_restore, 0, 'plan_reinstated',
                    v_seen_row.original_transaction_id, v_restore);
        END IF;
        RETURN v_restore;
    END IF;

    -- A NEW PAID PERIOD: the tier's full allocation; on an upgrade the leftovers carry on top,
    -- capped at the old allocation times the old period's elapsed share (Apple refunds the rest
    -- of that period). 198: the upgrade records which period it carried from.
    IF v_start_paid THEN
        SELECT monthly_credits INTO v_plan_alloc FROM public.plan_credits WHERE tier = v_sub.tier;
        IF v_plan_alloc IS NULL THEN
            v_plan_alloc := 0;
        END IF;

        IF v_running THEN
            -- floor(allocation x elapsed / span), MULTIPLIED BEFORE DIVIDING: elapsed / span
            -- first is a repeating NUMERIC (11/24 = 0.4583…) that truncates, and FLOOR then
            -- turns an exact 550 into 549. Clamped to [0, allocation].
            v_cap := EXTRACT(EPOCH FROM (now() - v_cur.period_start)) * v_cur.allocation
                     / NULLIF(EXTRACT(EPOCH FROM (v_cur.period_end - v_cur.period_start)), 0);
            v_carry := LEAST(v_remaining,
                             LEAST(GREATEST(FLOOR(COALESCE(v_cap, 0)), 0), v_cur.allocation)::INTEGER);
        END IF;

        INSERT INTO public.subscription_credit_periods
            (user_id, original_transaction_id, period_start, period_end, tier, allocation,
             carried, source, carried_from_period_id)
        VALUES (p_user_id, v_sub.original_transaction_id,
                LEAST(v_sub.current_period_end - INTERVAL '1 month', now()),
                v_sub.current_period_end, v_sub.tier, v_plan_alloc, v_carry,
                CASE WHEN v_running THEN 'upgrade' ELSE 'new_period' END,
                CASE WHEN v_running THEN v_cur.id END)
        ON CONFLICT (original_transaction_id, period_end) DO NOTHING
        RETURNING id INTO v_period_id;

        IF v_period_id IS NULL THEN
            -- Another account's call granted this key between the read above and here. Never
            -- twice: leave this balance alone and say so.
            RAISE WARNING 'ensure_credit_period: paid period %/% was granted concurrently elsewhere; user % not granted',
                v_sub.original_transaction_id, v_sub.current_period_end, p_user_id;
            RETURN v_remaining;
        END IF;

        v_dropped := v_remaining - v_carry;
        IF v_dropped > 0 THEN
            INSERT INTO public.credit_transactions
                (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
            VALUES (p_user_id, -v_dropped, -v_dropped, 0, 'monthly_expired', NULL, v_carry);
        END IF;

        UPDATE public.user_credits
           SET total          = v_plan_alloc + v_carry,
               used           = 0,
               tier_alloc     = v_plan_alloc,
               resets_at      = v_sub.current_period_end,
               paid_period_id = v_period_id,
               updated_at     = NOW()
         WHERE user_id = p_user_id;

        INSERT INTO public.credit_transactions
            (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
        VALUES (p_user_id, v_plan_alloc, v_plan_alloc, 0, 'plan_period',
                v_sub.original_transaction_id, v_plan_alloc + v_carry);
        -- 200 (final review): the plan_period row just written, under the lock. A debit after it
        -- was charged in this period whatever its transaction's start time.
        SELECT max(t.id) INTO v_applied
          FROM public.credit_transactions t WHERE t.user_id = p_user_id;
        UPDATE public.subscription_credit_periods
           SET applied_ledger_id = v_applied
         WHERE id = v_period_id;

        RETURN (v_plan_alloc + v_carry);
    END IF;

    -- The paid period in force is still running: nothing to do.
    IF v_running THEN
        RETURN (v_row.total - v_row.used);
    END IF;

    -- It is over. HOLD while it can still be paid for — 198: decided on the in-force period's OWN
    -- lineage row when it exists (another lineage in grace must not hold an expired period's
    -- leftovers, nor a Sandbox / comp-floor row lapse a Production one in grace); otherwise, as in
    -- 196, on the winning row. Else LAPSE: the leftovers expire and the calendar allowance starts.
    IF v_has_cur_sub THEN
        IF v_cur_holds THEN
            RETURN (v_row.total - v_row.used);
        END IF;
    ELSIF v_paid_row AND v_sub.status IN ('active', 'grace_period', 'billing_retry') THEN
        RETURN (v_row.total - v_row.used);
    END IF;

    IF v_remaining > 0 THEN
        INSERT INTO public.credit_transactions
            (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
        VALUES (p_user_id, -v_remaining, -v_remaining, 0, 'monthly_expired', NULL, 0);
    END IF;
    UPDATE public.user_credits
       SET total          = v_alloc,
           used           = 0,
           tier_alloc     = v_alloc,
           resets_at      = v_next_reset,
           paid_period_id = NULL,
           updated_at     = NOW()
     WHERE user_id = p_user_id;
    INSERT INTO public.credit_transactions
        (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
    VALUES (p_user_id, v_alloc, v_alloc, 0, 'monthly_reset',
            to_char(v_now_et, 'YYYY-MM'), v_alloc);
    RETURN v_alloc;
END;
$$;


--
-- Name: FUNCTION ensure_credit_period(p_user_id uuid); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.ensure_credit_period(p_user_id uuid) IS 'Brings the GRANTED pool up to date (196, 198, 200). Paid: one allocation per Apple paid period, from the account''s WINNING subscriptions row (198: one row per lineage) when it is PRODUCTION, active with a future end and above the complimentary floor — or (200) a later period that the in-force period''s own lineage row records while it holds, whatever its status, unless the register holds an unreversed refund of it; each (original_transaction_id, period_end) is granted at most once via subscription_credit_periods. A new period waits for the running one to end — and, while the in-force period''s own lineage still entitles, so does another lineage''s same-or-lower tier — unless it is a higher tier (an upgrade carries leftovers capped by the old period''s elapsed share, and records where it carried from); when the winner cannot start, the in-force lineage''s own next key is evaluated instead, so its renewal is never skipped. A refunded period (its lineage row revoked under its key, or revoke_requested_at) is clawed back and marked, with what the clawback covered (revoked_cover) and the ledger mark (revoked_ledger_id, 200); it is reinstated once if Apple reverses the refund and subscription_transactions holds no refund of it, minus the granted-pool spend after the mark net of its refunds, plus the refunds after it of charges made before it (200). A period start records its own plan_period row id (applied_ledger_id, 200), the ledger order refund_credits uses. HOLD/LAPSE follow the in-force lineage''s own row. Calendar (Free / complimentary / Sandbox): resets on the ET 1st with 194''s monthly_expired row. Never touches the purchased pool (App Store 3.1.1). Returns the granted remaining. service_role only.';


--
-- Name: finish_notification_job(text, timestamp with time zone, boolean, integer, timestamp with time zone, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.finish_notification_job(p_job text, p_now timestamp with time zone, p_success boolean, p_notified integer DEFAULT 0, p_cursor timestamp with time zone DEFAULT NULL::timestamp with time zone, p_error text DEFAULT NULL::text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_today DATE := (p_now AT TIME ZONE 'America/New_York')::date;
BEGIN
    UPDATE notification_job_state s
       SET claim_at       = NULL,
           run_day        = CASE WHEN p_success THEN v_today ELSE s.run_day END,
           last_run_at    = p_now,
           last_cursor    = CASE WHEN p_success AND p_cursor IS NOT NULL
                                 THEN p_cursor ELSE s.last_cursor END,
           notified_today = CASE WHEN s.run_day IS DISTINCT FROM v_today
                                 THEN COALESCE(p_notified, 0)
                                 ELSE s.notified_today + COALESCE(p_notified, 0) END,
           last_error     = p_error,
           updated_at     = p_now
     WHERE s.job = p_job;
END;
$$;


--
-- Name: finish_scheduled_job(text, timestamp with time zone, boolean, integer, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.finish_scheduled_job(p_job text, p_now timestamp with time zone, p_success boolean, p_items integer DEFAULT 0, p_error text DEFAULT NULL::text, p_timezone text DEFAULT 'UTC'::text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_today DATE := (p_now AT TIME ZONE p_timezone)::date;
BEGIN
    UPDATE notification_job_state s
       SET claim_at      = NULL,
           -- run_day advances ONLY on success, so a failed pass is retried on the next
           -- wake instead of being recorded as this day's run.
           run_day       = CASE WHEN p_success THEN v_today ELSE s.run_day END,
           last_run_at   = p_now,
           -- Overwritten, not accumulated: this is "what the LAST run wrote", which is
           -- what a consumer polling mid-window needs to read.
           items_written = COALESCE(p_items, 0),
           last_error    = p_error,
           updated_at    = p_now
     WHERE s.job = p_job;
END;
$$;


--
-- Name: finish_sentiment_backfill(text, uuid, text, timestamp with time zone, date, date, integer, integer, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.finish_sentiment_backfill(p_scope text, p_token uuid, p_status text, p_next_run_at timestamp with time zone, p_covered_from date, p_covered_to date, p_articles integer, p_labels integer, p_error text) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    IF p_status IS NULL OR p_status NOT IN ('queued', 'done', 'failed', 'unsupported') THEN
        RAISE EXCEPTION 'finish_sentiment_backfill: invalid status %', p_status
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;

    UPDATE public.news_sentiment_backfill
       SET status         = p_status,
           next_run_at    = COALESCE(p_next_run_at, now() + interval '1 day'),
           covered_from   = COALESCE(p_covered_from, covered_from),
           covered_to     = COALESCE(p_covered_to, covered_to),
           articles       = GREATEST(COALESCE(p_articles, 0), 0),
           labels         = GREATEST(COALESCE(p_labels, 0), 0),
           -- Success clears the failure count; a deferral gives back the attempt it cost.
           attempts       = CASE
                                WHEN p_status IN ('done', 'unsupported') THEN 0
                                WHEN p_status = 'queued' THEN GREATEST(attempts - 1, 0)
                                ELSE attempts
                            END,
           -- The cap's clock: moved by a failure only, cleared by success, kept by a deferral.
           last_failed_at = CASE
                                WHEN p_status = 'failed' THEN now()
                                WHEN p_status IN ('done', 'unsupported') THEN NULL
                                ELSE last_failed_at
                            END,
           last_error     = CASE WHEN p_error IS NULL THEN NULL ELSE left(p_error, 500) END,
           last_run_at    = now(),
           claim_token    = NULL,
           lease_until    = NULL,
           updated_at     = now()
     WHERE scope = p_scope
       AND claim_token = p_token;
    RETURN FOUND;
END;
$$;


--
-- Name: FUNCTION finish_sentiment_backfill(p_scope text, p_token uuid, p_status text, p_next_run_at timestamp with time zone, p_covered_from date, p_covered_to date, p_articles integer, p_labels integer, p_error text); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.finish_sentiment_backfill(p_scope text, p_token uuid, p_status text, p_next_run_at timestamp with time zone, p_covered_from date, p_covered_to date, p_articles integer, p_labels integer, p_error text) IS 'Closes a run for the holder of p_token: done / failed / unsupported / queued (deferred). Only failed moves last_failed_at. false = the claim was lost and nothing was written.';


--
-- Name: get_most_added_tickers(timestamp with time zone, integer, integer, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.get_most_added_tickers(p_since timestamp with time zone, p_min_users integer, p_limit integer, p_min_account_age_hours integer DEFAULT 24) RETURNS TABLE(ticker text, asset_type text, adders bigint)
    LANGUAGE sql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
    WITH adds AS (
        SELECT wi.user_id,
               lower(coalesce(wi.asset_type, 'stock')) AS kind,
               upper(wi.ticker) AS raw_ticker
          FROM public.watchlist_items wi
          JOIN public.users u ON u.id = wi.user_id   -- drops legacy guest rows
         WHERE wi.added_at >= p_since
           AND wi.added_at >= u.created_at
                              + make_interval(hours => GREATEST(COALESCE(p_min_account_age_hours, 24), 0))
           AND NOT u.is_admin
           AND lower(coalesce(wi.asset_type, 'stock')) IN ('stock', 'etf', 'crypto')
    ),
    normalized AS (
        SELECT d.user_id,
               d.kind,
               -- Coins are stored as the pair (BTCUSD, migration 160); search spells BTC.
               CASE WHEN d.kind = 'crypto' AND length(d.raw_ticker) > 3
                         AND right(d.raw_ticker, 3) = 'USD'
                    THEN left(d.raw_ticker, length(d.raw_ticker) - 3)
                    ELSE d.raw_ticker
               END AS symbol
          FROM adds d
    )
    SELECT n.symbol AS ticker,
           -- One security, rows declared differently by different writers: count them
           -- together and label by the most common kind (ties → 'etf' before 'stock').
           mode() WITHIN GROUP (ORDER BY n.kind) AS asset_type,
           COUNT(DISTINCT n.user_id)::BIGINT AS adders
      FROM normalized n
     GROUP BY n.symbol, (n.kind = 'crypto')
    HAVING COUNT(DISTINCT n.user_id) >= GREATEST(COALESCE(p_min_users, 3), 3)
     ORDER BY COUNT(DISTINCT n.user_id) DESC, n.symbol ASC
     LIMIT LEAST(GREATEST(COALESCE(p_limit, 20), 1), 100);
$$;


--
-- Name: FUNCTION get_most_added_tickers(p_since timestamp with time zone, p_min_users integer, p_limit integer, p_min_account_age_hours integer); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.get_most_added_tickers(p_since timestamp with time zone, p_min_users integer, p_limit integer, p_min_account_age_hours integer) IS 'Tickers added to watchlists since p_since by at least 3 distinct real accounts (never fewer, whatever p_min_users says), excluding each account''s first p_min_account_age_hours (onboarding) and admin accounts. A symbol''s stock and etf rows count as one security; a coin is its own row, returned in search spelling (BTCUSD → BTC). Returns no name: company_name is client-writable. Capped at 100 rows.';


--
-- Name: get_search_trending(date, integer, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.get_search_trending(p_since date, p_min_picks integer, p_limit integer) RETURNS TABLE(ticker text, asset_type text, picks bigint)
    LANGUAGE sql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
    -- ⚠️ Every column is alias-qualified: the RETURNS TABLE names are OUT parameters, and an
    -- unqualified `ticker` would be ambiguous.
    WITH per_type AS (
        SELECT s.ticker, s.asset_type, SUM(s.picks)::BIGINT AS picks
          FROM public.search_pick_daily s
         WHERE s.day >= p_since
         GROUP BY s.ticker, s.asset_type
    ),
    per_asset AS (
        SELECT p.ticker,
               -- One security, several declared types: label it by the majority.
               (array_agg(p.asset_type
                          ORDER BY p.picks DESC, (p.asset_type = 'stock') DESC, p.asset_type))[1]
                   AS asset_type,
               SUM(p.picks)::BIGINT AS picks
          FROM per_type p
         GROUP BY p.ticker, (p.asset_type = 'crypto')
    )
    SELECT a.ticker, a.asset_type, a.picks
      FROM per_asset a
     WHERE a.picks >= GREATEST(COALESCE(p_min_picks, 3), 3)
     ORDER BY a.picks DESC, a.ticker ASC
     LIMIT LEAST(GREATEST(COALESCE(p_limit, 20), 1), 100);
$$;


--
-- Name: FUNCTION get_search_trending(p_since date, p_min_picks integer, p_limit integer); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.get_search_trending(p_since date, p_min_picks integer, p_limit integer) IS 'Tickers ranked by de-duplicated search picks since p_since. Never returns a ticker below 3 picks, whatever p_min_picks says. Capped at 100 rows.';


--
-- Name: get_top_watchlist_tickers(integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.get_top_watchlist_tickers(n integer DEFAULT 20) RETURNS TABLE(ticker text, watch_count bigint)
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    RETURN QUERY
    SELECT wi.ticker, COUNT(*) as watch_count
    FROM watchlist_items wi
    GROUP BY wi.ticker
    ORDER BY watch_count DESC
    LIMIT n;
END;
$$;


--
-- Name: grant_feedback_reward(uuid, integer, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.grant_feedback_reward(p_user_id uuid, p_credits integer, p_ref_id text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST      CONSTANT UUID    := '00000000-0000-4000-8000-00000000dead';
    -- Mirrors scripts/grant_feedback_reward.py MAX_CREDITS (tests/test_feedback_reward_grant.py).
    _MAX        CONSTANT INTEGER := 200;
    v_ref       TEXT;
    v_spendable INTEGER;
    v_prior     public.credit_transactions%ROWTYPE;
BEGIN
    -- Every signed-out install shares the sentinel; crediting it would hand the reward to all
    -- of them. Same guard as ensure_credit_period / add_purchased_credits.
    IF p_user_id IS NULL OR p_user_id = _GUEST THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'reason', 'guest_or_null_user');
    END IF;

    IF p_credits IS NULL OR p_credits < 1 OR p_credits > _MAX THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'reason', 'credits_out_of_range');
    END IF;

    -- The report code is the idempotency key. A NULL would defeat the unique index (NULLs are
    -- distinct), so the same report could be rewarded repeatedly.
    v_ref := NULLIF(btrim(p_ref_id), '');
    IF v_ref IS NULL OR length(v_ref) > 64 THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'reason', 'bad_ref');
    END IF;

    IF NOT EXISTS (SELECT 1 FROM public.users WHERE id = p_user_id) THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'reason', 'unknown_user');
    END IF;

    -- Creates the balance row on a first touch, rolls a due period, and holds FOR UPDATE on
    -- the row until COMMIT. The replay lookup below must come AFTER it: before the lock, two
    -- concurrent grants of one report could both find nothing.
    PERFORM public.ensure_credit_period(p_user_id);

    SELECT * INTO v_prior
      FROM public.credit_transactions
     WHERE user_id = p_user_id AND reason = 'feedback_reward' AND ref_id = v_ref
     ORDER BY id
     LIMIT 1;
    IF FOUND THEN
        SELECT spendable INTO v_spendable FROM public.user_credits WHERE user_id = p_user_id;
        RETURN jsonb_build_object(
            'outcome',    'replay',
            'credits',    v_prior.delta,
            'spendable',  COALESCE(v_spendable, 0),
            'granted_at', v_prior.created_at
        );
    END IF;

    UPDATE public.user_credits
       SET purchased_total = purchased_total + p_credits,
           updated_at      = NOW()
     WHERE user_id = p_user_id
    RETURNING spendable INTO v_spendable;

    IF v_spendable IS NULL THEN
        -- ensure_credit_period guarantees a row for a real user. RAISE rather than report a
        -- grant that moved nothing.
        RAISE EXCEPTION
            'grant_feedback_reward: no user_credits row for % after ensure_credit_period',
            p_user_id;
    END IF;

    INSERT INTO public.credit_transactions
        (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
    VALUES
        (p_user_id, p_credits, 0, p_credits, 'feedback_reward', v_ref, v_spendable);

    RETURN jsonb_build_object(
        'outcome',   'granted',
        'credits',   p_credits,
        'spendable', v_spendable
    );
END;
$$;


--
-- Name: FUNCTION grant_feedback_reward(p_user_id uuid, p_credits integer, p_ref_id text); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.grant_feedback_reward(p_user_id uuid, p_credits integer, p_ref_id text) IS 'MANUAL ONLY (199): the owner runs scripts/grant_feedback_reward.py in apply mode after confirming a Help Us Improve report by hand. Nothing in app/ or the iOS app calls it, and nothing may: the app promises credits only for an issue the owner has confirmed. Adds p_credits (1..200) to the never-expiring purchased pool and writes one feedback_reward ledger row (granted_delta 0, purchased_delta p_credits, ref_id = the report code). Idempotent per (user, report code): a repeat returns ''replay'' and changes nothing. Writes no credit_purchases row (a reward is not revenue). service_role only.';


--
-- Name: grant_free_followup(uuid, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.grant_free_followup(p_session_id uuid, p_seconds integer) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
BEGIN
    IF p_session_id IS NULL THEN
        RETURN;
    END IF;

    UPDATE chat_sessions
       SET free_followup_until = CASE
               WHEN COALESCE(p_seconds, 0) > 0
                   THEN NOW() + make_interval(secs => p_seconds)
               ELSE NULL
           END
     WHERE id = p_session_id;
END;
$$;


--
-- Name: grant_tier_upgrade(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.grant_tier_upgrade(p_user_id uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
BEGIN
    IF p_user_id = '00000000-0000-4000-8000-00000000dead'::UUID THEN
        RETURN 0;
    END IF;
    -- Before 196 this topped the balance up to users.tier's full allocation on any upgrade —
    -- the first half of the double grant. A paid allocation now comes only from a paid period,
    -- and a raised complimentary (or Sandbox) tier is topped up by ensure_credit_period's
    -- calendar branch.
    RETURN public.ensure_credit_period(p_user_id);
END;
$$;


--
-- Name: FUNCTION grant_tier_upgrade(p_user_id uuid); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.grant_tier_upgrade(p_user_id uuid) IS 'Kept for its callers (iap_service.reconcile_user_tier, scripts/set_comp_tier.py). Since 196 it runs ensure_credit_period: a paid allocation is granted per Apple paid period there, and a raised complimentary or Sandbox tier is topped up by its calendar branch. service_role only.';


--
-- Name: guest_bucket_has_data(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.guest_bucket_has_data(p_bucket uuid) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT EXISTS (SELECT 1 FROM watchlist_items       WHERE user_id = p_bucket)
        OR EXISTS (SELECT 1 FROM portfolios            WHERE user_id = p_bucket)
        OR EXISTS (SELECT 1 FROM user_learn_progress   WHERE user_id = p_bucket)
        OR EXISTS (SELECT 1 FROM research_reports      WHERE user_id = p_bucket)
        OR EXISTS (SELECT 1 FROM chat_sessions         WHERE user_id = p_bucket)
        OR EXISTS (SELECT 1 FROM user_investor_profile WHERE user_id = p_bucket);
$$;


--
-- Name: FUNCTION guest_bucket_has_data(p_bucket uuid); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.guest_bucket_has_data(p_bucket uuid) IS 'True when the per-install guest bucket holds anything claimable. One round trip instead of six, for the launch-time no-op case of POST /users/me/claim-guest-data.';


--
-- Name: handle_new_auth_user(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.handle_new_auth_user() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_alloc INTEGER;
BEGIN
    INSERT INTO public.users (id, email, display_name, avatar_url)
    VALUES (
        NEW.id,
        NEW.email,
        COALESCE(
            NEW.raw_user_meta_data->>'display_name',
            NEW.raw_user_meta_data->>'full_name',
            split_part(NEW.email, '@', 1)
        ),
        NEW.raw_user_meta_data->>'avatar_url'
    )
    ON CONFLICT (id) DO NOTHING;

    -- Belt-and-braces only: trg_create_user_credits on public.users has already created
    -- this row, so the ON CONFLICT makes this a no-op on every real signup. It stays as a
    -- safety net for a direct public.users insert that somehow skips the trigger — but it
    -- must read the SAME source, or the net catches the user with the wrong number.
    SELECT monthly_credits INTO v_alloc
      FROM public.plan_credits
     WHERE tier = 'free'::public.user_tier;

    INSERT INTO public.user_credits (user_id, total, used, tier_alloc)
    VALUES (NEW.id, COALESCE(v_alloc, 0), 0, COALESCE(v_alloc, 0))
    ON CONFLICT (user_id) DO NOTHING;

    RETURN NEW;
EXCEPTION WHEN OTHERS THEN
    -- Mirror failure must never block the auth.users insert. Log it (visible in Postgres
    -- logs) and let the auth row through. A backfill script can sync any users that
    -- landed here.
    RAISE WARNING 'handle_new_auth_user failed for user % (%): %',
        NEW.id, NEW.email, SQLERRM;
    RETURN NEW;
END;
$$;


--
-- Name: increment_ai_insight_budget(date, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.increment_ai_insight_budget(p_day date, p_limit integer) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_count INTEGER;
BEGIN
    -- Guard the INSERT path. The cap below only constrains the DO UPDATE branch,
    -- so without this a limit of 0 (an intended kill switch) or NULL (a missing
    -- env var) would still grant the day's FIRST generation — the one case where
    -- the operator most wants zero.
    IF p_limit IS NULL OR p_limit <= 0 THEN
        RETURN -1;
    END IF;

    INSERT INTO ai_insight_budget (budget_day, gen_count, updated_at)
    VALUES (p_day, 1, NOW())
    ON CONFLICT (budget_day) DO UPDATE
        SET gen_count = ai_insight_budget.gen_count + 1,
            updated_at = NOW()
        WHERE ai_insight_budget.gen_count < p_limit
    RETURNING gen_count INTO v_count;

    -- No row returned => the WHERE on DO UPDATE failed => the cap is reached.
    -- Return -1 so the caller can distinguish "budget exhausted" from "count=N".
    IF v_count IS NULL THEN
        RETURN -1;
    END IF;
    RETURN v_count;
END;
$$;


--
-- Name: increment_chat_message_count(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.increment_chat_message_count() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    UPDATE chat_sessions
    SET message_count = message_count + 1,
        last_message_at = now()
    WHERE id = NEW.session_id;
    RETURN NEW;
END;
$$;


--
-- Name: increment_marketing_link_hits(text, date, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.increment_marketing_link_hits(p_campaign text, p_day date, p_count integer) RETURNS bigint
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_hits BIGINT;
BEGIN
    IF p_count IS NULL OR p_count < 1 OR p_count > 1000000 THEN
        RAISE EXCEPTION 'increment_marketing_link_hits: p_count must be between 1 and 1000000, got %',
            p_count
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;

    INSERT INTO public.marketing_link_hits (campaign, day, hits, updated_at)
    VALUES (p_campaign, p_day, p_count, now())
    ON CONFLICT (campaign, day) DO UPDATE
        SET hits = marketing_link_hits.hits + EXCLUDED.hits,
            updated_at = now()
    RETURNING hits INTO v_hits;

    RETURN v_hits;
END;
$$;


--
-- Name: FUNCTION increment_marketing_link_hits(p_campaign text, p_day date, p_count integer); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.increment_marketing_link_hits(p_campaign text, p_day date, p_count integer) IS 'Atomic upsert-increment of one (campaign, day) counter; returns the new total. Runs with the caller''s privileges (INVOKER): its only caller is service_role, which holds the table grant. Raises 22023 for a count outside 1..1000000.';


--
-- Name: increment_search_pick(date, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.increment_search_pick(p_day date, p_ticker text, p_asset_type text) RETURNS integer
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_today DATE := (now() AT TIME ZONE 'America/New_York')::date;
    v_picks INTEGER;
BEGIN
    IF p_day IS NULL OR p_day < v_today - 1 OR p_day > v_today + 1 THEN
        RAISE EXCEPTION 'increment_search_pick: p_day % is not within one day of ET today %',
            p_day, v_today
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;

    INSERT INTO public.search_pick_daily (day, ticker, asset_type, picks)
    VALUES (p_day, p_ticker, p_asset_type, 1)
    ON CONFLICT (day, ticker, asset_type) DO UPDATE
        SET picks = search_pick_daily.picks + 1
    RETURNING picks INTO v_picks;

    RETURN v_picks;
END;
$$;


--
-- Name: FUNCTION increment_search_pick(p_day date, p_ticker text, p_asset_type text); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.increment_search_pick(p_day date, p_ticker text, p_asset_type text) IS 'Atomic upsert-increment of one anonymous (day, ticker, asset_type) pick counter; returns the new count. INVOKER: its only caller is service_role. Raises 22023 for a day more than one day from ET today.';


--
-- Name: increment_updates_insight_success(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.increment_updates_insight_success(p_scope text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_count INTEGER;
BEGIN
    UPDATE updates_insight_state
       SET regen_count_today = regen_count_today + 1,
           updated_at = NOW()
     WHERE scope = p_scope
    RETURNING regen_count_today INTO v_count;
    RETURN COALESCE(v_count, 0);
END;
$$;


--
-- Name: marketing_request_replacement(uuid, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.marketing_request_replacement(p_run_id uuid, p_by text, p_not_after timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    -- Pinned equal to app/schemas/marketing.py REPLACEMENTS_PER_DAY / REPLACEABLE_SERIES / RUN_REPLACEMENT_MAX.
    c_per_day   CONSTANT INTEGER := 2;
    c_series    CONSTANT TEXT    := 'money_map';
    c_max       CONSTANT INTEGER := 2;
    c_zone      CONSTANT TEXT    := 'America/New_York';
    v_now       TIMESTAMPTZ;
    v_day       DATE;
    v_run       public.marketing_runs%ROWTYPE;
    v_newest    public.marketing_runs%ROWTYPE;
    v_script    RECORD;
    v_blocking  TEXT;
    v_pending   INTEGER;
    v_today     INTEGER;
    v_next      SMALLINT;
    v_new_id    UUID;
    v_rejected  UUID[];
    v_messages  JSONB;
BEGIN
    IF p_run_id IS NULL OR p_by IS NULL OR length(p_by) NOT BETWEEN 1 AND 64 OR p_not_after IS NULL THEN
        RAISE EXCEPTION 'marketing_request_replacement: p_run_id, p_by (1-64 chars) and p_not_after are required'
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;

    SELECT run_date INTO v_day FROM public.marketing_runs WHERE id = p_run_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'not_found');
    END IF;

    -- One replacement decision per ET day at a time, over BOTH lanes: the day's cap is counted and spent under it.
    -- marketing_restore_replaced takes the SAME lock.
    PERFORM pg_advisory_xact_lock(hashtextextended('marketing_request_replacement:' || v_day::text, 0));
    v_now := clock_timestamp();   -- after the lock wait: every stamp below and the cutoff use the same instant

    SELECT * INTO v_run FROM public.marketing_runs WHERE id = p_run_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'not_found');
    END IF;

    -- The (day, lane)'s newest run: a retried request finds its own replacement there and is answered again,
    -- read back from the ledger, never written twice. A run that was restored is never replayed. The replay is
    -- answered BEFORE the time check: a request that committed just before its cutoff and lost its response is still
    -- answered `requested` when the owner taps again after the cutoff (it changes nothing; it only reads back).
    SELECT * INTO v_newest FROM public.marketing_runs r
     WHERE r.run_date = v_run.run_date AND r.lane = v_run.lane
     ORDER BY r.replacement DESC
     LIMIT 1;
    IF v_newest.replaces_run_id = v_run.id AND v_newest.replacement = v_run.replacement + 1
       AND NOT (v_run.metadata ? 'restored_from') THEN
        RETURN jsonb_build_object(
            'outcome', 'requested', 'replayed', true,
            'run_id', v_newest.id,
            'replacement', v_newest.replacement,
            'status', v_newest.status,
            'replacements_today', CASE
                WHEN jsonb_typeof(v_run.metadata -> 'replaced_by' -> 'replacements_today') = 'number'
                THEN v_run.metadata -> 'replaced_by' -> 'replacements_today'
                ELSE to_jsonb((SELECT count(*) FROM public.marketing_runs r2
                                WHERE r2.run_date = v_run.run_date AND r2.replacement >= 1))
            END,
            'rejected_post_ids', COALESCE(
                (SELECT jsonb_agg(p.id ORDER BY p.id) FROM public.marketing_posts p
                  WHERE p.run_id = v_run.id
                    AND p.metadata -> 'review' ->> 'replaced_by_run_id' = v_newest.id::text),
                '[]'::jsonb),
            'review_message_ids', COALESCE(
                (SELECT jsonb_agg(DISTINCT p.metadata -> 'review_message_id') FROM public.marketing_posts p
                  WHERE p.run_id = v_run.id
                    AND p.metadata -> 'review' ->> 'replaced_by_run_id' = v_newest.id::text
                    AND jsonb_typeof(p.metadata -> 'review_message_id') = 'number'
                    AND NULLIF(p.metadata ->> 'review_preview_at', '') IS NULL),
                '[]'::jsonb),
            'from_source_ref', v_newest.metadata -> 'replacement_request' -> 'from_source_ref');
    END IF;

    IF v_now >= p_not_after OR (v_now AT TIME ZONE c_zone)::date <> v_run.run_date THEN
        RETURN jsonb_build_object('outcome', 'too_late');
    END IF;
    IF v_newest.replacement > v_run.replacement THEN
        RETURN jsonb_build_object('outcome', 'already_replaced', 'run_id', v_newest.id,
                                  'replacement', v_newest.replacement, 'status', v_newest.status);
    END IF;
    IF v_run.status <> 'media_ready' THEN
        RETURN jsonb_build_object('outcome', 'not_ready', 'status', v_run.status);
    END IF;

    SELECT s.status, s.template_id, s.source_ref INTO v_script
      FROM public.marketing_scripts s WHERE s.run_id = p_run_id;
    IF NOT FOUND THEN    -- separate IF: plpgsql does not promise to short-circuit OR, and v_script is unset here
        RETURN jsonb_build_object('outcome', 'not_money_map');
    END IF;
    IF v_script.status <> 'accepted' OR v_script.template_id IS DISTINCT FROM c_series THEN
        RETURN jsonb_build_object('outcome', 'not_money_map');
    END IF;

    -- Every post of the run, locked in ONE order (id) for every caller of either function.
    PERFORM 1 FROM public.marketing_posts p WHERE p.run_id = p_run_id ORDER BY p.id FOR UPDATE;
    -- The blocking set: every status from which a post can reach, or has reached, a platform. Pinned equal to
    -- app/schemas/marketing.py REPLACEMENT_BLOCKING_POST_STATUSES.
    SELECT string_agg(DISTINCT p.status, ',' ORDER BY p.status) INTO v_blocking
      FROM public.marketing_posts p
     WHERE p.run_id = p_run_id AND p.status IN ('approved', 'queued', 'published', 'failed', 'retracted');
    IF v_blocking IS NOT NULL THEN
        RETURN jsonb_build_object('outcome', 'member_decided', 'statuses', v_blocking);
    END IF;
    SELECT count(*) INTO v_pending FROM public.marketing_posts p
     WHERE p.run_id = p_run_id AND p.status = 'pending_review';
    IF v_pending = 0 THEN
        RETURN jsonb_build_object('outcome', 'nothing_pending');
    END IF;

    SELECT count(*) INTO v_today FROM public.marketing_runs r
     WHERE r.run_date = v_run.run_date AND r.replacement >= 1;
    IF v_today >= c_per_day OR v_run.replacement >= c_max THEN
        RETURN jsonb_build_object('outcome', 'cap_reached', 'today', v_today);
    END IF;
    v_next := v_run.replacement + 1;

    -- No `p_by` on the new row: it is echoed to the media worker on its claim.
    INSERT INTO public.marketing_runs
        (run_date, lane, replacement, replaces_run_id, status, stage, content_class, dry_run, attempts,
         metadata, created_at, updated_at)
    VALUES
        (v_run.run_date, v_run.lane, v_next, v_run.id, 'planned', 'planned', v_run.content_class, v_run.dry_run, 0,
         jsonb_build_object('replacement_request', jsonb_build_object(
             'at', v_now, 'from_run_id', v_run.id, 'from_source_ref', v_script.source_ref)),
         v_now, v_now)
    RETURNING id INTO v_new_id;

    WITH rejected AS (
        UPDATE public.marketing_posts p
           SET status = 'rejected',
               updated_at = v_now,
               metadata = p.metadata || jsonb_build_object('review', jsonb_build_object(
                   'decision', 'rejected', 'by', p_by, 'at', v_now,
                   'replaced_by_run_id', v_new_id, 'replacement', v_next))
         WHERE p.run_id = p_run_id AND p.status = 'pending_review'
        RETURNING p.id,
                  p.metadata -> 'review_message_id' AS mid,
                  p.metadata ->> 'review_preview_at' AS preview
    )
    SELECT array_agg(id ORDER BY id),
           COALESCE(jsonb_agg(DISTINCT mid) FILTER (
               WHERE jsonb_typeof(mid) = 'number' AND NULLIF(preview, '') IS NULL), '[]'::jsonb)
      INTO v_rejected, v_messages
      FROM rejected;

    UPDATE public.marketing_runs
       SET metadata = metadata || jsonb_build_object('replaced_by', jsonb_build_object(
               'run_id', v_new_id, 'replacement', v_next, 'at', v_now, 'by', p_by,
               'rejected', coalesce(cardinality(v_rejected), 0),
               'replacements_today', v_today + 1, 'not_after', p_not_after)),
           updated_at = v_now
     WHERE id = p_run_id;

    RETURN jsonb_build_object(
        'outcome', 'requested', 'replayed', false,
        'run_id', v_new_id,
        'replacement', v_next,
        'replacements_today', v_today + 1,
        'rejected_post_ids', COALESCE(to_jsonb(v_rejected), '[]'::jsonb),
        'review_message_ids', v_messages,
        'from_source_ref', v_script.source_ref);
END;
$$;


--
-- Name: FUNCTION marketing_request_replacement(p_run_id uuid, p_by text, p_not_after timestamp with time zone); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.marketing_request_replacement(p_run_id uuid, p_by text, p_not_after timestamp with time zone) IS 'The review bot''s "🔄 Next company" (owner decision 2026-11-27, Money Map only, 2 a day over both lanes): in one transaction, reject every pending_review post of a media_ready money_map run and insert its planned replacement run, or return why not ({"outcome": not_found | too_late | already_replaced | not_ready | not_money_map | member_decided | nothing_pending | cap_reached | requested}). A retry of a request that already landed answers requested with replayed = true, read back, never a second write. INVOKER; service_role only (migration 215).';


--
-- Name: marketing_restore_replaced(uuid, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.marketing_restore_replaced(p_run_id uuid, p_by text, p_now timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $_$
DECLARE
    -- Pinned equal to app/schemas/marketing.py REPLACEMENT_MAX_ATTEMPTS / RESTORE_FINAL_RUN_STATUSES and to
    -- app/services/marketing/run_service.py _REVIEW_OFFER_STAMPS (the stamps that mark a post as offered).
    c_max_attempts CONSTANT INTEGER := 2;
    c_offer_stamps CONSTANT TEXT[]  := ARRAY['review_bundle', 'review_notified_at', 'review_message_id',
                                             'review_message_ids'];
    c_zone         CONSTANT TEXT    := 'America/New_York';
    c_uuid         CONSTANT TEXT    := '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
    v_now          TIMESTAMPTZ;
    v_judge        TIMESTAMPTZ;
    v_day          DATE;
    v_run          public.marketing_runs%ROWTYPE;
    v_rep          public.marketing_runs%ROWTYPE;
    v_rep_text     TEXT;
    v_rep_id       UUID;
    v_newest       UUID;
    v_restored     UUID[];
BEGIN
    IF p_run_id IS NULL OR p_by IS NULL OR length(p_by) NOT BETWEEN 1 AND 64 OR p_now IS NULL THEN
        RAISE EXCEPTION 'marketing_restore_replaced: p_run_id, p_by (1-64 chars) and p_now are required'
            USING ERRCODE = '22023';  -- invalid_parameter_value
    END IF;

    SELECT run_date INTO v_day FROM public.marketing_runs WHERE id = p_run_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'not_found');
    END IF;

    -- The SAME per-ET-day lock as marketing_request_replacement: a restore and a request never interleave.
    PERFORM pg_advisory_xact_lock(hashtextextended('marketing_request_replacement:' || v_day::text, 0));
    v_now := clock_timestamp();

    SELECT * INTO v_run FROM public.marketing_runs WHERE id = p_run_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'not_found');
    END IF;

    -- (1) the replaced run is still media_ready
    IF v_run.status <> 'media_ready' THEN
        RETURN jsonb_build_object('outcome', 'not_restorable', 'status', v_run.status);
    END IF;

    -- (2) its replaced_by names the NEWEST run of its (day, lane), which replaces it, and that run is over
    v_rep_text := v_run.metadata -> 'replaced_by' ->> 'run_id';
    IF COALESCE(v_rep_text ~ c_uuid, false) = false THEN
        RETURN jsonb_build_object('outcome', 'not_restorable');
    END IF;
    v_rep_id := v_rep_text::uuid;
    SELECT r.id INTO v_newest FROM public.marketing_runs r
     WHERE r.run_date = v_run.run_date AND r.lane = v_run.lane
     ORDER BY r.replacement DESC
     LIMIT 1;
    IF v_newest IS DISTINCT FROM v_rep_id THEN
        RETURN jsonb_build_object('outcome', 'not_restorable');
    END IF;
    SELECT * INTO v_rep FROM public.marketing_runs WHERE id = v_rep_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'not_restorable');
    END IF;
    IF v_rep.replaces_run_id IS DISTINCT FROM v_run.id THEN
        RETURN jsonb_build_object('outcome', 'not_restorable');
    END IF;
    -- Over = it can never post: skipped / published / media_ready (no claim takes those again), or failed at its
    -- 2-attempt cap. A failed run below its cap may still be re-claimed and make posts, so it is "running".
    IF NOT (v_rep.status IN ('skipped', 'published', 'media_ready')
            OR (v_rep.status = 'failed' AND v_rep.attempts >= c_max_attempts)) THEN
        RETURN jsonb_build_object('outcome', 'replacement_running', 'status', v_rep.status,
                                  'attempts', v_rep.attempts);
    END IF;

    -- (3) the replacement made NO post at all, of any status: at most one PUBLISHING run per (day, lane)
    IF EXISTS (SELECT 1 FROM public.marketing_posts p WHERE p.run_id = v_rep.id) THEN
        RETURN jsonb_build_object('outcome', 'replacement_has_posts');
    END IF;

    -- (5) already restored: answer again, read back, never a second write. Answered BEFORE the day check (4): a
    -- restore that committed just before midnight and lost its response is still answered `restored` on a retry.
    IF v_run.metadata ? 'restored_from' THEN
        RETURN jsonb_build_object(
            'outcome', 'restored', 'replayed', true,
            'post_ids', COALESCE(
                (SELECT jsonb_agg(p.id ORDER BY p.id) FROM public.marketing_posts p
                  WHERE p.run_id = v_run.id
                    AND p.metadata -> 'restored' ->> 'by_run_id' = v_rep.id::text),
                '[]'::jsonb));
    END IF;

    -- (4) the run's own ET day (the later of the two clocks judges). Its END, not the lane's tap cutoff: a replacement
    -- asked for late (its first start tick, 22:15 ET main / 15:15 ET spotlight, is already past the 22:10 / 15:10 tap
    -- cutoff) or one that was never started ends after that cutoff, and the original must still come back. The
    -- original's posts stay fresh for the publisher through the next ET day (run_service.is_fresh).
    v_judge := GREATEST(v_now, p_now);
    IF (v_judge AT TIME ZONE c_zone)::date <> v_run.run_date THEN
        RETURN jsonb_build_object('outcome', 'too_late');
    END IF;

    -- Every post of the run, locked in ONE order (id), as marketing_request_replacement locks them.
    PERFORM 1 FROM public.marketing_posts p WHERE p.run_id = v_run.id ORDER BY p.id FOR UPDATE;

    WITH restored AS (
        UPDATE public.marketing_posts p
           SET status = 'pending_review',
               updated_at = v_now,
               metadata = (p.metadata - 'review' - c_offer_stamps)
                          || jsonb_build_object('restored', jsonb_build_object(
                                 'by_run_id', v_rep.id, 'at', v_now, 'by', p_by))
         WHERE p.run_id = v_run.id
           AND p.status = 'rejected'
           AND p.metadata -> 'review' ->> 'replaced_by_run_id' = v_rep.id::text
        RETURNING p.id
    )
    SELECT array_agg(id ORDER BY id) INTO v_restored FROM restored;

    UPDATE public.marketing_runs
       SET metadata = metadata || jsonb_build_object('restored_from', jsonb_build_object(
               'run_id', v_rep.id, 'at', v_now)),
           updated_at = v_now
     WHERE id = v_run.id;

    RETURN jsonb_build_object(
        'outcome', 'restored', 'replayed', false,
        'post_ids', COALESCE(to_jsonb(v_restored), '[]'::jsonb));
END;
$_$;


--
-- Name: FUNCTION marketing_restore_replaced(p_run_id uuid, p_by text, p_now timestamp with time zone); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.marketing_restore_replaced(p_run_id uuid, p_by text, p_now timestamp with time zone) IS 'The review bot''s "↩ Post {SYM} after all" (owner decision 2026-11-27): when the replacement of a media_ready run ended with NO post (skipped, published, media_ready, or failed at its 2-attempt cap), put back to pending_review exactly the posts its request rejected, until the end of the run''s own ET day, or return why not ({"outcome": not_found | not_restorable | replacement_running | replacement_has_posts | too_late | restored}). A replay answers restored with replayed = true, read back. INVOKER; service_role only (migration 215).';


--
-- Name: mint_widget_holdings_grant(uuid, uuid, bigint, text, integer, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.mint_widget_holdings_grant(p_user_id uuid, p_sid uuid, p_minted_iat bigint, p_key_hash text, p_ttl_days integer, p_max_live integer) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $_$
DECLARE
    v_now       timestamptz;
    v_pw        timestamptz;
    v_sr        timestamptz;
    v_stamp     timestamptz;
    v_fam       public.auth_refresh_families%ROWTYPE;
    v_pred      public.widget_holdings_grants%ROWTYPE;
    v_has_pred  boolean := false;
    v_new       uuid := gen_random_uuid();
    v_expires   timestamptz;
    v_capped    uuid[];
BEGIN
    IF p_user_id IS NULL OR p_sid IS NULL OR p_minted_iat IS NULL OR p_key_hash IS NULL
       OR p_ttl_days IS NULL OR p_max_live IS NULL THEN
        RAISE EXCEPTION 'mint_widget_holdings_grant: a required argument is NULL'
            USING ERRCODE = '22004';
    END IF;
    IF p_key_hash !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'mint_widget_holdings_grant: p_key_hash is not 64 lower-case hex'
            USING ERRCODE = '22023';
    END IF;
    IF p_ttl_days < 1 OR p_ttl_days > 30 THEN
        RAISE EXCEPTION 'mint_widget_holdings_grant: p_ttl_days % outside 1..30', p_ttl_days
            USING ERRCODE = '22023';
    END IF;
    IF p_max_live < 1 OR p_max_live > 10 THEN
        RAISE EXCEPTION 'mint_widget_holdings_grant: p_max_live % outside 1..10', p_max_live
            USING ERRCODE = '22023';
    END IF;
    IF p_minted_iat <= 0 THEN
        RAISE EXCEPTION 'mint_widget_holdings_grant: p_minted_iat must be positive'
            USING ERRCODE = '22023';
    END IF;

    -- Serialised with rotation, logout and sign-out-all of the same account (214:147-154): a
    -- revocation that commits while this waits must win.
    PERFORM public._lock_refresh_sessions(p_user_id);
    -- Read AFTER the lock: `now()` is the transaction start, which can precede a mint that
    -- committed while this one waited — and the cap below orders by created_at.
    v_now := clock_timestamp();

    -- Bounded CROSS-USER prune of rows dead for more than a day. SKIP LOCKED: a mint never waits
    -- on another account's row (it runs under a 3 s client bound).
    DELETE FROM public.widget_holdings_grants
     WHERE ctid IN (
         SELECT d.ctid
           FROM public.widget_holdings_grants d
          WHERE COALESCE(d.revoked_at, d.expires_at) < now() - interval '1 day'
          LIMIT 500
          FOR UPDATE SKIP LOCKED
     );

    SELECT u.password_changed_at, u.sessions_revoked_at INTO v_pw, v_sr
      FROM public.users u WHERE u.id = p_user_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'account_missing');
    END IF;
    v_stamp := GREATEST(v_pw, v_sr);

    -- Every grant of the account the stamps evicted is REVOKED here, under the lock (D4: no
    -- holding left behind on a dead row). A password change / reset / set or a sign-out-all
    -- whose family was already pruned evicts a grant without revoking it, and an evicted device
    -- can no longer revoke by key — so a later mint by ANY device of the account sweeps them
    -- (the check revokes one the first time it is presented). The same comparison as the
    -- predicate: whole seconds, minted_iat.
    IF v_stamp IS NOT NULL THEN
        UPDATE public.widget_holdings_grants g
           SET revoked_at = v_now, revoke_reason = 'session_ended',
               push_token = NULL, push_environment = NULL, last_head_ticker = NULL
         WHERE g.user_id = p_user_id
           AND g.revoked_at IS NULL
           AND to_timestamp(g.minted_iat) < date_trunc('second', v_stamp);
    END IF;

    IF v_stamp IS NOT NULL AND to_timestamp(p_minted_iat) < date_trunc('second', v_stamp) THEN
        RETURN jsonb_build_object('status', 'evicted');
    END IF;

    SELECT * INTO v_fam
      FROM public.auth_refresh_families f
     WHERE f.family_id = p_sid AND f.user_id = p_user_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'session_unknown');
    END IF;
    IF v_fam.revoked_at IS NOT NULL THEN
        RETURN jsonb_build_object('status', 'session_revoked');
    END IF;

    -- Older superseded rows of this session → 'renewed' (at most two keys per session live).
    UPDATE public.widget_holdings_grants g
       SET revoked_at = v_now, revoke_reason = 'renewed',
           push_token = NULL, push_environment = NULL, last_head_ticker = NULL
     WHERE g.sid = p_sid
       AND g.user_id = p_user_id
       AND g.revoked_at IS NULL
       AND g.superseded_by IS NOT NULL;

    -- The live predecessor: its push columns and head ticker move to the successor.
    SELECT * INTO v_pred
      FROM public.widget_holdings_grants g
     WHERE g.sid = p_sid
       AND g.user_id = p_user_id
       AND g.revoked_at IS NULL
       AND g.superseded_by IS NULL
       AND g.expires_at > v_now
     ORDER BY g.created_at DESC
     LIMIT 1
     FOR UPDATE;
    v_has_pred := FOUND;

    -- Every non-superseded row of the session is superseded (normally exactly one). Push
    -- columns are nulled BEFORE the INSERT: the push token is UNIQUE.
    UPDATE public.widget_holdings_grants g
       SET superseded_by = v_new,
           expires_at = LEAST(g.expires_at, v_now + interval '24 hours'),
           push_token = NULL, push_environment = NULL, push_token_updated_at = NULL,
           push_last_sent_at = NULL, push_sent_day = NULL, push_sent_count = 0,
           push_bad_since = NULL, push_last_error = NULL, last_head_ticker = NULL
     WHERE g.sid = p_sid
       AND g.user_id = p_user_id
       AND g.revoked_at IS NULL
       AND g.superseded_by IS NULL;

    v_expires := v_now + make_interval(days => p_ttl_days);
    INSERT INTO public.widget_holdings_grants (
        grant_id, user_id, key_hash, sid, minted_iat, created_at, expires_at,
        last_head_ticker, push_token, push_environment, push_token_updated_at,
        push_last_sent_at, push_sent_day, push_sent_count, push_bad_since, push_last_error
    ) VALUES (
        v_new, p_user_id, p_key_hash, p_sid, p_minted_iat, v_now, v_expires,
        CASE WHEN v_has_pred THEN v_pred.last_head_ticker END,
        CASE WHEN v_has_pred THEN v_pred.push_token END,
        CASE WHEN v_has_pred THEN v_pred.push_environment END,
        CASE WHEN v_has_pred THEN v_pred.push_token_updated_at END,
        CASE WHEN v_has_pred THEN v_pred.push_last_sent_at END,
        CASE WHEN v_has_pred THEN v_pred.push_sent_day END,
        CASE WHEN v_has_pred THEN v_pred.push_sent_count ELSE 0 END,
        CASE WHEN v_has_pred THEN v_pred.push_bad_since END,
        CASE WHEN v_has_pred THEN v_pred.push_last_error END
    );

    -- The per-account cap counts live NON-superseded rows; the new row is never capped. A capped
    -- row's own superseded predecessors die with it.
    SELECT array_agg(c.grant_id) INTO v_capped
      FROM (
          SELECT g.grant_id
            FROM public.widget_holdings_grants g
           WHERE g.user_id = p_user_id
             AND g.revoked_at IS NULL
             AND g.superseded_by IS NULL
             AND g.expires_at > v_now
             AND g.grant_id <> v_new
           ORDER BY g.created_at DESC, g.grant_id DESC
          OFFSET p_max_live - 1
      ) c;
    IF v_capped IS NOT NULL THEN
        UPDATE public.widget_holdings_grants g
           SET revoked_at = v_now, revoke_reason = 'cap',
               push_token = NULL, push_environment = NULL, last_head_ticker = NULL
         WHERE g.user_id = p_user_id
           AND g.revoked_at IS NULL
           AND (g.grant_id = ANY(v_capped) OR g.superseded_by = ANY(v_capped));
    END IF;

    RETURN jsonb_build_object(
        'status', 'minted',
        'grant_id', v_new,
        'expires_at', to_char(v_expires AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"')
    );
END;
$_$;


--
-- Name: news_sentiment_daily(text, date); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.news_sentiment_daily(p_scope text, p_since date) RETURNS TABLE(day date, bullish bigint, bearish bigint, neutral bigint)
    LANGUAGE sql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
    -- ⚠️ Every column is alias-qualified: the RETURNS TABLE names are OUT parameters.
    -- The floor keeps a bad p_since from walking more than the retention window.
    -- Rows the chart gate keeps off the chart (skip_reason, migration 191) are not counted.
    SELECT l.et_day                                        AS day,
           count(*) FILTER (WHERE l.sentiment = 'bullish') AS bullish,
           count(*) FILTER (WHERE l.sentiment = 'bearish') AS bearish,
           count(*) FILTER (WHERE l.sentiment = 'neutral') AS neutral
      FROM public.news_sentiment_log l
     WHERE l.scope = p_scope
       AND l.skip_reason IS NULL
       AND l.et_day >= GREATEST(
               COALESCE(p_since, (now() AT TIME ZONE 'America/New_York')::date - 90),
               (now() AT TIME ZONE 'America/New_York')::date - 400
           )
     GROUP BY l.et_day
     ORDER BY l.et_day ASC;
$$;


--
-- Name: FUNCTION news_sentiment_daily(p_scope text, p_since date); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.news_sentiment_daily(p_scope text, p_since date) IS 'Per-ET-day counts of bullish / bearish / neutral labels for one scope since p_since (never more than 400 days back), counting only rows the chart gate keeps (skip_reason IS NULL). Days with no counted article are absent, not zero. INVOKER: its only caller is service_role.';


--
-- Name: note_widget_holdings_head(uuid, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.note_widget_holdings_head(p_grant_id uuid, p_ticker text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_ticker text := NULLIF(upper(btrim(p_ticker)), '');
    v_n      integer;
BEGIN
    IF p_grant_id IS NULL THEN
        RAISE EXCEPTION 'note_widget_holdings_head: p_grant_id is NULL' USING ERRCODE = '22004';
    END IF;
    IF v_ticker IS NOT NULL AND length(v_ticker) > 32 THEN
        RAISE EXCEPTION 'note_widget_holdings_head: ticker longer than 32' USING ERRCODE = '22023';
    END IF;

    UPDATE public.widget_holdings_grants g
       SET last_head_ticker = v_ticker
     WHERE g.grant_id = p_grant_id
       AND g.revoked_at IS NULL
       AND g.last_head_ticker IS DISTINCT FROM v_ticker;
    GET DIAGNOSTICS v_n = ROW_COUNT;

    RETURN jsonb_build_object('status', CASE WHEN v_n > 0 THEN 'noted' ELSE 'unchanged' END);
END;
$$;


--
-- Name: publish_theme_rotation(uuid, jsonb, date); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.publish_theme_rotation(p_run_id uuid, p_baskets jsonb, p_as_of date) RETURNS text
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_status    TEXT;
    v_mode      TEXT;
    v_published TIMESTAMPTZ;
    v_slug      TEXT;
    v_entry     JSONB;
    v_current   TEXT[];
    v_blocked   TEXT[];
    v_enabled   BOOLEAN;
    v_expected  TEXT[];
    v_new       TEXT[];
BEGIN
    SELECT status, mode, published_at INTO v_status, v_mode, v_published
      FROM theme_rotation_runs WHERE id = p_run_id FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'theme_rotation_run_not_found:%', p_run_id;
    END IF;
    -- published_at as well as status: a failure write that raced a lost publish answer
    -- must never make a published month publishable again.
    IF v_status = 'published' OR v_published IS NOT NULL THEN
        RETURN 'already_published';
    END IF;
    IF v_mode <> 'live' OR v_status <> 'computed' THEN
        RAISE EXCEPTION 'theme_rotation_not_publishable:%:%', v_mode, v_status;
    END IF;

    FOR v_slug, v_entry IN SELECT key, value FROM jsonb_each(p_baskets) LOOP
        SELECT tickers, blocked_tickers, rotation_enabled
          INTO v_current, v_blocked, v_enabled
          FROM trending_themes WHERE slug = v_slug FOR UPDATE;
        IF NOT FOUND THEN
            RAISE EXCEPTION 'theme_basket_missing:%', v_slug;
        END IF;
        v_expected := ARRAY(SELECT e FROM jsonb_array_elements_text(v_entry -> 'expected')
                                     WITH ORDINALITY AS t(e, n) ORDER BY n);
        v_new      := ARRAY(SELECT e FROM jsonb_array_elements_text(v_entry -> 'tickers')
                                     WITH ORDINALITY AS t(e, n) ORDER BY n);
        -- Compared sorted, so a reorder in Studio is not a content change. The service
        -- sends `expected` exactly as it read the array (case and duplicates included).
        IF (SELECT COALESCE(array_agg(x ORDER BY x), '{}') FROM unnest(v_current) x)
           IS DISTINCT FROM
           (SELECT COALESCE(array_agg(x ORDER BY x), '{}') FROM unnest(v_expected) x) THEN
            RAISE EXCEPTION 'theme_basket_changed:%', v_slug;
        END IF;
        IF COALESCE(cardinality(v_new), 0) = 0 THEN
            RAISE EXCEPTION 'theme_basket_empty:%', v_slug;
        END IF;
        -- The editor's overrides win too, not only `tickers`: rotation switched off for the
        -- theme, or a stock blocked, while the run was computing → refuse (the run retries
        -- and re-reads them). Blocked entries are compared trimmed and upper-cased, as the
        -- service reads them.
        IF NOT COALESCE(v_enabled, TRUE)
           OR v_new && ARRAY(SELECT upper(btrim(b)) FROM unnest(COALESCE(v_blocked, '{}')) b) THEN
            RAISE EXCEPTION 'theme_basket_changed:%', v_slug;
        END IF;
        UPDATE trending_themes
           SET tickers = v_new, tickers_as_of = p_as_of, updated_at = NOW()
         WHERE slug = v_slug;
    END LOOP;

    UPDATE theme_rotation_runs
       SET status = 'published', published_at = NOW(), finished_at = NOW()
     WHERE id = p_run_id;
    RETURN 'published';
END;
$$;


--
-- Name: purge_ownerless_subscription_transactions(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.purge_ownerless_subscription_transactions() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
BEGIN
    DELETE FROM public.subscription_transactions t
     WHERE t.user_id IS NULL
       AND t.original_transaction_id IN (
             SELECT s.original_transaction_id FROM public.subscriptions s
              WHERE s.user_id = OLD.id AND s.original_transaction_id IS NOT NULL
             UNION
             SELECT p.original_transaction_id FROM public.subscription_credit_periods p
              WHERE p.user_id = OLD.id
             UNION
             SELECT o.original_transaction_id FROM public.subscription_transactions o
              WHERE o.user_id = OLD.id)
       AND NOT EXISTS (SELECT 1 FROM public.subscriptions s2
                        WHERE s2.original_transaction_id = t.original_transaction_id
                          AND s2.user_id <> OLD.id)
       AND NOT EXISTS (SELECT 1 FROM public.subscription_credit_periods p2
                        WHERE p2.original_transaction_id = t.original_transaction_id
                          AND p2.user_id <> OLD.id)
       AND NOT EXISTS (SELECT 1 FROM public.subscription_transactions o2
                        WHERE o2.original_transaction_id = t.original_transaction_id
                          AND o2.user_id IS NOT NULL
                          AND o2.user_id <> OLD.id);
    RETURN OLD;
EXCEPTION WHEN OTHERS THEN
    -- Never block an account deletion over register hygiene: the rows stay, as before 201.
    RAISE WARNING 'purge_ownerless_subscription_transactions: could not purge the ownerless register rows of user % (%: %) — the account is still deleted; the rows stay',
        OLD.id, SQLSTATE, SQLERRM;
    RETURN OLD;
END;
$$;


--
-- Name: FUNCTION purge_ownerless_subscription_transactions(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.purge_ownerless_subscription_transactions() IS 'BEFORE DELETE trigger on public.users (201, IAP audit F17): deletes the ownerless subscription_transactions rows of the account''s lineages (named by its subscriptions rows, credit periods or owned register rows) before the cascade removes them, unless another account still references that lineage. Owned rows go by the FK cascade. RETURN OLD on every path is mandatory: NULL would silently skip the public.users delete under the auth.users cascade (orphaned data, deletion reported as done); an error is caught and logged as a WARNING so a deletion never fails over this purge.';


--
-- Name: record_deleted_account(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.record_deleted_account(p_user_id uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_n integer := 0;
BEGIN
    IF p_user_id IS NULL THEN
        RETURN 0;
    END IF;

    -- Retention: nothing older than 90 days survives a write.
    DELETE FROM public.deleted_account_fingerprints WHERE expires_at <= now();

    INSERT INTO public.deleted_account_fingerprints AS f (fingerprint, kind, expires_at)
    SELECT DISTINCT ON (fp.fingerprint) fp.fingerprint, fp.kind, now() + INTERVAL '90 days'
      FROM public._account_fingerprints(p_user_id) fp
     WHERE fp.fingerprint IS NOT NULL
     ORDER BY fp.fingerprint, fp.kind
    ON CONFLICT (fingerprint) DO UPDATE
       SET last_recorded_at = now(),
           expires_at       = now() + INTERVAL '90 days',
           times_recorded   = f.times_recorded + 1;
    GET DIAGNOSTICS v_n = ROW_COUNT;
    RETURN v_n;
END;
$$;


--
-- Name: FUNCTION record_deleted_account(p_user_id uuid); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.record_deleted_account(p_user_id uuid) IS 'Records the fingerprints of an account about to be deleted (DELETE /users/me, before admin.delete_user) for 90 days, and prunes expired rows. Returns the rows written. Raises on failure. service_role only. Migration 211, audit CC-01.';


--
-- Name: record_subscription_transaction(text, text, text, uuid, text, timestamp with time zone, timestamp with time zone, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.record_subscription_transaction(p_environment text, p_transaction_id text, p_original_transaction_id text, p_user_id uuid, p_tier text, p_period_end timestamp with time zone, p_revocation_date timestamp with time zone, p_kind text, p_signed_at timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_owner UUID;
    v_at    TIMESTAMPTZ;
    v_t     public.subscription_transactions%ROWTYPE;
BEGIN
    IF p_kind IS NULL OR p_kind NOT IN ('applied', 'revoked', 'reversed') THEN
        RAISE EXCEPTION 'record_subscription_transaction: unknown kind %', p_kind;
    END IF;
    IF COALESCE(p_environment, '') = '' OR COALESCE(p_transaction_id, '') = ''
       OR COALESCE(p_original_transaction_id, '') = '' THEN
        RAISE EXCEPTION 'record_subscription_transaction: environment, transaction_id and original_transaction_id are required';
    END IF;
    -- A reversal is evidence only with Apple's own date: stamped now(), it would outrank every
    -- refund signed before now and read "not refunded" (a second refund included).
    IF p_kind = 'reversed' AND p_signed_at IS NULL THEN
        RAISE EXCEPTION 'record_subscription_transaction: a reversal needs Apple''s signedDate';
    END IF;

    -- A token can name a deleted account: keep an owner only if it exists.
    IF p_user_id IS NOT NULL THEN
        SELECT u.id INTO v_owner FROM public.users u WHERE u.id = p_user_id FOR KEY SHARE;
    END IF;
    -- Serialise with revoke_paid_period / ensure_credit_period on this account (same lock order:
    -- the balance row first), so a reversal recorded here cannot interleave with a clawback that
    -- read the register before it.
    IF v_owner IS NOT NULL THEN
        PERFORM 1 FROM public.user_credits WHERE user_id = v_owner FOR UPDATE;
    END IF;

    -- A refund with no signedDate is stamped now(): later than any pre-refund signature, so it
    -- fails toward "refunded".
    v_at := COALESCE(p_signed_at, now());

    INSERT INTO public.subscription_transactions AS t
        (environment, transaction_id, original_transaction_id, user_id, tier, period_end,
         revocation_date, applied_at, revoked_signed_at, reversed_signed_at)
    VALUES (p_environment, p_transaction_id, p_original_transaction_id, v_owner,
            NULLIF(p_tier, '')::public.user_tier, p_period_end, p_revocation_date,
            CASE WHEN p_kind = 'applied'  THEN now() END,
            CASE WHEN p_kind = 'revoked'  THEN v_at END,
            CASE WHEN p_kind = 'reversed' THEN v_at END)
    ON CONFLICT (environment, transaction_id) DO UPDATE SET
        user_id            = COALESCE(t.user_id, EXCLUDED.user_id),
        tier               = COALESCE(t.tier, EXCLUDED.tier),
        period_end         = COALESCE(t.period_end, EXCLUDED.period_end),
        revocation_date    = COALESCE(EXCLUDED.revocation_date, t.revocation_date),
        applied_at         = COALESCE(t.applied_at, EXCLUDED.applied_at),
        revoked_signed_at  = GREATEST(t.revoked_signed_at, EXCLUDED.revoked_signed_at),
        reversed_signed_at = GREATEST(t.reversed_signed_at, EXCLUDED.reversed_signed_at),
        updated_at         = now()
    RETURNING * INTO v_t;

    IF v_owner IS NOT NULL AND v_t.user_id IS DISTINCT FROM v_owner THEN
        RAISE WARNING 'record_subscription_transaction: %/% is recorded for user %, not %',
            p_environment, p_transaction_id, v_t.user_id, v_owner;
    END IF;

    RETURN jsonb_build_object(
        'applied_at',         v_t.applied_at,
        'revoked_signed_at',  v_t.revoked_signed_at,
        'reversed_signed_at', v_t.reversed_signed_at,
        'user_id',            v_t.user_id,
        'refunded',           (v_t.revoked_signed_at IS NOT NULL
                               AND (v_t.reversed_signed_at IS NULL
                                    OR v_t.reversed_signed_at < v_t.revoked_signed_at)));
END;
$$;


--
-- Name: FUNCTION record_subscription_transaction(p_environment text, p_transaction_id text, p_original_transaction_id text, p_user_id uuid, p_tier text, p_period_end timestamp with time zone, p_revocation_date timestamp with time zone, p_kind text, p_signed_at timestamp with time zone); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.record_subscription_transaction(p_environment text, p_transaction_id text, p_original_transaction_id text, p_user_id uuid, p_tier text, p_period_end timestamp with time zone, p_revocation_date timestamp with time zone, p_kind text, p_signed_at timestamp with time zone) IS 'Records what iap_service learned about one Apple subscription transaction: applied to a lineage row (applied_at, first time only), a refund (revoked_signed_at) or a reversal (reversed_signed_at, needs Apple''s signedDate). Every column only moves forward. Takes the owner''s user_credits lock first. Returns the merged row and whether it is refunded. service_role only. 198.';


--
-- Name: refund_credits(uuid, integer, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.refund_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_spendable      INTEGER;
    v_old_used       INTEGER;
    v_old_pused      INTEGER;
    v_debit_id       BIGINT;
    v_spent_granted  INTEGER;
    v_spent_purch    INTEGER;
    v_have_split     BOOLEAN := FALSE;
    v_searched       BOOLEAN := FALSE;
    v_back_granted   INTEGER := 0;
    v_back_purch     INTEGER := 0;
    v_reversed_id    BIGINT;
    v_outcome        TEXT := 'refunded';
    v_debit_at       TIMESTAMPTZ;
    v_cover_id       BIGINT;
    v_cover          INTEGER;
    v_absorb         INTEGER := 0;
    v_settled        BIGINT;
    v_short          INTEGER := 0;
BEGIN
    IF p_user_id = _GUEST THEN
        SELECT spendable INTO v_spendable
          FROM public.user_credits WHERE user_id = p_user_id;
        RETURN jsonb_build_object(
            'outcome', 'guest', 'refunded', 0, 'spendable', COALESCE(v_spendable, 0));
    END IF;

    IF p_amount IS NULL OR p_amount <= 0 THEN
        SELECT spendable INTO v_spendable
          FROM public.user_credits WHERE user_id = p_user_id;
        RETURN jsonb_build_object(
            'outcome', 'invalid', 'reason', 'non_positive_amount',
            'refunded', 0, 'spendable', v_spendable);
    END IF;

    SELECT used, purchased_used INTO v_old_used, v_old_pused
      FROM public.user_credits
     WHERE user_id = p_user_id
       FOR UPDATE;

    IF NOT FOUND THEN
        -- 139 returned a bare NULL here, which `refund_ledgered` could not tell apart from a
        -- transport fault. It is now its own outcome; NULL is reserved for "the round trip
        -- failed", matching revoke_purchased_credits.
        RETURN jsonb_build_object(
            'outcome', 'no_credits_row', 'refunded', 0, 'spendable', NULL);
    END IF;

    -- 200 (IAP audit F10): roll the period first, as spend_credits does. A refund that lands after
    -- a paid-period or calendar boundary that nothing had rolled yet was paired against the ENDED
    -- period's pool, answered 'refunded', and the next roll expired those credits with it: no
    -- REFUND LEAK alert, and the chip said 'Refunded'. Rolled first, it sees the new pool and takes
    -- the documented capped_to_zero path (owed, alerted). Here, not before the lock: ensure would
    -- INSERT a row for a deleted user (23503) instead of answering no_credits_row. The same lock
    -- is held (ensure's FOR UPDATE on this row is a no-op), so the order stays user_credits first.
    PERFORM public.ensure_credit_period(p_user_id);
    SELECT used, purchased_used INTO v_old_used, v_old_pused
      FROM public.user_credits WHERE user_id = p_user_id;

    IF p_ref_id IS NOT NULL AND p_ref_id <> '' THEN
        v_searched := TRUE;
        SELECT t.id, -t.granted_delta, -t.purchased_delta, t.created_at
          INTO v_debit_id, v_spent_granted, v_spent_purch, v_debit_at
          FROM public.credit_transactions t
         WHERE t.user_id = p_user_id
           AND t.ref_id  = p_ref_id
           AND t.delta   = -p_amount
           -- A clawback is not a spend. Both carry a negative delta AND a ref_id, so without
           -- this they are pairable debits: a refund could "reverse" a subscription or pack
           -- revocation and hand back credits that were deliberately taken away.
           AND t.reason NOT IN ('pack_revoked', 'tier_revoked')
           AND NOT EXISTS (
                 SELECT 1 FROM public.credit_transactions r
                  WHERE r.reverses_id = t.id
               )
         ORDER BY t.id DESC
         LIMIT 1;

        IF FOUND AND (COALESCE(v_spent_granted, 0) <> 0 OR COALESCE(v_spent_purch, 0) <> 0) THEN
            v_have_split := TRUE;
        END IF;
    END IF;

    -- 200 (IAP audit F15): a charge that an Apple-refunded allocation already paid for. Its period
    -- was clawed back AFTER this debit (revoked_ledger_id >= the debit's id) while the debit was
    -- charged in it (after the period's own plan_period row, applied_ledger_id — ledger order, so
    -- no race between transaction start times; periods started before 200 fall back to
    -- applied_at), and the clawback wrote that spend off (revoked_cover).
    -- Paid back now, it came out of the calendar floor — a second payback, or, once the keyed
    -- clawback had started the next period, a false 'owed' alert. The covered part moves to the
    -- period's revoked_remaining instead (a reversal gives it back); the rest is refunded as before.
    -- Lock order: user_credits (above), then the period row, as in ensure_credit_period.
    IF v_have_split AND COALESCE(v_spent_granted, 0) > 0 THEN
        SELECT p.id, p.revoked_cover INTO v_cover_id, v_cover
          FROM public.subscription_credit_periods p
         WHERE p.user_id = p_user_id
           AND p.revoked_at IS NOT NULL
           AND p.revoked_cover > 0
           AND p.revoked_ledger_id >= v_debit_id
           AND (CASE WHEN p.applied_ledger_id IS NOT NULL THEN p.applied_ledger_id < v_debit_id
                     ELSE p.applied_at <= v_debit_at END)
         ORDER BY p.revoked_ledger_id, p.id
         LIMIT 1
           FOR UPDATE;
        IF FOUND THEN
            v_absorb := LEAST(v_spent_granted, v_cover);
            UPDATE public.subscription_credit_periods
               SET revoked_cover     = revoked_cover - v_absorb,
                   revoked_remaining = COALESCE(revoked_remaining, 0) + v_absorb
             WHERE id = v_cover_id;
            v_spent_granted := v_spent_granted - v_absorb;
        END IF;
    END IF;

    IF v_have_split THEN
        -- Exact reversal, each side capped BOTH by what the paired spend took from that pool
        -- and by what the pool currently shows as spent.
        v_back_purch   := LEAST(GREATEST(v_spent_purch, 0), p_amount, v_old_pused);
        v_back_granted := LEAST(GREATEST(v_spent_granted, 0), p_amount - v_back_purch,
                                v_old_used);
    ELSIF v_debit_id IS NOT NULL OR NOT v_searched THEN
        -- Either a debit was found whose split is unknown (a pre-117 row), or there was no
        -- ref_id to search by at all. Both are genuinely "unknown split": granted-first,
        -- overflowing to purchased only if granted cannot absorb it. The non-farmable
        -- direction, and the one that cannot silently swallow a legitimate refund.
        v_back_granted := LEAST(p_amount, v_old_used);
        v_back_purch   := LEAST(p_amount - v_back_granted, v_old_pused);
    ELSE
        -- 139's fix: we DID search on a ref_id and found no UN-REVERSED debit, so paying from
        -- the user's current `used` would MINT credits. Refund nothing.
        --
        -- 142 adds the half 139 could not express: WHY there was no match. Re-run the same
        -- lookup without the reverses_id anti-join. If a debit turns up, this is a replayed
        -- refund of a charge already given back — benign, and the caller must not page anyone.
        -- If nothing turns up, the ref_id or the amount does not match any charge and the user
        -- is owed credits nobody will notice they are owed.
        SELECT t.id INTO v_reversed_id
          FROM public.credit_transactions t
         WHERE t.user_id = p_user_id
           AND t.ref_id  = p_ref_id
           AND t.delta   = -p_amount
           AND t.reason NOT IN ('pack_revoked', 'tier_revoked')
         ORDER BY t.id DESC
         LIMIT 1;

        IF v_reversed_id IS NOT NULL THEN
            v_outcome := 'already_refunded';
            -- 200: what the earlier refund settled — the credits it moved plus what a clawback
            -- covered (credit_transactions.covered). Less than the charge (a partial refund, or a
            -- partly covered one whose rest was capped) and the replay says so (`short`), so a
            -- retried lost reply never reads as settled while the rest is still owed.
            SELECT COALESCE(SUM(r.delta), 0) + COALESCE(SUM(r.covered), 0) INTO v_settled
              FROM public.credit_transactions r
             WHERE r.reverses_id = v_reversed_id;
            v_short := GREATEST(p_amount - v_settled, 0);
        ELSE
            v_outcome := 'no_matching_debit';
            -- Kept from 139. Redundant now that the outcome reaches the application, but free,
            -- and the only signal visible when reading Postgres logs directly.
            RAISE WARNING 'refund_credits: no un-reversed debit for user=% ref_id=% amount=% '
                          '(the refund ref_id or amount does not match its charge) '
                          '— refunding nothing',
                          p_user_id, p_ref_id, p_amount;
        END IF;
    END IF;

    IF v_back_granted + v_back_purch = 0 THEN
        -- 200 (IAP audit F15): the clawback covered the charge, so nothing moves. Wholly covered,
        -- nothing is owed (covered_by_clawback). Partly covered with the rest capped to zero, the
        -- rest is owed (capped_to_zero; `covered` is the absorbed part, so p_amount - covered is
        -- owed). Either way a 0/0/0 row
        -- pairs the debit (reverses_id), so a replay answers already_refunded and can never absorb
        -- the cover twice.
        IF v_absorb > 0 THEN
            IF v_spent_granted + GREATEST(COALESCE(v_spent_purch, 0), 0) > 0 THEN
                v_outcome := 'capped_to_zero';
                RAISE WARNING 'refund_credits: matched debit % for user=% ref_id=%: a clawback '
                              'covered % of the % credits and the pools could absorb none of '
                              'the rest (used=%, purchased_used=%) — refunding nothing more',
                              v_debit_id, p_user_id, p_ref_id, v_absorb, p_amount, v_old_used,
                              v_old_pused;
            ELSE
                v_outcome := 'covered_by_clawback';
            END IF;
            SELECT spendable INTO v_spendable
              FROM public.user_credits WHERE user_id = p_user_id;
            INSERT INTO public.credit_transactions
                (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after,
                 reverses_id, covered)
            VALUES
                (p_user_id, 0, 0, 0, p_reason, p_ref_id, v_spendable, v_debit_id, v_absorb);
            RETURN jsonb_build_object(
                'outcome', v_outcome, 'refunded', 0, 'covered', v_absorb,
                'spendable', v_spendable);
        END IF;

        -- A MATCHED debit whose caps collapsed to zero is NOT a success. The reachable path is
        -- the month boundary: `ensure_credit_period` resets `used` to 0, so a report charged in
        -- month M and refunded in M+1 (the reconciliation sweep crosses that boundary on its
        -- own schedule) reads v_old_used = 0 and both LEAST() caps go to zero. The user was
        -- charged, is owed, and `research_reports.is_refunded` is already burned.
        --
        -- Labelling that 'refunded' would hand the caller a success for the exact silent-money
        -- case this migration exists to surface. `v_debit_id IS NOT NULL` is already known here,
        -- so it costs nothing to say so.
        --
        -- Deliberately NOT applied when `NOT v_searched` (no ref_id to search by): there is no
        -- debit to point at, so "owed" is unprovable and claiming it would be a false alarm.
        IF v_outcome = 'refunded' AND v_debit_id IS NOT NULL THEN
            v_outcome := 'capped_to_zero';
            RAISE WARNING 'refund_credits: matched debit % for user=% ref_id=% but the pools '
                          'could absorb none of the % credits (used=%, purchased_used=%) '
                          '— refunding nothing',
                          v_debit_id, p_user_id, p_ref_id, p_amount, v_old_used, v_old_pused;
        END IF;

        SELECT spendable INTO v_spendable
          FROM public.user_credits WHERE user_id = p_user_id;
        -- `refunded` with 0 survives only for the genuinely-nothing-to-give-back case, exactly
        -- as revoke_purchased_credits reports `reclaimed: 0`.
        RETURN jsonb_build_object(
            'outcome', v_outcome, 'refunded', 0, 'spendable', v_spendable)
            || CASE WHEN v_short > 0 THEN jsonb_build_object('short', v_short)
                    ELSE '{}'::jsonb END;
    END IF;

    UPDATE public.user_credits
       SET used           = used - v_back_granted,
           purchased_used = purchased_used - v_back_purch,
           updated_at     = NOW()
     WHERE user_id = p_user_id
    RETURNING spendable INTO v_spendable;

    INSERT INTO public.credit_transactions
        (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after,
         reverses_id, covered)
    VALUES
        (p_user_id, v_back_granted + v_back_purch, v_back_granted, v_back_purch,
         p_reason, p_ref_id, v_spendable, v_debit_id, v_absorb);

    -- 'covered' only when a clawback absorbed part of it (200), so every other reply keeps 142's
    -- shape.
    RETURN jsonb_build_object(
        'outcome', 'refunded',
        'refunded', v_back_granted + v_back_purch,
        'spendable', v_spendable)
        || CASE WHEN v_absorb > 0 THEN jsonb_build_object('covered', v_absorb)
                ELSE '{}'::jsonb END;
END;
$$;


--
-- Name: FUNCTION refund_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.refund_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text) IS 'Reverses the RECORDED split of a spend. Returns JSONB {outcome, refunded, spendable} as of migration 142 (was INTEGER spendable), plus `covered` when an Apple-refund clawback already paid for part of the charge (200). outcome: refunded | already_refunded | no_matching_debit | capped_to_zero | covered_by_clawback | guest | invalid | no_credits_row. TWO of those mean the user is OWED credits and credit_service.refund_ledgered logs them as a REFUND LEAK at ERROR: `no_matching_debit` (no debit matched this ref_id/amount) and `capped_to_zero` (the debit matched but the pools absorbed none of it — a charge and refund that straddle a period boundary). Since 200 it runs ensure_credit_period first, as spend_credits does, so that boundary is seen whether or not anything rolled the period in between. `covered_by_clawback` (200): the charge was made in a subscription period Apple refunded, and the clawback already wrote that spend off, so nothing is owed; the covered credits go to the period''s revoked_remaining and a 0/0/0 row pairs the debit. `already_refunded` is an idempotent replay and must NOT page. Excludes pack_revoked / tier_revoked rows from the debit match (139) so a report refund can never reverse an Apple clawback.';


--
-- Name: refund_user_credits(uuid, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.refund_user_credits(p_user_id uuid, p_amount integer) RETURNS integer
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    new_remaining INT;
BEGIN
    UPDATE public.user_credits
       SET used       = GREATEST(0, used - p_amount),
           updated_at = now()
     WHERE user_id   = p_user_id
    RETURNING (total - used) INTO new_remaining;

    RETURN new_remaining;
END;
$$;


--
-- Name: FUNCTION refund_user_credits(p_user_id uuid, p_amount integer); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.refund_user_credits(p_user_id uuid, p_amount integer) IS 'DEPRECATED (migration 118). Pool-blind, and writes no ledger row and no granted/purchased split, so a later refund cannot be reversed exactly. Use refund_credits. Unused by application code as of migration 118.';


--
-- Name: reinstate_paid_carry(uuid, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.reinstate_paid_carry(p_user_id uuid, p_original_transaction_id text, p_period_end timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST   CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_row    public.user_credits%ROWTYPE;
    v_p      public.subscription_credit_periods%ROWTYPE;
    v_u      public.subscription_credit_periods%ROWTYPE;
    v_x      INTEGER;
BEGIN
    IF p_user_id = _GUEST THEN
        RETURN jsonb_build_object('outcome', 'guest');
    END IF;

    SELECT * INTO v_row FROM public.user_credits WHERE user_id = p_user_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'no_balance');
    END IF;

    SELECT * INTO v_p FROM public.subscription_credit_periods
     WHERE original_transaction_id = p_original_transaction_id
       AND period_end = p_period_end
       AND user_id = p_user_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'no_period');
    END IF;

    SELECT * INTO v_u FROM public.subscription_credit_periods
     WHERE carried_from_period_id = v_p.id
       AND user_id = p_user_id
     ORDER BY id DESC
     LIMIT 1
       FOR UPDATE;
    IF NOT FOUND OR v_u.carry_revoked_at IS NULL THEN
        RETURN jsonb_build_object('outcome', 'nothing_to_reinstate');
    END IF;

    -- Under the balance lock: a refund of that period that Apple signed AFTER the reversal (it
    -- refunded it again) keeps the carry clawed back, whatever the caller decided.
    IF EXISTS (SELECT 1 FROM public.subscription_transactions t
                WHERE t.original_transaction_id = p_original_transaction_id
                  AND t.period_end = p_period_end
                  AND t.revoked_signed_at IS NOT NULL
                  AND (t.reversed_signed_at IS NULL OR t.reversed_signed_at < t.revoked_signed_at)) THEN
        RETURN jsonb_build_object('outcome', 'still_refunded');
    END IF;

    v_x := COALESCE(v_u.carry_revoked, 0);
    IF v_row.paid_period_id IS NOT DISTINCT FROM v_u.id THEN
        IF v_x > 0 THEN
            UPDATE public.user_credits
               SET total      = total + v_x,
                   updated_at = NOW()
             WHERE user_id = p_user_id;
            INSERT INTO public.credit_transactions
                (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
            VALUES (p_user_id, v_x, v_x, 0, 'plan_reinstated',
                    p_original_transaction_id, v_row.total + v_x - v_row.used);
        END IF;
        UPDATE public.subscription_credit_periods
           SET carry_reinstated_at = now(),
               carry_revoked_at    = NULL
         WHERE id = v_u.id AND carry_revoked_at IS NOT NULL;
        RETURN jsonb_build_object('outcome', 'carry_reinstated', 'carry', v_x);
    ELSIF v_u.revoked_at IS NOT NULL THEN
        UPDATE public.subscription_credit_periods
           SET revoked_remaining   = COALESCE(revoked_remaining, 0) + v_x,
               carry_reinstated_at = now(),
               carry_revoked_at    = NULL
         WHERE id = v_u.id AND carry_revoked_at IS NOT NULL;
        RETURN jsonb_build_object('outcome', 'carry_reinstated_to_revoked', 'carry', v_x);
    END IF;

    -- The upgrade period has ended: the carry would have expired with it.
    UPDATE public.subscription_credit_periods
       SET carry_reinstated_at = now(),
           carry_revoked_at    = NULL
     WHERE id = v_u.id AND carry_revoked_at IS NOT NULL;
    RETURN jsonb_build_object('outcome', 'carry_expired');
END;
$$;


--
-- Name: FUNCTION reinstate_paid_carry(p_user_id uuid, p_original_transaction_id text, p_period_end timestamp with time zone); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.reinstate_paid_carry(p_user_id uuid, p_original_transaction_id text, p_period_end timestamp with time zone) IS 'REFUND_REVERSED of the period an upgrade carried leftovers from (198): gives back the carry revoke_paid_period took, once per clawback — to the balance while the upgrade is in force, to its revoked_remaining while it is clawed back; nothing after it ended — and clears carry_revoked_at, so a later refund takes it again. Re-checks subscription_transactions under the balance lock (a refund signed after the reversal keeps it clawed: ''still_refunded''). Never touches the purchased pool. service_role only.';


--
-- Name: release_chat_turn(uuid, date); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.release_chat_turn(p_user_id uuid, p_day date) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_count INTEGER;
BEGIN
    UPDATE chat_usage_budget
       SET turn_count = GREATEST(0, turn_count - 1),
           updated_at = NOW()
     WHERE user_id = p_user_id
       AND budget_day = p_day
    RETURNING turn_count INTO v_count;

    -- No row (never claimed today) => nothing to release.
    RETURN COALESCE(v_count, 0);
END;
$$;


--
-- Name: release_guest_report(uuid, date); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.release_guest_report(p_bucket_key uuid, p_period date) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_count INTEGER;
BEGIN
    UPDATE guest_report_budget
       SET report_count = GREATEST(0, report_count - 1),
           updated_at = NOW()
     WHERE bucket_key = p_bucket_key
       AND period_month = p_period
    RETURNING report_count INTO v_count;

    -- No row (never claimed this month) => nothing to release.
    RETURN COALESCE(v_count, 0);
END;
$$;


--
-- Name: renew_sentiment_backfill(text, uuid, integer, date, date); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.renew_sentiment_backfill(p_scope text, p_token uuid, p_lease_seconds integer, p_covered_from date, p_covered_to date) RETURNS boolean
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    UPDATE public.news_sentiment_backfill
       SET lease_until  = now() + make_interval(secs => GREATEST(COALESCE(p_lease_seconds, 300), 60)),
           covered_from = COALESCE(p_covered_from, covered_from),
           covered_to   = COALESCE(p_covered_to, covered_to),
           updated_at   = now()
     WHERE scope = p_scope
       AND claim_token = p_token
       AND status = 'running';
    RETURN FOUND;
END;
$$;


--
-- Name: FUNCTION renew_sentiment_backfill(p_scope text, p_token uuid, p_lease_seconds integer, p_covered_from date, p_covered_to date); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.renew_sentiment_backfill(p_scope text, p_token uuid, p_lease_seconds integer, p_covered_from date, p_covered_to date) IS 'Extends the lease and records the covered range — only for the holder of p_token. false = the claim was lost; the worker must stop.';


--
-- Name: revoke_all_refresh_sessions(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.revoke_all_refresh_sessions(p_user_id uuid) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_stamp    timestamptz;
    v_families integer;
BEGIN
    IF p_user_id IS NULL THEN
        RAISE EXCEPTION 'revoke_all_refresh_sessions: p_user_id is NULL';
    END IF;

    PERFORM public._lock_refresh_sessions(p_user_id);

    -- The NEXT whole second, read AFTER the lock (review 2026-11-26). Every eviction check floors
    -- the stamp to whole seconds because `iat` has none, so a stamp inside second S spared every
    -- token minted earlier in S — e.g. a thief refreshing once a second kept an access token for
    -- up to 60 minutes. Rounding UP evicts all of S. Nothing legitimate is minted in S: this call
    -- hands the caller no tokens. `clock_timestamp()`, not `now()`: `now()` is the transaction
    -- start, which can precede a rotation that committed while this call waited for the lock.
    v_stamp := date_trunc('second', clock_timestamp()) + interval '1 second';

    -- The stamp is what evicts: every token minted before it is refused on refresh and on
    -- every route that reads the users row — legacy tokens with no session row included.
    UPDATE public.users SET sessions_revoked_at = v_stamp WHERE id = p_user_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'account_missing');
    END IF;

    -- The session rows are revoked too, so they read as ended rather than merely stale.
    UPDATE public.auth_refresh_families
       SET revoked_at = v_stamp, revoke_reason = 'signout_all'
     WHERE user_id = p_user_id AND revoked_at IS NULL;
    GET DIAGNOSTICS v_families = ROW_COUNT;

    PERFORM public._prune_refresh_sessions(p_user_id);

    RETURN jsonb_build_object(
        'status', 'revoked', 'families', v_families,
        'sessions_revoked_at', to_char(v_stamp AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"')
    );
END;
$$;


--
-- Name: revoke_paid_period(uuid, text, text, text, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.revoke_paid_period(p_user_id uuid, p_environment text, p_transaction_id text, p_original_transaction_id text, p_period_end timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST     CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_row      public.user_credits%ROWTYPE;
    v_t        public.subscription_transactions%ROWTYPE;
    v_p        public.subscription_credit_periods%ROWTYPE;
    v_u        public.subscription_credit_periods%ROWTYPE;
    v_x        INTEGER;
    v_after    BIGINT;
    v_now_et   TIMESTAMP;
BEGIN
    IF p_user_id = _GUEST THEN
        RETURN jsonb_build_object('outcome', 'guest');
    END IF;

    SELECT * INTO v_row FROM public.user_credits WHERE user_id = p_user_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'no_balance');
    END IF;

    -- Re-checked UNDER the balance lock: a REFUND_REVERSED recorded since the caller decided
    -- (record_subscription_transaction takes the same lock first) keeps the credits.
    SELECT * INTO v_t FROM public.subscription_transactions
     WHERE environment = p_environment AND transaction_id = p_transaction_id;
    IF NOT FOUND THEN
        RAISE WARNING 'revoke_paid_period: %/% is not in subscription_transactions; nothing clawed back',
            p_environment, p_transaction_id;
        RETURN jsonb_build_object('outcome', 'not_recorded');
    END IF;
    IF NOT (v_t.revoked_signed_at IS NOT NULL
            AND (v_t.reversed_signed_at IS NULL OR v_t.reversed_signed_at < v_t.revoked_signed_at)) THEN
        RETURN jsonb_build_object('outcome', 'reversed');
    END IF;

    SELECT * INTO v_p FROM public.subscription_credit_periods
     WHERE original_transaction_id = p_original_transaction_id
       AND period_end = p_period_end
       FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'no_period');
    END IF;
    IF v_p.user_id <> p_user_id THEN
        RAISE WARNING 'revoke_paid_period: period %/% belongs to user %, not %; nothing clawed back',
            p_original_transaction_id, p_period_end, v_p.user_id, p_user_id;
        RETURN jsonb_build_object('outcome', 'other_owner');
    END IF;

    -- The refunded period IS the one in force: ask ensure_credit_period's REFUND branch for it
    -- (196's arithmetic, in one place), then let it start the next period.
    IF v_row.paid_period_id IS NOT DISTINCT FROM v_p.id THEN
        UPDATE public.subscription_credit_periods
           SET revoke_requested_at = COALESCE(revoke_requested_at, now())
         WHERE id = v_p.id;
        PERFORM public.ensure_credit_period(p_user_id);
        PERFORM public.ensure_credit_period(p_user_id);
        SELECT paid_period_id INTO v_after FROM public.user_credits WHERE user_id = p_user_id;
        IF v_after IS NOT DISTINCT FROM v_p.id THEN
            RAISE WARNING 'revoke_paid_period: period %/% of user % is still in force after the clawback',
                p_original_transaction_id, p_period_end, p_user_id;
            RETURN jsonb_build_object('outcome', 'still_in_force');
        END IF;
        RETURN jsonb_build_object('outcome', 'clawed_back');
    END IF;

    IF v_p.revoked_at IS NOT NULL THEN
        RETURN jsonb_build_object('outcome', 'already_revoked');
    END IF;

    -- Not in force. The period an upgrade CARRIED leftovers from: take the carry back — once per
    -- refund. carry_revoked_at is set while the carry is clawed back and cleared when a reversal
    -- gives it back, so Apple refunding the period AGAIN after a reversal takes it again (review of
    -- the fix pass, 2026-10-15; a duplicate of an already-reversed refund never gets here — D4).
    SELECT * INTO v_u FROM public.subscription_credit_periods
     WHERE carried_from_period_id = v_p.id
       AND user_id = p_user_id
     ORDER BY id DESC
     LIMIT 1
       FOR UPDATE;
    IF FOUND AND v_u.carry_revoked_at IS NULL THEN
        v_now_et := (now() AT TIME ZONE 'America/New_York');
        IF v_row.paid_period_id IS NOT DISTINCT FROM v_u.id THEN
            -- The upgrade is in force: from the balance (never below what was spent).
            v_x := LEAST(v_u.carried, GREATEST(v_row.total - v_row.used, 0));
            IF v_x > 0 THEN
                UPDATE public.user_credits
                   SET total      = total - v_x,
                       updated_at = NOW()
                 WHERE user_id = p_user_id;
                INSERT INTO public.credit_transactions
                    (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
                VALUES (p_user_id, -v_x, -v_x, 0, 'tier_revoked',
                        to_char(v_now_et, 'YYYY-MM'), v_row.total - v_x - v_row.used);
            END IF;
            UPDATE public.subscription_credit_periods
               SET carry_revoked = v_x, carry_revoked_at = now()
             WHERE id = v_u.id AND carry_revoked_at IS NULL;
            RETURN jsonb_build_object('outcome', 'carry_clawed_back', 'carry', v_x);
        ELSIF v_u.revoked_at IS NOT NULL THEN
            -- The upgrade was itself clawed back: take the carry out of what a reversal of that
            -- refund would give back.
            v_x := LEAST(v_u.carried, COALESCE(v_u.revoked_remaining, 0));
            UPDATE public.subscription_credit_periods
               SET revoked_remaining = COALESCE(revoked_remaining, 0) - v_x,
                   carry_revoked     = v_x,
                   carry_revoked_at  = now()
             WHERE id = v_u.id AND carry_revoked_at IS NULL;
            RETURN jsonb_build_object('outcome', 'carry_clawed_back_from_revoked', 'carry', v_x);
        END IF;
        -- The upgrade period has ended: the carry expired with it.
    END IF;

    RETURN jsonb_build_object('outcome', 'not_in_force');
END;
$$;


--
-- Name: FUNCTION revoke_paid_period(p_user_id uuid, p_environment text, p_transaction_id text, p_original_transaction_id text, p_period_end timestamp with time zone); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.revoke_paid_period(p_user_id uuid, p_environment text, p_transaction_id text, p_original_transaction_id text, p_period_end timestamp with time zone) IS 'Keyed clawback (198): the refund of Apple transaction (environment, transaction_id), whose period is (original_transaction_id, period_end). Under the user_credits lock it re-checks that subscription_transactions still holds the refund (else ''reversed''). If that period is in force it sets revoke_requested_at and runs ensure_credit_period twice (196''s clawback, then the next period); if an upgrade carried leftovers from it, the carry is taken back once per refund (from the balance, or from the clawed-back upgrade''s revoked_remaining; a reinstatement clears carry_revoked_at). Never touches subscriptions, the tier or the purchased pool. Returns {outcome}. service_role only.';


--
-- Name: revoke_purchased_credits(text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.revoke_purchased_credits(p_transaction_id text, p_environment text DEFAULT 'Production'::text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_env         TEXT;
    v_row         public.credit_purchases%ROWTYPE;
    v_credits_row public.user_credits%ROWTYPE;
    v_new_total   INTEGER;
    v_delta       INTEGER;
    v_writeoff    INTEGER;
    v_spendable   INTEGER;
BEGIN
    IF p_transaction_id IS NULL OR p_transaction_id = '' THEN
        RETURN jsonb_build_object('outcome', 'invalid', 'reason', 'missing_transaction_id');
    END IF;

    v_env := COALESCE(NULLIF(p_environment, ''), 'Production');

    SELECT * INTO v_row FROM public.credit_purchases
     WHERE environment = v_env AND transaction_id = p_transaction_id
     FOR UPDATE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'unknown');
    END IF;

    IF v_row.revoked_at IS NOT NULL THEN
        SELECT spendable INTO v_spendable
          FROM public.user_credits WHERE user_id = v_row.user_id;
        RETURN jsonb_build_object(
            'outcome',   'already_revoked',
            'spendable', COALESCE(v_spendable, 0)
        );
    END IF;

    UPDATE public.credit_purchases
       SET revoked_at = NOW()
     WHERE id = v_row.id;

    SELECT * INTO v_credits_row FROM public.user_credits
     WHERE user_id = v_row.user_id FOR UPDATE;

    IF NOT FOUND THEN
        RETURN jsonb_build_object('outcome', 'revoked', 'spendable', 0, 'reclaimed', 0);
    END IF;

    v_new_total := GREATEST(v_credits_row.purchased_used,
                            v_credits_row.purchased_total - v_row.credits);
    v_delta     := v_new_total - v_credits_row.purchased_total;   -- <= 0

    -- How far the floor lifted the total: the portion of this pack already spent. Clamped to
    -- [0, purchased_used] so a corrupt row (credits > purchased_total) cannot drive either
    -- column negative and trip a CHECK.
    v_writeoff := LEAST(
        GREATEST(v_new_total - (v_credits_row.purchased_total - v_row.credits), 0),
        v_credits_row.purchased_used
    );

    IF v_delta = 0 AND v_writeoff = 0 THEN
        RETURN jsonb_build_object(
            'outcome',   'revoked',
            'spendable', v_credits_row.spendable,
            'reclaimed', 0
        );
    END IF;

    UPDATE public.user_credits
       SET purchased_total = v_new_total - v_writeoff,
           purchased_used  = purchased_used - v_writeoff,
           updated_at      = NOW()
     WHERE user_id = v_row.user_id
    RETURNING spendable INTO v_spendable;

    -- Ledger the change in SPENDABLE (v_delta). The write-off moves total and used by the
    -- same amount, so it contributes nothing to the balance and must not be double-counted.
    IF v_delta <> 0 THEN
        INSERT INTO public.credit_transactions
            (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
        VALUES
            (v_row.user_id, v_delta, 0, v_delta, 'pack_revoked', p_transaction_id, v_spendable);
    END IF;

    RETURN jsonb_build_object(
        'outcome',   'revoked',
        'spendable', v_spendable,
        'reclaimed', -v_delta
    );
END;
$$;


--
-- Name: revoke_refresh_family(uuid, uuid, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.revoke_refresh_family(p_user_id uuid, p_family_id uuid, p_reason text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_fam public.auth_refresh_families%ROWTYPE;
BEGIN
    IF p_user_id IS NULL OR p_family_id IS NULL OR p_reason IS NULL THEN
        RAISE EXCEPTION 'revoke_refresh_family: a required argument is NULL';
    END IF;
    IF p_reason NOT IN ('logout', 'reuse') THEN
        RAISE EXCEPTION 'revoke_refresh_family: unknown reason %', p_reason;
    END IF;

    PERFORM public._lock_refresh_sessions(p_user_id);

    -- Scoped to the caller: another account's session id reads as unknown, never as revoked.
    SELECT * INTO v_fam FROM public.auth_refresh_families f
     WHERE f.family_id = p_family_id AND f.user_id = p_user_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'unknown');
    END IF;
    IF v_fam.revoked_at IS NOT NULL THEN
        RETURN jsonb_build_object('status', 'already_revoked', 'reason', v_fam.revoke_reason);
    END IF;

    UPDATE public.auth_refresh_families
       SET revoked_at = now(), revoke_reason = p_reason
     WHERE family_id = p_family_id;
    RETURN jsonb_build_object('status', 'revoked');
END;
$$;


--
-- Name: revoke_tier_credits(uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.revoke_tier_credits(p_user_id uuid) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST        CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_free        INTEGER;
    v_row         public.user_credits%ROWTYPE;
    v_cur         public.subscription_credit_periods%ROWTYPE;
    v_cur_sub     public.subscriptions%ROWTYPE;
    v_has_cur_sub BOOLEAN := FALSE;
    v_floor       INTEGER;
    v_writeoff    INTEGER;
    v_delta       INTEGER;
    v_now_et      TIMESTAMP;
    v_next_reset  TIMESTAMPTZ;
BEGIN
    IF p_user_id = _GUEST THEN
        RETURN 0;
    END IF;

    SELECT monthly_credits INTO v_free FROM public.plan_credits WHERE tier = 'free';
    IF v_free IS NULL THEN
        v_free := 0;
    END IF;

    SELECT * INTO v_row FROM public.user_credits WHERE user_id = p_user_id FOR UPDATE;
    IF NOT FOUND THEN
        RETURN 0;
    END IF;

    v_now_et     := (now() AT TIME ZONE 'America/New_York');
    v_next_reset := (date_trunc('month', v_now_et) + INTERVAL '1 month')
                        AT TIME ZONE 'America/New_York';

    -- 196: in paid mode, claw back only when the refunded transaction IS the period in force.
    -- ensure_credit_period (run first by iap_service) has normally done it already and left
    -- paid mode; reaching here still in paid mode means the refund was for another period.
    -- 198: the period's OWN lineage row decides (an account can hold several rows).
    IF v_row.paid_period_id IS NOT NULL THEN
        SELECT * INTO v_cur FROM public.subscription_credit_periods WHERE id = v_row.paid_period_id;
        SELECT * INTO v_cur_sub
          FROM public.subscriptions
         WHERE user_id = p_user_id
           AND original_transaction_id = v_cur.original_transaction_id;
        v_has_cur_sub := FOUND;
        IF NOT COALESCE(v_has_cur_sub
                        AND v_cur_sub.status = 'revoked'
                        AND v_cur_sub.original_transaction_id = v_cur.original_transaction_id
                        AND v_cur_sub.current_period_end = v_cur.period_end, FALSE) THEN
            RAISE WARNING 'revoke_tier_credits: user % - the refunded transaction is not the paid period in force (%/%); nothing clawed back',
                p_user_id, v_cur.original_transaction_id, v_cur.period_end;
            RETURN (v_row.total - v_row.used);
        END IF;
        UPDATE public.subscription_credit_periods
           SET revoked_at        = now(),
               revoked_remaining = GREATEST(v_row.total - v_row.used, 0)
         WHERE id = v_cur.id
           AND revoked_at IS NULL;
    END IF;

    v_floor := GREATEST(v_free, v_row.used);

    -- Write off the spend that the refunded subscription paid for, exactly as section 5 does
    -- for a charged-back pack. Flooring `total` at `used` and leaving `used` alone left a
    -- high-water mark that survives into the NEXT subscription: `grant_tier_upgrade` would
    -- raise `total` to the new allocation but `used` still carried the old tier's spending,
    -- so `remaining` stayed 0 and the paid re-subscribe delivered nothing usable.
    -- `remaining` is unchanged by the write-off (both columns move together).
    v_writeoff := GREATEST(v_row.used - v_free, 0);

    -- Idempotent: a replayed REFUND finds total already at the floor. `tier_alloc` is still
    -- written, because the first delivery may have landed before this migration. 196: a
    -- refund also ends paid mode, so the pool follows the ET calendar from now on.
    IF v_row.total <= v_floor AND v_writeoff = 0 THEN
        UPDATE public.user_credits
           SET tier_alloc     = LEAST(v_row.tier_alloc, v_free),
               resets_at      = CASE WHEN v_row.paid_period_id IS NULL THEN resets_at
                                     ELSE v_next_reset END,
               paid_period_id = NULL,
               updated_at     = NOW()
         WHERE user_id = p_user_id;
        RETURN (v_row.total - v_row.used);
    END IF;

    v_delta := v_floor - v_row.total;          -- <= 0, the change in `remaining`

    UPDATE public.user_credits
       SET total          = v_floor - v_writeoff,
           used           = used - v_writeoff,
           tier_alloc     = LEAST(v_row.tier_alloc, v_free),
           resets_at      = CASE WHEN v_row.paid_period_id IS NULL THEN resets_at
                                 ELSE v_next_reset END,
           paid_period_id = NULL,
           updated_at     = NOW()
     WHERE user_id = p_user_id;

    IF v_delta <> 0 THEN
        INSERT INTO public.credit_transactions
            (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
        VALUES (p_user_id, v_delta, v_delta, 0, 'tier_revoked',
                to_char(v_now_et, 'YYYY-MM'), v_floor - v_row.used);
    END IF;

    RETURN (v_floor - v_row.used);
END;
$$;


--
-- Name: FUNCTION revoke_tier_credits(p_user_id uuid); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.revoke_tier_credits(p_user_id uuid) IS 'Apple REFUND/REVOKE of a subscription (legacy backstop; iap_service calls revoke_paid_period once 198 is applied): claws back the unspent granted pool to GREATEST(free allocation, used) and writes off the spend (139), then leaves paid mode (196). In paid mode it acts only when the in-force period''s own lineage row (198) is revoked under that period''s key; otherwise it logs a WARNING and changes nothing. Never touches the purchased pool. service_role only.';


--
-- Name: revoke_widget_holdings_grant(uuid, uuid, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.revoke_widget_holdings_grant(p_grant_id uuid, p_user_id uuid, p_reason text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_n integer;
BEGIN
    IF p_grant_id IS NULL OR p_user_id IS NULL OR p_reason IS NULL THEN
        RAISE EXCEPTION 'revoke_widget_holdings_grant: a required argument is NULL'
            USING ERRCODE = '22004';
    END IF;
    IF p_reason NOT IN ('app_revoked', 'widget_removed') THEN
        RAISE EXCEPTION 'revoke_widget_holdings_grant: unknown reason %', p_reason
            USING ERRCODE = '22023';
    END IF;

    UPDATE public.widget_holdings_grants g
       SET revoked_at = now(), revoke_reason = p_reason,
           push_token = NULL, push_environment = NULL, last_head_ticker = NULL
     WHERE g.grant_id = p_grant_id
       AND g.user_id = p_user_id
       AND g.revoked_at IS NULL;
    GET DIAGNOSTICS v_n = ROW_COUNT;

    RETURN jsonb_build_object(
        'status', CASE WHEN v_n > 0 THEN 'revoked' ELSE 'already_revoked_or_unknown' END
    );
END;
$$;


--
-- Name: rotate_refresh_token(uuid, uuid, bigint, bigint, boolean, uuid, uuid, timestamp with time zone, integer, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.rotate_refresh_token(p_user_id uuid, p_jti uuid, p_token_iat bigint, p_token_exp bigint, p_legacy boolean, p_new_jti uuid, p_new_family_id uuid, p_new_expires_at timestamp with time zone, p_grace_seconds integer, p_max_children integer) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
DECLARE
    v_now        timestamptz := now();
    v_pw         timestamptz;
    v_sr         timestamptz;
    v_stamp      timestamptz;
    v_tok        public.auth_refresh_tokens%ROWTYPE;
    v_fam        public.auth_refresh_families%ROWTYPE;
    v_age        double precision;
    v_auth_epoch bigint;
BEGIN
    IF p_user_id IS NULL OR p_jti IS NULL OR p_new_jti IS NULL OR p_token_iat IS NULL
       OR p_new_expires_at IS NULL THEN
        RAISE EXCEPTION 'rotate_refresh_token: a required argument is NULL';
    END IF;

    PERFORM public._lock_refresh_sessions(p_user_id);

    -- Re-checked HERE, under the lock, although the backend checks both before calling: a
    -- sign-out-all that commits between that check and this rotation must still win.
    SELECT u.password_changed_at, u.sessions_revoked_at INTO v_pw, v_sr
      FROM public.users u WHERE u.id = p_user_id;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('status', 'account_missing');
    END IF;
    v_stamp := GREATEST(v_pw, v_sr);   -- GREATEST ignores NULLs
    -- Whole seconds, as everywhere else: `iat` has no fraction, the stamp has microseconds.
    IF v_stamp IS NOT NULL AND to_timestamp(p_token_iat) < date_trunc('second', v_stamp) THEN
        RETURN jsonb_build_object('status', 'evicted');
    END IF;

    SELECT * INTO v_tok FROM public.auth_refresh_tokens t WHERE t.jti = p_jti;

    IF NOT FOUND THEN
        IF NOT COALESCE(p_legacy, false) THEN
            RETURN jsonb_build_object('status', 'unknown');
        END IF;
        -- First use of a pre-214 token: record it as already used, under a new session, and
        -- mint its successor there. A second use of the same legacy token then finds this row.
        IF p_new_family_id IS NULL OR p_token_exp IS NULL THEN
            RAISE EXCEPTION 'rotate_refresh_token: a legacy token needs p_new_family_id and p_token_exp';
        END IF;
        INSERT INTO public.auth_refresh_families (family_id, user_id, created_at, auth_time)
        VALUES (p_new_family_id, p_user_id, v_now, NULL);
        INSERT INTO public.auth_refresh_tokens
            (jti, family_id, user_id, parent_jti, issued_at, expires_at,
             revoked_at, replaced_by, child_count, legacy)
        VALUES
            (p_jti, p_new_family_id, p_user_id, NULL, to_timestamp(p_token_iat),
             to_timestamp(p_token_exp), v_now, p_new_jti, 1, true);
        INSERT INTO public.auth_refresh_tokens (jti, family_id, user_id, parent_jti, issued_at, expires_at)
        VALUES (p_new_jti, p_new_family_id, p_user_id, p_jti, v_now, p_new_expires_at);
        PERFORM public._prune_refresh_sessions(p_user_id);
        RETURN jsonb_build_object(
            'status', 'rotated', 'family_id', p_new_family_id, 'auth_time', NULL, 'legacy', true
        );
    END IF;

    IF v_tok.user_id <> p_user_id THEN
        RETURN jsonb_build_object('status', 'mismatch');
    END IF;

    SELECT * INTO v_fam FROM public.auth_refresh_families f WHERE f.family_id = v_tok.family_id;
    IF v_fam.revoked_at IS NOT NULL THEN
        RETURN jsonb_build_object(
            'status', 'revoked', 'reason', v_fam.revoke_reason, 'family_id', v_fam.family_id
        );
    END IF;

    IF v_tok.expires_at <= v_now THEN
        RETURN jsonb_build_object('status', 'expired', 'family_id', v_fam.family_id);
    END IF;

    v_auth_epoch := floor(EXTRACT(EPOCH FROM v_fam.auth_time))::bigint;

    IF v_tok.revoked_at IS NULL THEN
        UPDATE public.auth_refresh_tokens
           SET revoked_at = v_now, replaced_by = p_new_jti, child_count = child_count + 1
         WHERE jti = p_jti;
        INSERT INTO public.auth_refresh_tokens (jti, family_id, user_id, parent_jti, issued_at, expires_at)
        VALUES (p_new_jti, v_fam.family_id, p_user_id, p_jti, v_now, p_new_expires_at);
        PERFORM public._prune_refresh_sessions(p_user_id);
        RETURN jsonb_build_object(
            'status', 'rotated', 'family_id', v_fam.family_id, 'auth_time', v_auth_epoch
        );
    END IF;

    v_age := EXTRACT(EPOCH FROM (v_now - v_tok.revoked_at));
    IF v_age <= GREATEST(COALESCE(p_grace_seconds, 0), 0)
       AND v_tok.child_count < GREATEST(COALESCE(p_max_children, 1), 1) THEN
        UPDATE public.auth_refresh_tokens SET child_count = child_count + 1 WHERE jti = p_jti;
        INSERT INTO public.auth_refresh_tokens (jti, family_id, user_id, parent_jti, issued_at, expires_at)
        VALUES (p_new_jti, v_fam.family_id, p_user_id, p_jti, v_now, p_new_expires_at);
        RETURN jsonb_build_object(
            'status', 'grace', 'family_id', v_fam.family_id, 'auth_time', v_auth_epoch,
            'age_seconds', v_age, 'child_count', v_tok.child_count + 1
        );
    END IF;

    UPDATE public.auth_refresh_families
       SET revoked_at = v_now, revoke_reason = 'reuse'
     WHERE family_id = v_fam.family_id;
    RETURN jsonb_build_object(
        'status', 'reuse', 'family_id', v_fam.family_id, 'age_seconds', v_age,
        'child_count', v_tok.child_count
    );
END;
$$;


--
-- Name: search_all_chunks(public.vector, double precision, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.search_all_chunks(query_embedding public.vector, match_threshold double precision DEFAULT 0.7, match_count integer DEFAULT 10) RETURNS TABLE(source_type text, source_id uuid, source_label text, section_title text, chunk_text text, similarity double precision)
    LANGUAGE plpgsql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    RETURN QUERY
    (
        SELECT
            'book'::TEXT AS source_type,
            bc.book_id AS source_id,
            b.title || ' by ' || b.author AS source_label,
            bc.section_title,
            bc.chunk_text,
            (1 - (bc.embedding <=> query_embedding))::FLOAT AS similarity
        FROM book_chunks bc
        JOIN books b ON bc.book_id = b.id
        WHERE (1 - (bc.embedding <=> query_embedding)) > match_threshold
    )
    UNION ALL
    (
        SELECT
            'article'::TEXT,
            ac.article_id,
            'Article' AS source_label,
            ac.section_title,
            ac.chunk_text,
            (1 - (ac.embedding <=> query_embedding))::FLOAT
        FROM article_chunks ac
        WHERE (1 - (ac.embedding <=> query_embedding)) > match_threshold
    )
    UNION ALL
    (
        SELECT
            'filing'::TEXT,
            cfc.id,
            cfc.ticker || ' ' || cfc.filing_type || ' ' || cfc.fiscal_year::TEXT AS source_label,
            cfc.section_title,
            cfc.chunk_text,
            (1 - (cfc.embedding <=> query_embedding))::FLOAT
        FROM company_filing_chunks cfc
        WHERE (1 - (cfc.embedding <=> query_embedding)) > match_threshold
    )
    ORDER BY similarity DESC
    LIMIT match_count;
END;
$$;


--
-- Name: FUNCTION search_all_chunks(query_embedding public.vector, match_threshold double precision, match_count integer); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.search_all_chunks(query_embedding public.vector, match_threshold double precision, match_count integer) IS 'Cross-source RAG search across books, articles, and SEC filings.';


--
-- Name: search_article_chunks(public.vector, double precision, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.search_article_chunks(query_embedding public.vector, match_threshold double precision DEFAULT 0.7, match_count integer DEFAULT 5) RETURNS TABLE(id uuid, article_id uuid, section_title text, chunk_text text, similarity double precision)
    LANGUAGE plpgsql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    RETURN QUERY
    SELECT
        ac.id,
        ac.article_id,
        ac.section_title,
        ac.chunk_text,
        (1 - (ac.embedding <=> query_embedding))::FLOAT AS similarity
    FROM article_chunks ac
    WHERE (1 - (ac.embedding <=> query_embedding)) > match_threshold
    ORDER BY ac.embedding <=> query_embedding
    LIMIT match_count;
END;
$$;


--
-- Name: search_book_chunks(public.vector, double precision, integer, uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.search_book_chunks(query_embedding public.vector, match_threshold double precision DEFAULT 0.7, match_count integer DEFAULT 5, filter_book_id uuid DEFAULT NULL::uuid) RETURNS TABLE(id uuid, book_id uuid, book_title text, book_author text, chapter_number integer, section_title text, chunk_text text, similarity double precision)
    LANGUAGE plpgsql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    RETURN QUERY
    SELECT
        bc.id,
        bc.book_id,
        b.title AS book_title,
        b.author AS book_author,
        bc.chapter_number,
        bc.section_title,
        bc.chunk_text,
        (1 - (bc.embedding <=> query_embedding))::FLOAT AS similarity
    FROM book_chunks bc
    JOIN books b ON bc.book_id = b.id
    WHERE (1 - (bc.embedding <=> query_embedding)) > match_threshold
      AND (filter_book_id IS NULL OR bc.book_id = filter_book_id)
    ORDER BY bc.embedding <=> query_embedding
    LIMIT match_count;
END;
$$;


--
-- Name: FUNCTION search_book_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_book_id uuid); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.search_book_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_book_id uuid) IS 'Semantic search across book content. Returns top matches above similarity threshold.';


--
-- Name: search_filing_chunks(public.vector, double precision, integer, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.search_filing_chunks(query_embedding public.vector, match_threshold double precision DEFAULT 0.7, match_count integer DEFAULT 5, filter_ticker text DEFAULT NULL::text, filter_filing_type text DEFAULT NULL::text) RETURNS TABLE(id uuid, ticker text, filing_type text, fiscal_year integer, fiscal_quarter integer, section_title text, chunk_text text, similarity double precision)
    LANGUAGE plpgsql STABLE
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    RETURN QUERY
    SELECT
        cfc.id,
        cfc.ticker,
        cfc.filing_type,
        cfc.fiscal_year,
        cfc.fiscal_quarter,
        cfc.section_title,
        cfc.chunk_text,
        (1 - (cfc.embedding <=> query_embedding))::FLOAT AS similarity
    FROM company_filing_chunks cfc
    WHERE (1 - (cfc.embedding <=> query_embedding)) > match_threshold
      AND (filter_ticker IS NULL OR cfc.ticker = filter_ticker)
      AND (filter_filing_type IS NULL OR cfc.filing_type = filter_filing_type)
    ORDER BY cfc.embedding <=> query_embedding
    LIMIT match_count;
END;
$$;


--
-- Name: FUNCTION search_filing_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_ticker text, filter_filing_type text); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.search_filing_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_ticker text, filter_filing_type text) IS 'Semantic search across SEC filing chunks. Optionally filter by ticker and filing type.';


--
-- Name: set_active_portfolio(uuid, uuid); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.set_active_portfolio(p_user_id uuid, p_portfolio_id uuid) RETURNS boolean
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    v_owned BOOLEAN;
BEGIN
    -- Serialise on the USER, not on the target row. A row lock on `id = p_portfolio_id` is
    -- what an earlier draft used, and it does not serialise anything: two concurrent
    -- switches for the same user lock DIFFERENT rows, so both proceed. Worked interleaving,
    -- with the user's active row currently C:
    --
    --   T1 locks A, clears C, sets A = TRUE  (uncommitted)
    --   T2 locks B (no conflict), its clear blocks on T1's lock of C
    --   T1 commits; T2 re-checks C, now FALSE, so T2's clear matches NOTHING —
    --     A's new TRUE version postdates T2's clear snapshot
    --   T2 sets B = TRUE  →  duplicate key on idx_portfolios_one_active_per_user
    --
    -- And when the user has ZERO active rows — a state this schema explicitly expects and
    -- heals — neither clear touches anything, so there is no incidental lock contention to
    -- narrow the window at all and the collision window is the whole transaction.
    --
    -- An advisory lock keyed on the user is the only thing that covers both. It is
    -- transaction-scoped, so it releases on COMMIT/ROLLBACK with no unlock path to forget.
    PERFORM pg_advisory_xact_lock(hashtextextended(p_user_id::text, 0));

    SELECT TRUE INTO v_owned
      FROM public.portfolios
     WHERE user_id = p_user_id AND id = p_portfolio_id;

    IF NOT FOUND THEN
        RETURN FALSE;   -- not this user's portfolio (or gone) — caller answers 404
    END IF;

    -- TWO statements, deliberately. The obvious one-statement form
    --     UPDATE portfolios SET is_active = (id = p_portfolio_id) WHERE user_id = p_user_id
    -- transiently holds two TRUE rows for the same user while the executor walks them, and a
    -- plain unique INDEX is checked per row and cannot be deferred. That form therefore fails
    -- with a duplicate-key error whenever the new row happens to be visited before the old one
    -- is cleared — i.e. intermittently, depending on physical row order. Clear, then set.
    UPDATE public.portfolios
       SET is_active = FALSE, updated_at = NOW()
     WHERE user_id = p_user_id AND is_active AND id <> p_portfolio_id;

    -- `AND NOT is_active` keeps re-activating the current group a genuine no-op instead of a
    -- spurious updated_at bump.
    UPDATE public.portfolios
       SET is_active = TRUE, updated_at = NOW()
     WHERE user_id = p_user_id AND id = p_portfolio_id AND NOT is_active;

    RETURN TRUE;
END;
$$;


--
-- Name: spend_credits(uuid, integer, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.spend_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text) RETURNS integer
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_spendable       INTEGER;
    v_granted_taken   INTEGER;
    v_purchased_taken INTEGER;
BEGIN
    -- Guests are never metered (shared pool; never refilled). Return current spendable
    -- (non-NULL = "ok, not charged") without debiting.
    IF p_user_id = _GUEST THEN
        SELECT spendable INTO v_spendable
          FROM public.user_credits WHERE user_id = p_user_id;
        RETURN COALESCE(v_spendable, 0);
    END IF;

    -- Non-positive charge is a caller/sign bug — no-op (a negative amount would MINT credits
    -- via the predicate below). Return current spendable, no debit, no ledger row.
    IF p_amount IS NULL OR p_amount <= 0 THEN
        SELECT spendable INTO v_spendable
          FROM public.user_credits WHERE user_id = p_user_id;
        RETURN COALESCE(v_spendable, 0);
    END IF;

    -- Roll into the current month's tier allocation first (no-op mid-month). This takes
    -- SELECT ... FOR UPDATE on the single user_credits row and holds it for this whole
    -- transaction, so the charge below serializes with concurrent spends and grants.
    PERFORM public.ensure_credit_period(p_user_id);

    -- ⚠️ ONE STATEMENT, ON PURPOSE. Every right-hand side is evaluated against the PRE-UPDATE
    -- tuple, so the granted/purchased split is computed atomically with the guard that
    -- authorises it. `prev` captures the old values so RETURNING (which sees the NEW row) can
    -- report how much came from each pool.
    --
    -- Do NOT refactor this into "read the balance, decide the split, then update". That
    -- reintroduces exactly the race the WHERE clause exists to close: two concurrent spends
    -- would both read a sufficient balance and both debit, overdrawing the account. The guard
    -- is the entire atomicity story of the credit system (migration 101), and a read-then-write
    -- makes it decorative.
    --
    -- Do NOT simplify to "wholly granted OR wholly purchased" either — a user with 15 granted
    -- and 1000 purchased would be refused a 20-credit report they can clearly afford.
    --
    -- GREATEST(0, total - used) rather than (total - used): `used > total` is not forbidden by
    -- any CHECK, and a negative granted remainder would otherwise make LEAST() subtract from
    -- `used` — a silent credit mint.
    WITH prev AS (
        SELECT used AS old_used, purchased_used AS old_purchased_used
          FROM public.user_credits
         WHERE user_id = p_user_id
           FOR UPDATE
    )
    UPDATE public.user_credits u
       SET used           = u.used
                              + LEAST(p_amount, GREATEST(0, u.total - u.used)),
           purchased_used = u.purchased_used
                              + GREATEST(0, p_amount - GREATEST(0, u.total - u.used)),
           updated_at     = NOW()
      FROM prev
     WHERE u.user_id = p_user_id
       AND (u.total - u.used) + (u.purchased_total - u.purchased_used) >= p_amount
    RETURNING u.spendable,
              (u.used - prev.old_used),
              (u.purchased_used - prev.old_purchased_used)
      INTO v_spendable, v_granted_taken, v_purchased_taken;

    IF v_spendable IS NULL THEN
        RETURN NULL;  -- insufficient (caller → 402); nothing debited, no ledger row
    END IF;

    -- Ledger the spend in the SAME transaction (guaranteed, not best-effort). The split is
    -- what makes an exact refund possible later — see the header.
    INSERT INTO public.credit_transactions
        (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
    VALUES
        (p_user_id, -p_amount, -v_granted_taken, -v_purchased_taken,
         p_reason, p_ref_id, v_spendable);

    RETURN v_spendable;
END;
$$;


--
-- Name: start_refresh_family(uuid, uuid, uuid, timestamp with time zone, timestamp with time zone); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.start_refresh_family(p_user_id uuid, p_family_id uuid, p_jti uuid, p_expires_at timestamp with time zone, p_auth_time timestamp with time zone) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    IF p_user_id IS NULL OR p_family_id IS NULL OR p_jti IS NULL OR p_expires_at IS NULL THEN
        RAISE EXCEPTION 'start_refresh_family: a required argument is NULL';
    END IF;

    PERFORM public._lock_refresh_sessions(p_user_id);

    IF NOT EXISTS (SELECT 1 FROM public.users u WHERE u.id = p_user_id) THEN
        RETURN jsonb_build_object('status', 'account_missing');
    END IF;

    INSERT INTO public.auth_refresh_families (family_id, user_id, created_at, auth_time)
    VALUES (p_family_id, p_user_id, now(), p_auth_time);

    INSERT INTO public.auth_refresh_tokens (jti, family_id, user_id, parent_jti, issued_at, expires_at)
    VALUES (p_jti, p_family_id, p_user_id, NULL, now(), p_expires_at);

    PERFORM public._prune_refresh_sessions(p_user_id);

    RETURN jsonb_build_object('status', 'started', 'family_id', p_family_id);
END;
$$;


--
-- Name: subscriptions_keep_max_period_end(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.subscriptions_keep_max_period_end() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    -- GREATEST ignores NULLs, and keeps an 'infinity' (an unknown mark) for good. Never touches
    -- updated_at: iap_service fences its writes on it.
    IF TG_OP = 'UPDATE' AND NEW.original_transaction_id IS DISTINCT FROM OLD.original_transaction_id THEN
        -- Re-pointed to ANOTHER lineage (only code from before 198, or the new backend for up to
        -- 300 s after it lands, does that): the mark describes this lineage's periods, so it
        -- starts again from its own. NEW.max_period_end still holds OLD's when the writer did not
        -- set it, so it is not read (review #0, 2026-10-15).
        NEW.max_period_end := NEW.current_period_end;
    ELSIF TG_OP = 'UPDATE' THEN
        NEW.max_period_end := GREATEST(NEW.max_period_end, OLD.max_period_end,
                                       OLD.current_period_end, NEW.current_period_end);
    ELSE
        NEW.max_period_end := GREATEST(NEW.max_period_end, NEW.current_period_end);
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: sync_public_user_email(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.sync_public_user_email() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
BEGIN
    IF NEW.email IS NULL OR btrim(NEW.email) = '' THEN
        RETURN NEW;
    END IF;
    UPDATE public.users
       SET email = NEW.email,
           updated_at = now()
     WHERE id = NEW.id
       AND email IS DISTINCT FROM NEW.email;
    RETURN NEW;
EXCEPTION WHEN OTHERS THEN
    RAISE WARNING 'sync_public_user_email failed for user %: % (SQLSTATE %)',
        NEW.id, SQLERRM, SQLSTATE;
    RETURN NEW;
END;
$$;


--
-- Name: FUNCTION sync_public_user_email(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.sync_public_user_email() IS 'AFTER UPDATE OF email on auth.users: copies a changed, non-empty address into public.users.email (read by change-password, set-password and Profile). Fails open. Migration 212, audit CC-09.';


--
-- Name: touch_whale_snapshot_processed_at(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.touch_whale_snapshot_processed_at() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    NEW.processed_at = NOW();
    RETURN NEW;
END;
$$;


--
-- Name: update_updated_at_column(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.update_updated_at_column() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$;


--
-- Name: update_whale_followers_count(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.update_whale_followers_count() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        UPDATE whales SET followers_count = followers_count + 1
        WHERE id = NEW.whale_id;
        RETURN NEW;
    ELSIF TG_OP = 'DELETE' THEN
        UPDATE whales SET followers_count = followers_count - 1
        WHERE id = OLD.whale_id;
        RETURN OLD;
    END IF;
    RETURN NULL;
END;
$$;


--
-- Name: widget_holdings_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.widget_holdings_grants (
    grant_id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    key_hash text NOT NULL,
    sid uuid NOT NULL,
    minted_iat bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    last_used_at timestamp with time zone,
    revoked_at timestamp with time zone,
    revoke_reason text,
    superseded_by uuid,
    last_head_ticker text,
    push_token text,
    push_environment text,
    push_token_updated_at timestamp with time zone,
    push_last_sent_at timestamp with time zone,
    push_sent_day date,
    push_sent_count integer DEFAULT 0 NOT NULL,
    push_bad_since timestamp with time zone,
    push_last_error text,
    CONSTRAINT widget_holdings_grants_head_ticker_check CHECK (((last_head_ticker IS NULL) OR ((length(last_head_ticker) >= 1) AND (length(last_head_ticker) <= 32)))),
    CONSTRAINT widget_holdings_grants_key_hash_check CHECK ((key_hash ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT widget_holdings_grants_life_check CHECK (((expires_at > created_at) AND (expires_at <= (created_at + '31 days'::interval)))),
    CONSTRAINT widget_holdings_grants_minted_iat_check CHECK ((minted_iat > 0)),
    CONSTRAINT widget_holdings_grants_push_count_check CHECK ((push_sent_count >= 0)),
    CONSTRAINT widget_holdings_grants_push_environment_check CHECK (((push_environment IS NULL) OR (push_environment = ANY (ARRAY['sandbox'::text, 'production'::text])))),
    CONSTRAINT widget_holdings_grants_push_error_check CHECK (((push_last_error IS NULL) OR (length(push_last_error) <= 200))),
    CONSTRAINT widget_holdings_grants_push_pair_check CHECK (((push_token IS NULL) = (push_environment IS NULL))),
    CONSTRAINT widget_holdings_grants_push_token_check CHECK (((push_token IS NULL) OR ((push_token ~ '^[0-9a-f]+$'::text) AND ((length(push_token) >= 32) AND (length(push_token) <= 400)) AND ((length(push_token) % 2) = 0)))),
    CONSTRAINT widget_holdings_grants_revoke_reason_check CHECK (((revoke_reason IS NULL) OR (revoke_reason = ANY (ARRAY['logout'::text, 'reuse'::text, 'signout_all'::text, 'session_ended'::text, 'renewed'::text, 'cap'::text, 'app_revoked'::text, 'widget_removed'::text])))),
    CONSTRAINT widget_holdings_grants_revoked_pair_check CHECK (((revoked_at IS NULL) = (revoke_reason IS NULL)))
);


--
-- Name: TABLE widget_holdings_grants; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.widget_holdings_grants IS 'Per-device Home Screen widget Holdings credential (owner 2026-11-27, "Own key, 30-day life"): the SHA-256 of an opaque cwh1_ key, minted only inside a POST /auth/refresh rotation, sent by the widget extension to GET /widget/holdings-mover. Revoked by the auth_refresh_families trigger (logout, reuse, sign-out-all), evicted by the users stamps (one predicate, widget_holdings_grant_is_live), superseded on renewal, cascades with the account. Also holds the device''s WidgetKit push token and head ticker. Service-role only. Migration 216.';


--
-- Name: COLUMN widget_holdings_grants.key_hash; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.widget_holdings_grants.key_hash IS 'Lower-case hex SHA-256 of the full cwh1_ key. The key itself is never stored or logged.';


--
-- Name: COLUMN widget_holdings_grants.sid; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.widget_holdings_grants.sid IS 'The 214 session (auth_refresh_families.family_id) this grant was minted under. No FK: families are pruned and a grant outlives an idle session (30 days, owner decision).';


--
-- Name: COLUMN widget_holdings_grants.minted_iat; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.widget_holdings_grants.minted_iat IS 'iat of the access token minted in the same refresh. Eviction compares this against the later of users.password_changed_at / sessions_revoked_at, whole seconds — never created_at.';


--
-- Name: COLUMN widget_holdings_grants.superseded_by; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.widget_holdings_grants.superseded_by IS 'The successor minted under the same sid. A superseded grant keeps working for at most 24 h (expires_at clamped) and is revoked ''renewed'' on the successor''s first check.';


--
-- Name: COLUMN widget_holdings_grants.last_head_ticker; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.widget_holdings_grants.last_head_ticker IS 'The ticker the device''s Holdings tile last led with (push targeting). Nulled on revocation.';


--
-- Name: COLUMN widget_holdings_grants.push_token; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.widget_holdings_grants.push_token IS 'WidgetKit push token of the device holding this grant (iOS 26+). Uploaded by the APP via PUT /widget/push-token. Content-free wakes only; useless without our APNs .p8; never logged in full. Nulled on every revocation.';


--
-- Name: COLUMN widget_holdings_grants.push_token_updated_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.widget_holdings_grants.push_token_updated_at IS 'Set on every registration; compared with APNs'' 410 timestamp before a token is cleared.';


--
-- Name: COLUMN widget_holdings_grants.push_sent_day; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.widget_holdings_grants.push_sent_day IS 'ET calendar day push_sent_count counts (the daily cap survives a restart).';


--
-- Name: widget_holdings_grant_is_live(public.widget_holdings_grants); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.widget_holdings_grant_is_live(g public.widget_holdings_grants) RETURNS boolean
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT g.revoked_at IS NULL
       AND g.expires_at > now()
       AND EXISTS (
           SELECT 1
             FROM public.users u
            WHERE u.id = g.user_id
              AND (
                  -- GREATEST ignores NULLs; whole seconds, as 214 (iat has no fraction).
                  GREATEST(u.password_changed_at, u.sessions_revoked_at) IS NULL
                  OR to_timestamp(g.minted_iat)
                     >= date_trunc('second', GREATEST(u.password_changed_at, u.sessions_revoked_at))
              )
       );
$$;


--
-- Name: widget_push_register(uuid, uuid, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.widget_push_register(p_user_id uuid, p_grant_id uuid, p_token text, p_environment text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $_$
DECLARE
    v public.widget_holdings_grants%ROWTYPE;
BEGIN
    IF p_user_id IS NULL OR p_grant_id IS NULL THEN
        RAISE EXCEPTION 'widget_push_register: a required argument is NULL' USING ERRCODE = '22004';
    END IF;
    IF p_token IS NOT NULL THEN
        -- Postgres caps a regex repetition count at 255, hence `+` and an explicit length.
        IF p_token !~ '^[0-9a-f]+$' OR length(p_token) NOT BETWEEN 32 AND 400
           OR length(p_token) % 2 <> 0 THEN
            RAISE EXCEPTION 'widget_push_register: malformed token' USING ERRCODE = '22023';
        END IF;
        IF p_environment IS NULL OR p_environment NOT IN ('sandbox', 'production') THEN
            RAISE EXCEPTION 'widget_push_register: unknown environment' USING ERRCODE = '22023';
        END IF;
    END IF;

    -- Ownership FIRST, under a row lock, before any other row is touched.
    SELECT * INTO v
      FROM public.widget_holdings_grants g
     WHERE g.grant_id = p_grant_id AND g.user_id = p_user_id
       FOR UPDATE;
    IF NOT FOUND THEN
        RETURN jsonb_build_object('stored', false, 'grant_usable', false);
    END IF;
    -- Unknown, foreign, dead and superseded are one indistinguishable answer.
    IF v.superseded_by IS NOT NULL OR NOT public.widget_holdings_grant_is_live(v) THEN
        RETURN jsonb_build_object('stored', false, 'grant_usable', false);
    END IF;

    IF p_token IS NULL THEN
        UPDATE public.widget_holdings_grants g
           SET push_token = NULL, push_environment = NULL, push_token_updated_at = now(),
               push_bad_since = NULL, push_last_error = NULL
         WHERE g.grant_id = p_grant_id;
        RETURN jsonb_build_object('stored', true, 'grant_usable', true);
    END IF;

    -- One row per device token: detach it from any other row, then set it here.
    UPDATE public.widget_holdings_grants g
       SET push_token = NULL, push_environment = NULL, push_token_updated_at = now(),
           push_bad_since = NULL, push_last_error = 'moved to another grant'
     WHERE g.push_token = p_token
       AND g.grant_id <> p_grant_id;

    UPDATE public.widget_holdings_grants g
       SET push_token = p_token, push_environment = p_environment,
           push_token_updated_at = now(), push_bad_since = NULL, push_last_error = NULL
     WHERE g.grant_id = p_grant_id;

    RETURN jsonb_build_object('stored', true, 'grant_usable', true);
END;
$_$;


--
-- Name: widget_push_settle(jsonb); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.widget_push_settle(p_outcomes jsonb) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $_$
DECLARE
    e           jsonb;
    v_gid       uuid;
    v_tok       text;
    v_out       text;
    v_ts        timestamptz;
    v_err       text;
    v_count     boolean;
    v_n         integer;
    v_today     date := (now() AT TIME ZONE 'America/New_York')::date;
    n_accepted  integer := 0;
    n_gone      integer := 0;
    n_bad       integer := 0;
    n_cleared   integer := 0;
    n_retry     integer := 0;
    n_not_sent  integer := 0;
    n_unmatched integer := 0;
    n_skipped   integer := 0;
BEGIN
    IF p_outcomes IS NULL OR jsonb_typeof(p_outcomes) <> 'array' THEN
        RAISE EXCEPTION 'widget_push_settle: p_outcomes must be a JSON array' USING ERRCODE = '22023';
    END IF;
    IF jsonb_array_length(p_outcomes) > 100 THEN
        RAISE EXCEPTION 'widget_push_settle: at most 100 outcomes per call' USING ERRCODE = '22023';
    END IF;

    FOR e IN SELECT value FROM jsonb_array_elements(p_outcomes) LOOP
        -- Shape checks by pattern, never by a failing cast (no subtransaction per element).
        IF jsonb_typeof(e) <> 'object'
           OR jsonb_typeof(e->'grant_id') IS DISTINCT FROM 'string'
           OR (e->>'grant_id') !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
           OR jsonb_typeof(e->'token') IS DISTINCT FROM 'string'
           OR (e->>'token') !~ '^[0-9a-f]+$'
           OR length(e->>'token') NOT BETWEEN 32 AND 400
           OR jsonb_typeof(e->'outcome') IS DISTINCT FROM 'string' THEN
            n_skipped := n_skipped + 1;
            CONTINUE;
        END IF;
        v_gid := (e->>'grant_id')::uuid;
        v_tok := e->>'token';
        v_out := e->>'outcome';
        v_err := left(NULLIF(e->>'error', ''), 200);

        IF v_out = 'accepted' THEN
            -- CASE, not OR: SQL guarantees no evaluation order, and a cast of a non-boolean
            -- string would raise.
            v_count := CASE WHEN jsonb_typeof(e->'count') = 'boolean'
                            THEN (e->>'count') = 'true' ELSE true END;
            UPDATE public.widget_holdings_grants g
               SET push_last_sent_at = now(),
                   push_sent_count = CASE
                       WHEN NOT v_count THEN g.push_sent_count
                       WHEN g.push_sent_day = v_today THEN g.push_sent_count + 1
                       ELSE 1 END,
                   push_sent_day = CASE WHEN v_count THEN v_today ELSE g.push_sent_day END,
                   push_bad_since = NULL, push_last_error = NULL
             WHERE g.grant_id = v_gid AND g.push_token = v_tok;
            GET DIAGNOSTICS v_n = ROW_COUNT;
            IF v_n > 0 THEN n_accepted := n_accepted + 1; ELSE n_unmatched := n_unmatched + 1; END IF;

        ELSIF v_out = 'gone' THEN
            -- APNs' 410 `timestamp`: milliseconds since the epoch. Absent or out of range →
            -- now(). Nested IFs: a cast must never run on a value the type check refused.
            v_ts := now();
            IF jsonb_typeof(e->'apns_ts') = 'number' THEN
                IF (e->>'apns_ts')::numeric BETWEEN 0 AND 100000000000000 THEN
                    v_ts := to_timestamp((e->>'apns_ts')::double precision / 1000.0);
                END IF;
            END IF;
            UPDATE public.widget_holdings_grants g
               SET push_token = NULL, push_environment = NULL, push_bad_since = NULL,
                   push_last_error = left(COALESCE(v_err, '410 Unregistered'), 200)
             WHERE g.grant_id = v_gid AND g.push_token = v_tok
               AND (g.push_token_updated_at IS NULL OR g.push_token_updated_at <= v_ts);
            GET DIAGNOSTICS v_n = ROW_COUNT;
            IF v_n > 0 THEN n_gone := n_gone + 1; ELSE n_unmatched := n_unmatched + 1; END IF;

        ELSIF v_out = 'bad' THEN
            UPDATE public.widget_holdings_grants g
               SET push_last_sent_at = now(),
                   push_sent_count = CASE WHEN g.push_sent_day = v_today
                                          THEN g.push_sent_count + 1 ELSE 1 END,
                   push_sent_day = v_today,
                   push_bad_since = COALESCE(g.push_bad_since, now()),
                   push_last_error = COALESCE(v_err, 'bad device token')
             WHERE g.grant_id = v_gid AND g.push_token = v_tok;
            GET DIAGNOSTICS v_n = ROW_COUNT;
            IF v_n > 0 THEN n_bad := n_bad + 1; ELSE n_unmatched := n_unmatched + 1; END IF;
            UPDATE public.widget_holdings_grants g
               SET push_token = NULL, push_environment = NULL, push_bad_since = NULL,
                   push_last_error = 'cleared: refused by APNs for over 24 h'
             WHERE g.grant_id = v_gid AND g.push_token = v_tok
               AND g.push_bad_since < now() - interval '24 hours';
            GET DIAGNOSTICS v_n = ROW_COUNT;
            n_cleared := n_cleared + v_n;

        ELSIF v_out = 'retry' THEN
            UPDATE public.widget_holdings_grants g
               SET push_last_error = COALESCE(v_err, 'retry')
             WHERE g.grant_id = v_gid AND g.push_token = v_tok;
            n_retry := n_retry + 1;

        ELSIF v_out = 'not_sent' THEN
            n_not_sent := n_not_sent + 1;

        ELSE
            n_skipped := n_skipped + 1;
        END IF;
    END LOOP;

    RETURN jsonb_build_object(
        'status', 'settled',
        'accepted', n_accepted, 'gone', n_gone, 'bad', n_bad, 'cleared_bad', n_cleared,
        'retry', n_retry, 'not_sent', n_not_sent, 'unmatched', n_unmatched, 'skipped', n_skipped
    );
END;
$_$;


--
-- Name: widget_push_targets(text[], boolean, uuid[], uuid, integer); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.widget_push_targets(p_scopes text[], p_all boolean, p_grant_ids uuid[], p_after uuid, p_limit integer) RETURNS TABLE(grant_id uuid, user_id uuid, push_token text, push_environment text, last_head_ticker text, push_last_sent_at timestamp with time zone, push_sent_day date, push_sent_count integer)
    LANGUAGE sql STABLE SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
    SELECT g.grant_id, g.user_id, g.push_token, g.push_environment, g.last_head_ticker,
           g.push_last_sent_at, g.push_sent_day, g.push_sent_count
      FROM public.widget_holdings_grants g
     WHERE g.push_token IS NOT NULL
       AND g.superseded_by IS NULL
       AND public.widget_holdings_grant_is_live(g)
       AND (p_after IS NULL OR g.grant_id > p_after)
       AND (
           COALESCE(p_all, false)
           OR g.grant_id = ANY(COALESCE(p_grant_ids, '{}'::uuid[]))
           OR g.last_head_ticker = ANY(
               ARRAY(SELECT upper(btrim(s)) FROM unnest(COALESCE(p_scopes, '{}'::text[])) AS s)
           )
       )
     ORDER BY g.grant_id
     LIMIT LEAST(GREATEST(COALESCE(p_limit, 1000), 1), 1000);
$$;


--
-- Name: withhold_returning_welcome_credits(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.withhold_returning_welcome_credits() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    SET row_security TO 'off'
    AS $$
DECLARE
    _GUEST   CONSTANT UUID := '00000000-0000-4000-8000-00000000dead';
    v_hits   integer := 0;
    v_alias  boolean := FALSE;
    v_canon  text;
    v_row    public.user_credits%ROWTYPE;
    v_others integer;
BEGIN
    IF NEW.id = _GUEST THEN
        RETURN NULL;
    END IF;

    -- Retention: an expired row is removed here too, and never matched below.
    DELETE FROM public.deleted_account_fingerprints WHERE expires_at <= now();

    UPDATE public.deleted_account_fingerprints f
       SET times_matched = f.times_matched + 1,
           last_matched_at = now()
     WHERE f.expires_at > now()
       AND f.fingerprint IN (
           SELECT fp.fingerprint FROM public._account_fingerprints(NEW.id) fp
            WHERE fp.fingerprint IS NOT NULL
       );
    GET DIAGNOSTICS v_hits = ROW_COUNT;

    -- An alias of a LIVE account (foo+2@gmail.com beside foo@gmail.com) is the same inbox: it
    -- has had its welcome grant already.
    IF v_hits = 0 THEN
        v_canon := public.canonical_account_email(NEW.email);
        IF v_canon IS NOT NULL THEN
            -- Two alias sign-ups committing at the same moment would each miss the other's
            -- uncommitted row. This lock (held to commit) serialises them on the canonical
            -- address, so the second one's EXISTS, a new statement under READ COMMITTED, sees
            -- the first one's committed row. A hash collision only serialises two sign-ups.
            PERFORM pg_advisory_xact_lock(hashtext('welcome:' || v_canon));
            SELECT EXISTS (
                SELECT 1 FROM public.users u
                 WHERE public.canonical_account_email(u.email) = v_canon
                   AND u.id <> NEW.id
                   AND u.id <> _GUEST
            ) INTO v_alias;
        END IF;
    END IF;

    IF v_hits = 0 AND NOT v_alias THEN
        RETURN NULL;
    END IF;

    SELECT * INTO v_row FROM public.user_credits WHERE user_id = NEW.id FOR UPDATE;
    IF NOT FOUND THEN
        -- create_user_credits failed (it fails soft). ensure_credit_period will seed this account
        -- on first read; say so rather than guess.
        RAISE WARNING 'withhold_returning_welcome_credits: no user_credits row for returning user %', NEW.id;
        RETURN NULL;
    END IF;

    -- Only the untouched opening grant, in the GRANTED pool. Anything else means this is not
    -- the brand-new account the trigger was written for: leave it alone and say so.
    IF v_row.used <> 0 OR v_row.purchased_total <> 0 OR v_row.purchased_used <> 0
       OR v_row.paid_period_id IS NOT NULL OR v_row.total <= 0
       OR v_row.total <> v_row.tier_alloc THEN
        RAISE WARNING 'withhold_returning_welcome_credits: user % is not an untouched opening grant (total %, used %, tier_alloc %); left alone',
            NEW.id, v_row.total, v_row.used, v_row.tier_alloc;
        RETURN NULL;
    END IF;
    SELECT count(*) INTO v_others
      FROM public.credit_transactions
     WHERE user_id = NEW.id AND reason <> 'grant';
    IF v_others > 0 THEN
        RAISE WARNING 'withhold_returning_welcome_credits: user % already has % ledger row(s) besides the opening grant; left alone',
            NEW.id, v_others;
        RETURN NULL;
    END IF;

    -- Append, never rewrite: the opening grant row stays, and this row takes it back, so the
    -- Credit History reads "+50 Welcome credits, -50 Welcome credits already claimed" and
    -- SUM(delta) still equals `spendable`. ref_id NULL so no refund can ever pair with it.
    INSERT INTO public.credit_transactions
        (user_id, delta, granted_delta, purchased_delta, reason, ref_id, balance_after)
    VALUES (NEW.id, -v_row.total, -v_row.total, 0, 'welcome_withheld', NULL, 0);

    -- `total` ONLY. `tier_alloc` stays at the period's allowance on purpose: ensure_credit_period
    -- tops a calendar account up whenever `tier_alloc` is below its plan's allocation (the
    -- mid-month raise branch, 139/196), so zeroing it re-granted the 50 as `tier_upgrade` on the
    -- very next balance read (found by the local end-to-end run, 2026-11-26). Left at 50 it says
    -- "this period's allowance is accounted for", and a real mid-month raise (a comp tier) still
    -- tops up to the full new allocation, because that branch adds `alloc - total`.
    UPDATE public.user_credits
       SET total = 0, updated_at = now()
     WHERE user_id = NEW.id;

    RAISE LOG 'withhold_returning_welcome_credits: welcome grant withheld for user % (fingerprint hits %, live alias %)',
        NEW.id, v_hits, v_alias;
    RETURN NULL;
EXCEPTION WHEN OTHERS THEN
    -- Never block a sign-up over a credit control (the 044 pattern). The block's own writes are
    -- rolled back with it, so a half-withheld grant cannot be left behind.
    RAISE WARNING 'withhold_returning_welcome_credits failed for user %: % (SQLSTATE %)',
        NEW.id, SQLERRM, SQLSTATE;
    RETURN NULL;
END;
$$;


--
-- Name: FUNCTION withhold_returning_welcome_credits(); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.withhold_returning_welcome_credits() IS 'DEFERRED AFTER INSERT on auth.users (runs at commit, when the identity rows exist): withholds the untouched free welcome grant (granted pool only) from an account whose email/Apple/Google fingerprint matches an unexpired deleted_account_fingerprints row, or whose canonical email belongs to another live account. Fails open. Migration 211, CC-01.';


--
-- Name: apply_rls(jsonb, integer); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.apply_rls(wal jsonb, max_record_bytes integer DEFAULT (1024 * 1024)) RETURNS SETOF realtime.wal_rls
    LANGUAGE plpgsql
    AS $$
declare
    -- Regclass of the table e.g. public.notes
    entity_ regclass = (quote_ident(wal ->> 'schema') || '.' || quote_ident(wal ->> 'table'))::regclass;

    -- I, U, D, T: insert, update ...
    action realtime.action = (
        case wal ->> 'action'
            when 'I' then 'INSERT'
            when 'U' then 'UPDATE'
            when 'D' then 'DELETE'
            else 'ERROR'
        end
    );

    -- Is row level security enabled for the table
    is_rls_enabled bool = relrowsecurity from pg_class where oid = entity_;

    subscriptions realtime.subscription[] = array_agg(subs)
        from
            realtime.subscription subs
        where
            subs.entity = entity_
            -- Filter by action early - only get subscriptions interested in this action
            -- action_filter column can be: '*' (all), 'INSERT', 'UPDATE', or 'DELETE'
            and (subs.action_filter = '*' or subs.action_filter = action::text);

    -- Subscription vars
    working_role regrole;
    working_selected_columns text[];
    claimed_role regrole;

    sub realtime.subscription;
    subscription_has_access bool;
    visible_to_subscription_ids uuid[] = '{}';

    -- structured info for wal's columns
    columns realtime.wal_column[];
    -- previous identity values for update/delete
    old_columns realtime.wal_column[];

    -- the same values as wal2json sent them, which is what filters compare against
    raw_columns realtime.wal_column[] =
        array_agg((x->>'name', x->>'type', x->>'typeoid', x->'value', null, null)::realtime.wal_column)
        from jsonb_array_elements(wal -> 'columns') x;
    raw_old_columns realtime.wal_column[] =
        array_agg((x->>'name', x->>'type', x->>'typeoid', x->'value', null, null)::realtime.wal_column)
        from jsonb_array_elements(wal -> 'identity') x;

    error_record_exceeds_max_size boolean = octet_length(wal::text) > max_record_bytes;

    -- Primary jsonb output for record
    output jsonb;

    -- Loop record for iterating unique roles (outer loop)
    role_record record;
    -- Loop record for iterating unique selected_columns within a role (inner loop)
    cols_record record;
    -- Subscriptions visible at the role level (before fanning out by selected_columns)
    visible_role_subs realtime.subscription[] = '{}';

begin
    perform set_config('role', null, true);

    columns =
        array_agg(
            (
                x->>'name',
                x->>'type',
                x->>'typeoid',
                realtime.cast(
                    (x->'value') #>> '{}',
                    coalesce(
                        (x->>'typeoid')::regtype, -- null when wal2json version <= 2.4
                        (x->>'type')::regtype
                    )
                ),
                (pks ->> 'name') is not null,
                true
            )::realtime.wal_column
        )
        from
            jsonb_array_elements(wal -> 'columns') x
            left join jsonb_array_elements(wal -> 'pk') pks
                on (x ->> 'name') = (pks ->> 'name');

    old_columns =
        array_agg(
            (
                x->>'name',
                x->>'type',
                x->>'typeoid',
                realtime.cast(
                    (x->'value') #>> '{}',
                    coalesce(
                        (x->>'typeoid')::regtype, -- null when wal2json version <= 2.4
                        (x->>'type')::regtype
                    )
                ),
                (pks ->> 'name') is not null,
                true
            )::realtime.wal_column
        )
        from
            jsonb_array_elements(wal -> 'identity') x
            left join jsonb_array_elements(wal -> 'pk') pks
                on (x ->> 'name') = (pks ->> 'name');

    for role_record in
        select claims_role
        from (select distinct claims_role from unnest(subscriptions)) t
        order by claims_role::text
    loop
        working_role := role_record.claims_role;

        -- Update `is_selectable` for columns and old_columns (once per role)
        columns =
            array_agg(
                (
                    c.name,
                    c.type_name,
                    c.type_oid,
                    c.value,
                    c.is_pkey,
                    pg_catalog.has_column_privilege(working_role, entity_, c.name, 'SELECT')
                )::realtime.wal_column
            )
            from
                unnest(columns) c;

        old_columns =
                array_agg(
                    (
                        c.name,
                        c.type_name,
                        c.type_oid,
                        c.value,
                        c.is_pkey,
                        pg_catalog.has_column_privilege(working_role, entity_, c.name, 'SELECT')
                    )::realtime.wal_column
                )
                from
                    unnest(old_columns) c;

        if action <> 'DELETE' and count(1) = 0 from unnest(columns) c where c.is_pkey then
            -- Fan out 400 error per distinct selected_columns for this role
            for cols_record in
                select selected_columns
                from (select distinct selected_columns from unnest(subscriptions) s where s.claims_role = working_role) t
                order by coalesce(array_to_string(selected_columns, ','), '')
            loop
                working_selected_columns := cols_record.selected_columns;
                return next (
                    jsonb_build_object(
                        'schema', wal ->> 'schema',
                        'table', wal ->> 'table',
                        'type', action
                    ),
                    is_rls_enabled,
                    (select array_agg(s.subscription_id) from unnest(subscriptions) as s where s.claims_role = working_role and (s.selected_columns is not distinct from working_selected_columns)),
                    array['Error 400: Bad Request, no primary key']
                )::realtime.wal_rls;
            end loop;

        -- The claims role does not have SELECT permission to the primary key of entity
        elsif action <> 'DELETE' and sum(c.is_selectable::int) <> count(1) from unnest(columns) c where c.is_pkey then
            -- Fan out 401 error per distinct selected_columns for this role
            for cols_record in
                select selected_columns
                from (select distinct selected_columns from unnest(subscriptions) s where s.claims_role = working_role) t
                order by coalesce(array_to_string(selected_columns, ','), '')
            loop
                working_selected_columns := cols_record.selected_columns;
                return next (
                    jsonb_build_object(
                        'schema', wal ->> 'schema',
                        'table', wal ->> 'table',
                        'type', action
                    ),
                    is_rls_enabled,
                    (select array_agg(s.subscription_id) from unnest(subscriptions) as s where s.claims_role = working_role and (s.selected_columns is not distinct from working_selected_columns)),
                    array['Error 401: Unauthorized']
                )::realtime.wal_rls;
            end loop;

        else
            -- Create the prepared statement (once per role)
            if is_rls_enabled and action <> 'DELETE' then
                if (select 1 from pg_prepared_statements where name = 'walrus_rls_stmt' limit 1) > 0 then
                    deallocate walrus_rls_stmt;
                end if;
                execute realtime.build_prepared_statement_sql('walrus_rls_stmt', entity_, columns);
            end if;

            -- Collect all visible subscriptions for this role (filter check + RLS check)
            visible_role_subs = '{}';

            for sub in (
                    select
                        subs.*
                    from
                        unnest(subscriptions) subs
                    where
                        subs.entity = entity_
                        and subs.claims_role = working_role
                        and (
                            realtime.is_visible_through_filters(raw_columns, subs.filters)
                            or (
                              action = 'DELETE'
                              and realtime.is_visible_through_filters(raw_old_columns, subs.filters)
                            )
                        )
            ) loop

                if not is_rls_enabled or action = 'DELETE' then
                    visible_role_subs = visible_role_subs || sub;
                else
                    -- Check if RLS allows the role to see the record
                    perform
                        -- Trim leading and trailing quotes from working_role because set_config
                        -- doesn't recognize the role as valid if they are included
                        set_config('role', trim(both '"' from working_role::text), true),
                        set_config('request.jwt.claims', sub.claims::text, true);

                    execute 'execute walrus_rls_stmt' into subscription_has_access;

                    -- Reset the role on every FOR..LOOP batch execution.
                    -- The first batch of 10 rows is pre-fetched using the current connection role (PG internal behaviour)
                    -- then we have to reset it again otherwise it would use the role defined in the `set_config` above
                    -- to fetch the remaining rows when rows>10, which could be a user-defined role that lacks execution grants.
                    -- The flow is:
                    --   1. run batch with conn role
                    --   2. set_config working_role
                    --   3. execute walrus
                    --   4. reset role (revert)
                    --   5. repeat
                    perform set_config('role', null, true);

                    if subscription_has_access then
                        visible_role_subs = visible_role_subs || sub;
                    end if;
                end if;
            end loop;

            perform set_config('role', null, true);

            -- Inner loop: per distinct selected_columns for this role
            for cols_record in
                select selected_columns
                from (select distinct selected_columns from unnest(subscriptions) s where s.claims_role = working_role) t
                order by coalesce(array_to_string(selected_columns, ','), '')
            loop
                working_selected_columns := cols_record.selected_columns;

                output = jsonb_build_object(
                    'schema', wal ->> 'schema',
                    'table', wal ->> 'table',
                    'type', action,
                    'commit_timestamp', to_char(
                        ((wal ->> 'timestamp')::timestamptz at time zone 'utc'),
                        'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'
                    ),
                    'columns', (
                        select
                            jsonb_agg(
                                jsonb_build_object(
                                    'name', pa.attname,
                                    'type', pt.typname
                                )
                                order by pa.attnum asc
                            )
                        from
                            pg_attribute pa
                            join pg_type pt
                                on pa.atttypid = pt.oid
                            left join (
                                select unnest(conkey) as pkey_attnum
                                from pg_constraint
                                where conrelid = entity_ and contype = 'p'
                            ) pk on pk.pkey_attnum = pa.attnum
                        where
                            attrelid = entity_
                            and attnum > 0
                            and pg_catalog.has_column_privilege(working_role, entity_, pa.attname, 'SELECT')
                            and (working_selected_columns is null or pa.attname = any(working_selected_columns) or pk.pkey_attnum is not null)
                    )
                )
                -- Add "record" key for insert and update
                || case
                    when action in ('INSERT', 'UPDATE') then
                        jsonb_build_object(
                            'record',
                            (
                                select
                                    jsonb_object_agg(
                                        -- if unchanged toast, get column name and value from old record
                                        coalesce((c).name, (oc).name),
                                        case
                                            when (c).name is null then (oc).value
                                            else (c).value
                                        end
                                    )
                                from
                                    unnest(columns) c
                                    full outer join unnest(old_columns) oc
                                        on (c).name = (oc).name
                                where
                                    coalesce((c).is_selectable, (oc).is_selectable)
                                    and (working_selected_columns is null or coalesce((c).name, (oc).name) = any(working_selected_columns) or coalesce((c).is_pkey, (oc).is_pkey))
                                    and ( not error_record_exceeds_max_size or (octet_length((c).value::text) <= 64))
                            )
                        )
                    else '{}'::jsonb
                end
                -- Add "old_record" key for update and delete
                || case
                    when action = 'UPDATE' then
                        jsonb_build_object(
                                'old_record',
                                (
                                    select jsonb_object_agg((c).name, (c).value)
                                    from unnest(old_columns) c
                                    where
                                        (c).is_selectable
                                        and (working_selected_columns is null or (c).name = any(working_selected_columns) or (c).is_pkey)
                                        and ( not error_record_exceeds_max_size or (octet_length((c).value::text) <= 64))
                                )
                            )
                    when action = 'DELETE' then
                        jsonb_build_object(
                            'old_record',
                            (
                                select jsonb_object_agg((c).name, (c).value)
                                from unnest(old_columns) c
                                where
                                    (c).is_selectable
                                    and (working_selected_columns is null or (c).name = any(working_selected_columns) or (c).is_pkey)
                                    and ( not error_record_exceeds_max_size or (octet_length((c).value::text) <= 64))
                                    and ( not is_rls_enabled or (c).is_pkey ) -- if RLS enabled, we can't secure deletes so filter to pkey
                            )
                        )
                    else '{}'::jsonb
                end;

                -- Visible subscriptions of the current selected_columns group
                visible_to_subscription_ids = coalesce(
                    (
                        select array_agg(s.subscription_id)
                        from unnest(visible_role_subs) s
                        where s.selected_columns is not distinct from working_selected_columns
                    ),
                    '{}'::uuid[]
                );

                return next (
                    output,
                    is_rls_enabled,
                    visible_to_subscription_ids,
                    case
                        when error_record_exceeds_max_size then array['Error 413: Payload Too Large']
                        else '{}'
                    end
                )::realtime.wal_rls;
            end loop;

        end if;
    end loop;

    perform set_config('role', null, true);
end;
$$;


--
-- Name: authorize(text, text, text, text, text, text[], text[]); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.authorize(role_name text, topic_name text, claims text, sub text, headers text, read_extensions text[], write_extensions text[], OUT read_allowed boolean[], OUT write_allowed boolean[]) RETURNS record
    LANGUAGE plpgsql
    AS $$
declare
  probe_ids uuid[];
  probe_inserted_at timestamp := now() at time zone 'utc';
  visible_ids uuid[];
  ext text;
  allowed boolean;
begin
  -- The probe inserts are rolled back, but they still give the transaction an xid, so it ends
  -- in a commit. Nothing durable was written, so skip waiting on the WAL flush and sync standbys.
  -- Set outside the block below, whose rollback would undo it.
  perform set_config('synchronous_commit', 'off', true);

  -- The RAISE at the end of this block rolls back everything in it.
  begin
    probe_ids := array(select gen_random_uuid() from unnest(read_extensions));

    insert into realtime.messages (id, topic, extension, inserted_at, updated_at)
    select p.id, topic_name, p.extension, probe_inserted_at, probe_inserted_at
    from unnest(probe_ids, read_extensions) as p(id, extension);

    perform set_config('role', role_name, true),
            set_config('realtime.topic', topic_name, true),
            set_config('request.jwt.claims', claims, true),
            set_config('request.jwt.claim.sub', sub, true),
            set_config('request.jwt.claim.role', role_name, true),
            set_config('request.headers', headers, true);

    -- One lookup for every probe, by the full primary key. Skipped without probes, so the
    -- SELECT policies are not planned for a write.
    if cardinality(probe_ids) > 0 then
      visible_ids := array(
        select m.id
        from realtime.messages m
        where m.inserted_at = probe_inserted_at
          and m.id = any(probe_ids));
    end if;

    read_allowed := array(
      select p.id = any(visible_ids)
      from unnest(probe_ids) with ordinality as p(id, n)
      order by p.n);

    write_allowed := '{}';

    foreach ext in array write_extensions loop
      begin
        insert into realtime.messages (topic, extension, inserted_at, updated_at)
        values (topic_name, ext, now() at time zone 'utc', now() at time zone 'utc');

        allowed := true;
      exception when insufficient_privilege then
        allowed := false;
      end;

      write_allowed := write_allowed || allowed;
    end loop;

    raise sqlstate 'RTA01';
  exception when sqlstate 'RTA01' then
    null;
  end;
end;
$$;


--
-- Name: broadcast_changes(text, text, text, text, text, record, record, text); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.broadcast_changes(topic_name text, event_name text, operation text, table_name text, table_schema text, new record, old record, level text DEFAULT 'ROW'::text) RETURNS void
    LANGUAGE plpgsql
    AS $$
DECLARE
    -- Declare a variable to hold the JSONB representation of the row
    row_data jsonb := '{}'::jsonb;
BEGIN
    IF level = 'STATEMENT' THEN
        RAISE EXCEPTION 'function can only be triggered for each row, not for each statement';
    END IF;
    -- Check the operation type and handle accordingly
    IF operation = 'INSERT' OR operation = 'UPDATE' OR operation = 'DELETE' THEN
        row_data := jsonb_build_object('old_record', OLD, 'record', NEW, 'operation', operation, 'table', table_name, 'schema', table_schema);
        PERFORM realtime.send (row_data, event_name, topic_name);
    ELSE
        RAISE EXCEPTION 'Unexpected operation type: %', operation;
    END IF;
EXCEPTION
    WHEN OTHERS THEN
        RAISE EXCEPTION 'Failed to process the row: %', SQLERRM;
END;

$$;


--
-- Name: build_prepared_statement_sql(text, regclass, realtime.wal_column[]); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.build_prepared_statement_sql(prepared_statement_name text, entity regclass, columns realtime.wal_column[]) RETURNS text
    LANGUAGE sql
    AS $$
      /*
      Builds a sql string that, if executed, creates a prepared statement to
      tests retrive a row from *entity* by its primary key columns.
      Example
          select realtime.build_prepared_statement_sql('public.notes', '{"id"}'::text[], '{"bigint"}'::text[])
      */
          select
      'prepare ' || prepared_statement_name || ' as
          select
              exists(
                  select
                      1
                  from
                      ' || entity || '
                  where
                      ' || string_agg(quote_ident(pkc.name) || '=' || quote_nullable(pkc.value #>> '{}') , ' and ') || '
              )'
          from
              unnest(columns) pkc
          where
              pkc.is_pkey
          group by
              entity
      $$;


--
-- Name: cast(text, regtype); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime."cast"(val text, type_ regtype) RETURNS jsonb
    LANGUAGE plpgsql IMMUTABLE
    AS $$
declare
  res jsonb;
begin
  if type_::text = 'bytea' then
    return to_jsonb(val);
  end if;
  execute format('select to_jsonb(%L::'|| pg_catalog.format_type(type_, -1) || ')', val) into res;
  return res;
end
$$;


--
-- Name: check_equality_op(realtime.equality_op, regtype, text, text); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text) RETURNS boolean
    LANGUAGE plpgsql IMMUTABLE
    AS $$
/*
Casts *val_1* and *val_2* as type *type_* and check the *op* condition for truthiness
*/
declare
    type_name text = pg_catalog.format_type(type_, -1);
    op_symbol text = (
        case
            when op = 'eq' then '='
            when op = 'neq' then '!='
            when op = 'lt' then '<'
            when op = 'lte' then '<='
            when op = 'gt' then '>'
            when op = 'gte' then '>='
            when op = 'in' then '= any'
            else 'UNKNOWN OP'
        end
    );
    res boolean;
begin
    execute format(
        'select %L::'|| type_name || ' ' || op_symbol
        || ' ( %L::'
        || (
            case
                when op = 'in' then type_name || '[]'
                else type_name end
        )
        || ')', val_1, val_2) into res;
    return res;
end;
$$;


--
-- Name: check_equality_op(realtime.equality_op, regtype, text, text, boolean); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text, negate boolean) RETURNS boolean
    LANGUAGE plpgsql STABLE
    AS $$
declare
    type_name text = pg_catalog.format_type(type_, -1);
    op_symbol text;
    res boolean;
begin
    -- IS DISTINCT FROM / IS NOT DISTINCT FROM: infix, both sides typed literals
    if op = 'isdistinct' then
        execute format(
            'select %L::%s %s %L::%s',
            val_1,
            type_name,
            case when negate then 'IS NOT DISTINCT FROM' else 'IS DISTINCT FROM' end,
            val_2,
            type_name
        ) into res;
        return res;
    end if;

    -- IS requires a keyword RHS (NULL, TRUE, FALSE, UNKNOWN), not a typed literal
    if op = 'is' then
        if val_2 not in ('null', 'true', 'false', 'unknown') then
            raise exception 'invalid value for is filter: must be null, true, false, or unknown';
        end if;
        execute format(
            'select %L::%s %s %s',
            val_1,
            type_name,
            case when negate then 'IS NOT' else 'IS' end,
            upper(val_2)
        ) into res;
        return res;
    end if;

    op_symbol = case
        when op = 'eq'    then '='
        when op = 'neq'   then '!='
        when op = 'lt'    then '<'
        when op = 'lte'   then '<='
        when op = 'gt'    then '>'
        when op = 'gte'   then '>='
        when op = 'in'    then '= any'
        when op = 'like'   then 'LIKE'
        when op = 'ilike'  then 'ILIKE'
        when op = 'match'  then '~'
        when op = 'imatch' then '~*'
        else null
    end;

    if op_symbol is null then
        raise exception 'unsupported equality operator: %', op::text;
    end if;

    execute format(
        'select %L::%s %s (%L::%s)',
        val_1,
        type_name,
        op_symbol,
        val_2,
        case when op = 'in' then type_name || '[]' else type_name end
    ) into res;

    return case when negate then not res else res end;
end;
$$;


--
-- Name: filters_hash(realtime.user_defined_filter[]); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.filters_hash(filters realtime.user_defined_filter[]) RETURNS bytea
    LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
    AS $$
  select pg_catalog.int8send(pg_catalog.hash_array_extended(filters, 0))
      || pg_catalog.int8send(pg_catalog.hash_array_extended(filters, 1))
$$;


--
-- Name: is_visible_through_filters(realtime.wal_column[], realtime.user_defined_filter[]); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.is_visible_through_filters(columns realtime.wal_column[], filters realtime.user_defined_filter[]) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
    select
        filters is null
        or array_length(filters, 1) is null
        or coalesce(
            count(col.name) = count(1)
            and sum(
                realtime.check_equality_op(
                    op:=f.op,
                    type_:=coalesce(col.type_oid::regtype, col.type_name::regtype),
                    val_1:=col.value #>> '{}',
                    val_2:=f.value,
                    negate:=coalesce(f.negate, false)
                )::int
            ) filter (where col.name is not null) = count(col.name),
            false
        )
    from
        unnest(filters) f
        left join unnest(columns) col
            on f.column_name = col.name;
$$;


--
-- Name: list_changes(name, name, integer, integer); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.list_changes(publication name, slot_name name, max_changes integer, max_record_bytes integer) RETURNS TABLE(wal jsonb, is_rls_enabled boolean, subscription_ids uuid[], errors text[], slot_changes_count bigint)
    LANGUAGE sql
    SET log_min_messages TO 'fatal'
    AS $$
  WITH pub AS (
    SELECT
      concat_ws(
        ',',
        CASE WHEN bool_or(pubinsert) THEN 'insert' ELSE NULL END,
        CASE WHEN bool_or(pubupdate) THEN 'update' ELSE NULL END,
        CASE WHEN bool_or(pubdelete) THEN 'delete' ELSE NULL END
      ) AS w2j_actions,
      coalesce(
        string_agg(
          realtime.wal2json_escape_identifier(schemaname::text)
          || '.'
          || realtime.wal2json_escape_identifier(tablename::text),
          ','
        ) filter (WHERE ppt.tablename IS NOT NULL),
        ''
      ) AS w2j_add_tables
    FROM pg_publication pp
    LEFT JOIN pg_publication_tables ppt ON pp.pubname = ppt.pubname
    WHERE pp.pubname = publication
    GROUP BY pp.pubname
    LIMIT 1
  ),
  -- MATERIALIZED ensures pg_logical_slot_get_changes is called exactly once
  w2j AS MATERIALIZED (
    SELECT x.*, pub.w2j_add_tables
    FROM pub,
         pg_logical_slot_get_changes(
           slot_name, null, max_changes,
           'include-pk', 'true',
           'include-transaction', 'false',
           'include-timestamp', 'true',
           'include-type-oids', 'true',
           'format-version', '2',
           'actions', pub.w2j_actions,
           'add-tables', pub.w2j_add_tables
         ) x
  ),
  slot_count AS (
    SELECT count(*)::bigint AS cnt
    FROM w2j
    WHERE w2j.w2j_add_tables <> ''
  ),
  rls_filtered AS (
    SELECT xyz.wal, xyz.is_rls_enabled, xyz.subscription_ids, xyz.errors
    FROM w2j,
         realtime.apply_rls(
           wal := w2j.data::jsonb,
           max_record_bytes := max_record_bytes
         ) xyz(wal, is_rls_enabled, subscription_ids, errors)
    WHERE w2j.w2j_add_tables <> ''
      AND xyz.subscription_ids[1] IS NOT NULL
  )
  SELECT rf.wal, rf.is_rls_enabled, rf.subscription_ids, rf.errors, sc.cnt
  FROM rls_filtered rf, slot_count sc

  UNION ALL

  SELECT null, null, null, null, sc.cnt
  FROM slot_count sc
  WHERE NOT EXISTS (SELECT 1 FROM rls_filtered)
$$;


--
-- Name: list_changes_sync(name, name, integer, integer); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.list_changes_sync(publication name, slot_name name, max_changes integer, max_record_bytes integer) RETURNS TABLE(wal jsonb, is_rls_enabled boolean, subscription_ids uuid[], errors text[], slot_changes_count bigint)
    LANGUAGE sql
    SET log_min_messages TO 'fatal'
    AS $$
  WITH pub AS (
    SELECT
      concat_ws(
        ',',
        CASE WHEN bool_or(pubinsert) THEN 'insert' ELSE NULL END,
        CASE WHEN bool_or(pubupdate) THEN 'update' ELSE NULL END,
        CASE WHEN bool_or(pubdelete) THEN 'delete' ELSE NULL END
      ) AS w2j_actions,
      coalesce(
        string_agg(
          realtime.wal2json_escape_identifier(schemaname::text)
          || '.'
          || realtime.wal2json_escape_identifier(tablename::text),
          ','
        ) filter (WHERE ppt.tablename IS NOT NULL),
        ''
      ) AS w2j_add_tables
    FROM pg_publication pp
    LEFT JOIN pg_publication_tables ppt ON pp.pubname = ppt.pubname
    WHERE pp.pubname = publication
    GROUP BY pp.pubname
    LIMIT 1
  ),
  -- MATERIALIZED ensures the slot is read exactly once.
  consumed AS MATERIALIZED (
    SELECT x.*, pub.w2j_add_tables
    FROM pub,
         realtime.settled_changes(
           slot_name, max_changes,
           'include-pk', 'true',
           'include-transaction', 'false',
           'include-timestamp', 'true',
           'include-type-oids', 'true',
           'format-version', '2',
           'actions', pub.w2j_actions,
           'add-tables', pub.w2j_add_tables
         ) x
  ),
  slot_count AS (
    SELECT count(*)::bigint AS cnt
    FROM consumed
    WHERE consumed.w2j_add_tables <> ''
  ),
  rls_filtered AS (
    SELECT xyz.wal, xyz.is_rls_enabled, xyz.subscription_ids, xyz.errors
    FROM consumed,
         realtime.apply_rls(
           wal := consumed.data::jsonb,
           max_record_bytes := max_record_bytes
         ) xyz(wal, is_rls_enabled, subscription_ids, errors)
    WHERE consumed.w2j_add_tables <> ''
      AND xyz.subscription_ids[1] IS NOT NULL
  )
  SELECT rf.wal, rf.is_rls_enabled, rf.subscription_ids, rf.errors, sc.cnt
  FROM rls_filtered rf, slot_count sc

  UNION ALL

  SELECT null, null, null, null, sc.cnt
  FROM slot_count sc
  WHERE NOT EXISTS (SELECT 1 FROM rls_filtered)
$$;


--
-- Name: quote_wal2json(regclass); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.quote_wal2json(entity regclass) RETURNS text
    LANGUAGE sql IMMUTABLE STRICT
    AS $$
  SELECT
    realtime.wal2json_escape_identifier(nsp.nspname::text)
    || '.'
    || realtime.wal2json_escape_identifier(pc.relname::text)
  FROM pg_class pc
  JOIN pg_namespace nsp ON pc.relnamespace = nsp.oid
  WHERE pc.oid = entity
$$;


--
-- Name: send(jsonb, text, text, boolean); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.send(payload jsonb, event text, topic text, private boolean DEFAULT true) RETURNS void
    LANGUAGE plpgsql
    AS $$
DECLARE
  generated_id uuid;
  final_payload jsonb;
BEGIN
  BEGIN
    generated_id := gen_random_uuid();

    -- Add the generated UUID as 'id' to object payloads that don't have one
    IF jsonb_typeof(payload) <> 'object' OR payload ? 'id' THEN
      final_payload := payload;
    ELSE
      final_payload := jsonb_set(payload, '{id}', to_jsonb(generated_id));
    END IF;

    -- Set the topic configuration
    EXECUTE format('SET LOCAL realtime.topic TO %L', topic);

    INSERT INTO realtime.messages (id, payload, event, topic, private, extension)
    VALUES (generated_id, final_payload, event, topic, private, 'broadcast');
  EXCEPTION
    WHEN OTHERS THEN
      RAISE WARNING 'WarnSendingBroadcastMessage: %', SQLERRM;
  END;
END;
$$;


--
-- Name: send_binary(bytea, text, text, boolean); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.send_binary(payload bytea, event text, topic text, private boolean DEFAULT true) RETURNS void
    LANGUAGE plpgsql
    AS $$
DECLARE
  generated_id uuid;
BEGIN
  BEGIN
    generated_id := gen_random_uuid();

    EXECUTE format('SET LOCAL realtime.topic TO %L', topic);

    INSERT INTO realtime.messages (id, binary_payload, event, topic, private, extension)
    VALUES (generated_id, payload, event, topic, private, 'broadcast');
  EXCEPTION
    WHEN OTHERS THEN
      RAISE WARNING 'WarnSendingBroadcastMessage: %', SQLERRM;
  END;
END;
$$;


--
-- Name: settled_changes(name, integer, text[]); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.settled_changes(slot_name name, max_changes integer, VARIADIC opts text[]) RETURNS TABLE(lsn pg_lsn, xid xid, data text)
    LANGUAGE plpgsql
    AS $$
declare
  upto pg_lsn;
  total bigint;
  xids xid[];
  starts bigint[];
  snapshot pg_snapshot;
  running_xids xid[];
  xmax_age int;
  cut bigint;
begin
  -- Each statement in a volatile function takes its own snapshot, which is what lets the
  -- check below see a writer that was still in flight when the peek ran. Under REPEATABLE
  -- READ the snapshot never advances, so a deferred change would never be released.
  if current_setting('transaction_isolation') <> 'read committed' then
    raise exception 'realtime.settled_changes requires READ COMMITTED';
  end if;

  -- The peek and the read below cover the same WAL, so the read cannot reach a commit the
  -- check never saw.
  upto := pg_current_wal_flush_lsn();

  -- One entry per transaction, in commit order: its xid and the position of its first
  -- change. The peek uses the caller's own options, so max_changes counts exactly what the
  -- read counts. A non-transactional logical message is emitted as soon as it is decoded,
  -- tagged with the xid of whatever transaction wrote it, so it does not mark where that
  -- transaction starts.
  select coalesce(sum(g.n), 0),
         array_agg(g.x order by g.first) filter (where g.first is not null),
         array_agg(g.first order by g.first) filter (where g.first is not null)
    into total, xids, starts
    from (
      select p.xid as x, count(*) as n,
             min(p.ord) filter (where not case
               when starts_with(p.data, '{"action":"M"') then (p.data::jsonb->>'transactional')::boolean is false
               else false
             end) as first
      from pg_logical_slot_peek_changes(slot_name, upto, max_changes, variadic opts)
           with ordinality as p(lsn, xid, data, ord)
      group by p.xid
    ) g;

  -- Nothing for the caller, but the slot still has to move past what the peek covered.
  if total = 0 then
    perform pg_replication_slot_advance(slot_name, upto);
    return;
  end if;

  if xids is not null then
    -- Taken after the peek is materialized, so a writer that was still in flight during
    -- decoding is guaranteed to show up here.
    snapshot := pg_current_snapshot();

    -- A commit record reaches the WAL before the writer leaves the proc array, so a change
    -- can be decoded while its row is invisible. apply_rls would resolve a policy against a
    -- row it cannot see and authorize it for nobody, while the read consumed it regardless.
    --
    -- xip lists transactions running when the snapshot was taken. It does not cover a writer
    -- whose xid sits at or beyond xmax, which never appears there, so the horizon is checked
    -- too. age() counts backwards from the current xid and so compares correctly across
    -- wraparound.
    select coalesce(array_agg(running.x::xid), array[]::xid[])
      into running_xids
      from pg_snapshot_xip(snapshot) running(x);
    xmax_age := age(pg_snapshot_xmax(snapshot)::xid);

    select min(u.s) into cut
      from unnest(xids, starts) as u(x, s)
      where u.x = any(running_xids) or age(u.x) <= xmax_age;
  end if;

  -- The read stops right after the commit that brings its count to upto_nchanges, so the
  -- count of changes in front of the first unsettled transaction stops it just before that
  -- transaction.
  if cut is null then
    return query
      select p.* from pg_logical_slot_get_changes(slot_name, upto, max_changes, variadic opts) p;
  elsif cut > 1 then
    return query
      select p.* from pg_logical_slot_get_changes(slot_name, upto, (cut - 1)::int, variadic opts) p;
  end if;
end;
$$;


--
-- Name: subscription_check_filters(); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.subscription_check_filters() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
declare
    col_names text[] = coalesce(
            array_agg(a.attname order by a.attnum),
            '{}'::text[]
        )
        from
            pg_catalog.pg_attribute a
        where
            a.attrelid = new.entity
            and a.attnum > 0
            and not a.attisdropped
            and pg_catalog.has_column_privilege(
                (new.claims ->> 'role'),
                a.attrelid,
                a.attnum,
                'SELECT'
            );
    filter realtime.user_defined_filter;
    col_type regtype;
    in_val jsonb;
    selected_col text;
begin
    for filter in select * from unnest(new.filters) loop
        if not filter.column_name = any(col_names) then
            raise exception 'invalid column for filter %', filter.column_name;
        end if;

        col_type = (
            select atttypid::regtype
            from pg_catalog.pg_attribute
            where attrelid = new.entity
                  and attname = filter.column_name
        );
        if col_type is null then
            raise exception 'failed to lookup type for column %', filter.column_name;
        end if;

        if filter.op = 'in'::realtime.equality_op then
            in_val = realtime.cast(filter.value, (col_type::text || '[]')::regtype);
            if coalesce(jsonb_array_length(in_val), 0) > 100 then
                raise exception 'too many values for `in` filter. Maximum 100';
            end if;
        elsif filter.op = 'is'::realtime.equality_op then
            -- `is` requires a keyword RHS rather than a typed literal
            if filter.value not in ('null', 'true', 'false', 'unknown') then
                raise exception 'invalid value for is filter: must be null, true, false, or unknown';
            end if;
            -- IS NULL works for any type, but IS TRUE/FALSE/UNKNOWN require a boolean
            -- operand. Reject the non-null keywords on non-boolean columns here so they
            -- don't abort apply_rls at WAL time.
            if filter.value <> 'null' and col_type <> 'boolean'::regtype then
                raise exception 'is % filter requires a boolean column, got %', filter.value, col_type::text;
            end if;
        elsif filter.op in ('like'::realtime.equality_op, 'ilike'::realtime.equality_op) then
            -- like/ilike apply the text pattern operator (~~); reject column types that
            -- have no such operator instead of failing at WAL time
            if not exists (
                select 1 from pg_catalog.pg_operator
                where oprname = '~~' and oprleft = col_type
            ) then
                raise exception 'operator % requires a text-compatible column type, got %', filter.op::text, col_type::text;
            end if;
        elsif filter.op in ('match'::realtime.equality_op, 'imatch'::realtime.equality_op) then
            -- match/imatch apply the regex operators ~ / ~*; reject column types that have
            -- no such operator (e.g. integer) instead of failing at WAL time, mirroring the
            -- like/ilike guard above.
            if not exists (
                select 1 from pg_catalog.pg_operator
                where oprname = case when filter.op = 'imatch'::realtime.equality_op then '~*' else '~' end
                  and oprleft = col_type
                  and oprright = col_type
                  and oprresult = 'boolean'::regtype
            ) then
                raise exception 'operator % requires a text-compatible column type, got %', filter.op::text, col_type::text;
            end if;
            -- validate the regex eagerly so a bad pattern is rejected here, not inside
            -- apply_rls where it would abort the WAL stream for the entity
            begin
                perform '' ~ filter.value;
            exception when others then
                raise exception 'invalid regular expression for % filter: %', filter.op::text, sqlerrm;
            end;
        else
            -- eq/neq/lt/lte/gt/gte: value must be coercable to the type
            perform realtime.cast(filter.value, col_type);
        end if;
    end loop;

    if new.selected_columns is not null then
        for selected_col in select * from unnest(new.selected_columns) loop
            if not selected_col = any(col_names) then
                raise exception 'invalid column for select %', selected_col;
            end if;
        end loop;
    end if;

    -- Apply consistent order to filters so the unique constraint can't be tricked by a
    -- different filter order. negate is part of the sort key.
    new.filters = coalesce(
        array_agg(f order by f.column_name, f.op, f.value, f.negate),
        '{}'
    ) from unnest(new.filters) f;

    -- Normalize selected_columns order so ARRAY['a','b'] and ARRAY['b','a'] are treated
    -- as the same subscription group in apply_rls. Preserve an empty array as '{}'
    -- ("primary keys only") so it stays distinct from NULL ("all columns"); array_agg
    -- over an empty set would otherwise collapse '{}' back to NULL.
    if new.selected_columns is not null then
        new.selected_columns = coalesce(
            (
                select array_agg(c order by c)
                from unnest(new.selected_columns) c
            ),
            '{}'::text[]
        );
    end if;

    return new;
end;
$$;


--
-- Name: to_regrole(text); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.to_regrole(role_name text) RETURNS regrole
    LANGUAGE sql IMMUTABLE
    AS $$ select role_name::regrole $$;


--
-- Name: topic(); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.topic() RETURNS text
    LANGUAGE sql STABLE
    AS $$
select nullif(current_setting('realtime.topic', true), '')::text;
$$;


--
-- Name: wal2json_escape_identifier(text); Type: FUNCTION; Schema: realtime; Owner: -
--

CREATE FUNCTION realtime.wal2json_escape_identifier(name text) RETURNS text
    LANGUAGE sql IMMUTABLE STRICT
    AS $$
  -- Prefix `\`, `,`, `.`, and any whitespace with `\`
  SELECT regexp_replace(name, '([\\,.[:space:]])', '\\\1', 'g')
$$;


--
-- Name: allow_any_operation(text[]); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.allow_any_operation(expected_operations text[]) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
  WITH current_operation AS (
    SELECT storage.operation() AS raw_operation
  ),
  normalized AS (
    SELECT CASE
      WHEN raw_operation LIKE 'storage.%' THEN substr(raw_operation, 9)
      ELSE raw_operation
    END AS current_operation
    FROM current_operation
  )
  SELECT EXISTS (
    SELECT 1
    FROM normalized n
    CROSS JOIN LATERAL unnest(expected_operations) AS expected_operation
    WHERE expected_operation IS NOT NULL
      AND expected_operation <> ''
      AND n.current_operation = CASE
        WHEN expected_operation LIKE 'storage.%' THEN substr(expected_operation, 9)
        ELSE expected_operation
      END
  );
$$;


--
-- Name: allow_only_operation(text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.allow_only_operation(expected_operation text) RETURNS boolean
    LANGUAGE sql STABLE
    AS $$
  WITH current_operation AS (
    SELECT storage.operation() AS raw_operation
  ),
  normalized AS (
    SELECT
      CASE
        WHEN raw_operation LIKE 'storage.%' THEN substr(raw_operation, 9)
        ELSE raw_operation
      END AS current_operation,
      CASE
        WHEN expected_operation LIKE 'storage.%' THEN substr(expected_operation, 9)
        ELSE expected_operation
      END AS requested_operation
    FROM current_operation
  )
  SELECT CASE
    WHEN requested_operation IS NULL OR requested_operation = '' THEN FALSE
    ELSE COALESCE(current_operation = requested_operation, FALSE)
  END
  FROM normalized;
$$;


--
-- Name: can_insert_object(text, text, uuid, jsonb); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.can_insert_object(bucketid text, name text, owner uuid, metadata jsonb) RETURNS void
    LANGUAGE plpgsql
    AS $$
BEGIN
  INSERT INTO "storage"."objects" ("bucket_id", "name", "owner", "metadata") VALUES (bucketid, name, owner, metadata);
  -- hack to rollback the successful insert
  RAISE sqlstate 'PT200' using
  message = 'ROLLBACK',
  detail = 'rollback successful insert';
END
$$;


--
-- Name: delete_lifecycle_objects(uuid[]); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.delete_lifecycle_objects(object_ids uuid[]) RETURNS TABLE(id uuid, is_delete_marker boolean, metadata jsonb)
    LANGUAGE plpgsql
    AS $$
DECLARE
    object_id uuid;
    deleted_row storage.objects%ROWTYPE;
    deleted_ids uuid[];
    deleted_markers boolean[];
    deleted_metadata jsonb[];
    bulk_deleted boolean := false;
BEGIN
    -- Surface pre-existing deferred violations instead of treating them as blocked rows.
    SET CONSTRAINTS ALL IMMEDIATE;
    PERFORM set_config('storage.allow_delete_query', 'true', true);

    -- One subxact keeps the subxid cache from overflowing; rows return only once it commits.
    BEGIN
        WITH deleted AS (
            DELETE FROM storage.objects AS object_row
              WHERE object_row.id = ANY(object_ids) AND object_row.archived_at IS NOT NULL
              RETURNING object_row.id, object_row.is_delete_marker, object_row.metadata
        )
        SELECT array_agg(deleted.id), array_agg(deleted.is_delete_marker), array_agg(deleted.metadata)
          INTO deleted_ids, deleted_markers, deleted_metadata
          FROM deleted;
        bulk_deleted := true;
    EXCEPTION
        WHEN OTHERS THEN
            -- User triggers may use insufficient_privilege to block a row.
            IF SQLSTATE <> '42501' AND left(SQLSTATE, 2) IN ('08', '40', '42', '53', '55', '57', '58', 'XX') THEN
                RAISE;
            END IF;
    END;
    IF bulk_deleted THEN
        RETURN QUERY SELECT * FROM unnest(deleted_ids, deleted_markers, deleted_metadata);
        RETURN;
    END IF;

    FOREACH object_id IN ARRAY object_ids LOOP
        BEGIN
            DELETE FROM storage.objects AS object_row
              WHERE object_row.id = object_id AND object_row.archived_at IS NOT NULL
              RETURNING object_row.* INTO deleted_row;
            IF FOUND THEN
                id := deleted_row.id;
                is_delete_marker := deleted_row.is_delete_marker;
                metadata := deleted_row.metadata;
                RETURN NEXT;
            END IF;
        EXCEPTION
            WHEN OTHERS THEN
                IF SQLSTATE <> '42501' AND left(SQLSTATE, 2) IN ('08', '40', '42', '53', '55', '57', '58', 'XX') THEN
                    RAISE;
                END IF;
        END;
    END LOOP;
END;
$$;


--
-- Name: enforce_bucket_lifecycle_service_role(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.enforce_bucket_lifecycle_service_role() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
  IF current_user::text IS DISTINCT FROM TG_ARGV[0] THEN
    -- Keep this check AFTER caller RLS accepts the proposed row. The API
    -- recognizes this exact signal after rolling back its permission probe.
    RAISE EXCEPTION 'bucket control columns may only be changed by the configured storage service role'
      USING ERRCODE = 'PST01',
            SCHEMA = TG_TABLE_SCHEMA,
            TABLE = TG_TABLE_NAME,
            CONSTRAINT = TG_NAME;
  END IF;

  RETURN NULL;
END;
$$;


--
-- Name: enforce_bucket_name_length(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.enforce_bucket_name_length() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
begin
    if length(new.name) > 100 then
        raise exception 'bucket name "%" is too long (% characters). Max is 100.', new.name, length(new.name);
    end if;
    return new;
end;
$$;


--
-- Name: enforce_versioning_status_transition(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.enforce_versioning_status_transition() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.versioning_status = OLD.versioning_status THEN
        RETURN NEW;
    END IF;

    IF NEW.versioning_status = 'DISABLED' OR
       (OLD.versioning_status = 'DISABLED' AND NEW.versioning_status = 'SUSPENDED') THEN
        RAISE EXCEPTION 'Cannot transition bucket versioning status from % to %',
            OLD.versioning_status, NEW.versioning_status;
    END IF;

    RETURN NEW;
END;
$$;


--
-- Name: extension(text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.extension(name text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $$
    SELECT reverse(split_part(reverse((string_to_array(name, '/'))[array_length(string_to_array(name, '/'), 1)]), '.', 1))
$$;


--
-- Name: filename(text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.filename(name text) RETURNS text
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $$
    SELECT (string_to_array(name, '/'))[array_length(string_to_array(name, '/'), 1)]
$$;


--
-- Name: foldername(text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.foldername(name text) RETURNS text[]
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $$
    SELECT (string_to_array(name, '/'))[1 : array_length(string_to_array(name, '/'), 1) - 1]
$$;


--
-- Name: get_common_prefix(text, text, text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.get_common_prefix(p_key text, p_prefix text, p_delimiter text) RETURNS text
    LANGUAGE sql IMMUTABLE
    AS $$
SELECT CASE
    WHEN p_delimiter <> ''
         AND position(p_delimiter IN substring(p_key FROM length(p_prefix) + 1)) > 0
    THEN left(
        p_key,
        length(p_prefix)
            + position(p_delimiter IN substring(p_key FROM length(p_prefix) + 1))
            + length(p_delimiter) - 1
    )
    ELSE NULL
END;
$$;


--
-- Name: get_size_by_bucket(text, text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.get_size_by_bucket(noncurrent_versions text DEFAULT 'include'::text, delete_markers text DEFAULT 'include'::text) RETURNS TABLE(size bigint, bucket_id text)
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    -- COALESCE first: NULL NOT IN (...) evaluates to NULL (not TRUE), so a
    -- bare NOT IN check silently leaves an explicit NULL argument unreset.
    noncurrent_versions := COALESCE(noncurrent_versions, 'include');
    delete_markers := COALESCE(delete_markers, 'include');
    IF noncurrent_versions NOT IN ('exclude', 'only', 'include') THEN
        noncurrent_versions := 'include';
    END IF;
    IF delete_markers NOT IN ('exclude', 'only', 'include') THEN
        delete_markers := 'include';
    END IF;

    return query
        select sum((metadata->>'size')::bigint)::bigint as size, obj.bucket_id
        from "storage".objects as obj
        where (noncurrent_versions != 'exclude' OR obj.archived_at IS NULL)
          and (noncurrent_versions != 'only' OR obj.archived_at IS NOT NULL)
          and (delete_markers != 'exclude' OR NOT obj.is_delete_marker)
          and (delete_markers != 'only' OR obj.is_delete_marker)
        group by obj.bucket_id;
END
$$;


--
-- Name: list_multipart_uploads_with_delimiter(text, text, text, integer, text, text, text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.list_multipart_uploads_with_delimiter(bucket_id text, prefix_param text, delimiter_param text, max_keys integer DEFAULT 100, next_key_token text DEFAULT ''::text, next_upload_token text DEFAULT ''::text, raw_prefix_param text DEFAULT NULL::text) RETURNS TABLE(key text, id text, created_at timestamp with time zone)
    LANGUAGE sql STABLE
    AS $_$
WITH candidates AS (
    SELECT
        upload.key AS object_key,
        CASE
            WHEN position($3 IN substring(upload.key FROM length(coalesce($7, $2)) + 1)) > 0
            THEN left(
                upload.key,
                length(coalesce($7, $2))
                    + position($3 IN substring(upload.key FROM length(coalesce($7, $2)) + 1))
                    + length($3) - 1
            )
            ELSE upload.key
        END AS result_key,
        upload.id,
        upload.created_at,
        position($3 IN substring(upload.key FROM length(coalesce($7, $2)) + 1)) > 0 AS is_common_prefix
    FROM storage.s3_multipart_uploads AS upload
    WHERE upload.bucket_id = $1
      AND upload.key COLLATE "C" LIKE $2 || '%'
), filtered AS (
    SELECT candidate.*
    FROM candidates AS candidate
    WHERE $5 = ''
       OR candidate.result_key COLLATE "C" > $5
       OR (
           candidate.result_key COLLATE "C" = $5
           AND NOT candidate.is_common_prefix
           AND $6 <> ''
           -- A completed or aborted marker repeats the remaining same-key uploads.
           AND COALESCE(
               (candidate.created_at, candidate.id COLLATE "C") > (
                   SELECT marker.created_at, marker.id COLLATE "C"
                   FROM storage.s3_multipart_uploads AS marker
                   WHERE marker.bucket_id = $1
                     AND marker.key COLLATE "C" = $5
                     AND marker.id = $6
               ),
               TRUE
           )
       )
), ranked AS (
    SELECT
        filtered.*,
        row_number() OVER (
            PARTITION BY filtered.result_key COLLATE "C"
            ORDER BY filtered.created_at, filtered.id COLLATE "C"
        ) AS prefix_rank
    FROM filtered
)
SELECT ranked.result_key, ranked.id, ranked.created_at
FROM ranked
WHERE NOT ranked.is_common_prefix OR ranked.prefix_rank = 1
ORDER BY ranked.result_key COLLATE "C", ranked.created_at, ranked.id COLLATE "C"
LIMIT $4;
$_$;


--
-- Name: list_objects_with_delimiter(text, text, text, integer, text, text, text, text, text, timestamp with time zone, text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.list_objects_with_delimiter(_bucket_id text, prefix_param text, delimiter_param text, max_keys integer DEFAULT 100, start_after text DEFAULT ''::text, next_token text DEFAULT ''::text, sort_order text DEFAULT 'asc'::text, noncurrent_versions text DEFAULT 'exclude'::text, delete_markers text DEFAULT 'exclude'::text, next_token_archived_at timestamp with time zone DEFAULT NULL::timestamp with time zone, next_token_version text DEFAULT ''::text) RETURNS TABLE(name text, id uuid, metadata jsonb, updated_at timestamp with time zone, created_at timestamp with time zone, last_accessed_at timestamp with time zone, version text, archived_at timestamp with time zone, is_delete_marker boolean, is_versioned boolean)
    LANGUAGE plpgsql STABLE
    AS $_$
DECLARE
    v_peek_name TEXT;
    v_current RECORD;
    v_common_prefix TEXT;

    -- Configuration
    v_is_asc BOOLEAN;
    v_prefix TEXT;
    v_start TEXT;
    v_start_relative TEXT;
    v_upper_bound TEXT;
    v_file_batch_size INT;
    v_version_filter TEXT;

    -- true when noncurrent_versions can return >1 row per name; keeps them
    -- ordered most-recent-first and lets pagination resume mid-key
    v_multi_row BOOLEAN;
    v_name_order TEXT;
    v_exact_range_predicate TEXT;
    v_strict_range_predicate TEXT;
    v_inclusive_range_predicate TEXT;

    -- Seek state for the current name. archived_at is normalized to JavaScript's
    -- millisecond precision and version breaks ties within the same millisecond.
    -- Current rows use 'infinity'; NULL means no tiebreak has been established.
    v_next_seek TEXT;
    v_next_seek_at TIMESTAMPTZ;
    v_next_seek_version TEXT;
    v_next_seek_strict BOOLEAN := false;
    v_cursor_is_folder BOOLEAN;
    v_count INT := 0;
    v_previous_seek TEXT;
    v_previous_seek_at TIMESTAMPTZ;
    v_previous_seek_version TEXT;
    v_previous_count INT;

    -- Dynamic SQL for batch query only
    v_batch_query TEXT;
    v_batch_query_strict TEXT;
    v_delete_marker_peek_query TEXT;
    v_delete_marker_peek_query_strict TEXT;

BEGIN
    -- ========================================================================
    -- INITIALIZATION
    -- ========================================================================
    v_is_asc := lower(coalesce(sort_order, 'asc')) = 'asc';
    v_prefix := coalesce(prefix_param, '');
    v_start := CASE WHEN coalesce(next_token, '') <> '' THEN next_token ELSE coalesce(start_after, '') END;
    v_file_batch_size := LEAST(GREATEST(max_keys * 2, 100), 1000);
    v_next_seek_at := NULL;
    v_next_seek_version := '';

    -- COALESCE first: NULL NOT IN (...) evaluates to NULL (not TRUE), so a
    -- bare NOT IN check silently leaves an explicit NULL argument unreset.
    noncurrent_versions := COALESCE(noncurrent_versions, 'exclude');
    delete_markers := COALESCE(delete_markers, 'exclude');
    IF noncurrent_versions NOT IN ('exclude', 'only', 'include') THEN
        noncurrent_versions := 'exclude';
    END IF;
    IF delete_markers NOT IN ('exclude', 'only', 'include') THEN
        delete_markers := 'exclude';
    END IF;

    v_multi_row := noncurrent_versions IN ('only', 'include');
    v_name_order := CASE WHEN v_is_asc THEN 'ASC' ELSE 'DESC' END;

    v_version_filter := '';
    IF noncurrent_versions = 'exclude' THEN
        v_version_filter := v_version_filter || ' AND o.archived_at IS NULL';
    ELSIF noncurrent_versions = 'only' THEN
        v_version_filter := v_version_filter || ' AND o.archived_at IS NOT NULL';
    END IF;
    IF delete_markers = 'exclude' THEN
        v_version_filter := v_version_filter || ' AND NOT o.is_delete_marker';
    ELSIF delete_markers = 'only' THEN
        v_version_filter := v_version_filter || ' AND o.is_delete_marker';
    END IF;

    -- Calculate upper bound for prefix filtering (bytewise, using COLLATE "C")
    IF v_prefix = '' THEN
        v_upper_bound := NULL;
    ELSE
        v_upper_bound := left(v_prefix, -1) || chr(ascii(right(v_prefix, 1)) + 1);
    END IF;

    -- Keep caller-provided cursors inside the requested prefix range.
    IF v_start <> '' AND v_upper_bound IS NOT NULL THEN
        IF v_is_asc THEN
            IF v_start COLLATE "C" < v_prefix COLLATE "C" THEN
                v_start := '';
            ELSIF v_start COLLATE "C" >= v_upper_bound COLLATE "C" THEN
                RETURN;
            END IF;
        ELSE
            IF v_start COLLATE "C" < v_prefix COLLATE "C" THEN
                RETURN;
            ELSIF v_start COLLATE "C" >= v_upper_bound COLLATE "C" THEN
                v_start := '';
            END IF;
        END IF;
    END IF;

    v_start_relative := substring(v_start FROM length(v_prefix) + 1);

    -- Direction affects only the indexed name range and its ordering. Cursor
    -- state transitions and within-key version ordering stay shared.
    IF v_is_asc THEN
        v_exact_range_predicate := 'TRUE';
        v_strict_range_predicate := 'o.name COLLATE "C" > $2';
        v_inclusive_range_predicate := 'o.name COLLATE "C" >= $2';
        IF v_upper_bound IS NOT NULL THEN
            v_exact_range_predicate := 'o.name COLLATE "C" < $3';
            v_strict_range_predicate := v_strict_range_predicate || ' AND o.name COLLATE "C" < $3';
            v_inclusive_range_predicate := v_inclusive_range_predicate || ' AND o.name COLLATE "C" < $3';
        END IF;
    ELSE
        v_exact_range_predicate := 'TRUE';
        v_strict_range_predicate := 'o.name COLLATE "C" < $2';
        v_inclusive_range_predicate := 'o.name COLLATE "C" < $2';
        IF v_prefix <> '' THEN
            v_exact_range_predicate := 'o.name COLLATE "C" >= $3';
            v_strict_range_predicate := v_strict_range_predicate || ' AND o.name COLLATE "C" >= $3';
            v_inclusive_range_predicate := v_inclusive_range_predicate || ' AND o.name COLLATE "C" >= $3';
        END IF;
    END IF;

    -- Build batch query (dynamic SQL - called infrequently, amortized over many rows)
    -- The multi-row order matches the externally serialized cursor exactly:
    -- archived_at at millisecond precision, then version as the final tiebreak.
    --
    -- When v_multi_row, the seek is a keyset tuple comparison ("name > $2 OR
    -- (name = $2 AND tiebreak)") - Postgres won't split that OR into indexable
    -- form (confirmed even with fully literal values), so as one WHERE clause
    -- it forces a full bucket scan filtered row-by-row. Splitting it into two
    -- independently-indexable branches (exact name match with the tiebreak
    -- filter, vs. strictly-past names) combined with UNION ALL lets each
    -- branch keep name as a real index condition; the outer ORDER BY/LIMIT
    -- re-merges them into the same page the single query used to produce.
    IF v_multi_row THEN
        v_batch_query := format(
            $sql$
            SELECT *
            FROM (
                (
                    SELECT o.name, o.id, o.updated_at, o.created_at,
                           o.last_accessed_at, o.metadata, o.version,
                           o.archived_at, o.is_delete_marker, o.is_versioned
                    FROM storage.objects o
                    WHERE o.bucket_id = $1
                      AND o.name COLLATE "C" = $2
                      AND %s
                      AND NOT $7::boolean
                      AND (
                          $5::timestamptz IS NULL
                          OR COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) < $5
                          OR (
                              COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) = $5
                              AND COALESCE(o.version, '') > $6
                          )
                      )
                      %s
                    ORDER BY
                        COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) DESC,
                        COALESCE(o.version, '') ASC
                    LIMIT $4
                )
                UNION ALL
                (
                    SELECT o.name, o.id, o.updated_at, o.created_at,
                           o.last_accessed_at, o.metadata, o.version,
                           o.archived_at, o.is_delete_marker, o.is_versioned
                    FROM storage.objects o
                    WHERE o.bucket_id = $1
                      AND %s
                      %s
                    ORDER BY
                        o.name COLLATE "C" %s,
                        COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) DESC,
                        COALESCE(o.version, '') ASC
                    LIMIT $4
                )
            ) sub
            ORDER BY
                sub.name COLLATE "C" %s,
                COALESCE(date_trunc('milliseconds', sub.archived_at), 'infinity'::timestamptz) DESC,
                COALESCE(sub.version, '') ASC
            LIMIT $4
            $sql$,
            v_exact_range_predicate,
            v_version_filter,
            v_strict_range_predicate,
            v_version_filter,
            v_name_order,
            v_name_order
        );
    ELSE
        v_batch_query := format(
            $sql$
            SELECT o.name, o.id, o.updated_at, o.created_at,
                   o.last_accessed_at, o.metadata, o.version,
                   o.archived_at, o.is_delete_marker, o.is_versioned
            FROM storage.objects o
            WHERE o.bucket_id = $1
              AND %s
              %s
            ORDER BY o.name COLLATE "C" %s, o.archived_at DESC
            LIMIT $4
            $sql$,
            v_inclusive_range_predicate,
            v_version_filter,
            v_name_order
        );

        -- Strict counterpart of the query above: used once the single-row
        -- ASC batch advance (below) has left v_next_seek pointing at the
        -- last row already emitted, so an inclusive predicate would
        -- re-match it forever. Only single-row mode ever sets strict mode,
        -- so this variant is never needed when v_multi_row.
        v_batch_query_strict := format(
            $sql$
            SELECT o.name, o.id, o.updated_at, o.created_at,
                   o.last_accessed_at, o.metadata, o.version,
                   o.archived_at, o.is_delete_marker, o.is_versioned
            FROM storage.objects o
            WHERE o.bucket_id = $1
              AND %s
              %s
            ORDER BY o.name COLLATE "C" %s, o.archived_at DESC
            LIMIT $4
            $sql$,
            v_strict_range_predicate,
            v_version_filter,
            v_name_order
        );
    END IF;

    -- The static peek predicates cannot use the partial delete-marker index
    -- once PL/pgSQL switches to a generic plan because whether
    -- is_delete_marker is required remains parameter-dependent. Reuse the
    -- already-specialized batch query with a one-row limit for this sparse
    -- filter so the plan sees a literal `o.is_delete_marker` predicate.
    IF delete_markers = 'only' THEN
        v_delete_marker_peek_query :=
            'SELECT marker_page.name FROM (' || v_batch_query || ') marker_page LIMIT 1';
        IF NOT v_multi_row THEN
            v_delete_marker_peek_query_strict :=
                'SELECT marker_page.name FROM (' || v_batch_query_strict || ') marker_page LIMIT 1';
        END IF;
    END IF;

    -- ========================================================================
    -- SEEK INITIALIZATION: Determine starting position
    -- ========================================================================
    IF v_start = '' THEN
        IF v_is_asc THEN
            v_next_seek := v_prefix;
        ELSE
            -- DESC without cursor performs one specialized initial seek so
            -- partial current-version and delete-marker indexes remain available.
            EXECUTE format(
                'SELECT o.name FROM storage.objects o WHERE o.bucket_id = $1%s%s ORDER BY o.name COLLATE "C" DESC LIMIT 1',
                CASE WHEN v_upper_bound IS NOT NULL
                    THEN ' AND o.name COLLATE "C" >= $2 AND o.name COLLATE "C" < $3'
                    ELSE ''
                END,
                v_version_filter
            )
            INTO v_next_seek
            USING _bucket_id, v_prefix, v_upper_bound;

            IF v_next_seek IS NOT NULL THEN
                v_next_seek := v_next_seek || delimiter_param;
            ELSE
                RETURN;
            END IF;
        END IF;
    ELSE
        -- Folder continuation tokens retain their trailing delimiter. A
        -- delimiter-less startAfter is always a literal key boundary.
        v_cursor_is_folder := delimiter_param <> ''
            AND v_start_relative <> ''
            AND right(v_start_relative, length(delimiter_param)) = delimiter_param;

        IF v_cursor_is_folder THEN
            v_next_seek := CASE
                WHEN right(v_start, length(delimiter_param)) = delimiter_param
                    THEN v_start
                ELSE v_start || delimiter_param
            END;
            IF v_is_asc THEN
                v_next_seek := left(v_next_seek, -1)
                    || chr(ascii(right(v_next_seek, 1)) + 1);
            END IF;
            v_next_seek_strict := NOT v_is_asc;
        ELSE
            -- leaf object: when v_multi_row, stay on v_start with the
            -- caller-supplied tiebreak so a page boundary mid-key resumes
            -- that key's remaining rows instead of skipping them. Truncate
            -- to milliseconds like every other v_next_seek_at assignment -
            -- harmless today since object.ts's cursor always round-trips
            -- through JS Date first, but this shouldn't rely on that.
            IF v_multi_row THEN
                v_next_seek := v_start;
                v_next_seek_at := date_trunc('milliseconds', next_token_archived_at);
                v_next_seek_version := coalesce(next_token_version, '');
                v_next_seek_strict := coalesce(next_token, '') = '';
            ELSIF v_is_asc THEN
                v_next_seek := v_start;
                v_next_seek_strict := true;
            ELSE
                v_next_seek := v_start;
            END IF;
        END IF;
    END IF;

    -- ========================================================================
    -- MAIN LOOP: Hybrid peek-then-batch algorithm
    -- Uses STATIC SQL for peek (hot path) and DYNAMIC SQL for batch
    -- ========================================================================
    LOOP
        EXIT WHEN v_count >= max_keys;

        v_previous_seek := v_next_seek;
        v_previous_seek_at := v_next_seek_at;
        v_previous_seek_version := v_next_seek_version;
        v_previous_count := v_count;

        -- STEP 1: PEEK using STATIC SQL (plan cached, very fast)
        -- v_multi_row is branched here (rather than folded into the WHERE
        -- clause as a bound parameter) so each concrete query keeps an
        -- unconditional seek predicate - once PL/pgSQL switches to its
        -- cached generic plan (after 5 calls), a parameter-gated
        -- "(NOT v_multi_row AND name >= $x) OR (v_multi_row AND ...)"
        -- predicate stops the planner from using name as an index
        -- condition at all, degrading every subsequent peek to a full
        -- index scan filtered row-by-row instead of a bounded range scan.
        -- v_multi_row's seek predicate is a keyset tuple comparison
        -- ("name > x OR (name = x AND tiebreak)") - Postgres does not
        -- split this OR into indexable form even with fully literal
        -- values, so it falls back to a full scan filtered row-by-row.
        -- Splitting it into two independently-indexable branches (exact
        -- name match with the tiebreak filter, vs. strictly-past name)
        -- combined with UNION ALL lets each branch keep name as a real
        -- index condition; the outer ORDER BY/LIMIT picks whichever of
        -- the (at most 2) rows sorts first.
        IF delete_markers = 'only' THEN
            EXECUTE CASE WHEN v_next_seek_strict AND NOT v_multi_row
                THEN v_delete_marker_peek_query_strict
                ELSE v_delete_marker_peek_query
            END
                INTO v_peek_name
                USING _bucket_id, v_next_seek,
                    CASE WHEN v_is_asc THEN COALESCE(v_upper_bound, v_prefix) ELSE v_prefix END,
                    1, v_next_seek_at, v_next_seek_version, v_next_seek_strict;
        ELSIF v_multi_row THEN
            IF v_is_asc THEN
                IF v_upper_bound IS NOT NULL THEN
                    SELECT sub.name INTO v_peek_name FROM (
                        (SELECT o.name FROM storage.objects o
                         WHERE o.bucket_id = _bucket_id AND o.name COLLATE "C" = v_next_seek
                           AND o.name COLLATE "C" < v_upper_bound
                           AND NOT v_next_seek_strict
                           AND (v_next_seek_at IS NULL
                                OR COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) < v_next_seek_at
                                OR (COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) = v_next_seek_at
                                    AND COALESCE(o.version, '') > v_next_seek_version))
                           AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                           AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                           AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                           AND (delete_markers != 'only' OR o.is_delete_marker)
                         ORDER BY COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) DESC, COALESCE(o.version, '') ASC LIMIT 1)
                        UNION ALL
                        (SELECT o.name FROM storage.objects o
                         WHERE o.bucket_id = _bucket_id AND o.name COLLATE "C" > v_next_seek AND o.name COLLATE "C" < v_upper_bound
                           AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                           AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                           AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                           AND (delete_markers != 'only' OR o.is_delete_marker)
                         ORDER BY o.name COLLATE "C" ASC LIMIT 1)
                    ) sub ORDER BY sub.name COLLATE "C" ASC LIMIT 1;
                ELSE
                    SELECT sub.name INTO v_peek_name FROM (
                        (SELECT o.name FROM storage.objects o
                         WHERE o.bucket_id = _bucket_id AND o.name COLLATE "C" = v_next_seek
                           AND NOT v_next_seek_strict
                           AND (v_next_seek_at IS NULL
                                OR COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) < v_next_seek_at
                                OR (COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) = v_next_seek_at
                                    AND COALESCE(o.version, '') > v_next_seek_version))
                           AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                           AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                           AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                           AND (delete_markers != 'only' OR o.is_delete_marker)
                         ORDER BY COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) DESC, COALESCE(o.version, '') ASC LIMIT 1)
                        UNION ALL
                        (SELECT o.name FROM storage.objects o
                         WHERE o.bucket_id = _bucket_id AND o.name COLLATE "C" > v_next_seek
                           AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                           AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                           AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                           AND (delete_markers != 'only' OR o.is_delete_marker)
                         ORDER BY o.name COLLATE "C" ASC LIMIT 1)
                    ) sub ORDER BY sub.name COLLATE "C" ASC LIMIT 1;
                END IF;
            ELSE
                IF v_upper_bound IS NOT NULL THEN
                    SELECT sub.name INTO v_peek_name FROM (
                        (SELECT o.name FROM storage.objects o
                         WHERE o.bucket_id = _bucket_id AND o.name COLLATE "C" = v_next_seek
                           AND o.name COLLATE "C" >= v_prefix
                           AND NOT v_next_seek_strict
                           AND (v_next_seek_at IS NULL
                                OR COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) < v_next_seek_at
                                OR (COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) = v_next_seek_at
                                    AND COALESCE(o.version, '') > v_next_seek_version))
                           AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                           AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                           AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                           AND (delete_markers != 'only' OR o.is_delete_marker)
                         ORDER BY COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) DESC, COALESCE(o.version, '') ASC LIMIT 1)
                        UNION ALL
                        (SELECT o.name FROM storage.objects o
                         WHERE o.bucket_id = _bucket_id AND o.name COLLATE "C" < v_next_seek AND o.name COLLATE "C" >= v_prefix
                           AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                           AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                           AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                           AND (delete_markers != 'only' OR o.is_delete_marker)
                         ORDER BY o.name COLLATE "C" DESC LIMIT 1)
                    ) sub ORDER BY sub.name COLLATE "C" DESC LIMIT 1;
                ELSE
                    SELECT sub.name INTO v_peek_name FROM (
                        (SELECT o.name FROM storage.objects o
                         WHERE o.bucket_id = _bucket_id AND o.name COLLATE "C" = v_next_seek
                           AND NOT v_next_seek_strict
                           AND (v_next_seek_at IS NULL
                                OR COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) < v_next_seek_at
                                OR (COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) = v_next_seek_at
                                    AND COALESCE(o.version, '') > v_next_seek_version))
                           AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                           AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                           AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                           AND (delete_markers != 'only' OR o.is_delete_marker)
                         ORDER BY COALESCE(date_trunc('milliseconds', o.archived_at), 'infinity'::timestamptz) DESC, COALESCE(o.version, '') ASC LIMIT 1)
                        UNION ALL
                        (SELECT o.name FROM storage.objects o
                         WHERE o.bucket_id = _bucket_id AND o.name COLLATE "C" < v_next_seek
                           AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                           AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                           AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                           AND (delete_markers != 'only' OR o.is_delete_marker)
                         ORDER BY o.name COLLATE "C" DESC LIMIT 1)
                    ) sub ORDER BY sub.name COLLATE "C" DESC LIMIT 1;
                END IF;
            END IF;
        ELSE
            -- Single-row mode is always noncurrent_versions='exclude'. Keep
            -- this predicate literal so generic plans use the current index.
            IF v_is_asc THEN
                IF v_next_seek_strict AND v_upper_bound IS NOT NULL THEN
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = _bucket_id
                      AND o.name COLLATE "C" > v_next_seek
                      AND o.name COLLATE "C" < v_upper_bound
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                      AND (delete_markers != 'only' OR o.is_delete_marker)
                    ORDER BY o.name COLLATE "C" ASC LIMIT 1;
                ELSIF v_next_seek_strict THEN
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = _bucket_id
                      AND o.name COLLATE "C" > v_next_seek
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                      AND (delete_markers != 'only' OR o.is_delete_marker)
                    ORDER BY o.name COLLATE "C" ASC LIMIT 1;
                ELSIF v_upper_bound IS NOT NULL THEN
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = _bucket_id
                      AND o.name COLLATE "C" >= v_next_seek
                      AND o.name COLLATE "C" < v_upper_bound
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                      AND (delete_markers != 'only' OR o.is_delete_marker)
                    ORDER BY o.name COLLATE "C" ASC LIMIT 1;
                ELSE
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = _bucket_id
                      AND o.name COLLATE "C" >= v_next_seek
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                      AND (delete_markers != 'only' OR o.is_delete_marker)
                    ORDER BY o.name COLLATE "C" ASC LIMIT 1;
                END IF;
            ELSE
                IF v_upper_bound IS NOT NULL THEN
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = _bucket_id
                      AND o.name COLLATE "C" < v_next_seek
                      AND o.name COLLATE "C" >= v_prefix
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                      AND (delete_markers != 'only' OR o.is_delete_marker)
                    ORDER BY o.name COLLATE "C" DESC LIMIT 1;
                ELSE
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = _bucket_id
                      AND o.name COLLATE "C" < v_next_seek
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                      AND (delete_markers != 'only' OR o.is_delete_marker)
                    ORDER BY o.name COLLATE "C" DESC LIMIT 1;
                END IF;
            END IF;
        END IF;

        EXIT WHEN v_peek_name IS NULL;

        -- STEP 2: Check if this is a FOLDER or FILE
        v_common_prefix := storage.get_common_prefix(v_peek_name, v_prefix, delimiter_param);

        IF v_common_prefix IS NOT NULL THEN
            -- FOLDER: Emit and skip to next folder (no heap access needed)
            name := v_common_prefix;
            id := NULL;
            updated_at := NULL;
            created_at := NULL;
            last_accessed_at := NULL;
            metadata := NULL;
            version := NULL;
            archived_at := NULL;
            is_delete_marker := NULL;
            is_versioned := NULL;
            RETURN NEXT;
            v_count := v_count + 1;

            -- Advance seek past the folder range
            IF v_is_asc THEN
                v_next_seek := left(v_common_prefix, -1)
                    || chr(ascii(right(v_common_prefix, 1)) + 1);
            ELSE
                v_next_seek := v_common_prefix;
            END IF;
            v_next_seek_at := NULL;
            v_next_seek_version := '';
            v_next_seek_strict := NOT v_is_asc;
        ELSE
            -- FILE: Batch fetch using DYNAMIC SQL (overhead amortized over many rows)
            -- For ASC: upper_bound is the exclusive upper limit (< condition)
            -- For DESC: prefix is the inclusive lower limit (>= condition)
            FOR v_current IN EXECUTE CASE WHEN v_next_seek_strict AND NOT v_multi_row THEN v_batch_query_strict ELSE v_batch_query END
                USING _bucket_id, v_next_seek,
                CASE WHEN v_is_asc THEN COALESCE(v_upper_bound, v_prefix) ELSE v_prefix END, v_file_batch_size, v_next_seek_at, v_next_seek_version,
                v_next_seek_strict
            LOOP
                v_common_prefix := storage.get_common_prefix(v_current.name, v_prefix, delimiter_param);

                IF v_common_prefix IS NOT NULL THEN
                    -- Hit a folder: exit batch, let peek handle it. Reset
                    -- strict mode too it may have been set by an earlier
                    -- row in this same batch (see the single-row ASC advance
                    -- below), and v_next_seek here is the folder-triggering
                    -- row's own name, which the next peek must find inclusively.
                    v_next_seek := CASE
                        WHEN v_is_asc THEN v_current.name
                        ELSE v_current.name || delimiter_param
                    END;
                    v_next_seek_at := NULL;
                    v_next_seek_version := '';
                    v_next_seek_strict := false;
                    EXIT;
                END IF;

                -- Emit file
                name := v_current.name;
                id := v_current.id;
                updated_at := v_current.updated_at;
                created_at := v_current.created_at;
                last_accessed_at := v_current.last_accessed_at;
                metadata := v_current.metadata;
                version := v_current.version;
                archived_at := v_current.archived_at;
                is_delete_marker := v_current.is_delete_marker;
                is_versioned := v_current.is_versioned;
                RETURN NEXT;
                v_count := v_count + 1;

                -- when v_multi_row, stay on this name and record its
                -- archived_at as the new tiebreak so remaining rows for the
                -- same key are picked up before moving to the next name
                IF v_multi_row THEN
                    v_next_seek := v_current.name;
                    v_next_seek_at := COALESCE(date_trunc('milliseconds', v_current.archived_at), 'infinity'::timestamptz);
                    v_next_seek_version := COALESCE(v_current.version, '');
                    v_next_seek_strict := false;
                ELSIF v_is_asc THEN
                    -- Appending the delimiter as a fake lexical successor
                    -- would skip a real key like `name || '!'` (or any
                    -- character sorting below the delimiter), which sorts
                    -- between `name` and `name || delimiter`. Track the real
                    -- name and mark the next comparison strict instead.
                    v_next_seek := v_current.name;
                    v_next_seek_strict := true;
                ELSE
                    v_next_seek := v_current.name;
                END IF;

                EXIT WHEN v_count >= max_keys;
            END LOOP;
        END IF;

        IF v_count = v_previous_count
           AND v_next_seek IS NOT DISTINCT FROM v_previous_seek
           AND v_next_seek_at IS NOT DISTINCT FROM v_previous_seek_at
           AND v_next_seek_version IS NOT DISTINCT FROM v_previous_seek_version THEN
            RAISE EXCEPTION 'storage.list_objects_with_delimiter made no progress at seek (%, %, %)',
                v_next_seek, v_next_seek_at, v_next_seek_version;
        END IF;
    END LOOP;
END;
$_$;


--
-- Name: operation(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.operation() RETURNS text
    LANGUAGE plpgsql STABLE
    AS $$
BEGIN
    RETURN current_setting('storage.operation', true);
END;
$$;


--
-- Name: protect_active_lifecycle_states(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.protect_active_lifecycle_states() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM storage.bucket_lifecycle_states
        WHERE bucket_id = OLD.id
          AND NOT (
              continuation IS NULL
              OR (continuation @> '{"continuationVersion": 1}' AND continuation #> '{batch,inFlight}' IS NULL)
          )
    ) THEN
        RAISE EXCEPTION 'update or delete on table "buckets" violates foreign key constraint "bucket_lifecycle_states_bucket_id_fkey" on table "bucket_lifecycle_states"'
            USING ERRCODE = 'foreign_key_violation',
                  DETAIL = format('Key (id)=(%s) is still referenced from table "bucket_lifecycle_states".', OLD.id),
                  SCHEMA = 'storage',
                  TABLE = 'bucket_lifecycle_states',
                  CONSTRAINT = 'bucket_lifecycle_states_bucket_id_fkey';
    END IF;
    RETURN OLD;
END;
$$;


--
-- Name: protect_bucket_control_columns(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.protect_bucket_control_columns() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
  configuration_changed boolean;
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.lifecycle_configuration IS NOT NULL
       OR NEW.lifecycle_configuration_generation IS NOT NULL THEN
      IF NOT pg_has_role(current_user, TG_ARGV[0], 'MEMBER') THEN
        RAISE EXCEPTION 'only members of the configured storage service role may insert lifecycle policy state'
          USING ERRCODE = '42501',
                HINT = format(
                  'Insert with both lifecycle columns NULL and configure lifecycle through the Storage API afterward, or insert as a member of %I.',
                  TG_ARGV[0]
                );
      END IF;
    END IF;

    RETURN NEW;
  END IF;

  configuration_changed =
    OLD.lifecycle_configuration IS DISTINCT FROM NEW.lifecycle_configuration
    OR OLD.lifecycle_configuration_generation IS DISTINCT FROM NEW.lifecycle_configuration_generation;

  IF NOT configuration_changed THEN
    RETURN NEW;
  END IF;

  IF NEW.type IS DISTINCT FROM 'STANDARD' THEN
    RAISE EXCEPTION 'bucket versioning and lifecycle controls require a Standard bucket'
      USING ERRCODE = '0A000';
  END IF;

  IF NEW.lifecycle_configuration IS NULL
     AND NEW.lifecycle_configuration_generation IS NULL THEN
    RETURN NEW;
  END IF;

  IF NEW.lifecycle_configuration IS NULL
     OR NEW.lifecycle_configuration_generation IS NULL
     OR OLD.lifecycle_configuration IS NOT DISTINCT FROM NEW.lifecycle_configuration
     OR OLD.lifecycle_configuration_generation IS NOT DISTINCT FROM NEW.lifecycle_configuration_generation THEN
    RAISE EXCEPTION 'a changed lifecycle policy requires a new non-null generation'
      USING ERRCODE = '22023';
  END IF;

  RETURN NEW;
END;
$$;


--
-- Name: protect_delete(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.protect_delete() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    -- Check if storage.allow_delete_query is set to 'true'
    IF COALESCE(current_setting('storage.allow_delete_query', true), 'false') != 'true' THEN
        RAISE EXCEPTION 'Direct deletion from storage tables is not allowed. Use the Storage API instead.'
            USING HINT = 'This prevents accidental data loss from orphaned objects.',
                  ERRCODE = '42501';
    END IF;
    RETURN NULL;
END;
$$;


--
-- Name: reconcile_lifecycle_state(text, boolean); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.reconcile_lifecycle_state(target_bucket_id text, policy_changed boolean) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
DECLARE
    bucket storage.buckets%ROWTYPE;
    active boolean;
    idle boolean;
    state_generation uuid;
BEGIN
    SELECT * INTO bucket FROM storage.buckets WHERE id = target_bucket_id FOR NO KEY UPDATE;
    IF NOT FOUND THEN
        RETURN;
    END IF;

    SELECT continuation IS NULL OR (
               continuation @> '{"continuationVersion": 1}'
               AND continuation #> '{batch,inFlight}' IS NULL
           ), generation
    INTO idle, state_generation
    FROM storage.bucket_lifecycle_states
    WHERE bucket_id = target_bucket_id
    FOR UPDATE;

    IF bucket.lifecycle_configuration IS NULL THEN
        DELETE FROM storage.bucket_lifecycle_states
        WHERE bucket_id = target_bucket_id
          AND idle IS TRUE;

        UPDATE storage.bucket_lifecycle_states
        SET next_run_at = clock_timestamp(), updated_at = clock_timestamp()
        WHERE bucket_id = target_bucket_id
          AND idle IS NOT TRUE;
        RETURN;
    END IF;

    active := bucket.versioning_status <> 'DISABLED'
        AND bucket.lifecycle_configuration @> '{"rules":[{"status":"Enabled"}]}'::jsonb;

    -- The state row records the generation it was reconciled with so callers need not detect
    -- policy changes. Rows without a recorded generation keep their work.
    policy_changed := policy_changed OR (
        state_generation IS NOT NULL AND state_generation <> bucket.lifecycle_configuration_generation
    );

    INSERT INTO storage.bucket_lifecycle_states AS state (bucket_id, generation, next_run_at)
    VALUES (bucket.id, bucket.lifecycle_configuration_generation, CASE WHEN active THEN clock_timestamp() END)
    ON CONFLICT (bucket_id) DO UPDATE
    SET next_run_at = CASE
            WHEN policy_changed THEN
                CASE WHEN active OR idle IS NOT TRUE THEN clock_timestamp() END
            ELSE EXCLUDED.next_run_at
        END,
        generation = EXCLUDED.generation,
        claim_id = CASE WHEN policy_changed AND idle IS TRUE
                        THEN NULL ELSE state.claim_id END,
        claim_until = CASE WHEN policy_changed AND idle IS TRUE
                           THEN NULL ELSE state.claim_until END,
        continuation = CASE WHEN policy_changed AND idle IS TRUE
                            THEN NULL ELSE state.continuation END,
        failure_count = CASE WHEN policy_changed AND idle IS TRUE
                             THEN 0 ELSE state.failure_count END,
        last_error = CASE WHEN policy_changed AND idle IS TRUE
                          THEN NULL ELSE state.last_error END,
        updated_at = clock_timestamp()
    WHERE policy_changed OR (state.next_run_at IS NULL AND EXCLUDED.next_run_at IS NOT NULL);
END;
$$;


--
-- Name: search(text, text, integer, integer, integer, text, text, text, text, text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.search(prefix text, bucketname text, limits integer DEFAULT 100, levels integer DEFAULT 1, offsets integer DEFAULT 0, search text DEFAULT ''::text, sortcolumn text DEFAULT 'name'::text, sortorder text DEFAULT 'asc'::text, noncurrent_versions text DEFAULT 'exclude'::text, delete_markers text DEFAULT 'exclude'::text) RETURNS TABLE(name text, id uuid, updated_at timestamp with time zone, created_at timestamp with time zone, last_accessed_at timestamp with time zone, metadata jsonb, version text, archived_at timestamp with time zone, is_delete_marker boolean, is_versioned boolean)
    LANGUAGE plpgsql STABLE
    AS $_$
DECLARE
    v_peek_name TEXT;
    v_current RECORD;
    v_common_prefix TEXT;
    v_delimiter CONSTANT TEXT := '/';

    -- Configuration
    v_limit INT;
    v_prefix TEXT;
    v_prefix_lower TEXT;
    v_prefix_len INT;
    v_prefix_start INT;
    v_combined_levels INT;
    v_is_asc BOOLEAN;
    v_order_by TEXT;
    v_sort_order TEXT;
    v_upper_bound TEXT;
    v_file_batch_size INT;
    v_version_filter TEXT;
    v_multi_row BOOLEAN;

    -- Dynamic SQL for batch query only
    v_batch_query TEXT;
    v_delete_marker_peek_query TEXT;
    v_delete_marker_peek_query_strict TEXT;

    -- Seek state
    v_next_seek TEXT;
    v_next_seek_at TIMESTAMPTZ;
    v_next_seek_version TEXT;
    v_next_seek_strict BOOLEAN := false;
    v_count INT := 0;
    v_skipped INT := 0;
    v_previous_seek TEXT;
    v_previous_seek_at TIMESTAMPTZ;
    v_previous_seek_version TEXT;
    v_previous_count INT;
    v_previous_skipped INT;
BEGIN
    -- ========================================================================
    -- INITIALIZATION
    -- ========================================================================
    v_limit := LEAST(coalesce(limits, 100), 1500);
    v_prefix := coalesce(prefix, '') || coalesce(search, '');
    v_prefix_lower := lower(v_prefix);
    v_prefix_len := length(coalesce(prefix, ''));
    v_prefix_start := coalesce(array_length(string_to_array(coalesce(prefix, ''), v_delimiter), 1), 1);
    v_combined_levels := coalesce(array_length(string_to_array(v_prefix, v_delimiter), 1), 1);
    v_is_asc := lower(coalesce(sortorder, 'asc')) = 'asc';
    v_file_batch_size := LEAST(GREATEST(v_limit * 2, 100), 1000);
    v_next_seek_at := NULL;
    v_next_seek_version := '';

    -- COALESCE first: NULL NOT IN (...) evaluates to NULL (not TRUE), so a
    -- bare NOT IN check silently leaves an explicit NULL argument unreset.
    noncurrent_versions := COALESCE(noncurrent_versions, 'exclude');
    delete_markers := COALESCE(delete_markers, 'exclude');
    IF noncurrent_versions NOT IN ('exclude', 'only', 'include') THEN
        noncurrent_versions := 'exclude';
    END IF;
    IF delete_markers NOT IN ('exclude', 'only', 'include') THEN
        delete_markers := 'exclude';
    END IF;

    v_multi_row := noncurrent_versions IN ('only', 'include');

    v_version_filter := '';
    IF noncurrent_versions = 'exclude' THEN
        v_version_filter := v_version_filter || ' AND o.archived_at IS NULL';
    ELSIF noncurrent_versions = 'only' THEN
        v_version_filter := v_version_filter || ' AND o.archived_at IS NOT NULL';
    END IF;
    IF delete_markers = 'exclude' THEN
        v_version_filter := v_version_filter || ' AND NOT o.is_delete_marker';
    ELSIF delete_markers = 'only' THEN
        v_version_filter := v_version_filter || ' AND o.is_delete_marker';
    END IF;

    -- Validate sort column
    CASE lower(coalesce(sortcolumn, 'name'))
        WHEN 'name' THEN v_order_by := 'name';
        WHEN 'updated_at' THEN v_order_by := 'updated_at';
        WHEN 'created_at' THEN v_order_by := 'created_at';
        WHEN 'last_accessed_at' THEN v_order_by := 'last_accessed_at';
        ELSE v_order_by := 'name';
    END CASE;

    v_sort_order := CASE WHEN v_is_asc THEN 'asc' ELSE 'desc' END;

    -- ========================================================================
    -- NON-NAME SORTING: Use path_tokens approach
    -- ========================================================================
    IF v_order_by != 'name' THEN
        RETURN QUERY EXECUTE format(
            $sql$
            WITH folders AS (
                SELECT array_to_string(path_tokens[$1:$2], '/') AS folder
                FROM storage.objects
                WHERE objects.name ILIKE $3 || '%%'
                  AND bucket_id = $4
                  AND array_length(objects.path_tokens, 1) <> $2
                  AND ($7 != 'exclude' OR objects.archived_at IS NULL)
                  AND ($7 != 'only' OR objects.archived_at IS NOT NULL)
                  AND ($8 != 'exclude' OR NOT objects.is_delete_marker)
                  AND ($8 != 'only' OR objects.is_delete_marker)
                GROUP BY folder
                ORDER BY folder %s
            )
            (SELECT folder AS "name",
                   NULL::uuid AS id,
                   NULL::timestamptz AS updated_at,
                   NULL::timestamptz AS created_at,
                   NULL::timestamptz AS last_accessed_at,
                   NULL::jsonb AS metadata,
                   NULL::text AS version,
                   NULL::timestamptz AS archived_at,
                   NULL::boolean AS is_delete_marker,
                   NULL::boolean AS is_versioned FROM folders)
            UNION ALL
            (SELECT array_to_string(path_tokens[$1:$2], '/') AS "name",
                   id, updated_at, created_at, last_accessed_at, metadata,
                   version, archived_at, is_delete_marker, is_versioned
             FROM storage.objects
             WHERE objects.name ILIKE $3 || '%%'
               AND bucket_id = $4
               AND array_length(objects.path_tokens, 1) = $2
               AND ($7 != 'exclude' OR objects.archived_at IS NULL)
               AND ($7 != 'only' OR objects.archived_at IS NOT NULL)
               AND ($8 != 'exclude' OR NOT objects.is_delete_marker)
               AND ($8 != 'only' OR objects.is_delete_marker)
             -- name, then version, as tiebreaks so two versions of the same
             -- key tying on the sort column still sort deterministically
             ORDER BY %I %s, name COLLATE "C" %s, COALESCE(version, '') %s)
            LIMIT $5 OFFSET $6
            $sql$, v_sort_order, v_order_by, v_sort_order, v_sort_order, v_sort_order
        ) USING v_prefix_start, v_combined_levels, v_prefix, bucketname, v_limit, offsets, noncurrent_versions, delete_markers;
        RETURN;
    END IF;

    -- ========================================================================
    -- NAME SORTING: Hybrid skip-scan with batch optimization
    -- ========================================================================

    -- Calculate upper bound for prefix filtering
    IF v_prefix_lower = '' THEN
        v_upper_bound := NULL;
    ELSIF right(v_prefix_lower, 1) = v_delimiter THEN
        v_upper_bound := left(v_prefix_lower, -1) || chr(ascii(v_delimiter) + 1);
    ELSE
        v_upper_bound := left(v_prefix_lower, -1) || chr(ascii(right(v_prefix_lower, 1)) + 1);
    END IF;

    -- Build a resume-safe batch query. The exact-name branch returns remaining
    -- versions after the current (archived_at, version) boundary; the strict
    -- name branch returns subsequent keys. UNION ALL keeps both predicates
    -- independently indexable.
    IF v_is_asc THEN
        IF v_upper_bound IS NOT NULL THEN
            v_batch_query := 'SELECT * FROM (' ||
                '(SELECT o.name, o.id, o.updated_at, o.created_at, o.last_accessed_at, o.metadata, o.version, o.archived_at, o.is_delete_marker, o.is_versioned FROM storage.objects o ' ||
                'WHERE o.bucket_id = $1 AND lower(o.name) COLLATE "C" = $2 AND ($5::timestamptz IS NULL OR COALESCE(o.archived_at, ''infinity''::timestamptz) < $5 OR (COALESCE(o.archived_at, ''infinity''::timestamptz) = $5 AND COALESCE(o.version, '''') > $6))' ||
                v_version_filter || ' ORDER BY COALESCE(o.archived_at, ''infinity''::timestamptz) DESC, COALESCE(o.version, '''') ASC LIMIT $4) UNION ALL ' ||
                '(SELECT o.name, o.id, o.updated_at, o.created_at, o.last_accessed_at, o.metadata, o.version, o.archived_at, o.is_delete_marker, o.is_versioned FROM storage.objects o ' ||
                'WHERE o.bucket_id = $1 AND lower(o.name) COLLATE "C" > $2 AND lower(o.name) COLLATE "C" < $3' || v_version_filter ||
                ' ORDER BY lower(o.name) COLLATE "C" ASC, COALESCE(o.archived_at, ''infinity''::timestamptz) DESC, COALESCE(o.version, '''') ASC LIMIT $4)' ||
                ') sub ORDER BY lower(sub.name) COLLATE "C" ASC, COALESCE(sub.archived_at, ''infinity''::timestamptz) DESC, COALESCE(sub.version, '''') ASC LIMIT $4';
        ELSE
            v_batch_query := 'SELECT * FROM (' ||
                '(SELECT o.name, o.id, o.updated_at, o.created_at, o.last_accessed_at, o.metadata, o.version, o.archived_at, o.is_delete_marker, o.is_versioned FROM storage.objects o ' ||
                'WHERE o.bucket_id = $1 AND lower(o.name) COLLATE "C" = $2 AND ($5::timestamptz IS NULL OR COALESCE(o.archived_at, ''infinity''::timestamptz) < $5 OR (COALESCE(o.archived_at, ''infinity''::timestamptz) = $5 AND COALESCE(o.version, '''') > $6))' ||
                v_version_filter || ' ORDER BY COALESCE(o.archived_at, ''infinity''::timestamptz) DESC, COALESCE(o.version, '''') ASC LIMIT $4) UNION ALL ' ||
                '(SELECT o.name, o.id, o.updated_at, o.created_at, o.last_accessed_at, o.metadata, o.version, o.archived_at, o.is_delete_marker, o.is_versioned FROM storage.objects o ' ||
                'WHERE o.bucket_id = $1 AND lower(o.name) COLLATE "C" > $2' || v_version_filter ||
                ' ORDER BY lower(o.name) COLLATE "C" ASC, COALESCE(o.archived_at, ''infinity''::timestamptz) DESC, COALESCE(o.version, '''') ASC LIMIT $4)' ||
                ') sub ORDER BY lower(sub.name) COLLATE "C" ASC, COALESCE(sub.archived_at, ''infinity''::timestamptz) DESC, COALESCE(sub.version, '''') ASC LIMIT $4';
        END IF;
    ELSE
        IF v_upper_bound IS NOT NULL THEN
            v_batch_query := 'SELECT * FROM (' ||
                '(SELECT o.name, o.id, o.updated_at, o.created_at, o.last_accessed_at, o.metadata, o.version, o.archived_at, o.is_delete_marker, o.is_versioned FROM storage.objects o ' ||
                'WHERE o.bucket_id = $1 AND lower(o.name) COLLATE "C" = $2 AND ($5::timestamptz IS NULL OR COALESCE(o.archived_at, ''infinity''::timestamptz) < $5 OR (COALESCE(o.archived_at, ''infinity''::timestamptz) = $5 AND COALESCE(o.version, '''') > $6))' ||
                v_version_filter || ' ORDER BY COALESCE(o.archived_at, ''infinity''::timestamptz) DESC, COALESCE(o.version, '''') ASC LIMIT $4) UNION ALL ' ||
                '(SELECT o.name, o.id, o.updated_at, o.created_at, o.last_accessed_at, o.metadata, o.version, o.archived_at, o.is_delete_marker, o.is_versioned FROM storage.objects o ' ||
                'WHERE o.bucket_id = $1 AND lower(o.name) COLLATE "C" < $2 AND lower(o.name) COLLATE "C" >= $3' || v_version_filter ||
                ' ORDER BY lower(o.name) COLLATE "C" DESC, COALESCE(o.archived_at, ''infinity''::timestamptz) DESC, COALESCE(o.version, '''') ASC LIMIT $4)' ||
                ') sub ORDER BY lower(sub.name) COLLATE "C" DESC, COALESCE(sub.archived_at, ''infinity''::timestamptz) DESC, COALESCE(sub.version, '''') ASC LIMIT $4';
        ELSE
            v_batch_query := 'SELECT * FROM (' ||
                '(SELECT o.name, o.id, o.updated_at, o.created_at, o.last_accessed_at, o.metadata, o.version, o.archived_at, o.is_delete_marker, o.is_versioned FROM storage.objects o ' ||
                'WHERE o.bucket_id = $1 AND lower(o.name) COLLATE "C" = $2 AND ($5::timestamptz IS NULL OR COALESCE(o.archived_at, ''infinity''::timestamptz) < $5 OR (COALESCE(o.archived_at, ''infinity''::timestamptz) = $5 AND COALESCE(o.version, '''') > $6))' ||
                v_version_filter || ' ORDER BY COALESCE(o.archived_at, ''infinity''::timestamptz) DESC, COALESCE(o.version, '''') ASC LIMIT $4) UNION ALL ' ||
                '(SELECT o.name, o.id, o.updated_at, o.created_at, o.last_accessed_at, o.metadata, o.version, o.archived_at, o.is_delete_marker, o.is_versioned FROM storage.objects o ' ||
                'WHERE o.bucket_id = $1 AND lower(o.name) COLLATE "C" < $2' || v_version_filter ||
                ' ORDER BY lower(o.name) COLLATE "C" DESC, COALESCE(o.archived_at, ''infinity''::timestamptz) DESC, COALESCE(o.version, '''') ASC LIMIT $4)' ||
                ') sub ORDER BY lower(sub.name) COLLATE "C" DESC, COALESCE(sub.archived_at, ''infinity''::timestamptz) DESC, COALESCE(sub.version, '''') ASC LIMIT $4';
        END IF;
    END IF;

    -- Keep the delete-marker predicate literal so the cached generic
    -- plan can use idx_objects_delete_markers during the main-loop peek.
    IF delete_markers = 'only' THEN
        IF v_multi_row THEN
            v_delete_marker_peek_query :=
                'SELECT marker_page.name FROM (' || v_batch_query || ') marker_page LIMIT 1';
        ELSIF v_is_asc THEN
            -- Two separate literal query strings, not one gated by a bound
            -- boolean: folding "$n AND op1 OR NOT $n AND op2" into a single
            -- query defeats the generic plan's ability to push either
            -- comparison into the index. Branching in PL/pgSQL control flow
            -- instead keeps each query's index condition intact.
            v_delete_marker_peek_query :=
                'SELECT o.name FROM storage.objects o WHERE o.bucket_id = $1 ' ||
                'AND lower(o.name) COLLATE "C" >= $2' ||
                CASE WHEN v_upper_bound IS NOT NULL
                    THEN ' AND lower(o.name) COLLATE "C" < $3'
                    ELSE ''
                END ||
                v_version_filter ||
                ' ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1';
            -- Strict variant: used once the single-row ASC batch advance
            -- (below) has left v_next_seek pointing at the last row already
            -- emitted, so a plain >= would re-match it forever.
            v_delete_marker_peek_query_strict :=
                'SELECT o.name FROM storage.objects o WHERE o.bucket_id = $1 ' ||
                'AND lower(o.name) COLLATE "C" > $2' ||
                CASE WHEN v_upper_bound IS NOT NULL
                    THEN ' AND lower(o.name) COLLATE "C" < $3'
                    ELSE ''
                END ||
                v_version_filter ||
                ' ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1';
        ELSE
            v_delete_marker_peek_query :=
                'SELECT o.name FROM storage.objects o WHERE o.bucket_id = $1 ' ||
                'AND lower(o.name) COLLATE "C" < $2' ||
                CASE WHEN v_upper_bound IS NOT NULL
                    THEN ' AND lower(o.name) COLLATE "C" >= $3'
                    ELSE ''
                END ||
                v_version_filter ||
                ' ORDER BY lower(o.name) COLLATE "C" DESC LIMIT 1';
        END IF;
    END IF;

    -- Initialize seek position
    IF v_is_asc THEN
        v_next_seek := v_prefix_lower;
    ELSE
        -- DESC performs one specialized initial seek so partial current-version
        -- and delete-marker indexes remain available.
        EXECUTE format(
            'SELECT o.name FROM storage.objects o WHERE o.bucket_id = $1%s%s ORDER BY lower(o.name) COLLATE "C" DESC LIMIT 1',
            CASE WHEN v_upper_bound IS NOT NULL
                THEN ' AND lower(o.name) COLLATE "C" >= $2 AND lower(o.name) COLLATE "C" < $3'
                ELSE ''
            END,
            v_version_filter
        )
        INTO v_peek_name
        USING bucketname, v_prefix_lower, v_upper_bound;

        IF v_peek_name IS NOT NULL THEN
            v_next_seek := lower(v_peek_name) || v_delimiter;
        ELSE
            RETURN;
        END IF;
    END IF;

    -- ========================================================================
    -- MAIN LOOP: Hybrid peek-then-batch algorithm
    -- Uses STATIC SQL for peek (hot path) and DYNAMIC SQL for batch and
    -- the delete-marker-only path
    -- ========================================================================
    LOOP
        EXIT WHEN v_count >= v_limit;

        v_previous_seek := v_next_seek;
        v_previous_seek_at := v_next_seek_at;
        v_previous_seek_version := v_next_seek_version;
        v_previous_count := v_count;
        v_previous_skipped := v_skipped;

        -- STEP 1: PEEK
        v_peek_name := NULL;
        IF delete_markers = 'only' THEN
            EXECUTE CASE WHEN v_next_seek_strict
                THEN v_delete_marker_peek_query_strict
                ELSE v_delete_marker_peek_query
            END
                INTO v_peek_name
                USING bucketname, v_next_seek,
                    CASE WHEN v_is_asc THEN COALESCE(v_upper_bound, v_prefix_lower) ELSE v_prefix_lower END,
                    1, v_next_seek_at, v_next_seek_version;
        ELSIF v_multi_row AND v_next_seek_at IS NOT NULL THEN
            SELECT o.name INTO v_peek_name
            FROM storage.objects o
            WHERE o.bucket_id = bucketname
              AND lower(o.name) COLLATE "C" = v_next_seek
              AND (COALESCE(o.archived_at, 'infinity'::timestamptz) < v_next_seek_at
                   OR (COALESCE(o.archived_at, 'infinity'::timestamptz) = v_next_seek_at
                       AND COALESCE(o.version, '') > v_next_seek_version))
              AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
              AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
              AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
              AND (delete_markers != 'only' OR o.is_delete_marker)
            ORDER BY COALESCE(o.archived_at, 'infinity'::timestamptz) DESC,
                     COALESCE(o.version, '') ASC
            LIMIT 1;

            -- The current key is exhausted. Clear its version boundary and
            -- make the following ASC name peek strict. Appending '/' is not a
            -- valid lexical successor because keys ending in characters such
            -- as '!' sort between the exhausted name and name || '/'.
            IF v_peek_name IS NULL THEN
                IF v_is_asc THEN
                    v_next_seek_strict := true;
                END IF;
                v_next_seek_at := NULL;
                v_next_seek_version := '';
            END IF;
        END IF;

        -- Single-row mode is always noncurrent_versions='exclude'. Keep the
        -- current-row predicate literal so generic plans use the current index.
        IF delete_markers != 'only' AND v_peek_name IS NULL AND NOT v_multi_row THEN
            IF v_is_asc THEN
                IF v_next_seek_strict AND v_upper_bound IS NOT NULL THEN
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" > v_next_seek AND lower(o.name) COLLATE "C" < v_upper_bound
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                    ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1;
                ELSIF v_next_seek_strict THEN
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" > v_next_seek
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                    ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1;
                ELSIF v_upper_bound IS NOT NULL THEN
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" >= v_next_seek AND lower(o.name) COLLATE "C" < v_upper_bound
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                    ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1;
                ELSE
                    SELECT o.name INTO v_peek_name FROM storage.objects o
                    WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" >= v_next_seek
                      AND o.archived_at IS NULL
                      AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                    ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1;
                END IF;
            ELSIF v_upper_bound IS NOT NULL THEN
                SELECT o.name INTO v_peek_name FROM storage.objects o
                WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" < v_next_seek AND lower(o.name) COLLATE "C" >= v_prefix_lower
                  AND o.archived_at IS NULL
                  AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                ORDER BY lower(o.name) COLLATE "C" DESC LIMIT 1;
            ELSE
                SELECT o.name INTO v_peek_name FROM storage.objects o
                WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" < v_next_seek
                  AND o.archived_at IS NULL
                  AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                ORDER BY lower(o.name) COLLATE "C" DESC LIMIT 1;
            END IF;
        ELSIF delete_markers != 'only' AND v_peek_name IS NULL AND v_is_asc THEN
            IF v_next_seek_strict AND v_upper_bound IS NOT NULL THEN
                SELECT o.name INTO v_peek_name FROM storage.objects o
                WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" > v_next_seek AND lower(o.name) COLLATE "C" < v_upper_bound
                  AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                  AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                  AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                  AND (delete_markers != 'only' OR o.is_delete_marker)
                ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1;
            ELSIF v_next_seek_strict THEN
                SELECT o.name INTO v_peek_name FROM storage.objects o
                WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" > v_next_seek
                  AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                  AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                  AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                  AND (delete_markers != 'only' OR o.is_delete_marker)
                ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1;
            ELSIF v_upper_bound IS NOT NULL THEN
                SELECT o.name INTO v_peek_name FROM storage.objects o
                WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" >= v_next_seek AND lower(o.name) COLLATE "C" < v_upper_bound
                  AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                  AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                  AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                  AND (delete_markers != 'only' OR o.is_delete_marker)
                ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1;
            ELSE
                SELECT o.name INTO v_peek_name FROM storage.objects o
                WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" >= v_next_seek
                  AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                  AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                  AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                  AND (delete_markers != 'only' OR o.is_delete_marker)
                ORDER BY lower(o.name) COLLATE "C" ASC LIMIT 1;
            END IF;
        ELSIF delete_markers != 'only' AND v_peek_name IS NULL THEN
            IF v_upper_bound IS NOT NULL THEN
                SELECT o.name INTO v_peek_name FROM storage.objects o
                WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" < v_next_seek AND lower(o.name) COLLATE "C" >= v_prefix_lower
                  AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                  AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                  AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                  AND (delete_markers != 'only' OR o.is_delete_marker)
                ORDER BY lower(o.name) COLLATE "C" DESC LIMIT 1;
            ELSE
                SELECT o.name INTO v_peek_name FROM storage.objects o
                WHERE o.bucket_id = bucketname AND lower(o.name) COLLATE "C" < v_next_seek
                  AND (noncurrent_versions != 'exclude' OR o.archived_at IS NULL)
                  AND (noncurrent_versions != 'only' OR o.archived_at IS NOT NULL)
                  AND (delete_markers != 'exclude' OR NOT o.is_delete_marker)
                  AND (delete_markers != 'only' OR o.is_delete_marker)
                ORDER BY lower(o.name) COLLATE "C" DESC LIMIT 1;
            END IF;
        END IF;

        EXIT WHEN v_peek_name IS NULL;

        -- If the peek landed on a different key than we were tracking, any
        -- version boundary belongs to the OLD key and must not leak into the
        -- new one - e.g. the deleteMarkers='only' peek doesn't know or care
        -- whether it's continuing the same key or jumping to a new one, so
        -- it never clears these itself.
        IF lower(v_peek_name) IS DISTINCT FROM v_next_seek THEN
            v_next_seek_at := NULL;
            v_next_seek_version := '';
        END IF;

        -- The peek is authoritative for the next key to process. This is
        -- especially important after exhausting a multi-version key: the
        -- version boundary has been cleared, so executing the batch against
        -- a stale v_next_seek would replay every version of that old key.
        v_next_seek := lower(v_peek_name);
        v_next_seek_strict := false;

        -- STEP 2: Check if this is a FOLDER or FILE
        v_common_prefix := storage.get_common_prefix(lower(v_peek_name), v_prefix_lower, v_delimiter);

        IF v_common_prefix IS NOT NULL THEN
            -- FOLDER: Handle offset, emit if needed, skip to next folder
            IF v_skipped < offsets THEN
                v_skipped := v_skipped + 1;
            ELSE
                name := substring(rtrim(storage.get_common_prefix(v_peek_name, v_prefix, v_delimiter), v_delimiter) from v_prefix_len + 1);
                id := NULL;
                updated_at := NULL;
                created_at := NULL;
                last_accessed_at := NULL;
                metadata := NULL;
                version := NULL;
                archived_at := NULL;
                is_delete_marker := NULL;
                is_versioned := NULL;
                RETURN NEXT;
                v_count := v_count + 1;
            END IF;

            -- Advance seek past the folder range
            IF v_is_asc THEN
                v_next_seek := lower(left(v_common_prefix, -1)) || chr(ascii(v_delimiter) + 1);
            ELSE
                v_next_seek := lower(v_common_prefix);
            END IF;
            v_next_seek_at := NULL;
            v_next_seek_version := '';
        ELSE
            -- FILE: Batch fetch using DYNAMIC SQL (overhead amortized over many rows)
            -- For ASC: upper_bound is the exclusive upper limit (< condition)
            -- For DESC: prefix_lower is the inclusive lower limit (>= condition)
            FOR v_current IN EXECUTE v_batch_query
                USING bucketname, v_next_seek,
                    CASE WHEN v_is_asc THEN COALESCE(v_upper_bound, v_prefix_lower) ELSE v_prefix_lower END, v_file_batch_size,
                    v_next_seek_at, v_next_seek_version
            LOOP
                v_common_prefix := storage.get_common_prefix(lower(v_current.name), v_prefix_lower, v_delimiter);

                IF v_common_prefix IS NOT NULL THEN
                    -- Hit a folder: exit batch, let peek handle it. Reset
                    -- strict mode too - it may have been set by an earlier
                    -- row in this same batch (see the single-row ASC advance
                    -- below), and v_next_seek here is the folder-triggering
                    -- row's own name, which the next peek must find inclusively.
                    v_next_seek := CASE
                        WHEN v_is_asc THEN lower(v_current.name)
                        ELSE lower(v_current.name) || v_delimiter
                    END;
                    v_next_seek_at := NULL;
                    v_next_seek_version := '';
                    v_next_seek_strict := false;
                    EXIT;
                END IF;

                -- Handle offset skipping
                IF v_skipped < offsets THEN
                    v_skipped := v_skipped + 1;
                ELSE
                    -- Emit file
                    name := substring(v_current.name from v_prefix_len + 1);
                    id := v_current.id;
                    updated_at := v_current.updated_at;
                    created_at := v_current.created_at;
                    last_accessed_at := v_current.last_accessed_at;
                    metadata := v_current.metadata;
                    version := v_current.version;
                    archived_at := v_current.archived_at;
                    is_delete_marker := v_current.is_delete_marker;
                    is_versioned := v_current.is_versioned;
                    RETURN NEXT;
                    v_count := v_count + 1;
                END IF;

                -- Multi-row mode must remain on this key until all of its
                -- versions have crossed the internal batch boundary.
                IF v_multi_row THEN
                    v_next_seek := lower(v_current.name);
                    v_next_seek_at := COALESCE(v_current.archived_at, 'infinity'::timestamptz);
                    v_next_seek_version := COALESCE(v_current.version, '');
                ELSIF v_is_asc THEN
                    -- Appending the delimiter as a fake lexical successor would
                    -- skip a real key like `name || '!'` (or any character
                    -- sorting below the delimiter), which sorts between `name`
                    -- and `name || delimiter`. Track the real name and mark the
                    -- next comparison strict instead - same fix as the
                    -- exhausted-key case above.
                    v_next_seek := lower(v_current.name);
                    v_next_seek_strict := true;
                ELSE
                    v_next_seek := lower(v_current.name);
                END IF;

                EXIT WHEN v_count >= v_limit;
            END LOOP;
        END IF;

        IF v_count = v_previous_count
           AND v_skipped = v_previous_skipped
           AND v_next_seek IS NOT DISTINCT FROM v_previous_seek
           AND v_next_seek_at IS NOT DISTINCT FROM v_previous_seek_at
           AND v_next_seek_version IS NOT DISTINCT FROM v_previous_seek_version THEN
            RAISE EXCEPTION 'storage.search made no progress at seek (%, %, %)',
                v_next_seek, v_next_seek_at, v_next_seek_version;
        END IF;
    END LOOP;
END;
$_$;


--
-- Name: search_by_timestamp(text, text, integer, integer, text, text, text, text, text, text, text); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.search_by_timestamp(p_prefix text, p_bucket_id text, p_limit integer, p_level integer, p_start_after text, p_sort_order text, p_sort_column text, p_sort_column_after text, noncurrent_versions text DEFAULT 'exclude'::text, delete_markers text DEFAULT 'exclude'::text, p_start_after_version text DEFAULT ''::text) RETURNS TABLE(key text, name text, id uuid, updated_at timestamp with time zone, created_at timestamp with time zone, last_accessed_at timestamp with time zone, metadata jsonb, version text, archived_at timestamp with time zone, is_delete_marker boolean, is_versioned boolean)
    LANGUAGE plpgsql STABLE
    AS $_$
DECLARE
    v_cursor_op text;
    v_query text;
    v_prefix text;
    v_prefix_pattern text;
    v_sort_order text;
    v_sort_column text;
    v_version_tiebreak text;
BEGIN
    v_prefix := coalesce(p_prefix, '');
    -- Keep the raw prefix for common-prefix calculations and escape only LIKE metacharacters.
    v_prefix_pattern := replace(v_prefix, chr(92), chr(92) || chr(92));
    v_prefix_pattern := replace(v_prefix_pattern, '%', chr(92) || '%');
    v_prefix_pattern := replace(v_prefix_pattern, '_', chr(92) || '_');

    -- COALESCE first: NULL NOT IN (...) evaluates to NULL (not TRUE), so a
    -- bare NOT IN check silently leaves an explicit NULL argument unreset.
    noncurrent_versions := COALESCE(noncurrent_versions, 'exclude');
    delete_markers := COALESCE(delete_markers, 'exclude');
    IF noncurrent_versions NOT IN ('exclude', 'only', 'include') THEN
        noncurrent_versions := 'exclude';
    END IF;
    IF delete_markers NOT IN ('exclude', 'only', 'include') THEN
        delete_markers := 'exclude';
    END IF;

    -- $9 is only populated in multi-row mode; it's always '' otherwise, so
    -- only use each row's real version as a tiebreak in multi-row mode.
    v_version_tiebreak := CASE WHEN noncurrent_versions IN ('only', 'include') THEN 'COALESCE(version, '''')' ELSE '''''' END;

    -- Defense-in-depth: this function is independently reachable and must
    -- not trust p_sort_order/p_sort_column to already be validated by a
    -- caller. Normalize to the same strict allow-list storage.search_v2
    -- uses before interpolating anything into dynamic SQL below.
    v_sort_order := lower(coalesce(p_sort_order, 'asc'));
    IF v_sort_order NOT IN ('asc', 'desc') THEN
        v_sort_order := 'asc';
    END IF;

    v_sort_column := lower(coalesce(p_sort_column, 'updated_at'));
    IF v_sort_column NOT IN ('updated_at', 'created_at') THEN
        v_sort_column := 'updated_at';
    END IF;

    IF v_sort_order = 'asc' THEN
        v_cursor_op := '>';
    ELSE
        v_cursor_op := '<';
    END IF;

    v_query := format($sql$
        WITH raw_objects AS (
            SELECT
                o.name AS obj_name,
                o.id AS obj_id,
                o.updated_at AS obj_updated_at,
                o.created_at AS obj_created_at,
                o.last_accessed_at AS obj_last_accessed_at,
                o.metadata AS obj_metadata,
                o.version AS obj_version,
                o.archived_at AS obj_archived_at,
                o.is_delete_marker AS obj_is_delete_marker,
                o.is_versioned AS obj_is_versioned,
                storage.get_common_prefix(o.name, $1, '/') AS common_prefix
            FROM storage.objects o
            WHERE o.bucket_id = $2
              AND o.name COLLATE "C" LIKE $10 || '%%'
              AND ($7 != 'exclude' OR o.archived_at IS NULL)
              AND ($7 != 'only' OR o.archived_at IS NOT NULL)
              AND ($8 != 'exclude' OR NOT o.is_delete_marker)
              AND ($8 != 'only' OR o.is_delete_marker)
        ),
        -- Aggregate common prefixes (folders)
        -- Both created_at and updated_at use MIN(obj_created_at) to match the old prefixes table behavior
        aggregated_prefixes AS (
            SELECT
                common_prefix AS name,
                NULL::uuid AS id,
                MIN(obj_created_at) AS updated_at,
                MIN(obj_created_at) AS created_at,
                NULL::timestamptz AS last_accessed_at,
                NULL::jsonb AS metadata,
                NULL::text AS version,
                NULL::timestamptz AS archived_at,
                NULL::boolean AS is_delete_marker,
                NULL::boolean AS is_versioned,
                TRUE AS is_prefix
            FROM raw_objects
            WHERE common_prefix IS NOT NULL
            GROUP BY common_prefix
        ),
        leaf_objects AS (
            SELECT
                obj_name AS name,
                obj_id AS id,
                obj_updated_at AS updated_at,
                obj_created_at AS created_at,
                obj_last_accessed_at AS last_accessed_at,
                obj_metadata AS metadata,
                obj_version AS version,
                obj_archived_at AS archived_at,
                obj_is_delete_marker AS is_delete_marker,
                obj_is_versioned AS is_versioned,
                FALSE AS is_prefix
            FROM raw_objects
            WHERE common_prefix IS NULL
        ),
        combined AS (
            SELECT * FROM aggregated_prefixes
            UNION ALL
            SELECT * FROM leaf_objects
        ),
        filtered AS (
            SELECT *
            FROM combined
            WHERE (
                $5 = ''
                OR ROW(
                    COALESCE(date_trunc('milliseconds', %I), 'epoch'::timestamptz),
                    name COLLATE "C",
                    %s
                ) %s ROW(
                    -- truncated the same way as the stored value above
                    date_trunc('milliseconds', COALESCE(NULLIF($6, '')::timestamptz, 'epoch'::timestamptz)),
                    $5,
                    $9
                )
            )
        )
        SELECT
            split_part(name, '/', $3) AS key,
            name,
            id,
            updated_at,
            created_at,
            last_accessed_at,
            metadata,
            version,
            archived_at,
            is_delete_marker,
            is_versioned
        FROM filtered
        ORDER BY
            COALESCE(date_trunc('milliseconds', %I), 'epoch'::timestamptz) %s,
            name COLLATE "C" %s,
            COALESCE(version, '') %s
        LIMIT $4
    $sql$,
        v_sort_column,
        v_version_tiebreak,
        v_cursor_op,
        v_sort_column,
        v_sort_order,
        v_sort_order,
        v_sort_order
    );

    -- version is the third tiebreak component for two versions of the same
    -- key tying on both timestamp and name (see filtered CTE / ORDER BY above)
    RETURN QUERY EXECUTE v_query
    USING v_prefix, p_bucket_id, p_level, p_limit, p_start_after, p_sort_column_after, noncurrent_versions, delete_markers, coalesce(p_start_after_version, ''), v_prefix_pattern;
END;
$_$;


--
-- Name: search_v2(text, text, integer, integer, text, text, text, text, text, text, timestamp with time zone, text, boolean); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.search_v2(prefix text, bucket_name text, limits integer DEFAULT 100, levels integer DEFAULT 1, start_after text DEFAULT ''::text, sort_order text DEFAULT 'asc'::text, sort_column text DEFAULT 'name'::text, sort_column_after text DEFAULT ''::text, noncurrent_versions text DEFAULT 'exclude'::text, delete_markers text DEFAULT 'exclude'::text, start_after_archived_at timestamp with time zone DEFAULT NULL::timestamp with time zone, start_after_version text DEFAULT ''::text, start_after_is_continuation boolean DEFAULT false) RETURNS TABLE(key text, name text, id uuid, updated_at timestamp with time zone, created_at timestamp with time zone, last_accessed_at timestamp with time zone, metadata jsonb, version text, archived_at timestamp with time zone, is_delete_marker boolean, is_versioned boolean)
    LANGUAGE plpgsql STABLE
    AS $$
DECLARE
    v_sort_col text;
    v_sort_ord text;
    v_limit int;
BEGIN
    -- Cap limit to maximum of 1500 records
    v_limit := LEAST(coalesce(limits, 100), 1500);

    -- Validate and normalize sort_order
    v_sort_ord := lower(coalesce(sort_order, 'asc'));
    IF v_sort_ord NOT IN ('asc', 'desc') THEN
        v_sort_ord := 'asc';
    END IF;

    -- Validate and normalize sort_column
    v_sort_col := lower(coalesce(sort_column, 'name'));
    IF v_sort_col NOT IN ('name', 'updated_at', 'created_at') THEN
        v_sort_col := 'name';
    END IF;

    -- Route to appropriate implementation
    IF v_sort_col = 'name' THEN
        -- Use list_objects_with_delimiter for name sorting (most efficient: O(k * log n))
        RETURN QUERY
        SELECT
            split_part(l.name, '/', levels) AS key,
            l.name AS name,
            l.id,
            l.updated_at,
            l.created_at,
            l.last_accessed_at,
            l.metadata,
            l.version,
            l.archived_at,
            l.is_delete_marker,
            l.is_versioned
        FROM storage.list_objects_with_delimiter(
            bucket_name,
            coalesce(prefix, ''),
            '/',
            v_limit,
            CASE WHEN start_after_is_continuation THEN '' ELSE start_after END,
            CASE WHEN start_after_is_continuation THEN start_after ELSE '' END,
            v_sort_ord,
            noncurrent_versions,
            delete_markers,
            start_after_archived_at,
            start_after_version
        ) l;
    ELSE
        -- Use aggregation approach for timestamp sorting
        -- Not efficient for large datasets but supports correct pagination
        RETURN QUERY SELECT * FROM storage.search_by_timestamp(
            prefix, bucket_name, v_limit, levels, start_after,
            v_sort_ord, v_sort_col, sort_column_after,
            noncurrent_versions, delete_markers, start_after_version
        );
    END IF;
END;
$$;


--
-- Name: update_updated_at_column(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.update_updated_at_column() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW; 
END;
$$;


--
-- Name: wake_lifecycle_state(); Type: FUNCTION; Schema: storage; Owner: -
--

CREATE FUNCTION storage.wake_lifecycle_state() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
    IF TG_OP = 'INSERT' AND NEW.lifecycle_configuration IS NULL THEN
        RETURN NEW;
    END IF;

    PERFORM storage.reconcile_lifecycle_state(NEW.id, false);
    RETURN NEW;
END;
$$;


--
-- Name: audit_log_entries; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.audit_log_entries (
    instance_id uuid,
    id uuid NOT NULL,
    payload json,
    created_at timestamp with time zone,
    ip_address character varying(64) DEFAULT ''::character varying NOT NULL
);


--
-- Name: TABLE audit_log_entries; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.audit_log_entries IS 'Auth: Audit trail for user actions.';


--
-- Name: custom_oauth_providers; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.custom_oauth_providers (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    provider_type text NOT NULL,
    identifier text NOT NULL,
    name text NOT NULL,
    client_id text NOT NULL,
    client_secret text NOT NULL,
    acceptable_client_ids text[] DEFAULT '{}'::text[] NOT NULL,
    scopes text[] DEFAULT '{}'::text[] NOT NULL,
    pkce_enabled boolean DEFAULT true NOT NULL,
    attribute_mapping jsonb DEFAULT '{}'::jsonb NOT NULL,
    authorization_params jsonb DEFAULT '{}'::jsonb NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    email_optional boolean DEFAULT false NOT NULL,
    issuer text,
    discovery_url text,
    skip_nonce_check boolean DEFAULT false NOT NULL,
    cached_discovery jsonb,
    discovery_cached_at timestamp with time zone,
    authorization_url text,
    token_url text,
    userinfo_url text,
    jwks_uri text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    custom_claims_allowlist text[] DEFAULT '{}'::text[] NOT NULL,
    client_auth_method text DEFAULT 'client_secret'::text NOT NULL,
    client_assertion_audience text,
    CONSTRAINT custom_oauth_providers_authorization_url_https CHECK (((authorization_url IS NULL) OR (authorization_url ~~ 'https://%'::text))),
    CONSTRAINT custom_oauth_providers_authorization_url_length CHECK (((authorization_url IS NULL) OR (char_length(authorization_url) <= 2048))),
    CONSTRAINT custom_oauth_providers_client_id_length CHECK (((char_length(client_id) >= 1) AND (char_length(client_id) <= 512))),
    CONSTRAINT custom_oauth_providers_discovery_url_length CHECK (((discovery_url IS NULL) OR (char_length(discovery_url) <= 2048))),
    CONSTRAINT custom_oauth_providers_identifier_format CHECK ((identifier ~ '^[a-z0-9][a-z0-9:-]{0,48}[a-z0-9]$'::text)),
    CONSTRAINT custom_oauth_providers_issuer_length CHECK (((issuer IS NULL) OR ((char_length(issuer) >= 1) AND (char_length(issuer) <= 2048)))),
    CONSTRAINT custom_oauth_providers_jwks_uri_https CHECK (((jwks_uri IS NULL) OR (jwks_uri ~~ 'https://%'::text))),
    CONSTRAINT custom_oauth_providers_jwks_uri_length CHECK (((jwks_uri IS NULL) OR (char_length(jwks_uri) <= 2048))),
    CONSTRAINT custom_oauth_providers_name_length CHECK (((char_length(name) >= 1) AND (char_length(name) <= 100))),
    CONSTRAINT custom_oauth_providers_oauth2_requires_endpoints CHECK (((provider_type <> 'oauth2'::text) OR ((authorization_url IS NOT NULL) AND (token_url IS NOT NULL) AND (userinfo_url IS NOT NULL)))),
    CONSTRAINT custom_oauth_providers_oidc_discovery_url_https CHECK (((provider_type <> 'oidc'::text) OR (discovery_url IS NULL) OR (discovery_url ~~ 'https://%'::text))),
    CONSTRAINT custom_oauth_providers_oidc_issuer_https CHECK (((provider_type <> 'oidc'::text) OR (issuer IS NULL) OR (issuer ~~ 'https://%'::text))),
    CONSTRAINT custom_oauth_providers_oidc_requires_issuer CHECK (((provider_type <> 'oidc'::text) OR (issuer IS NOT NULL))),
    CONSTRAINT custom_oauth_providers_provider_type_check CHECK ((provider_type = ANY (ARRAY['oauth2'::text, 'oidc'::text]))),
    CONSTRAINT custom_oauth_providers_token_url_https CHECK (((token_url IS NULL) OR (token_url ~~ 'https://%'::text))),
    CONSTRAINT custom_oauth_providers_token_url_length CHECK (((token_url IS NULL) OR (char_length(token_url) <= 2048))),
    CONSTRAINT custom_oauth_providers_userinfo_url_https CHECK (((userinfo_url IS NULL) OR (userinfo_url ~~ 'https://%'::text))),
    CONSTRAINT custom_oauth_providers_userinfo_url_length CHECK (((userinfo_url IS NULL) OR (char_length(userinfo_url) <= 2048)))
);


--
-- Name: flow_state; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.flow_state (
    id uuid NOT NULL,
    user_id uuid,
    auth_code text,
    code_challenge_method auth.code_challenge_method,
    code_challenge text,
    provider_type text NOT NULL,
    provider_access_token text,
    provider_refresh_token text,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    authentication_method text NOT NULL,
    auth_code_issued_at timestamp with time zone,
    invite_token text,
    referrer text,
    oauth_client_state_id uuid,
    linking_target_id uuid,
    email_optional boolean DEFAULT false NOT NULL
);


--
-- Name: TABLE flow_state; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.flow_state IS 'Stores metadata for all OAuth/SSO login flows';


--
-- Name: identities; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.identities (
    provider_id text NOT NULL,
    user_id uuid NOT NULL,
    identity_data jsonb NOT NULL,
    provider text NOT NULL,
    last_sign_in_at timestamp with time zone,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    email text GENERATED ALWAYS AS (lower((identity_data ->> 'email'::text))) STORED,
    id uuid DEFAULT gen_random_uuid() NOT NULL
);


--
-- Name: TABLE identities; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.identities IS 'Auth: Stores identities associated to a user.';


--
-- Name: COLUMN identities.email; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.identities.email IS 'Auth: Email is a generated column that references the optional email property in the identity_data';


--
-- Name: instances; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.instances (
    id uuid NOT NULL,
    uuid uuid,
    raw_base_config text,
    created_at timestamp with time zone,
    updated_at timestamp with time zone
);


--
-- Name: TABLE instances; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.instances IS 'Auth: Manages users across multiple sites.';


--
-- Name: mfa_amr_claims; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.mfa_amr_claims (
    session_id uuid NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    authentication_method text NOT NULL,
    id uuid NOT NULL
);


--
-- Name: TABLE mfa_amr_claims; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.mfa_amr_claims IS 'auth: stores authenticator method reference claims for multi factor authentication';


--
-- Name: mfa_challenges; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.mfa_challenges (
    id uuid NOT NULL,
    factor_id uuid NOT NULL,
    created_at timestamp with time zone NOT NULL,
    verified_at timestamp with time zone,
    ip_address inet NOT NULL,
    otp_code text,
    web_authn_session_data jsonb
);


--
-- Name: TABLE mfa_challenges; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.mfa_challenges IS 'auth: stores metadata about challenge requests made';


--
-- Name: mfa_factors; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.mfa_factors (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    friendly_name text,
    factor_type auth.factor_type NOT NULL,
    status auth.factor_status NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone NOT NULL,
    secret text,
    phone text,
    last_challenged_at timestamp with time zone,
    web_authn_credential jsonb,
    web_authn_aaguid uuid,
    last_webauthn_challenge_data jsonb
);


--
-- Name: TABLE mfa_factors; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.mfa_factors IS 'auth: stores metadata about factors';


--
-- Name: COLUMN mfa_factors.last_webauthn_challenge_data; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.mfa_factors.last_webauthn_challenge_data IS 'Stores the latest WebAuthn challenge data including attestation/assertion for customer verification';


--
-- Name: mfa_recovery_code_sets; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.mfa_recovery_code_sets (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    mfa_factor_id uuid NOT NULL,
    failed_verification_count integer DEFAULT 0 NOT NULL,
    verification_locked_until timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT mfa_recovery_code_sets_failed_verification_count_check CHECK ((failed_verification_count >= 0))
);


--
-- Name: mfa_recovery_codes; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.mfa_recovery_codes (
    id uuid NOT NULL,
    mfa_recovery_code_set_id uuid NOT NULL,
    code_hash text NOT NULL,
    consumed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: oauth_authorizations; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.oauth_authorizations (
    id uuid NOT NULL,
    authorization_id text NOT NULL,
    client_id uuid NOT NULL,
    user_id uuid,
    redirect_uri text NOT NULL,
    scope text NOT NULL,
    state text,
    resource text,
    code_challenge text,
    code_challenge_method auth.code_challenge_method,
    response_type auth.oauth_response_type DEFAULT 'code'::auth.oauth_response_type NOT NULL,
    status auth.oauth_authorization_status DEFAULT 'pending'::auth.oauth_authorization_status NOT NULL,
    authorization_code text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone DEFAULT (now() + '00:03:00'::interval) NOT NULL,
    approved_at timestamp with time zone,
    nonce text,
    CONSTRAINT oauth_authorizations_authorization_code_length CHECK ((char_length(authorization_code) <= 255)),
    CONSTRAINT oauth_authorizations_code_challenge_length CHECK ((char_length(code_challenge) <= 128)),
    CONSTRAINT oauth_authorizations_expires_at_future CHECK ((expires_at > created_at)),
    CONSTRAINT oauth_authorizations_nonce_length CHECK ((char_length(nonce) <= 255)),
    CONSTRAINT oauth_authorizations_redirect_uri_length CHECK ((char_length(redirect_uri) <= 2048)),
    CONSTRAINT oauth_authorizations_resource_length CHECK ((char_length(resource) <= 2048)),
    CONSTRAINT oauth_authorizations_scope_length CHECK ((char_length(scope) <= 4096)),
    CONSTRAINT oauth_authorizations_state_length CHECK ((char_length(state) <= 4096))
);


--
-- Name: oauth_client_states; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.oauth_client_states (
    id uuid NOT NULL,
    provider_type text NOT NULL,
    code_verifier text,
    created_at timestamp with time zone NOT NULL
);


--
-- Name: TABLE oauth_client_states; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.oauth_client_states IS 'Stores OAuth states for third-party provider authentication flows where Supabase acts as the OAuth client.';


--
-- Name: oauth_clients; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.oauth_clients (
    id uuid NOT NULL,
    client_secret_hash text,
    registration_type auth.oauth_registration_type NOT NULL,
    redirect_uris text NOT NULL,
    grant_types text NOT NULL,
    client_name text,
    client_uri text,
    logo_uri text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    client_type auth.oauth_client_type DEFAULT 'confidential'::auth.oauth_client_type NOT NULL,
    token_endpoint_auth_method text NOT NULL,
    CONSTRAINT oauth_clients_client_name_length CHECK ((char_length(client_name) <= 1024)),
    CONSTRAINT oauth_clients_client_uri_length CHECK ((char_length(client_uri) <= 2048)),
    CONSTRAINT oauth_clients_logo_uri_length CHECK ((char_length(logo_uri) <= 2048)),
    CONSTRAINT oauth_clients_token_endpoint_auth_method_check CHECK ((token_endpoint_auth_method = ANY (ARRAY['client_secret_basic'::text, 'client_secret_post'::text, 'none'::text])))
);


--
-- Name: oauth_consents; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.oauth_consents (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    client_id uuid NOT NULL,
    scopes text NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    CONSTRAINT oauth_consents_revoked_after_granted CHECK (((revoked_at IS NULL) OR (revoked_at >= granted_at))),
    CONSTRAINT oauth_consents_scopes_length CHECK ((char_length(scopes) <= 2048)),
    CONSTRAINT oauth_consents_scopes_not_empty CHECK ((char_length(TRIM(BOTH FROM scopes)) > 0))
);


--
-- Name: one_time_tokens; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.one_time_tokens (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    token_type auth.one_time_token_type NOT NULL,
    token_hash text NOT NULL,
    relates_to text NOT NULL,
    created_at timestamp without time zone DEFAULT now() NOT NULL,
    updated_at timestamp without time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone,
    link_token_hash text,
    CONSTRAINT one_time_tokens_token_hash_check CHECK ((char_length(token_hash) > 0))
);


--
-- Name: refresh_tokens; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.refresh_tokens (
    instance_id uuid,
    id bigint NOT NULL,
    token character varying(255),
    user_id character varying(255),
    revoked boolean,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    parent character varying(255),
    session_id uuid
);


--
-- Name: TABLE refresh_tokens; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.refresh_tokens IS 'Auth: Store of tokens used to refresh JWT tokens once they expire.';


--
-- Name: refresh_tokens_id_seq; Type: SEQUENCE; Schema: auth; Owner: -
--

CREATE SEQUENCE auth.refresh_tokens_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: refresh_tokens_id_seq; Type: SEQUENCE OWNED BY; Schema: auth; Owner: -
--

ALTER SEQUENCE auth.refresh_tokens_id_seq OWNED BY auth.refresh_tokens.id;


--
-- Name: saml_providers; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.saml_providers (
    id uuid NOT NULL,
    sso_provider_id uuid NOT NULL,
    entity_id text NOT NULL,
    metadata_xml text NOT NULL,
    metadata_url text,
    attribute_mapping jsonb,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    name_id_format text,
    dedicated_scope boolean,
    CONSTRAINT "entity_id not empty" CHECK ((char_length(entity_id) > 0)),
    CONSTRAINT "metadata_url not empty" CHECK (((metadata_url = NULL::text) OR (char_length(metadata_url) > 0))),
    CONSTRAINT "metadata_xml not empty" CHECK ((char_length(metadata_xml) > 0))
);


--
-- Name: TABLE saml_providers; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.saml_providers IS 'Auth: Manages SAML Identity Provider connections.';


--
-- Name: saml_relay_states; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.saml_relay_states (
    id uuid NOT NULL,
    sso_provider_id uuid NOT NULL,
    request_id text NOT NULL,
    for_email text,
    redirect_to text,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    flow_state_id uuid,
    CONSTRAINT "request_id not empty" CHECK ((char_length(request_id) > 0))
);


--
-- Name: TABLE saml_relay_states; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.saml_relay_states IS 'Auth: Contains SAML Relay State information for each Service Provider initiated login.';


--
-- Name: schema_migrations; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.schema_migrations (
    version character varying(255) NOT NULL
);


--
-- Name: TABLE schema_migrations; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.schema_migrations IS 'Auth: Manages updates to the auth system.';


--
-- Name: scim_tokens; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.scim_tokens (
    id uuid NOT NULL,
    sso_provider_id uuid NOT NULL,
    token_hash text NOT NULL,
    prefix text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone,
    revoked_at timestamp with time zone,
    last_used_at timestamp with time zone,
    CONSTRAINT scim_tokens_expires_at_future CHECK (((expires_at IS NULL) OR (expires_at > created_at))),
    CONSTRAINT scim_tokens_revoked_after_created CHECK (((revoked_at IS NULL) OR (revoked_at >= created_at))),
    CONSTRAINT scim_tokens_token_hash_check CHECK ((token_hash ~ '^[0-9a-f]{64}$'::text))
);


--
-- Name: scim_users; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.scim_users (
    id uuid NOT NULL,
    sso_provider_id uuid NOT NULL,
    user_id uuid,
    resource jsonb NOT NULL,
    user_name text GENERATED ALWAYS AS (lower((resource ->> 'userName'::text))) STORED NOT NULL,
    external_id text GENERATED ALWAYS AS ((resource ->> 'externalId'::text)) STORED,
    active boolean GENERATED ALWAYS AS (COALESCE(((resource ->> 'active'::text))::boolean, true)) STORED NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone
);


--
-- Name: sessions; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.sessions (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    factor_id uuid,
    aal auth.aal_level,
    not_after timestamp with time zone,
    refreshed_at timestamp without time zone,
    user_agent text,
    ip inet,
    tag text,
    oauth_client_id uuid,
    refresh_token_hmac_key text,
    refresh_token_counter bigint,
    scopes text,
    CONSTRAINT sessions_scopes_length CHECK ((char_length(scopes) <= 4096))
);


--
-- Name: TABLE sessions; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.sessions IS 'Auth: Stores session data associated to a user.';


--
-- Name: COLUMN sessions.not_after; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.sessions.not_after IS 'Auth: Not after is a nullable column that contains a timestamp after which the session should be regarded as expired.';


--
-- Name: COLUMN sessions.refresh_token_hmac_key; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.sessions.refresh_token_hmac_key IS 'Holds a HMAC-SHA256 key used to sign refresh tokens for this session.';


--
-- Name: COLUMN sessions.refresh_token_counter; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.sessions.refresh_token_counter IS 'Holds the ID (counter) of the last issued refresh token.';


--
-- Name: sso_domains; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.sso_domains (
    id uuid NOT NULL,
    sso_provider_id uuid NOT NULL,
    domain text NOT NULL,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    CONSTRAINT "domain not empty" CHECK ((char_length(domain) > 0))
);


--
-- Name: TABLE sso_domains; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.sso_domains IS 'Auth: Manages SSO email address domain mapping to an SSO Identity Provider.';


--
-- Name: sso_providers; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.sso_providers (
    id uuid NOT NULL,
    resource_id text,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    disabled boolean,
    CONSTRAINT "resource_id not empty" CHECK (((resource_id = NULL::text) OR (char_length(resource_id) > 0)))
);


--
-- Name: TABLE sso_providers; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.sso_providers IS 'Auth: Manages SSO identity provider information; see saml_providers for SAML.';


--
-- Name: COLUMN sso_providers.resource_id; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.sso_providers.resource_id IS 'Auth: Uniquely identifies a SSO provider according to a user-chosen resource ID (case insensitive), useful in infrastructure as code.';


--
-- Name: users; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.users (
    instance_id uuid,
    id uuid NOT NULL,
    aud character varying(255),
    role character varying(255),
    email character varying(255),
    encrypted_password character varying(255),
    email_confirmed_at timestamp with time zone,
    invited_at timestamp with time zone,
    confirmation_token character varying(255),
    confirmation_sent_at timestamp with time zone,
    recovery_token character varying(255),
    recovery_sent_at timestamp with time zone,
    email_change_token_new character varying(255),
    email_change character varying(255),
    email_change_sent_at timestamp with time zone,
    last_sign_in_at timestamp with time zone,
    raw_app_meta_data jsonb,
    raw_user_meta_data jsonb,
    is_super_admin boolean,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    phone text DEFAULT NULL::character varying,
    phone_confirmed_at timestamp with time zone,
    phone_change text DEFAULT ''::character varying,
    phone_change_token character varying(255) DEFAULT ''::character varying,
    phone_change_sent_at timestamp with time zone,
    confirmed_at timestamp with time zone GENERATED ALWAYS AS (LEAST(email_confirmed_at, phone_confirmed_at)) STORED,
    email_change_token_current character varying(255) DEFAULT ''::character varying,
    email_change_confirm_status smallint DEFAULT 0,
    banned_until timestamp with time zone,
    reauthentication_token character varying(255) DEFAULT ''::character varying,
    reauthentication_sent_at timestamp with time zone,
    is_sso_user boolean DEFAULT false NOT NULL,
    deleted_at timestamp with time zone,
    is_anonymous boolean DEFAULT false NOT NULL,
    CONSTRAINT users_email_change_confirm_status_check CHECK (((email_change_confirm_status >= 0) AND (email_change_confirm_status <= 2)))
);


--
-- Name: TABLE users; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON TABLE auth.users IS 'Auth: Stores user login data within a secure schema.';


--
-- Name: COLUMN users.is_sso_user; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON COLUMN auth.users.is_sso_user IS 'Auth: Set this column to true when the account comes from SSO. These accounts can have duplicate emails.';


--
-- Name: webauthn_challenges; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.webauthn_challenges (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid,
    challenge_type text NOT NULL,
    session_data jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    CONSTRAINT webauthn_challenges_challenge_type_check CHECK ((challenge_type = ANY (ARRAY['signup'::text, 'registration'::text, 'authentication'::text])))
);


--
-- Name: webauthn_credentials; Type: TABLE; Schema: auth; Owner: -
--

CREATE TABLE auth.webauthn_credentials (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    credential_id bytea NOT NULL,
    public_key bytea NOT NULL,
    attestation_type text DEFAULT ''::text NOT NULL,
    aaguid uuid,
    sign_count bigint DEFAULT 0 NOT NULL,
    transports jsonb DEFAULT '[]'::jsonb NOT NULL,
    backup_eligible boolean DEFAULT false NOT NULL,
    backed_up boolean DEFAULT false NOT NULL,
    friendly_name text DEFAULT ''::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_used_at timestamp with time zone
);


--
-- Name: agent_personas; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.agent_personas (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    key text NOT NULL,
    name text NOT NULL,
    title text,
    tagline text,
    style text,
    description text,
    key_principles jsonb,
    accent_color text,
    icon_name text,
    focus text,
    famous_quotes jsonb,
    persona_prompt text,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE agent_personas; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.agent_personas IS 'AI investor personas (Buffett, Wood, Lynch, Ackman, etc.) with system prompts';


--
-- Name: COLUMN agent_personas.key; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.agent_personas.key IS 'Snake_case identifier: warren_buffett, cathie_wood, etc.';


--
-- Name: COLUMN agent_personas.persona_prompt; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.agent_personas.persona_prompt IS 'System prompt sent to LLM for report generation';


--
-- Name: ai_insight_budget; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ai_insight_budget (
    budget_day date NOT NULL,
    gen_count integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: ai_insight_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ai_insight_cache (
    id bigint NOT NULL,
    scope text NOT NULL,
    headline text NOT NULL,
    bullets jsonb NOT NULL,
    sentiment text NOT NULL,
    article_count integer DEFAULT 0 NOT NULL,
    inputset_id text NOT NULL,
    prompt_version integer DEFAULT 1 NOT NULL,
    ai_model text NOT NULL,
    trigger_reason text,
    generated_at timestamp with time zone DEFAULT now() NOT NULL,
    close_cycle timestamp with time zone NOT NULL,
    soft_expires_at timestamp with time zone NOT NULL,
    hard_expires_at timestamp with time zone NOT NULL,
    price_move jsonb,
    sources jsonb,
    CONSTRAINT ai_insight_article_count_check CHECK ((article_count >= 0)),
    CONSTRAINT ai_insight_bullets_check CHECK (((jsonb_typeof(bullets) = 'array'::text) AND ((jsonb_array_length(bullets) >= 2) AND (jsonb_array_length(bullets) <= 5)))),
    CONSTRAINT ai_insight_expiry_order_check CHECK ((soft_expires_at <= hard_expires_at)),
    CONSTRAINT ai_insight_headline_check CHECK (((char_length(headline) >= 1) AND (char_length(headline) <= 240))),
    CONSTRAINT ai_insight_scope_check CHECK (((char_length(scope) >= 1) AND (char_length(scope) <= 32))),
    CONSTRAINT ai_insight_sentiment_check CHECK ((lower(sentiment) = ANY (ARRAY['bullish'::text, 'bearish'::text, 'neutral'::text])))
);


--
-- Name: ai_insight_cache_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ai_insight_cache_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: ai_insight_cache_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ai_insight_cache_id_seq OWNED BY public.ai_insight_cache.id;


--
-- Name: analytics_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.analytics_events (
    id bigint NOT NULL,
    identity_key uuid NOT NULL,
    session_id text,
    event text NOT NULL,
    props jsonb DEFAULT '{}'::jsonb NOT NULL,
    app_version text,
    platform text,
    client_ts timestamp with time zone,
    server_ts timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE analytics_events; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.analytics_events IS 'First-party product analytics. identity_key = real user id OR per-install guest uuid (no FK, by design). props is low-cardinality dimensions only — never user-typed text. Swept on a retention window; not a system of record.';


--
-- Name: analytics_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.analytics_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: analytics_events_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.analytics_events_id_seq OWNED BY public.analytics_events.id;


--
-- Name: apple_sign_in_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.apple_sign_in_grants (
    user_id uuid NOT NULL,
    apple_sub text NOT NULL,
    client_id text NOT NULL,
    refresh_token text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT apple_sign_in_grants_apple_sub_check CHECK (((char_length(apple_sub) >= 1) AND (char_length(apple_sub) <= 255))),
    CONSTRAINT apple_sign_in_grants_client_id_check CHECK (((char_length(client_id) >= 1) AND (char_length(client_id) <= 255))),
    CONSTRAINT apple_sign_in_grants_refresh_token_check CHECK (((char_length(refresh_token) >= 1) AND (char_length(refresh_token) <= 4096)))
);


--
-- Name: TABLE apple_sign_in_grants; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.apple_sign_in_grants IS 'Sign in with Apple refresh token per user, kept ONLY so DELETE /users/me can revoke the Apple grant (Apple account-deletion guidance; SOC-04). Written by /auth/oauth from the sign-in''s authorization code (app >= 1.04), read once at deletion, cascades with the account. Service-role-only; the token is unusable without the .p8-signed client secret.';


--
-- Name: COLUMN apple_sign_in_grants.apple_sub; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.apple_sign_in_grants.apple_sub IS 'Apple user id (identity token sub = the app''s credential.user). The exchange stores a token only when the code''s subject equals the verified identity token''s.';


--
-- Name: COLUMN apple_sign_in_grants.refresh_token; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.apple_sign_in_grants.refresh_token IS 'Apple refresh token. A credential: never logged, never returned by any route.';


--
-- Name: article_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.article_chunks (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    article_id uuid NOT NULL,
    chunk_index integer NOT NULL,
    chunk_text text NOT NULL,
    embedding public.vector(1536),
    section_title text,
    token_count integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: auth_refresh_families; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auth_refresh_families (
    family_id uuid NOT NULL,
    user_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    auth_time timestamp with time zone,
    revoked_at timestamp with time zone,
    revoke_reason text,
    CONSTRAINT auth_refresh_families_revoke_reason_check CHECK (((revoke_reason IS NULL) OR (revoke_reason = ANY (ARRAY['logout'::text, 'reuse'::text, 'signout_all'::text])))),
    CONSTRAINT auth_refresh_families_revoked_pair_check CHECK (((revoked_at IS NULL) = (revoke_reason IS NULL)))
);


--
-- Name: TABLE auth_refresh_families; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.auth_refresh_families IS 'One row per app session (a sign-in on one device): the family of refresh tokens it rotates through, carried in every token as `sid`. revoked_at ends the session: logout, reuse of a retired token, or sign-out-all. Written only by the 214 functions. Migration 214.';


--
-- Name: auth_refresh_tokens; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.auth_refresh_tokens (
    jti uuid NOT NULL,
    family_id uuid NOT NULL,
    user_id uuid NOT NULL,
    parent_jti uuid,
    issued_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    revoked_at timestamp with time zone,
    replaced_by uuid,
    child_count integer DEFAULT 0 NOT NULL,
    legacy boolean DEFAULT false NOT NULL,
    CONSTRAINT auth_refresh_tokens_child_count_check CHECK ((child_count >= 0))
);


--
-- Name: TABLE auth_refresh_tokens; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.auth_refresh_tokens IS 'One row per app refresh token (jti claim). Single-use: /auth/refresh sets revoked_at + replaced_by and mints the successor; a retired token presented again outside the grace window revokes its whole family (auth_refresh_families). Rows past expires_at are pruned per user by the 214 functions. Written only by those functions. Migration 214.';


--
-- Name: book_chapters; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_chapters (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    book_id uuid NOT NULL,
    chapter_number integer NOT NULL,
    chapter_title text NOT NULL,
    sections jsonb NOT NULL,
    audio_duration_seconds integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: COLUMN book_chapters.sections; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.book_chapters.sections IS 'JSONB array: [{title, content, iconName?}]';


--
-- Name: book_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.book_chunks (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    book_id uuid NOT NULL,
    chapter_number integer,
    chunk_index integer NOT NULL,
    chunk_text text NOT NULL,
    embedding public.vector(1536),
    section_title text,
    token_count integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: books; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.books (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    title text NOT NULL,
    author text NOT NULL,
    description text,
    cover_image_name text,
    page_count integer,
    published_year integer,
    rating numeric,
    level public.book_level,
    is_most_read boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE books; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.books IS 'Investment education books available in the Learn section';


--
-- Name: chat_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_messages (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    session_id uuid NOT NULL,
    role public.chat_message_role NOT NULL,
    content text NOT NULL,
    rich_content jsonb,
    citations jsonb,
    tokens_used integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE chat_messages; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.chat_messages IS 'Individual messages within a chat session';


--
-- Name: COLUMN chat_messages.rich_content; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_messages.rich_content IS 'JSONB array of typed blocks: text, sentimentAnalysis, stockPerformance, riskFactors, tip, bulletPoints';


--
-- Name: COLUMN chat_messages.citations; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_messages.citations IS 'JSONB array: [{source, title, url?}]';


--
-- Name: chat_sessions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_sessions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    title text,
    session_type text DEFAULT 'NORMAL'::text NOT NULL,
    stock_id text,
    preview_message text,
    message_count integer DEFAULT 0 NOT NULL,
    is_saved boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_message_at timestamp with time zone DEFAULT now() NOT NULL,
    context_type text,
    reference_id text,
    context_snapshot text,
    memory_summary text,
    memory_summary_upto timestamp with time zone,
    free_followup_until timestamp with time zone
);


--
-- Name: TABLE chat_sessions; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.chat_sessions IS 'AI chat sessions. Types: BOOK, CONCEPT, STOCK, NORMAL, JOURNEY, REPORT';


--
-- Name: COLUMN chat_sessions.user_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_sessions.user_id IS 'A real public.users id, OR a per-INSTALL synthetic uuid from guest_user_id_for() for signed-out users. NO foreign key by design (migration 111), same as watchlist_items and research_reports. Account deletion therefore clears this table EXPLICITLY via _UNLINKED_USER_TABLES, not via a cascade; chat_messages still cascades from chat_sessions.';


--
-- Name: COLUMN chat_sessions.stock_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_sessions.stock_id IS 'Ticker symbol if chat is about a specific stock';


--
-- Name: COLUMN chat_sessions.context_type; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_sessions.context_type IS 'Screen the chat is grounded on (ChatContextType): TICKER_REPORT, STOCK, ETF, CRYPTO, INDEX, COMMODITY, MONEY_MOVES_ARTICLE, JOURNEY_LESSON, BOOK, NONE. NULL for legacy/general chats.';


--
-- Name: COLUMN chat_sessions.reference_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_sessions.reference_id IS 'Identifier the ChatContextResolver fetches by: ticker, "TICKER|persona" (reports), article slug, book curriculum order, etc. NULL when context_type is NONE/absent.';


--
-- Name: COLUMN chat_sessions.context_snapshot; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_sessions.context_snapshot IS 'Last on-screen grounding snapshot iOS sent (SendChatMessageRequest.context), persisted so a history reopen (where iOS sends no context) can replay the exact data the user saw. Written best-effort by the chat endpoints; NULL for legacy/general chats and any turn that never carried a client snapshot.';


--
-- Name: COLUMN chat_sessions.memory_summary; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_sessions.memory_summary IS 'Rolling flash-lite summary of the conversation turns older than the verbatim recent window, cached so it is not regenerated every turn. Written best-effort by ChatService._condense_history; NULL until a chat grows past _RECENT_TURNS.';


--
-- Name: COLUMN chat_sessions.memory_summary_upto; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_sessions.memory_summary_upto IS 'created_at of the newest chat_message included in memory_summary. The service regenerates the summary once CHAT_SUMMARY_REFRESH_AFTER_MESSAGES older-slice messages are newer than this watermark. NULL means no usable cached summary.';


--
-- Name: COLUMN chat_sessions.free_followup_until; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_sessions.free_followup_until IS 'When the session''s one free follow-up expires. Set after a CHARGED turn; cleared atomically by claim_free_followup(). NULL means no allowance. A free turn never sets it — that is what stops a free streak.';


--
-- Name: chat_starter_answers; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_starter_answers (
    question_hash text NOT NULL,
    answer_date date NOT NULL,
    question text NOT NULL,
    answer text NOT NULL,
    widget jsonb,
    suggestions jsonb DEFAULT '[]'::jsonb NOT NULL,
    tokens_used integer,
    model text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE chat_starter_answers; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.chat_starter_answers IS 'Pre-computed answers to the day''s Ask Cay AI suggestion chips, so tapping one replays a stored answer instead of paying a Gemini turn. Keyed on a versioned hash of the QUESTION, not the chip slot, because the chip set drifts intraday as the hot-ticker and hot-sector slots track the tape. One ET day of retention: yesterday''s answer to a "today" question is wrong, not merely stale. Written by app/services/chat_starter_warm_service.py; read by the chat streaming endpoint. (Before 2026-10-02 an answer could rest on a Google-grounded web search; that tier is retired and migration 189 purged its rows.)';


--
-- Name: COLUMN chat_starter_answers.question_hash; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_starter_answers.question_hash IS 'SHA-256 of a version prefix (v2) plus the NFKC-normalised, case-folded question text (chat_starter_warm_service.question_hash). Fixed-width key; the raw question is kept alongside so a collision would be visible rather than silent.';


--
-- Name: COLUMN chat_starter_answers.answer_date; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_starter_answers.answer_date IS 'ET trading day, matching the rotation''s own boundary. UTC here would roll the answers and the questions over at different moments.';


--
-- Name: chat_starters; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_starters (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    slug text NOT NULL,
    text text NOT NULL,
    scope text DEFAULT 'global'::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT chat_starters_scope_check CHECK ((scope = ANY (ARRAY['global'::text, 'ticker'::text, 'etf'::text, 'crypto'::text, 'commodity'::text, 'index'::text]))),
    CONSTRAINT chat_starters_text_length CHECK (((char_length(text) >= 4) AND (char_length(text) <= 140)))
);


--
-- Name: TABLE chat_starters; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.chat_starters IS 'Editorial pool of starter questions for the Ask Cay AI chat. One row per question; scope says which surface it belongs to (global chat, or an asset detail bar, whose rows carry a literal {symbol} placeholder the client fills in). The DAY''S selection is not stored - app/services/daily_rotation.py derives it as a pure function of the pool and the ET date, so every instance agrees without coordination. Read only by app/services/chat_starters_service.py and served via GET /api/v1/chat/starters; seeded from backend/data/chat_starters.json by scripts/seed_chat_starters.py.';


--
-- Name: COLUMN chat_starters.scope; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_starters.scope IS 'global | ticker | etf | crypto | commodity | index. Non-global rows MUST contain exactly one {symbol} placeholder; iOS drops any template it cannot fill rather than rendering a raw brace.';


--
-- Name: COLUMN chat_starters.sort_order; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.chat_starters.sort_order IS 'Editorial grouping only. It does NOT drive what the user sees: normalize_pool() sorts the pool canonically because PostgREST does not guarantee row order without an ORDER BY, and a position-dependent schedule would let two instances disagree on the same day.';


--
-- Name: chat_usage_budget; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chat_usage_budget (
    user_id uuid NOT NULL,
    budget_day date NOT NULL,
    turn_count integer DEFAULT 0 NOT NULL,
    token_count bigint DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: commodity_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.commodity_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    cache_key text NOT NULL,
    symbol text NOT NULL,
    category text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE commodity_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.commodity_cache IS 'Per-section commodity detail cache (12h TTL, enforced in application code via cached_at). cache_key = "{SYMBOL}:{category}" for category=derived, or "{SYMBOL}:chart:{range}:{interval}" for category=chart. Holds only sections that are expensive to rebuild AND slow to change; quotes and the raw daily history are deliberately excluded (a persisted price is a stale price, and the history is large enough that reading it back is slower than re-fetching it). Written by app/services/commodity_service.py.';


--
-- Name: company_filing_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.company_filing_chunks (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    filing_type text NOT NULL,
    fiscal_year integer,
    fiscal_quarter integer,
    chunk_index integer NOT NULL,
    chunk_text text NOT NULL,
    embedding public.vector(1536),
    section_title text,
    token_count integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE company_filing_chunks; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.company_filing_chunks IS 'Vectorized SEC filing chunks for RAG-based company research';


--
-- Name: company_profile_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.company_profile_cache (
    ticker text NOT NULL,
    profile_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: competitor_intel_audit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.competitor_intel_audit (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    ticker text NOT NULL,
    status text NOT NULL,
    raw_response jsonb,
    suggested_tickers text[],
    validated_tickers text[],
    rejected jsonb,
    source_labels text[],
    tokens_used integer,
    model_version text,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT competitor_intel_audit_status_check CHECK ((status = ANY (ARRAY['applied'::text, 'applied_with_rejections'::text, 'rejected_no_validated'::text, 'gemini_error'::text, 'skipped_kill_switch'::text])))
);


--
-- Name: TABLE competitor_intel_audit; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.competitor_intel_audit IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: competitor_intel_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.competitor_intel_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: competitor_intel_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.competitor_intel_audit_id_seq OWNED BY public.competitor_intel_audit.id;


--
-- Name: competitor_intel_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.competitor_intel_cache (
    ticker text NOT NULL,
    competitor_tickers text[] NOT NULL,
    source_labels text[] DEFAULT '{}'::text[] NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    model_version text,
    competitor_details jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: TABLE competitor_intel_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.competitor_intel_cache IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: COLUMN competitor_intel_cache.competitor_tickers; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.competitor_intel_cache.competitor_tickers IS 'Validated competitor tickers (FMP profile with positive market cap), ordered by grounded-research directness, most direct first (share of the focal company''s revenue each one contests). Mainly-customer / supplier / design-partner rows are excluded. Not ordered by market cap.';


--
-- Name: COLUMN competitor_intel_cache.competitor_details; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.competitor_intel_cache.competitor_details IS 'Per-competitor detail from the grounded research, keyed by ticker: {"TICKER": {"segment": "<where it competes, <= 48 chars, cleaned>"}}. A ticker with no usable label is absent. Written with model_version ''<model>|cip-v2''; a row stamped ''|cip-v2-nodetails'' was written before this column existed and is re-extracted.';


--
-- Name: competitor_map_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.competitor_map_cache (
    ticker text NOT NULL,
    status text NOT NULL,
    competitors jsonb DEFAULT '[]'::jsonb NOT NULL,
    filing_form text,
    filing_accession text,
    filing_date text,
    focal_name text,
    model_version text NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    CONSTRAINT competitor_map_cache_competitors_is_array CHECK ((jsonb_typeof(competitors) = 'array'::text)),
    CONSTRAINT competitor_map_cache_status_valid CHECK ((status = ANY (ARRAY['ok'::text, 'empty'::text])))
);


--
-- Name: TABLE competitor_map_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.competitor_map_cache IS 'Who competes with a company, most direct first, for the report''s competitor list (migration 223): the rivals its latest annual report names (basis filing), plus rivals from the model''s own knowledge when fewer than three check out (basis knowledge), each checked against the ticker''s FMP profile. Written and read only by app/services/competitor_map_service.py; rebuilt every 90 days.';


--
-- Name: corporate_action_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.corporate_action_cache (
    symbol text NOT NULL,
    kind text NOT NULL,
    from_date date NOT NULL,
    to_date date NOT NULL,
    events jsonb DEFAULT '[]'::jsonb NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE corporate_action_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.corporate_action_cache IS 'Stock splits and ex-dividend dates derived from entitled FMP price series, because /splits and /dividends are outside the signed Order Form and answer 402. Rows cover a CLOSED date window only: the adjustment-factor ratio inside a finished window is invariant under FMP''s later restatements, so such a row never needs invalidating. Written by app/services/corporate_actions_service.py; read by whale_service, holders_service and the two 13F hydration scripts.';


--
-- Name: COLUMN corporate_action_cache.kind; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.corporate_action_cache.kind IS '"split" (derived vs /non-split-adjusted) or "dividend" (vs /dividend-adjusted).';


--
-- Name: COLUMN corporate_action_cache.events; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.corporate_action_cache.events IS 'JSONB array of {date, observed, numerator, denominator}. numerator/denominator are NULL for an adjustment that is not a nameable split ratio — a spin-off, or a reverse split outside the classifier range. An empty array is a MEANINGFUL result ("no split in this window") and is the answer to the large majority of queries.';


--
-- Name: credit_packs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.credit_packs (
    product_id text NOT NULL,
    credits integer NOT NULL,
    price_cents integer DEFAULT 0 NOT NULL,
    display_name text NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT credit_packs_credits_positive CHECK ((credits > 0)),
    CONSTRAINT credit_packs_price_nonneg CHECK ((price_cents >= 0))
);


--
-- Name: credit_purchases; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.credit_purchases (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    transaction_id text NOT NULL,
    environment text DEFAULT 'Production'::text NOT NULL,
    original_transaction_id text,
    product_id text NOT NULL,
    credits integer NOT NULL,
    price_cents integer,
    app_account_token uuid,
    purchased_at timestamp with time zone,
    revoked_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT credit_purchases_credits_positive CHECK ((credits > 0))
);


--
-- Name: credit_purchases_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.credit_purchases_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: credit_purchases_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.credit_purchases_id_seq OWNED BY public.credit_purchases.id;


--
-- Name: credit_transactions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.credit_transactions (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    delta integer NOT NULL,
    reason text NOT NULL,
    ref_id text,
    balance_after integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    granted_delta integer DEFAULT 0 NOT NULL,
    purchased_delta integer DEFAULT 0 NOT NULL,
    reverses_id bigint,
    covered integer DEFAULT 0 NOT NULL
);


--
-- Name: COLUMN credit_transactions.balance_after; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.credit_transactions.balance_after IS 'The balance after this row, as its WRITER saw it. Two conventions, kept for history: spend_credits / refund_credits / add_purchased_credits / revoke_purchased_credits / the tester seed write spendable (both pools); the granted-pool writers (grant, monthly_reset, monthly_expired, tier_upgrade, tier_revoked) write the GRANTED remaining only. Nothing reads it — the balance is user_credits.spendable, and SUM(delta) ties out to it for history written after migration 194.';


--
-- Name: COLUMN credit_transactions.granted_delta; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.credit_transactions.granted_delta IS 'Signed portion of `delta` that moved the GRANTED pool. delta = granted_delta + purchased_delta for every row written from migration 118 onward. Rows written BEFORE 118 have 0/0 with a non-zero delta — refund_credits treats a 0/0 spend row as "unknown split" and falls back to granted-first, which is the direction that cannot mint permanent credits.';


--
-- Name: COLUMN credit_transactions.purchased_delta; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.credit_transactions.purchased_delta IS 'Signed portion of `delta` that moved the PURCHASED pool. See granted_delta.';


--
-- Name: COLUMN credit_transactions.reverses_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.credit_transactions.reverses_id IS 'For a refund row: the id of the DEBIT row it reverses. NULL on debits, on grants, on monthly resets, and on any refund that found no matching debit (the granted-first fallback). A debit with a row pointing at it is already reversed and can never be paired again — that is what makes over-returning to either pool impossible. See migration 124.';


--
-- Name: COLUMN credit_transactions.covered; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.credit_transactions.covered IS 'On a refund row (reverses_id set): how much of the charge an Apple-refund clawback had already paid for, so it was not paid back (refund_credits, migration 200). delta + covered = what the refund settled; a replay compares it with the charge and reports `short`. 0 on every other row and on rows written before 200.';


--
-- Name: credit_transactions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.credit_transactions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: credit_transactions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.credit_transactions_id_seq OWNED BY public.credit_transactions.id;


--
-- Name: crypto_coin_id_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crypto_coin_id_cache (
    symbol text NOT NULL,
    coingecko_id text NOT NULL,
    name text,
    cached_at timestamp with time zone DEFAULT now()
);


--
-- Name: crypto_fundamentals_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crypto_fundamentals_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    symbol text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now()
);


--
-- Name: crypto_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.crypto_snapshots (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    symbol text NOT NULL,
    category text NOT NULL,
    paragraphs jsonb NOT NULL,
    generated_at timestamp with time zone DEFAULT now(),
    generated_by text DEFAULT 'gemini-2.5-flash'::text
);


--
-- Name: dcf_fair_value_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.dcf_fair_value_cache (
    ticker text NOT NULL,
    model_version text NOT NULL,
    response_json jsonb NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE dcf_fair_value_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.dcf_fair_value_cache IS 'Tier-2 cache (24 h) of the Caydex Fair Value Estimate (DCF). One row per ticker; a row whose model_version differs from the running model is ignored. Global and impersonal: no per-user column may exist. Written and read by app/services/dcf_fair_value_service.py.';


--
-- Name: dcf_fair_value_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.dcf_fair_value_history (
    id bigint NOT NULL,
    ticker text NOT NULL,
    as_of_date date NOT NULL,
    model_version text NOT NULL,
    status text NOT NULL,
    refusal_code text,
    fair_value double precision,
    range_low double precision,
    range_high double precision,
    alternative_value double precision,
    price double precision,
    inputs jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT dcf_fair_value_history_check CHECK (((status = 'ok'::text) = (fair_value IS NOT NULL))),
    CONSTRAINT dcf_fair_value_history_check1 CHECK (((status = 'refused'::text) = (refusal_code IS NOT NULL))),
    CONSTRAINT dcf_fair_value_history_status_check CHECK ((status = ANY (ARRAY['ok'::text, 'refused'::text])))
);


--
-- Name: TABLE dcf_fair_value_history; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.dcf_fair_value_history IS 'Append-only record of every Caydex Fair Value Estimate computed: one row per (ticker, ET date, model version) with the inputs it depended on. FMP keeps no consensus history, so this is the only record of what the forecast was on a given day, and of what was published. Never updated or deleted by the app. Global and impersonal: no per-user column may exist.';


--
-- Name: COLUMN dcf_fair_value_history.as_of_date; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.dcf_fair_value_history.as_of_date IS 'ET calendar date of the computation (one row per ticker per day per model version).';


--
-- Name: COLUMN dcf_fair_value_history.price; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.dcf_fair_value_history.price IS 'Share price when computed, for later analysis only. The value itself does not use it.';


--
-- Name: COLUMN dcf_fair_value_history.inputs; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.dcf_fair_value_history.inputs IS 'Every input: rates, beta, shares, debt, the 5 fiscal years used, the consensus rows.';


--
-- Name: dcf_fair_value_history_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.dcf_fair_value_history_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: dcf_fair_value_history_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.dcf_fair_value_history_id_seq OWNED BY public.dcf_fair_value_history.id;


--
-- Name: deleted_account_fingerprints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.deleted_account_fingerprints (
    fingerprint text NOT NULL,
    kind text NOT NULL,
    first_recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    last_recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    times_recorded integer DEFAULT 1 NOT NULL,
    times_matched integer DEFAULT 0 NOT NULL,
    last_matched_at timestamp with time zone,
    CONSTRAINT deleted_account_fingerprints_fingerprint_check CHECK ((fingerprint ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT deleted_account_fingerprints_kind_check CHECK ((kind ~ '^[a-z0-9_]{1,32}$'::text)),
    CONSTRAINT deleted_account_fingerprints_times_matched_check CHECK ((times_matched >= 0)),
    CONSTRAINT deleted_account_fingerprints_times_recorded_check CHECK ((times_recorded >= 1))
);


--
-- Name: TABLE deleted_account_fingerprints; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.deleted_account_fingerprints IS 'HMAC-SHA256 fingerprints (Vault key deleted_account_fingerprint_key) of DELETED accounts: canonical email and Apple/Google subject. No user id, no email. Read only by the sign-up trigger that withholds the free welcome grant from a returning account; written by record_deleted_account() from DELETE /users/me. Kept 90 days from the last deletion (expires_at), never matched after that. Migration 211, audit CC-01. SERVICE-ROLE ONLY.';


--
-- Name: device_tokens; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.device_tokens (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    token text NOT NULL,
    platform text DEFAULT 'ios'::text NOT NULL,
    environment text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: device_tokens_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.device_tokens_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: device_tokens_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.device_tokens_id_seq OWNED BY public.device_tokens.id;


--
-- Name: earnings_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.earnings_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL,
    next_earnings_date text
);


--
-- Name: earnings_filing_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.earnings_filing_cache (
    symbol text NOT NULL,
    report_date date NOT NULL,
    accession text NOT NULL,
    verifier_version integer NOT NULL,
    accepted_at timestamp with time zone,
    url text,
    revenue double precision,
    eps_adjusted double precision,
    eps_gaap double precision,
    fiscal_period text,
    guidance text,
    revenue_rounding double precision,
    eps_rounding double precision,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    guidance_rows jsonb,
    prior_guidance_rows jsonb,
    prior_accession text
);


--
-- Name: TABLE earnings_filing_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.earnings_filing_cache IS 'What each company''s own 8-K Item 2.02 earnings release said, for the live earnings card: FMP can take until the next morning to fill the same figures, and FMP never carries the outlook or the filing link. One row per (symbol, report date), written when a verified filing reaches its record and read back once per process for the days a record stays readable (the live days and the trading day before them), so a restart neither loses a figure nor reads the filing again. A row of another verifier_version reads as no row. Figures from SEC filings only, never FMP data. report_date is its TTL: no expires_at and no clean-up job. service_role only. Written and read only by app/services/earnings_live_service.py.';


--
-- Name: COLUMN earnings_filing_cache.symbol; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.symbol IS 'The ticker, upper case, as the live records key it.';


--
-- Name: COLUMN earnings_filing_cache.report_date; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.report_date IS 'The report''s date on the earnings calendar: the ET day whose record holds this filing.';


--
-- Name: COLUMN earnings_filing_cache.accession; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.accession IS 'SEC accession number of the 8-K, e.g. 0000050863-26-000123. A restored accession is not read again.';


--
-- Name: COLUMN earnings_filing_cache.verifier_version; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.verifier_version IS 'earnings_filing_service.FILING_VERIFIER_VERSION when the row was kept. A row of another version reads as no row, so what an older verifier kept never comes back after a fix.';


--
-- Name: COLUMN earnings_filing_cache.accepted_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.accepted_at IS 'When EDGAR accepted the filing. NULL when SEC gave no readable time.';


--
-- Name: COLUMN earnings_filing_cache.url; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.url IS 'The filing''s index page on sec.gov, behind "View the filing".';


--
-- Name: COLUMN earnings_filing_cache.revenue; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.revenue IS 'Quarterly revenue in dollars, the number printed in the release. NULL when none verified.';


--
-- Name: COLUMN earnings_filing_cache.eps_adjusted; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.eps_adjusted IS 'Adjusted (non-GAAP) diluted EPS as printed. NULL when none verified.';


--
-- Name: COLUMN earnings_filing_cache.eps_gaap; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.eps_gaap IS 'GAAP diluted EPS as printed. NULL when none verified.';


--
-- Name: COLUMN earnings_filing_cache.fiscal_period; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.fiscal_period IS 'The quarter as the release names it, e.g. Q3 2026.';


--
-- Name: COLUMN earnings_filing_cache.guidance; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.guidance IS 'One sentence of the company''s own outlook, grounded in a verbatim quote.';


--
-- Name: COLUMN earnings_filing_cache.revenue_rounding; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.revenue_rounding IS 'Half the last digit revenue was printed to, in dollars: $17.1 billion is any figure within $50M, so a consensus inside that band is neither beaten nor missed.';


--
-- Name: COLUMN earnings_filing_cache.eps_rounding; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.eps_rounding IS 'Half the last digit adjusted EPS was printed to, in dollars. Same rule as revenue_rounding.';


--
-- Name: COLUMN earnings_filing_cache.computed_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.computed_at IS 'The moment the figures reached their record. The sheet''s "updated" time comes back from it.';


--
-- Name: COLUMN earnings_filing_cache.guidance_rows; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.guidance_rows IS 'The release''s own guidance figures for revenue and EPS, next quarter and full year: a list of {metric, period, low, high, banded}, each number read by code from a verbatim span of the release and measured against the quarter''s own actuals. NULL when none verified.';


--
-- Name: COLUMN earnings_filing_cache.prior_guidance_rows; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.prior_guidance_rows IS 'The same rows from the company''s PREVIOUS results release (45-200 days earlier), read once for the Raised / Lowered / Maintained tag. An empty list when that release gave none; NULL while it was never read or the read failed.';


--
-- Name: COLUMN earnings_filing_cache.prior_accession; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.earnings_filing_cache.prior_accession IS 'SEC accession number of that previous release, set once its read settled, so a restart never reads it again. NULL while it was never read or the read failed.';


--
-- Name: etf_snapshot_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.etf_snapshot_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    symbol text NOT NULL,
    category text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now()
);


--
-- Name: TABLE etf_snapshot_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.etf_snapshot_cache IS 'Per-section ETF detail cache. Categories: fundamentals (profile projection + etf-info + holders + sector weights + dividends), derived (performance periods + benchmark CAGR), chart:{range}:{interval} (non-intraday bars only), plus the three older finished-response categories profile / holdings_risk / dividend_history. 12h TTL for the section categories and 24h for the response ones, both enforced in application code via cached_at. Holds only sections that CANNOT contain a live price: the quote and the related-ETF quotes are in-process only, and the raw daily history is excluded because reading ~1 MB back is slower than re-fetching it from FMP. That exclusion is what let etf_service._refresh_volatile be deleted rather than fixed. Written by app/services/etf_service.py.';


--
-- Name: geopolitical_macro_audit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geopolitical_macro_audit (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    status text NOT NULL,
    factor_count integer,
    factors jsonb,
    raw_response jsonb,
    search_queries text[],
    tokens_used integer,
    model_version text,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT geopolitical_macro_audit_status_check CHECK ((status = ANY (ARRAY['applied'::text, 'no_factors'::text, 'kept_last_good'::text, 'gemini_error'::text, 'skipped_kill_switch'::text])))
);


--
-- Name: TABLE geopolitical_macro_audit; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.geopolitical_macro_audit IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: geopolitical_macro_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.geopolitical_macro_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: geopolitical_macro_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.geopolitical_macro_audit_id_seq OWNED BY public.geopolitical_macro_audit.id;


--
-- Name: geopolitical_macro_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geopolitical_macro_cache (
    scope text DEFAULT 'global'::text NOT NULL,
    factors jsonb DEFAULT '[]'::jsonb NOT NULL,
    model_version text,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL
);


--
-- Name: TABLE geopolitical_macro_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.geopolitical_macro_cache IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: growth_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.growth_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL,
    next_earnings_date text
);


--
-- Name: guest_report_budget; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.guest_report_budget (
    bucket_key uuid NOT NULL,
    period_month date NOT NULL,
    report_count integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE guest_report_budget; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.guest_report_budget IS 'Per-INSTALL monthly AI-report allowance for signed-out users. bucket_key is the synthetic guest id from guest_user_id_for() and deliberately has NO FK to public.users. Authenticated users are metered by user_credits instead.';


--
-- Name: health_check_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.health_check_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now(),
    next_earnings_date text
);


--
-- Name: hedge_fund_quarters; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.hedge_fund_quarters (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    year integer NOT NULL,
    quarter integer NOT NULL,
    quarter_date text NOT NULL,
    buy_volume numeric(20,2) DEFAULT 0,
    sell_volume numeric(20,2) DEFAULT 0,
    net_flow numeric(20,2) DEFAULT 0,
    buyers_count integer DEFAULT 0,
    sellers_count integer DEFAULT 0,
    computed_at timestamp with time zone DEFAULT now(),
    CONSTRAINT hedge_fund_quarters_buy_volume_nonneg CHECK ((buy_volume >= (0)::numeric)),
    CONSTRAINT hedge_fund_quarters_buyers_count_nonneg CHECK ((buyers_count >= 0)),
    CONSTRAINT hedge_fund_quarters_quarter_range CHECK (((quarter >= 1) AND (quarter <= 4))),
    CONSTRAINT hedge_fund_quarters_sell_volume_nonneg CHECK ((sell_volume >= (0)::numeric)),
    CONSTRAINT hedge_fund_quarters_sellers_count_nonneg CHECK ((sellers_count >= 0))
);


--
-- Name: holders_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.holders_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now()
);


--
-- Name: index_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.index_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    cache_key text NOT NULL,
    symbol text NOT NULL,
    category text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE index_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.index_cache IS 'Per-section index detail cache (12h TTL, enforced in application code via cached_at). cache_key = "{SYMBOL}:{category}" for category=derived or constituents, or "{SYMBOL}:chart:{range}:{interval}" for category=chart. Holds only sections that are expensive to rebuild AND slow to change; the quote, every quote-derived key statistic and the raw daily history are deliberately excluded (a persisted price is a stale price, and the history is large enough that reading it back is slower than re-fetching it). Supersedes the whole-payload index_detail_cache from migration 032. Written by app/services/index_service.py.';


--
-- Name: index_macro_forecast_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.index_macro_forecast_cache (
    symbol text NOT NULL,
    story_template text NOT NULL,
    indicators_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: industry_dossier; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.industry_dossier (
    id bigint NOT NULL,
    industry text NOT NULL,
    sector text NOT NULL,
    current_tam_b numeric(14,2),
    future_tam_b numeric(14,2),
    current_year text,
    future_year text,
    cagr_5y_pct numeric(8,4),
    lifecycle_phase text DEFAULT 'mature'::text NOT NULL,
    hhi numeric(10,2),
    top1_share_pct numeric(6,2),
    top2_share_pct numeric(6,2),
    concentration_label text,
    constituent_count integer,
    source_grain text NOT NULL,
    source_label text NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone DEFAULT (now() + '8 days'::interval) NOT NULL,
    tam_scope text DEFAULT 'us'::text NOT NULL,
    cagr_start_year integer,
    concentration_basis text,
    CONSTRAINT industry_dossier_cagr_start_year_check CHECK (((cagr_start_year IS NULL) OR ((cagr_start_year >= 1990) AND (cagr_start_year <= 2100)))),
    CONSTRAINT industry_dossier_concentration_basis_check CHECK (((concentration_basis IS NULL) OR (concentration_basis = ANY (ARRAY['revenue_share'::text, 'market_cap'::text])))),
    CONSTRAINT industry_dossier_concentration_label_check CHECK ((concentration_label = ANY (ARRAY['monopoly'::text, 'duopoly'::text, 'oligopoly'::text, 'fragmented'::text]))),
    CONSTRAINT industry_dossier_lifecycle_phase_check CHECK ((lifecycle_phase = ANY (ARRAY['emerging'::text, 'secular_growth'::text, 'mature'::text, 'declining'::text]))),
    CONSTRAINT industry_dossier_source_grain_check CHECK ((source_grain = ANY (ARRAY['industry'::text, 'sector'::text, 'all_industry'::text]))),
    CONSTRAINT industry_dossier_tam_scope_check CHECK ((tam_scope = ANY (ARRAY['us'::text, 'global'::text])))
);


--
-- Name: COLUMN industry_dossier.expires_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.industry_dossier.expires_at IS 'Informational only: no reader checks it. A stored row is served until the quarterly recompute (or an admin refresh) replaces it; its zero / grain guards decide when.';


--
-- Name: COLUMN industry_dossier.cagr_start_year; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.industry_dossier.cagr_start_year IS 'First year of the window cagr_5y_pct is measured over (Census: the 2017 Economic Census; FRED: the oldest valid observation). The window ends at current_year. NULL = no growth rate, or a FRED row computed before migration 203.';


--
-- Name: COLUMN industry_dossier.concentration_basis; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.industry_dossier.concentration_basis IS 'What hhi / top1_share_pct / top2_share_pct / concentration_label are shares of: revenue_share (listed constituents'' TTM revenue, from 2026-10-22) or market_cap (rows before). NULL = not measured.';


--
-- Name: industry_dossier_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.industry_dossier_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: industry_dossier_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.industry_dossier_id_seq OWNED BY public.industry_dossier.id;


--
-- Name: industry_moat_benchmarks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.industry_moat_benchmarks (
    id bigint NOT NULL,
    industry text NOT NULL,
    pillar_name text NOT NULL,
    peer_average_score numeric(3,1) NOT NULL,
    sample_size integer NOT NULL,
    score_p25 numeric(3,1),
    score_p75 numeric(3,1),
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    model_version text
);


--
-- Name: industry_moat_benchmarks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.industry_moat_benchmarks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: industry_moat_benchmarks_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.industry_moat_benchmarks_id_seq OWNED BY public.industry_moat_benchmarks.id;


--
-- Name: industry_override_audit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.industry_override_audit (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    industry text NOT NULL,
    sector text NOT NULL,
    status text NOT NULL,
    raw_response jsonb,
    phase_a_tam_b numeric(14,2),
    applied_tam_b numeric(14,2),
    applied_cagr_pct numeric(8,4),
    applied_source_label text,
    rejection_reason text,
    tokens_used integer,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    model_version text,
    CONSTRAINT industry_override_audit_status_check CHECK ((status = ANY (ARRAY['applied'::text, 'applied_with_warning'::text, 'rejected_validation'::text, 'rejected_sanity'::text, 'rejected_low_confidence'::text, 'rejected_below_phase_a'::text, 'gemini_error'::text, 'skipped_kill_switch'::text])))
);


--
-- Name: TABLE industry_override_audit; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.industry_override_audit IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: COLUMN industry_override_audit.model_version; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.industry_override_audit.model_version IS 'Gemini model identifier captured from the API response (e.g. gemini-1.5-pro). Null for rows written before migration 052 and for skipped_kill_switch rows.';


--
-- Name: industry_override_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.industry_override_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: industry_override_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.industry_override_audit_id_seq OWNED BY public.industry_override_audit.id;


--
-- Name: ip_intel_audit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ip_intel_audit (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    ticker text NOT NULL,
    status text NOT NULL,
    payload jsonb,
    uspto_total integer,
    uspto_recent_5y integer,
    fda_active integer,
    assignee_name text,
    sponsor_name text,
    error_detail text,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ip_intel_audit_status_check CHECK ((status = ANY (ARRAY['applied'::text, 'applied_partial'::text, 'rejected_no_data'::text, 'uspto_error'::text, 'fda_error'::text, 'skipped'::text])))
);


--
-- Name: ip_intel_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.ip_intel_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: ip_intel_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.ip_intel_audit_id_seq OWNED BY public.ip_intel_audit.id;


--
-- Name: ip_intel_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ip_intel_cache (
    ticker text NOT NULL,
    payload jsonb NOT NULL,
    source_labels text[] DEFAULT '{}'::text[] NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL
);


--
-- Name: learn_narration_jobs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.learn_narration_jobs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    piece_id uuid,
    round integer NOT NULL,
    script jsonb NOT NULL,
    script_sha256 text NOT NULL,
    engine text NOT NULL,
    voice text NOT NULL,
    pipeline_version text NOT NULL,
    status text DEFAULT 'queued'::text NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    worker_failures integer DEFAULT 0 NOT NULL,
    lease_reclaims integer DEFAULT 0 NOT NULL,
    claim_nonce text,
    claimed_at timestamp with time zone,
    heartbeat_at timestamp with time zone,
    lease_until timestamp with time zone,
    audio_path text,
    audio_bytes bigint,
    duration_seconds double precision,
    timings jsonb,
    checks jsonb,
    error text,
    finished_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    catalog_slug text,
    CONSTRAINT learn_narration_jobs_catalog_slug_check CHECK (((catalog_slug IS NULL) OR ((catalog_slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'::text) AND (char_length(catalog_slug) <= 160)))),
    CONSTRAINT learn_narration_jobs_claimed_has_lease CHECK (((status <> 'in_progress'::text) OR ((lease_until IS NOT NULL) AND (claim_nonce IS NOT NULL)))),
    CONSTRAINT learn_narration_jobs_counts_check CHECK (((attempts >= 0) AND (worker_failures >= 0) AND (lease_reclaims >= 0))),
    CONSTRAINT learn_narration_jobs_engine_check CHECK ((engine = ANY (ARRAY['chatterbox'::text, 'kokoro'::text]))),
    CONSTRAINT learn_narration_jobs_one_subject CHECK (((piece_id IS NULL) <> (catalog_slug IS NULL))),
    CONSTRAINT learn_narration_jobs_ready_has_audio CHECK (((status <> 'ready'::text) OR ((audio_path IS NOT NULL) AND (audio_bytes IS NOT NULL) AND (duration_seconds IS NOT NULL)))),
    CONSTRAINT learn_narration_jobs_result_ranges CHECK ((((audio_bytes IS NULL) OR (audio_bytes > 0)) AND ((duration_seconds IS NULL) OR (duration_seconds > (0)::double precision)))),
    CONSTRAINT learn_narration_jobs_round_check CHECK ((round >= 1)),
    CONSTRAINT learn_narration_jobs_script_check CHECK (((jsonb_typeof(script) = ANY (ARRAY['array'::text, 'object'::text])) AND (script_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT learn_narration_jobs_status_check CHECK ((status = ANY (ARRAY['queued'::text, 'in_progress'::text, 'ready'::text, 'failed'::text, 'cancelled'::text]))),
    CONSTRAINT learn_narration_jobs_text_caps CHECK ((((char_length(voice) >= 1) AND (char_length(voice) <= 80)) AND ((char_length(pipeline_version) >= 1) AND (char_length(pipeline_version) <= 80)) AND ((claim_nonce IS NULL) OR (claim_nonce ~ '^[0-9a-f]{16}$'::text)) AND ((error IS NULL) OR (char_length(error) <= 2000))))
);


--
-- Name: TABLE learn_narration_jobs; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.learn_narration_jobs IS 'Wiser weekly content engine (migration 204): the narrator worker''s queue, one job per (piece, round) — Retry narration opens a new round — or, since migration 207, per (catalog_slug, round) for a hand-written Money Moves catalog article rendered on the narrator instead of a laptop. engine / voice / pipeline_version are frozen per job. A claim bumps attempts and mints claim_nonce; every worker write is fenced on both, so a re-claimed zombie writes nothing. Worker failures (<= 2) and lease re-claims (<= 4) are capped separately. The worker holds no Supabase key: it reaches this table only through the token-gated internal API (/api/v1/internal/learn). service_role only.';


--
-- Name: COLUMN learn_narration_jobs.piece_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_narration_jobs.piece_id IS 'The weekly piece this job narrates (FK, ON DELETE CASCADE), or NULL for a catalog article''s job (catalog_slug set instead — migration 207). Exactly one of the two is set (CHECK).';


--
-- Name: COLUMN learn_narration_jobs.engine; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_narration_jobs.engine IS 'chatterbox | kokoro, frozen when the job is enqueued (LEARN_NARRATOR_ENGINE at that time). A worker is offered only the jobs whose engine it declares it can render.';


--
-- Name: COLUMN learn_narration_jobs.attempts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_narration_jobs.attempts IS 'Claims ever made. Each claim sets attempts + 1 and a fresh claim_nonce; the worker presents <attempts>.<nonce> on every call and every write is fenced on both.';


--
-- Name: COLUMN learn_narration_jobs.worker_failures; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_narration_jobs.worker_failures IS 'Failures the worker reported. Back to queued while below the cap, failed at it.';


--
-- Name: COLUMN learn_narration_jobs.lease_reclaims; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_narration_jobs.lease_reclaims IS 'Times an in_progress job whose lease ran out (a killed render) was claimed again. At the cap the next expiry closes the job failed instead.';


--
-- Name: COLUMN learn_narration_jobs.catalog_slug; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_narration_jobs.catalog_slug IS 'Set (and piece_id NULL) when the job narrates a hand-written Money Moves CATALOG article rather than a weekly piece (migration 207, owner 2026-11-01): the article''s slug, lowercase kebab-case. Its audio goes to audio/catalog/<slug>-<sha256[:12]>.m4a in the private money-moves-media bucket; completing it moves no piece and alerts the owner, who downloads it with scripts/learn_catalog_fetch.py. Queued by scripts/learn_catalog_narrate.py; first write wins on UNIQUE (catalog_slug, round). Exactly one of piece_id / catalog_slug is set (CHECK).';


--
-- Name: learn_weekly_pieces; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.learn_weekly_pieces (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    period_key text NOT NULL,
    kind text NOT NULL,
    category text,
    scheduled_publish_at timestamp with time zone NOT NULL,
    hold_until timestamp with time zone NOT NULL,
    dry_run boolean DEFAULT true NOT NULL,
    status text DEFAULT 'planned'::text NOT NULL,
    generation_id uuid,
    lease_until timestamp with time zone,
    generations integer DEFAULT 0 NOT NULL,
    content_rejections integer DEFAULT 0 NOT NULL,
    writer_failures integer DEFAULT 0 NOT NULL,
    build_attempts integer DEFAULT 0 NOT NULL,
    progress jsonb DEFAULT '{}'::jsonb NOT NULL,
    topic jsonb,
    subjects jsonb DEFAULT '[]'::jsonb NOT NULL,
    fact_sheet jsonb,
    fact_sheet_sha256 text,
    slug text,
    title text,
    draft jsonb,
    draft_sha256 text,
    validation jsonb,
    tokens_used integer DEFAULT 0 NOT NULL,
    narration_job_id uuid,
    review_round integer DEFAULT 0 NOT NULL,
    review_message_ids jsonb DEFAULT '[]'::jsonb NOT NULL,
    reviewed_by text,
    reviewed_at timestamp with time zone,
    reject_reason text,
    publish_lease_until timestamp with time zone,
    published_at timestamp with time zone,
    unpublished_at timestamp with time zone,
    last_error text,
    last_stage text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT learn_weekly_pieces_category_check CHECK (((category IS NULL) OR (category = ANY (ARRAY['blueprints'::text, 'valueTraps'::text, 'battles'::text])))),
    CONSTRAINT learn_weekly_pieces_counts_check CHECK (((generations >= 0) AND (content_rejections >= 0) AND (writer_failures >= 0) AND (build_attempts >= 0) AND (tokens_used >= 0) AND (review_round >= 0))),
    CONSTRAINT learn_weekly_pieces_dry_run_never_publishes CHECK ((NOT (dry_run AND (status = ANY (ARRAY['publishing'::text, 'published'::text]))))),
    CONSTRAINT learn_weekly_pieces_hold_after_publish CHECK ((hold_until >= scheduled_publish_at)),
    CONSTRAINT learn_weekly_pieces_json_shapes CHECK (((jsonb_typeof(progress) = 'object'::text) AND (jsonb_typeof(subjects) = 'array'::text) AND (jsonb_typeof(review_message_ids) = 'array'::text) AND ((topic IS NULL) OR (jsonb_typeof(topic) = 'object'::text)) AND ((fact_sheet IS NULL) OR (jsonb_typeof(fact_sheet) = 'object'::text)) AND ((draft IS NULL) OR (jsonb_typeof(draft) = 'object'::text)) AND ((validation IS NULL) OR (jsonb_typeof(validation) = 'object'::text)))),
    CONSTRAINT learn_weekly_pieces_kind_check CHECK ((kind = ANY (ARRAY['deep_dive'::text, 'slot'::text]))),
    CONSTRAINT learn_weekly_pieces_period_key_check CHECK ((((kind = 'deep_dive'::text) AND (period_key ~ '^[0-9]{4}-W(0[1-9]|[1-4][0-9]|5[0-3]):deep_dive$'::text)) OR ((kind = 'slot'::text) AND (period_key ~ '^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01]):slot$'::text)))),
    CONSTRAINT learn_weekly_pieces_sha_check CHECK ((((fact_sheet_sha256 IS NULL) OR (fact_sheet_sha256 ~ '^[0-9a-f]{64}$'::text)) AND ((draft_sha256 IS NULL) OR (draft_sha256 ~ '^[0-9a-f]{64}$'::text)))),
    CONSTRAINT learn_weekly_pieces_slug_check CHECK (((slug IS NULL) OR ((slug ~ '^[a-z0-9]+(-[a-z0-9]+)*$'::text) AND (char_length(slug) <= 160)))),
    CONSTRAINT learn_weekly_pieces_status_check CHECK ((status = ANY (ARRAY['planned'::text, 'topic_pending'::text, 'building'::text, 'drafted'::text, 'media_pending'::text, 'ready_for_review'::text, 'in_review'::text, 'approved'::text, 'publishing'::text, 'published'::text, 'rehearsed'::text, 'skipped'::text, 'failed'::text, 'owner_rejected'::text, 'expired'::text, 'unpublished'::text]))),
    CONSTRAINT learn_weekly_pieces_text_caps CHECK ((((title IS NULL) OR ((char_length(title) >= 1) AND (char_length(title) <= 300))) AND ((reviewed_by IS NULL) OR (char_length(reviewed_by) <= 200)) AND ((reject_reason IS NULL) OR (char_length(reject_reason) <= 2000)) AND ((last_error IS NULL) OR (char_length(last_error) <= 2000)) AND ((last_stage IS NULL) OR (char_length(last_stage) <= 100))))
);


--
-- Name: TABLE learn_weekly_pieces; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.learn_weekly_pieces IS 'Wiser weekly content engine (migration 204): one row per period (2026-W43:deep_dive | 2026-10-26:slot) — the week-level exactly-once claim and the piece''s whole life: topic, SEC/case-library fact sheet, the draft (iOS shape) while it is reviewed, review state and publish record. A draft reaches money_move_articles only after the owner approves it in Telegram. A builder holds the row through lease_until + a fresh generation_id (one conditional UPDATE) and every write is fenced on it (the marketing_scripts model). dry_run is frozen at creation and a dry-run piece can never be publishing/published. Written only by app/services/learn_weekly/ledger.py; service_role only.';


--
-- Name: COLUMN learn_weekly_pieces.period_key; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_weekly_pieces.period_key IS 'The period the piece is for: <ISO year>-W<ISO week>:deep_dive (the week it publishes in) or <ET publish date>:slot. UNIQUE: a second create for the same period adopts the first row.';


--
-- Name: COLUMN learn_weekly_pieces.hold_until; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_weekly_pieces.hold_until IS 'End of the review hold. An unapproved piece expires after it, and Approve is refused at or after it. Never earlier than scheduled_publish_at (CHECK).';


--
-- Name: COLUMN learn_weekly_pieces.dry_run; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_weekly_pieces.dry_run IS 'Frozen at creation from LEARN_WEEKLY_DRY_RUN. TRUE = the piece ends rehearsed; it can never be publishing or published (CHECK). The ONE exception (owner 2026-11-01): ledger.promote_rehearsed_sync (scripts/learn_weekly_promote.py) moves a rehearsed dry-run piece to approved with dry_run FALSE in one fenced UPDATE — the W44 rehearsal the owner approved and chose to publish. No other code path ever rewrites dry_run.';


--
-- Name: COLUMN learn_weekly_pieces.status; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_weekly_pieces.status IS 'planned → topic_pending → building → drafted → media_pending → ready_for_review → in_review → approved → publishing → published (→ unpublished); a dry run ends rehearsed. Other ends: skipped, failed, owner_rejected, expired. Every change is a compare-and-swap on the observed status.';


--
-- Name: COLUMN learn_weekly_pieces.generation_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_weekly_pieces.generation_id IS 'Fencing token. Set by the conditional UPDATE that acquires the build lease; every later write of that generation is conditional on it, so a superseded generation cannot land.';


--
-- Name: COLUMN learn_weekly_pieces.topic; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_weekly_pieces.topic IS 'The topic decision: the top 3 with their scores, the owner''s pick and the peg facts with their SEC URLs. FMP-derived numbers in it are nulled by the FMP-termination purge statement.';


--
-- Name: COLUMN learn_weekly_pieces.subjects; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_weekly_pieces.subjects IS 'The piece''s subjects, a JSON array of {name, cik, ticker} (contracts.Subject) — read with fact_sheet.theme_slug by the no-repeat windows (theme 4 weeks, company 12 weeks).';


--
-- Name: COLUMN learn_weekly_pieces.narration_job_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.learn_weekly_pieces.narration_job_id IS 'Soft pointer to the narration job the review bundle carries (no FK: the job''s piece_id FK is the enforced edge, and a circular FK would make re-applying this migration non-idempotent).';


--
-- Name: lessons; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.lessons (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    title text NOT NULL,
    description text,
    duration_minutes integer,
    category text DEFAULT 'standard'::text NOT NULL,
    level public.lesson_level NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    story_content jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE lessons; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.lessons IS 'Investor journey lessons organized by level';


--
-- Name: COLUMN lessons.story_content; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.lessons.story_content IS 'JSONB: {lessonLabel, lessonNumber, totalLessonsInLevel, estimatedMinutes, cards[]}';


--
-- Name: market_close_snapshot; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.market_close_snapshot (
    symbol text NOT NULL,
    trade_date date NOT NULL,
    close numeric NOT NULL,
    volume bigint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    previous_close numeric,
    previous_trade_date date
);


--
-- Name: TABLE market_close_snapshot; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.market_close_snapshot IS 'Most recent official close per symbol, ingested daily from FMP /stable/batch-eod. Supplies the denominator for batch day-change %, which the entitled company-screener cannot provide (it has no change field) and profile can only give one symbol at a time. Service-role only: a bulk close dump must not be readable with the shipped anon key (FMP ToS 2.6.1). Index/commodity/crypto/FX symbols are filtered out on ingest — they are not in any purchased package.';


--
-- Name: COLUMN market_close_snapshot.previous_close; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.market_close_snapshot.previous_close IS 'Official close of the session BEFORE `trade_date`. The day-change denominator when the market is shut and the live price already equals `close` — without it every change % reads 0.00%% overnight and at weekends.';


--
-- Name: COLUMN market_close_snapshot.previous_trade_date; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.market_close_snapshot.previous_trade_date IS 'Session date for `previous_close`. Stored so a stale or skipped ingest is visible in the data rather than only in the logs.';


--
-- Name: market_deep_dive_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.market_deep_dive_cache (
    symbol text NOT NULL,
    context_hash text NOT NULL,
    report_markdown text NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: marketing_assets; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.marketing_assets (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    run_id uuid NOT NULL,
    kind text NOT NULL,
    storage_path text NOT NULL,
    content_type text NOT NULL,
    bytes bigint,
    sha256 text NOT NULL,
    duration_seconds numeric(8,3),
    status text DEFAULT 'pending_upload'::text NOT NULL,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT marketing_assets_kind_check CHECK ((kind = ANY (ARRAY['manifest'::text, 'script'::text, 'audio'::text, 'podcast_audio'::text, 'video'::text, 'card'::text, 'carousel'::text, 'caption'::text, 'blog'::text]))),
    CONSTRAINT marketing_assets_status_check CHECK ((status = ANY (ARRAY['pending_upload'::text, 'ready'::text, 'failed'::text])))
);


--
-- Name: TABLE marketing_assets; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.marketing_assets IS 'Every artefact the marketing engine renders for a run (narration, podcast MP3, MP4, the video cards and the 4:5 post image), keyed by its content-addressed path in the PUBLIC marketing-media bucket. Two-phase upload: pending_upload while the worker holds a signed upload URL, ready once the API has verified the object (size and content type). Since 2026-10-09 (rules/marketing.md §1) a rendered asset may carry FMP-derived company facts — statement figures, earnings against estimates, filings as filed, company logos used only to identify the company — but never a market price, a % price move, a price chart, ETF data or an FMP credit, never a person''s photo, and congressional data only as unnamed counts of at least two members. Company logos are stored by the web side under logos/<sha256[:32]>.<png|jpg> in the same bucket, referenced from marketing_scripts.output; they have no row here.';


--
-- Name: marketing_link_hits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.marketing_link_hits (
    campaign text NOT NULL,
    day date NOT NULL,
    hits bigint DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT marketing_link_hits_campaign_check CHECK ((campaign ~ '^[a-z0-9_-]{1,40}$'::text)),
    CONSTRAINT marketing_link_hits_hits_check CHECK ((hits >= 0))
);


--
-- Name: TABLE marketing_link_hits; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.marketing_link_hits IS 'Per-campaign daily tap counts for the smart link GET /go/{campaign}. Hits are batched in-process and flushed every 60 s through increment_marketing_link_hits (one call per campaign and ET day), so the redirect does no I/O. campaign comes from a public URL, so the CHECK repeats the allow-pattern the route enforces before counting.';


--
-- Name: marketing_posts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.marketing_posts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    run_id uuid NOT NULL,
    platform text NOT NULL,
    format text NOT NULL,
    status text DEFAULT 'pending_review'::text NOT NULL,
    title text,
    caption text DEFAULT ''::text NOT NULL,
    asset_ids uuid[] DEFAULT '{}'::uuid[] NOT NULL,
    idempotency_key text NOT NULL,
    external_id text,
    external_url text,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text,
    cost_micros bigint DEFAULT 0 NOT NULL,
    metrics jsonb DEFAULT '{}'::jsonb NOT NULL,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    claimed_at timestamp with time zone,
    approved_at timestamp with time zone,
    approved_by text,
    published_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT marketing_posts_format_check CHECK ((format = ANY (ARRAY['video'::text, 'carousel'::text, 'image'::text, 'text'::text, 'podcast'::text, 'article'::text]))),
    CONSTRAINT marketing_posts_platform_check CHECK ((platform = ANY (ARRAY['tiktok'::text, 'youtube'::text, 'instagram'::text, 'facebook'::text, 'linkedin'::text, 'threads'::text, 'bluesky'::text, 'x'::text, 'pinterest'::text, 'mastodon'::text, 'podcast'::text, 'blog'::text, 'hashnode'::text, 'devto'::text]))),
    CONSTRAINT marketing_posts_status_check CHECK ((status = ANY (ARRAY['pending_review'::text, 'approved'::text, 'rejected'::text, 'queued'::text, 'published'::text, 'failed'::text, 'skipped'::text, 'retracted'::text])))
);


--
-- Name: TABLE marketing_posts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.marketing_posts IS 'Publish ledger of the marketing engine: one row per (run, platform, format). Born pending_review; an admin (or MARKETING_AUTO_PUBLISH) makes it approved; the publisher loop in app/main.py claims it (approved → queued, atomically) before the first external call, then records published | failed with the platform''s id/URL, the attempt count and the cost in micro-dollars. idempotency_key is the key presented to the outlet, so a restart cannot double-post.';


--
-- Name: marketing_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.marketing_runs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    run_date date NOT NULL,
    status text DEFAULT 'planned'::text NOT NULL,
    stage text DEFAULT 'planned'::text NOT NULL,
    content_class text DEFAULT 'A'::text NOT NULL,
    template_id text,
    source_ref text,
    worker_version text,
    dry_run boolean DEFAULT true NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    started_at timestamp with time zone,
    finished_at timestamp with time zone,
    timings jsonb DEFAULT '{}'::jsonb NOT NULL,
    metadata jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    lane text DEFAULT 'main'::text NOT NULL,
    replacement smallint DEFAULT 0 NOT NULL,
    replaces_run_id uuid,
    CONSTRAINT marketing_runs_content_class_check CHECK ((content_class = ANY (ARRAY['A'::text, 'C'::text, 'F'::text]))),
    CONSTRAINT marketing_runs_lane_valid CHECK ((lane = ANY (ARRAY['main'::text, 'spotlight'::text, 'studio_a'::text, 'studio_b'::text]))),
    CONSTRAINT marketing_runs_replacement_valid CHECK (((replacement >= 0) AND (replacement <= 2))),
    CONSTRAINT marketing_runs_replaces_run_id_valid CHECK (((replacement = 0) = (replaces_run_id IS NULL))),
    CONSTRAINT marketing_runs_stage_check CHECK ((stage = ANY (ARRAY['planned'::text, 'selected'::text, 'scripted'::text, 'voiced'::text, 'rendered'::text, 'assets_ready'::text]))),
    CONSTRAINT marketing_runs_status_check CHECK ((status = ANY (ARRAY['planned'::text, 'in_progress'::text, 'media_ready'::text, 'published'::text, 'failed'::text, 'skipped'::text])))
);


--
-- Name: TABLE marketing_runs; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.marketing_runs IS 'One row per (ET calendar day, lane, replacement) of the zero-touch marketing engine (SYSTEM_DESIGN_GUIDELINES §12). The media worker CLAIMS a day''s run by inserting this row (UNIQUE (run_date, lane, replacement), migration 215: the main lane every day, the spotlight lane on its own weekdays, and up to two owner-requested replacements a day) and checkpoints its last completed stage here so a killed or skipped Railway cron slot resumes on the next hourly tick instead of starting over or double-producing. Written through the token-gated internal API (app/api/v1/endpoints/marketing_internal.py), marketing_request_replacement and marketing_restore_replaced; the worker holds no Supabase key.';


--
-- Name: COLUMN marketing_runs.content_class; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_runs.content_class IS 'Informational mirror of the day''s content class, written best-effort by script_service._heal_mirror: A = educational lesson (writer + semantic judge), C = reportorial-filings template, F = company-fundamentals template. The authoritative class derives from marketing_scripts.template_id; create_posts never gates on this column.';


--
-- Name: COLUMN marketing_runs.lane; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_runs.lane IS 'Which run of the day this row is: main or spotlight (claimed by the media worker, migration 210), or studio_a / studio_b (an approved marketing_studio_items row released by the web, migration 222; no worker claims one).';


--
-- Name: COLUMN marketing_runs.replacement; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_runs.replacement IS '0 for a day''s own run of its lane; 1 or 2 for a replacement the owner asked for from the review bot ("🔄 Next company", Money Map only, at most 2 a day over both lanes), written once by marketing_request_replacement. The claim key is UNIQUE (run_date, lane, replacement) (migration 215).';


--
-- Name: COLUMN marketing_runs.replaces_run_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_runs.replaces_run_id IS 'The run this replacement replaces (its pending posts were rejected in the same transaction); NULL exactly when replacement = 0.';


--
-- Name: marketing_scripts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.marketing_scripts (
    run_id uuid NOT NULL,
    status text DEFAULT 'selected'::text NOT NULL,
    source_ref text,
    template_id text,
    fact_sheet jsonb DEFAULT '{}'::jsonb NOT NULL,
    output jsonb,
    violations jsonb DEFAULT '[]'::jsonb NOT NULL,
    generation_id uuid,
    lease_until timestamp with time zone,
    generations integer DEFAULT 0 NOT NULL,
    retry_not_before timestamp with time zone,
    last_error text,
    model text,
    prompt_version text,
    tokens_used integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    run_date date NOT NULL,
    content_rejections integer DEFAULT 0 NOT NULL,
    reject_reason text,
    claude_usage jsonb,
    lane text DEFAULT 'main'::text NOT NULL,
    replacement smallint DEFAULT 0 NOT NULL,
    CONSTRAINT marketing_scripts_claude_usage_object CHECK (((claude_usage IS NULL) OR (jsonb_typeof(claude_usage) = 'object'::text))),
    CONSTRAINT marketing_scripts_content_rejections_nonneg CHECK ((content_rejections >= 0)),
    CONSTRAINT marketing_scripts_generations_check CHECK ((generations >= 0)),
    CONSTRAINT marketing_scripts_lane_valid CHECK ((lane = ANY (ARRAY['main'::text, 'spotlight'::text]))),
    CONSTRAINT marketing_scripts_reject_reason_valid CHECK (((reject_reason IS NULL) OR (reject_reason = ANY (ARRAY['content'::text, 'writer_unavailable'::text, 'empty_pool'::text, 'source_ineligible'::text, 'nothing_qualified'::text])))),
    CONSTRAINT marketing_scripts_replacement_valid CHECK (((replacement >= 0) AND (replacement <= 2))),
    CONSTRAINT marketing_scripts_status_check CHECK ((status = ANY (ARRAY['rest_day'::text, 'selected'::text, 'generating'::text, 'accepted'::text, 'rejected'::text])))
);


--
-- Name: TABLE marketing_scripts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.marketing_scripts IS 'One row per marketing run: the day''s frozen selection (run_date, source_ref, template_id — whose registry entry decides the content class) and either the class-A writer''s output with the fact sheet it was grounded on, or a class-C/F template''s composed output with the as-filed record it was composed from (inserted accepted by the selecting INSERT: no writer, no lease, tokens_used 0). Written ONLY by the web side (kick-and-poll through the internal API; the worker never writes it). Output lives here and never in the public marketing-media bucket or in marketing_runs.metadata, whose key-by-key merge is not atomic and is echoed to the worker on every response. A writer generation holds the row through lease_until plus a fresh generation_id taken by one conditional UPDATE, and every terminal write is fenced on that generation_id. accepted is terminal and its output immutable: the day''s posts are built from it. Two writer caps: 4 content rejections (reject_reason content) and 4 generations ending without a verdict (writer_unavailable); a cap reached under an expired lease is closed by the next kick.';


--
-- Name: COLUMN marketing_scripts.fact_sheet; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.fact_sheet IS 'The item''s cleaned fact sheet, for audit: written at selection and REWRITTEN with the accepted package. Each generation grounds against the LIVE bundle, so the accepted row records the sheet its output was actually validated against.';


--
-- Name: COLUMN marketing_scripts.output; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.output IS 'The accepted package. NULL until status = accepted, immutable afterwards.';


--
-- Name: COLUMN marketing_scripts.violations; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.violations IS 'Why the latest generation was repaired or rejected: on rejection, every round of that generation, each entry tagged with its round; on acceptance, the surviving package''s dropped-outlet violations.';


--
-- Name: COLUMN marketing_scripts.generation_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.generation_id IS 'Fencing token. Set by the conditional UPDATE that acquires the lease; every later write of that generation is conditional on it, so a superseded generation cannot land.';


--
-- Name: COLUMN marketing_scripts.run_date; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.run_date IS 'The run''s ET day, written in the selecting INSERT. Selection''s "recent picks" window reads this table by it, never the best-effort mirror on marketing_runs.';


--
-- Name: COLUMN marketing_scripts.content_rejections; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.content_rejections IS 'Generations the validators rejected (the content cap). generations - content_rejections is the writer-failure count, which has its own cap.';


--
-- Name: COLUMN marketing_scripts.reject_reason; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.reject_reason IS 'Why a rejected row was closed: content (the validators, 4 times) | writer_unavailable (4 generations ended without a verdict) | empty_pool | source_ineligible | nothing_qualified (a spotlight day whose series chain found no record; the run closes skipped, never the lesson).';


--
-- Name: COLUMN marketing_scripts.claude_usage; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.claude_usage IS 'The Claude tokens inside tokens_used (never in addition to it), by served model and kind: {"<model>": {"input", "output", "cache_read", "cache_write"}}, summed over every generation of the run, failed Claude attempts included (migration 206). NULL = no Claude token was billed (the MARKETING_*_PROVIDER switches on gemini, or a row older than 206). Written only by app/services/marketing/script_service.py, and only when a generation billed Claude; the weekly digest prices it at Claude list prices and tokens_used minus it at the Gemini rate.';


--
-- Name: COLUMN marketing_scripts.lane; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.lane IS 'The lane of the run this script belongs to (migration 210), copied from marketing_runs.lane by the selecting INSERT (run_service.insert_script, the only writer). Lets the readers that take one script per day tell the main and spotlight scripts of one day apart.';


--
-- Name: COLUMN marketing_scripts.replacement; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.marketing_scripts.replacement IS 'The replacement number of the script''s run, copied by run_service.insert_script (the one writer).';


--
-- Name: marketing_studio_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.marketing_studio_items (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    slug text NOT NULL,
    run_date date NOT NULL,
    lane text NOT NULL,
    topic text NOT NULL,
    title text NOT NULL,
    subjects text[] DEFAULT '{}'::text[] NOT NULL,
    sources jsonb DEFAULT '[]'::jsonb NOT NULL,
    posts jsonb NOT NULL,
    media jsonb NOT NULL,
    status text DEFAULT 'scheduled'::text NOT NULL,
    dry_run boolean DEFAULT false NOT NULL,
    version integer DEFAULT 1 NOT NULL,
    released text[] DEFAULT '{}'::text[] NOT NULL,
    run_id uuid,
    approved_by text NOT NULL,
    approved_at timestamp with time zone DEFAULT now() NOT NULL,
    last_error text,
    alerted_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT marketing_studio_items_lane_valid CHECK ((lane = ANY (ARRAY['studio_a'::text, 'studio_b'::text]))),
    CONSTRAINT marketing_studio_items_shape_valid CHECK (((jsonb_typeof(posts) = 'array'::text) AND (jsonb_typeof(media) = 'object'::text) AND (jsonb_typeof(sources) = 'array'::text))),
    CONSTRAINT marketing_studio_items_status_valid CHECK ((status = ANY (ARRAY['scheduled'::text, 'done'::text, 'cancelled'::text])))
);


--
-- Name: TABLE marketing_studio_items; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.marketing_studio_items IS 'Marketing stories the owner approved on the laptop review page for one ET day and slot (migration 222). The web releases each platform''s post into marketing_runs / marketing_assets / marketing_posts at its own time (app/services/marketing/studio_service.py); until then nothing of it is in the posting ledger. Every write is a compare-and-swap on version.';


--
-- Name: marketing_studio_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.marketing_studio_state (
    id smallint DEFAULT 1 NOT NULL,
    seen_at timestamp with time zone DEFAULT now() NOT NULL,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT marketing_studio_state_one_row CHECK ((id = 1))
);


--
-- Name: TABLE marketing_studio_state; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.marketing_studio_state IS 'One row the web refreshes while MARKETING_STUDIO_ENABLED is on: which platforms it can post to and whether publishing is live, so the laptop page can say if the schedule will really go out (migration 222).';


--
-- Name: moat_intel_audit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.moat_intel_audit (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    ticker text NOT NULL,
    status text NOT NULL,
    raw_response jsonb,
    pillars_requested text[],
    pillars_resolved text[],
    rejected jsonb,
    source_labels text[],
    tokens_used integer,
    model_version text,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT moat_intel_audit_status_check CHECK ((status = ANY (ARRAY['applied'::text, 'applied_with_rejections'::text, 'rejected_no_validated'::text, 'gemini_error'::text, 'skipped_kill_switch'::text])))
);


--
-- Name: TABLE moat_intel_audit; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.moat_intel_audit IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: moat_intel_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.moat_intel_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: moat_intel_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.moat_intel_audit_id_seq OWNED BY public.moat_intel_audit.id;


--
-- Name: moat_intel_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.moat_intel_cache (
    ticker text NOT NULL,
    pillar_scores jsonb NOT NULL,
    source_labels text[] DEFAULT '{}'::text[] NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    model_version text
);


--
-- Name: TABLE moat_intel_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.moat_intel_cache IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: money_move_articles; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.money_move_articles (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    title text NOT NULL,
    subtitle text,
    category public.money_move_category NOT NULL,
    author_name text,
    author_credentials text,
    author_avatar_name text,
    published_at timestamp with time zone,
    read_time_minutes integer,
    sections jsonb,
    statistics jsonb,
    related_articles jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    slug text,
    content jsonb,
    view_count text,
    is_featured boolean DEFAULT false NOT NULL,
    has_audio_version boolean DEFAULT false NOT NULL,
    audio_url text,
    audio_duration_seconds integer,
    sort_order integer DEFAULT 0 NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    image_url text,
    source text DEFAULT 'bundle'::text NOT NULL,
    CONSTRAINT money_move_articles_source_check CHECK ((source = ANY (ARRAY['bundle'::text, 'weekly'::text])))
);


--
-- Name: TABLE money_move_articles; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.money_move_articles IS 'Money Moves articles (Learn): investment case studies — blueprints, value traps and battles. source = bundle (seeded from the bundled JSON) or weekly (published by the Wiser weekly pipeline after owner approval). Titles are unique case-folded (iOS keys by title). service_role only since migration 204: the app reads it through the backend.';


--
-- Name: COLUMN money_move_articles.sections; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.money_move_articles.sections IS 'JSONB array: [{type, title?, content?, items?[], imageURL?}]';


--
-- Name: COLUMN money_move_articles.content; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.money_move_articles.content IS 'JSONB passthrough of the full iOS MoneyMoveArticleDTO (camelCase keys). Source of truth for the served article.';


--
-- Name: COLUMN money_move_articles.audio_url; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.money_move_articles.audio_url IS 'Public money-moves-media URL of the narration .m4a (Achird TTS). NULL until voice is generated.';


--
-- Name: COLUMN money_move_articles.image_url; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.money_move_articles.image_url IS 'Public URL of the 1206x678 hero plate in the money-moves-images bucket. Authoritative over content->>''imageUrl''. NULL means no artwork yet; iOS falls back to heroGradientColors.';


--
-- Name: COLUMN money_move_articles.source; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.money_move_articles.source IS 'bundle = seeded from the bundled money_moves.json by scripts/seed_money_moves.py; weekly = published by the Wiser weekly pipeline from an approved learn_weekly_pieces row (and deleted by its Unpublish). Migration 204.';


--
-- Name: news_sentiment_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.news_sentiment_log (
    scope text NOT NULL,
    article_key uuid NOT NULL,
    et_day date NOT NULL,
    sentiment text NOT NULL,
    confidence smallint,
    source text DEFAULT 'live'::text NOT NULL,
    labelled_at timestamp with time zone DEFAULT now() NOT NULL,
    model text,
    labeller smallint,
    skip_reason text,
    title_hash uuid,
    CONSTRAINT news_sentiment_log_confidence_check CHECK (((confidence >= 0) AND (confidence <= 100))),
    CONSTRAINT news_sentiment_log_labeller_check CHECK (((labeller IS NULL) OR ((labeller >= 1) AND (labeller <= 100)))),
    CONSTRAINT news_sentiment_log_model_check CHECK (((model IS NULL) OR (char_length(model) <= 80))),
    CONSTRAINT news_sentiment_log_scope_check CHECK (((char_length(scope) >= 1) AND (char_length(scope) <= 32))),
    CONSTRAINT news_sentiment_log_sentiment_check CHECK ((sentiment = ANY (ARRAY['bullish'::text, 'bearish'::text, 'neutral'::text]))),
    CONSTRAINT news_sentiment_log_skip_reason_check CHECK (((skip_reason IS NULL) OR (skip_reason = ANY (ARRAY['off_topic'::text, 'holdings_filing'::text, 'solicitation'::text, 'duplicate_title'::text])))),
    CONSTRAINT news_sentiment_log_source_check CHECK ((source = ANY (ARRAY['live'::text, 'seed'::text, 'backfill'::text])))
);


--
-- Name: TABLE news_sentiment_log; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.news_sentiment_log IS 'One row per (scope, article) holding Cay AI''s bullish/bearish/neutral label for a news article and the ET day it was published — the history behind the Updates news-sentiment timeline. Stores NO headline, URL, summary or publisher (migration 104: no long-term copy of news text); article_key is md5(external_id)::uuid. First label wins (ON CONFLICT DO NOTHING). Written by app/services/news_sentiment_trend_service.py (record_labels, called from news_cache_service._enrich_articles_uncached), read through news_sentiment_daily(); rows older than 120 days are swept.';


--
-- Name: COLUMN news_sentiment_log.article_key; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.news_sentiment_log.article_key IS 'md5(external_id)::uuid — de-duplicates an article within a scope; cannot recover it.';


--
-- Name: COLUMN news_sentiment_log.model; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.news_sentiment_log.model IS 'The model that produced the label (news_llm.news_model_name()); NULL for rows written before migration 181.';


--
-- Name: COLUMN news_sentiment_log.labeller; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.news_sentiment_log.labeller IS 'Which labelling rules wrote the row (news_sentiment_trend_service.TONE_LABELLER_VERSION): 2 = the scope-named question with a relevance answer and the chart gate (2026-10-10). NULL = earlier rules; migration 192 deletes those for re-labellable scopes and re-queues their backfill.';


--
-- Name: COLUMN news_sentiment_log.skip_reason; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.news_sentiment_log.skip_reason IS 'Why the chart gate keeps this article OFF the News Tone chart (news_sentiment_trend_service.tone_skip_reason): off_topic / holdings_filing / solicitation / duplicate_title; NULL = counted. Stored so the verdict is first-label-wins like the label (the backfill never re-asks).';


--
-- Name: COLUMN news_sentiment_log.title_hash; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.news_sentiment_log.title_hash IS 'md5 of the normalised headline (news_tone_filters.title_key) as a uuid — never the text. A counted row with the same scope, ET day and hash makes a later copy a duplicate_title skip.';


--
-- Name: notification_job_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notification_job_state (
    job text NOT NULL,
    enabled boolean DEFAULT true NOT NULL,
    run_day date,
    claim_at timestamp with time zone,
    last_run_at timestamp with time zone,
    last_cursor timestamp with time zone,
    runs_today integer DEFAULT 0 NOT NULL,
    notified_today integer DEFAULT 0 NOT NULL,
    last_error text,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    items_written integer DEFAULT 0 NOT NULL,
    CONSTRAINT notification_job_state_counts_check CHECK (((runs_today >= 0) AND (notified_today >= 0)))
);


--
-- Name: TABLE notification_job_state; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.notification_job_state IS 'Cross-instance claim + daily budget for scheduled background jobs. Originally the notification senders (earnings, smart_money, profile_match), now also non-notification jobs such as whale_hydration_full. One row per job name. `enabled` is a no-deploy kill switch. Claim via claim_notification_job() (ET day boundary) or claim_scheduled_job() (caller-chosen timezone); release via the matching finish_*() function.';


--
-- Name: COLUMN notification_job_state.items_written; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.notification_job_state.items_written IS 'Rows the job actually WROTE on its last run (0 = it ran but had nothing to do). Distinct from notified_today, which counts notifications delivered and accumulates across a day. Lets a consumer tell "ran and wrote nothing" from "never ran" — the whale latency measurement depends on exactly that distinction.';


--
-- Name: plan_credits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.plan_credits (
    tier public.user_tier NOT NULL,
    monthly_credits integer NOT NULL,
    price_cents integer DEFAULT 0 NOT NULL,
    display_name text NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT plan_credits_monthly_nonneg CHECK ((monthly_credits >= 0)),
    CONSTRAINT plan_credits_price_nonneg CHECK ((price_cents >= 0))
);


--
-- Name: podcast_episodes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.podcast_episodes (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    guid uuid DEFAULT gen_random_uuid() NOT NULL,
    run_id uuid,
    title text NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    mp3_path text NOT NULL,
    bytes bigint NOT NULL,
    duration_seconds integer NOT NULL,
    published_at timestamp with time zone DEFAULT now() NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE podcast_episodes; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.podcast_episodes IS 'Episodes of the self-hosted podcast RSS feed. Apple Podcasts and Spotify offer NO upload API: they ingest an RSS feed submitted once and re-poll it, so this table IS the podcast. guid never changes and mp3_path is immutable (Spotify only re-fetches an enclosure whose path changed).';


--
-- Name: portfolio_amount_basis; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.portfolio_amount_basis (
    portfolio_id uuid NOT NULL,
    ticker text NOT NULL,
    entered_amount numeric(20,2) NOT NULL,
    implied_shares double precision NOT NULL,
    last_price double precision NOT NULL,
    last_price_at timestamp with time zone NOT NULL,
    CONSTRAINT portfolio_amount_basis_entered_amount_check CHECK (((entered_amount > (0)::numeric) AND (entered_amount <> 'NaN'::numeric))),
    CONSTRAINT portfolio_amount_basis_implied_shares_check CHECK (((implied_shares > (0)::double precision) AND (implied_shares < 'Infinity'::double precision))),
    CONSTRAINT portfolio_amount_basis_last_price_check CHECK (((last_price > (0)::double precision) AND (last_price < 'Infinity'::double precision)))
);


--
-- Name: TABLE portfolio_amount_basis; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.portfolio_amount_basis IS 'One row per holding entered as a DOLLAR AMOUNT: the shares that amount bought at the price of the moment it was typed (implied_shares), so its value follows the live price. Read and written by portfolio_live_amounts.py. A row whose entered_amount differs from portfolio_items.market_value is ignored and rebuilt. Migration 221.';


--
-- Name: COLUMN portfolio_amount_basis.implied_shares; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_amount_basis.implied_shares IS 'entered_amount / price when typed, multiplied by every stock split since.';


--
-- Name: COLUMN portfolio_amount_basis.last_price; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_amount_basis.last_price IS 'The price the row was last checked at (moved forward every few days): a split shows as a jump from it; also the fallback while prices are unavailable.';


--
-- Name: portfolio_digest_attempts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.portfolio_digest_attempts (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    portfolio_id uuid NOT NULL,
    week_label text NOT NULL,
    outcome text DEFAULT 'pending'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    CONSTRAINT portfolio_digest_attempts_outcome_check CHECK ((outcome = ANY (ARRAY['pending'::text, 'ready'::text, 'degraded'::text, 'void'::text]))),
    CONSTRAINT portfolio_digest_attempts_week_label_check CHECK ((week_label ~ '^\d{4}-W\d{2}$'::text))
);


--
-- Name: TABLE portfolio_digest_attempts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.portfolio_digest_attempts IS 'Weekly cap ledger for the AI portfolio digest: one row per generation attempt past the cache. pending/ready/degraded count toward PORTFOLIO_DIGEST_MAX_PER_PORTFOLIO_WEEK and _PER_USER_WEEK; void (no model call made) does not. portfolio_id has no FK on purpose. Written only through claim_portfolio_digest_attempt. Service-role-only.';


--
-- Name: COLUMN portfolio_digest_attempts.outcome; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_attempts.outcome IS 'pending (claimed) | ready | degraded (counts) | void (stopped before any model call; does not count).';


--
-- Name: portfolio_digest_attempts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.portfolio_digest_attempts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: portfolio_digest_attempts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.portfolio_digest_attempts_id_seq OWNED BY public.portfolio_digest_attempts.id;


--
-- Name: portfolio_digest_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.portfolio_digest_cache (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    portfolio_id uuid NOT NULL,
    week_label text NOT NULL,
    holdings_hash text NOT NULL,
    digest_version text NOT NULL,
    digest jsonb NOT NULL,
    facts jsonb,
    model text,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    CONSTRAINT portfolio_digest_cache_digest_version_check CHECK (((char_length(digest_version) >= 1) AND (char_length(digest_version) <= 64))),
    CONSTRAINT portfolio_digest_cache_holdings_hash_check CHECK ((holdings_hash ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT portfolio_digest_cache_model_check CHECK (((model IS NULL) OR ((char_length(model) >= 1) AND (char_length(model) <= 128)))),
    CONSTRAINT portfolio_digest_cache_week_label_check CHECK ((week_label ~ '^\d{4}-W\d{2}$'::text))
);


--
-- Name: TABLE portfolio_digest_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.portfolio_digest_cache IS 'Weekly AI portfolio digests (Tier 2 cache), one per (portfolio, covered ISO week, entered-holdings hash). Written only after a POST /portfolios/{id}/digest generation passed its checks; read by GET. Cascades with the portfolio and the account. Service-role-only.';


--
-- Name: COLUMN portfolio_digest_cache.week_label; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_cache.week_label IS 'ISO week of the covered Monday (YYYY-Www): the last completed Mon-Fri week in US Eastern time.';


--
-- Name: COLUMN portfolio_digest_cache.holdings_hash; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_cache.holdings_hash IS 'sha256 hex of the sorted entered rows (ticker, shares, market_value to the cent) and their count. Never price-derived.';


--
-- Name: COLUMN portfolio_digest_cache.digest_version; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_cache.digest_version IS 'Prompt / facts / rules version the digest was built under; a different value reads outdated.';


--
-- Name: COLUMN portfolio_digest_cache.digest; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_cache.digest IS 'The served digest (DigestBodyResponse): code-rendered rows plus validated, number-free AI text.';


--
-- Name: COLUMN portfolio_digest_cache.facts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_cache.facts IS 'The exact facts sent to the model (tickers, % weights, labels, dated events). No dollar amounts, share counts or portfolio name. Server-side audit only; never served.';


--
-- Name: COLUMN portfolio_digest_cache.model; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_cache.model IS 'The model that wrote the text. Server-side only; never serialised into a response.';


--
-- Name: portfolio_digest_cache_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.portfolio_digest_cache_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: portfolio_digest_cache_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.portfolio_digest_cache_id_seq OWNED BY public.portfolio_digest_cache.id;


--
-- Name: portfolio_digest_schedule; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.portfolio_digest_schedule (
    user_id uuid NOT NULL,
    consent_version integer NOT NULL,
    enabled_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT portfolio_digest_schedule_consent_version_check CHECK (((consent_version >= 1) AND (consent_version <= 999)))
);


--
-- Name: TABLE portfolio_digest_schedule; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.portfolio_digest_schedule IS 'One row per account whose app reported Portfolio Insights ON with the Cay AI permission that says the weekly summary is written each Saturday (consent_version = the accepted version). The Saturday portfolio-summary job writes summaries only for these accounts (and only on Pro/Max). Turning Insights off or withdrawing the permission deletes the row. Written by PUT /api/v1/portfolios/digest/schedule (portfolio_digest_schedule.py). Migration 220.';


--
-- Name: COLUMN portfolio_digest_schedule.consent_version; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_schedule.consent_version IS 'The Cay AI permission version the app reported when it turned the schedule on; the job re-checks it against PORTFOLIO_DIGEST_MIN_CONSENT_VERSION on every run.';


--
-- Name: COLUMN portfolio_digest_schedule.enabled_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolio_digest_schedule.enabled_at IS 'When the row was first written (kept across later ON reports).';


--
-- Name: portfolio_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.portfolio_items (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    portfolio_id uuid NOT NULL,
    ticker text NOT NULL,
    "position" integer DEFAULT 0 NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    shares numeric(20,4),
    market_value numeric(20,2),
    CONSTRAINT portfolio_items_market_value_nonneg CHECK (((market_value IS NULL) OR (market_value >= (0)::numeric))),
    CONSTRAINT portfolio_items_shares_nonneg CHECK (((shares IS NULL) OR (shares >= (0)::numeric)))
);


--
-- Name: portfolios; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.portfolios (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    name text NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    is_active boolean DEFAULT false NOT NULL
);


--
-- Name: COLUMN portfolios.user_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolios.user_id IS 'A real public.users id, OR a per-INSTALL synthetic uuid from guest_user_id_for() for signed-out users. NO foreign key by design (migration 108), same as watchlist_items. Account deletion clears this table explicitly.';


--
-- Name: COLUMN portfolios.is_active; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.portfolios.is_active IS 'At most one row per user is TRUE: the group currently driving Home, Updates and Tracking. Enforced by idx_portfolios_one_active_per_user. The backend only ever writes it through set_active_portfolio() / ensure_active_portfolio(); note that is a convention, NOT a privilege boundary — migration 037 granted table-level UPDATE on portfolios to authenticated, so a signed-in caller can still clear their own flag directly via PostgREST. The index makes that unable to produce two active groups, and GET /portfolios re-heals zero. See migration 126.';


--
-- Name: price_alerts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.price_alerts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    ticker text NOT NULL,
    asset_type text DEFAULT 'stock'::text NOT NULL,
    kind text NOT NULL,
    threshold numeric NOT NULL,
    repeat_mode text DEFAULT 'once'::text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    armed boolean DEFAULT true NOT NULL,
    last_price numeric,
    last_evaluated_at timestamp with time zone,
    last_triggered_at timestamp with time zone,
    trigger_count integer DEFAULT 0 NOT NULL,
    note text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT price_alerts_kind_check CHECK ((kind = ANY (ARRAY['price_above'::text, 'price_below'::text, 'percent_move'::text]))),
    CONSTRAINT price_alerts_repeat_check CHECK ((repeat_mode = ANY (ARRAY['once'::text, 'daily'::text]))),
    CONSTRAINT price_alerts_threshold_check CHECK (((threshold > (0)::numeric) AND (threshold = threshold))),
    CONSTRAINT price_alerts_trigger_count_check CHECK ((trigger_count >= 0))
);


--
-- Name: TABLE price_alerts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.price_alerts IS 'User-set price rules evaluated by the 60s price-alert loop. `armed` is a hysteresis latch (a stock oscillating around the threshold must fire ONCE); `last_price` NULL means never-observed, which SEEDS rather than fires.';


--
-- Name: price_catalyst_audit; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.price_catalyst_audit (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    ticker text NOT NULL,
    status text NOT NULL,
    change_pct double precision,
    window_label text,
    tag text,
    reason text,
    sources jsonb,
    raw_response jsonb,
    search_queries text[],
    tokens_used integer,
    model_version text,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT price_catalyst_audit_status_check CHECK ((status = ANY (ARRAY['applied'::text, 'no_catalyst'::text, 'gemini_error'::text, 'skipped_kill_switch'::text])))
);


--
-- Name: TABLE price_catalyst_audit; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.price_catalyst_audit IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: price_catalyst_audit_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.price_catalyst_audit_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: price_catalyst_audit_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.price_catalyst_audit_id_seq OWNED BY public.price_catalyst_audit.id;


--
-- Name: price_catalyst_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.price_catalyst_cache (
    ticker text NOT NULL,
    tag text,
    reason text,
    sources jsonb DEFAULT '[]'::jsonb NOT NULL,
    model_version text,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    window_label text,
    change_pct double precision
);


--
-- Name: TABLE price_catalyst_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.price_catalyst_cache IS 'RETIRED 2026-10-02 (Google Search grounding terms). Purged by migration 188; no code reads or writes it.';


--
-- Name: profit_power_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.profit_power_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now(),
    next_earnings_date text
);


--
-- Name: push_send_log; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.push_send_log (
    user_id uuid NOT NULL,
    dedup_key text NOT NULL,
    sent_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE push_send_log; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.push_send_log IS 'One row per push actually delivered. The PK is the dedup claim: insert BEFORE sending, and treat a conflict as "already sent". Prevents duplicate alerts across retries and across Railway instances. Swept on a retention window.';


--
-- Name: research_reports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.research_reports (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    ticker text NOT NULL,
    company_name text NOT NULL,
    investor_persona text NOT NULL,
    status public.report_status DEFAULT 'pending'::public.report_status NOT NULL,
    progress integer DEFAULT 0 NOT NULL,
    current_step text,
    error_message text,
    estimated_time_remaining integer,
    title text,
    executive_summary text,
    investment_thesis jsonb,
    pros jsonb,
    cons jsonb,
    moat_analysis jsonb,
    valuation_analysis jsonb,
    risk_assessment jsonb,
    full_report text,
    key_takeaways jsonb,
    action_recommendation text,
    generation_time_seconds integer,
    tokens_used integer,
    user_rating integer,
    user_feedback text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    overall_score numeric,
    fair_value_estimate numeric,
    ticker_report_data jsonb,
    industry text,
    is_refunded boolean DEFAULT false NOT NULL,
    credits_charged integer DEFAULT 5 NOT NULL,
    pdf_path text,
    pdf_status text DEFAULT 'pending'::text,
    pdf_generated_at timestamp with time zone,
    processing_started_at timestamp with time zone,
    refund_outcome text,
    CONSTRAINT research_reports_fair_value_nonneg CHECK (((fair_value_estimate IS NULL) OR (fair_value_estimate >= (0)::numeric))),
    CONSTRAINT research_reports_overall_score_check CHECK (((overall_score >= (0)::numeric) AND (overall_score <= (100)::numeric))),
    CONSTRAINT research_reports_progress_check CHECK (((progress >= 0) AND (progress <= 100))),
    CONSTRAINT research_reports_user_rating_check CHECK (((user_rating >= 1) AND (user_rating <= 5)))
);


--
-- Name: TABLE research_reports; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.research_reports IS 'AI research reports. Dual-purpose: task queue + content store.';


--
-- Name: COLUMN research_reports.user_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.user_id IS 'Owner. Deliberately NOT a foreign key (migration 110): holds either a real public.users id or a synthetic per-install uuid5 for signed-out guests, mirroring watchlist_items and portfolios (migration 108). Account deletion therefore purges this table EXPLICITLY via _UNLINKED_USER_TABLES in app/api/v1/endpoints/users.py — there is no cascade.';


--
-- Name: COLUMN research_reports.investment_thesis; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.investment_thesis IS 'JSONB: {summary, key_drivers[], risks[], time_horizon, conviction_level}';


--
-- Name: COLUMN research_reports.moat_analysis; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.moat_analysis IS 'JSONB: {moat_rating, moat_sources[], moat_sustainability, competitive_position, barriers_to_entry[]}';


--
-- Name: COLUMN research_reports.valuation_analysis; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.valuation_analysis IS 'JSONB: {valuation_rating, key_metrics{}, historical_context, margin_of_safety}';


--
-- Name: COLUMN research_reports.risk_assessment; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.risk_assessment IS 'JSONB: {overall_risk, business_risks[], financial_risks[], market_risks[]}';


--
-- Name: COLUMN research_reports.overall_score; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.overall_score IS 'AI-generated quality score 0-100 (used in home feed & report cards)';


--
-- Name: COLUMN research_reports.fair_value_estimate; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.fair_value_estimate IS 'Estimated fair value per share (used in home feed & report cards)';


--
-- Name: COLUMN research_reports.ticker_report_data; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.ticker_report_data IS 'Full TickerReportResponse JSON from multi-agent research. Matches the exact schema expected by iOS TickerReportView.';


--
-- Name: COLUMN research_reports.refund_outcome; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.research_reports.refund_outcome IS 'What the refund behind is_refunded actually did. is_refunded is the one-shot claim, set BEFORE refund_credits runs; this is written AFTER, best-effort, by research_reconciliation_service.record_refund_outcome — never inside the is_refunded compare-and-set, and an unconfirmed label never overwrites a confirmed one. refunded / already_refunded / covered_by_clawback (200: an Apple-refund clawback already paid for the charge) / guest / invalid / legacy (charged under the bare-ticker ref before per-report refs, so it cannot be re-checked) / manual (corrected by hand) = the credits are back. rpc_failed = the round trip failed on the unique per-report ref; the reconciliation loop retries it ONCE on that ref -> a settled outcome or retry_rpc_failed. legacy_rpc_failed = failed on the legacy bare-ticker ref, never retried. Anything else (no_matching_debit, capped_to_zero, partial, no_credits_row, unknown, retry_rpc_failed) = still owed: a REFUND LEAK was paged; fix by hand, then set manual. NULL on a claimed row = the stamp never landed; served as not confirmed and re-checked on its per-report ref by the retry pass after a 30-minute grace. The Reports list serves this as refund_confirmed. See migrations 195, 200.';


--
-- Name: revenue_breakdown_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.revenue_breakdown_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now(),
    next_earnings_date text
);


--
-- Name: search_pick_daily; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.search_pick_daily (
    day date NOT NULL,
    ticker text NOT NULL,
    asset_type text NOT NULL,
    picks integer DEFAULT 0 NOT NULL,
    CONSTRAINT search_pick_daily_asset_type_check CHECK ((asset_type = ANY (ARRAY['stock'::text, 'etf'::text, 'fund'::text, 'crypto'::text]))),
    CONSTRAINT search_pick_daily_picks_check CHECK ((picks >= 0)),
    CONSTRAINT search_pick_daily_ticker_check CHECK ((ticker ~ '^[A-Z0-9][A-Z0-9.-]{0,9}$'::text))
);


--
-- Name: TABLE search_pick_daily; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.search_pick_daily IS 'Anonymous daily counters behind the "Trending searches" chips: one row per (ET day, ticker, asset type) with a de-duplicated count of search-result taps by signed-in accounts. No user, device, IP or session column exists and none may ever be added — nothing here is linked to a person — and no timestamp beyond the day, which could be matched against request logs. Written by app/services/search_pick_service.py (increment_search_pick), read by app/services/search_trending_service.py (get_search_trending); rows older than 14 days are swept.';


--
-- Name: COLUMN search_pick_daily.picks; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.search_pick_daily.picks IS 'De-duplicated picks (one per account per ticker per 7 ET days, enforced on the device and in server memory) — NOT a proven count of distinct people: a server restart plus a second device or a reinstall can count one person twice.';


--
-- Name: sec_concept_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sec_concept_cache (
    cik text NOT NULL,
    concept text NOT NULL,
    found boolean NOT NULL,
    facts jsonb,
    newest_end date,
    fetched_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE sec_concept_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.sec_concept_cache IS 'Tier-2 (24 h) cache of SEC EDGAR XBRL companyconcept facts (us-gaap cash-flow concepts) used to verify the Signal of Confidence buyback figure: FMP''s commonStockRepurchased is sometimes employee tax withholding or a preferred redemption, and the company''s own filing says which. One row per (CIK, concept); found=false caches SEC''s 404 (the company never used the concept). Public-domain SEC data, service_role only like every cache since 164. Written and read only by app/services/sec_concept_service.py.';


--
-- Name: COLUMN sec_concept_cache.cik; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.sec_concept_cache.cik IS 'SEC Central Index Key, 10 digits zero-padded (e.g. 0000050863 for Intel).';


--
-- Name: COLUMN sec_concept_cache.concept; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.sec_concept_cache.concept IS 'us-gaap element name, e.g. PaymentsForRepurchaseOfCommonStock or PaymentsRelatedToTaxWithholdingForShareBasedCompensation.';


--
-- Name: COLUMN sec_concept_cache.found; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.sec_concept_cache.found IS 'false = SEC answered 404: the company never reported this concept. An answer, not a zero; facts is NULL.';


--
-- Name: COLUMN sec_concept_cache.facts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.sec_concept_cache.facts IS 'The companyconcept payload trimmed to {"units": {"USD": [rows]}}: 10-Q / 10-K rows and their amendments only, keys start, end, val, filed, form. NULL when found is false.';


--
-- Name: COLUMN sec_concept_cache.newest_end; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.sec_concept_cache.newest_end IS 'Latest period end among the stored facts. A row trailing the charted quarter by more than 7 days is refetched (at most hourly), so a newly filed 10-Q is picked up.';


--
-- Name: COLUMN sec_concept_cache.fetched_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.sec_concept_cache.fetched_at IS 'When SEC was last asked. Fresh for 24 h; served as stale up to 30 days while SEC fails.';


--
-- Name: sector_aggregates; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sector_aggregates (
    sector text NOT NULL,
    total_revenue_usd numeric(24,2),
    cagr_5yr_pct numeric(9,4),
    hhi numeric(10,4),
    top1_share_pct numeric(7,4),
    top2_share_pct numeric(7,4),
    num_constituents integer,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT sector_aggregates_top1_share_pct_range CHECK (((top1_share_pct IS NULL) OR ((top1_share_pct >= (0)::numeric) AND (top1_share_pct <= (100)::numeric)))),
    CONSTRAINT sector_aggregates_top2_share_pct_range CHECK (((top2_share_pct IS NULL) OR ((top2_share_pct >= (0)::numeric) AND (top2_share_pct <= (100)::numeric))))
);


--
-- Name: sector_benchmarks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.sector_benchmarks (
    id bigint NOT NULL,
    sector text NOT NULL,
    metric_name text NOT NULL,
    period_type text NOT NULL,
    period_label text NOT NULL,
    median_value numeric(20,6) NOT NULL,
    sample_size integer DEFAULT 0 NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    industry text DEFAULT ''::text NOT NULL,
    CONSTRAINT sector_benchmarks_period_type_check CHECK ((period_type = ANY (ARRAY['annual'::text, 'quarterly'::text, 'ttm'::text, 'calendar_quarter'::text]))),
    CONSTRAINT sector_benchmarks_sample_size_nonneg CHECK ((sample_size >= 0))
);


--
-- Name: sector_benchmarks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.sector_benchmarks ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.sector_benchmarks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: share_class_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.share_class_cache (
    symbol text NOT NULL,
    cik text,
    accession text,
    form text,
    reason text NOT NULL,
    listed_shares double precision NOT NULL,
    statement_shares double precision NOT NULL,
    period_end date,
    classes jsonb,
    known boolean DEFAULT true NOT NULL,
    rule_version integer NOT NULL,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT share_class_cache_classes_is_array CHECK (((classes IS NULL) OR (jsonb_typeof(classes) = 'array'::text))),
    CONSTRAINT share_class_cache_counts_positive CHECK (((listed_shares > (0)::double precision) AND (statement_shares > (0)::double precision)))
);


--
-- Name: TABLE share_class_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.share_class_cache IS 'Companies whose FMP market cap was checked for a share class left out (migration 226): FMP''s share count, the newest statement''s, and the count per class from the filing''s cover page on SEC EDGAR; classes NULL when FMP''s figure stands. Share counts only, never a price or a cap. Written and read only by app/services/company_shares_service.py; asked again after 30 days or a newer quarter.';


--
-- Name: short_interest_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.short_interest_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now()
);


--
-- Name: signal_of_confidence_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.signal_of_confidence_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now(),
    next_earnings_date text
);


--
-- Name: signals_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.signals_cache (
    id bigint NOT NULL,
    cache_key text NOT NULL,
    data jsonb NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL
);


--
-- Name: signals_cache_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.signals_cache_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: signals_cache_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.signals_cache_id_seq OWNED BY public.signals_cache.id;


--
-- Name: snapshot_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.snapshot_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    category text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now()
);


--
-- Name: social_mentions_history; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.social_mentions_history (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    mentions integer DEFAULT 0 NOT NULL,
    upvotes integer DEFAULT 0 NOT NULL,
    rank integer,
    source text DEFAULT 'apewisdom'::text NOT NULL,
    snapshot_date date NOT NULL,
    created_at timestamp with time zone DEFAULT now()
);


--
-- Name: TABLE social_mentions_history; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.social_mentions_history IS 'Daily ApeWisdom Reddit-mention snapshots per ticker (30-day retention), written by the social snapshot job and read by social_mentions_service for the 7-day counts. Service-role-only; migration 169 added the table GRANT that 078 omitted.';


--
-- Name: stock_fundamentals_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.stock_fundamentals_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    response_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now()
);


--
-- Name: subscription_credit_periods; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscription_credit_periods (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    original_transaction_id text NOT NULL,
    period_start timestamp with time zone NOT NULL,
    period_end timestamp with time zone NOT NULL,
    tier public.user_tier NOT NULL,
    allocation integer NOT NULL,
    carried integer DEFAULT 0 NOT NULL,
    source text NOT NULL,
    applied_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_at timestamp with time zone,
    revoked_remaining integer,
    reinstated_at timestamp with time zone,
    revoke_requested_at timestamp with time zone,
    carried_from_period_id bigint,
    carry_revoked integer,
    carry_revoked_at timestamp with time zone,
    carry_reinstated_at timestamp with time zone,
    revoked_cover integer,
    revoked_ledger_id bigint,
    applied_ledger_id bigint,
    CONSTRAINT subscription_credit_periods_allocation_nonneg CHECK ((allocation >= 0)),
    CONSTRAINT subscription_credit_periods_carried_nonneg CHECK ((carried >= 0)),
    CONSTRAINT subscription_credit_periods_carry_revoked_nonneg CHECK (((carry_revoked IS NULL) OR (carry_revoked >= 0))),
    CONSTRAINT subscription_credit_periods_revoked_cover_nonneg CHECK (((revoked_cover IS NULL) OR (revoked_cover >= 0))),
    CONSTRAINT subscription_credit_periods_revoked_remaining_nonneg CHECK (((revoked_remaining IS NULL) OR (revoked_remaining >= 0))),
    CONSTRAINT subscription_credit_periods_source CHECK ((source = ANY (ARRAY['new_period'::text, 'upgrade'::text, 'backfill'::text]))),
    CONSTRAINT subscription_credit_periods_span CHECK ((period_end > period_start))
);


--
-- Name: TABLE subscription_credit_periods; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.subscription_credit_periods IS 'Every Apple paid subscription period whose credit allocation was granted, keyed (original_transaction_id, period_end) UNIQUE so a period is granted at most once per account (the rows go with the account). Written only by ensure_credit_period, revoke_tier_credits (revoked_at, revoked_remaining), revoke_paid_period (revoke_requested_at, carry_revoked, carry_revoked_at, revoked_remaining), reinstate_paid_carry (carry_reinstated_at, carry_revoked_at, revoked_remaining), refund_credits (revoked_cover, revoked_remaining: 200) and 196''s backfill; user_credits.paid_period_id points at the one in force. A key granted before and not in force is never re-applied, so an older JWS re-submitted later cannot re-grant; a revoked one is reinstated once per clawback when Apple reverses the refund — never while subscription_transactions holds an unreversed refund of it — with revoked_remaining adjusted as ensure_credit_period describes (200); a later refund claws it back again and re-stamps revoked_at, keeping reinstated_at. revoked_cover / revoked_ledger_id: what the clawback covered and where the ledger stood (200); applied_ledger_id: where it stood at the period''s start (200). carried_from_period_id: the period an upgrade carried leftovers from. period_start is current_period_end - 1 month (the subscriptions row stores no start). carried = unused credits kept on an upgrade, capped by the old period''s elapsed share. SERVICE-ROLE ONLY. Migrations 196, 198, 200.';


--
-- Name: COLUMN subscription_credit_periods.revoke_requested_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscription_credit_periods.revoke_requested_at IS 'Set by revoke_paid_period when the refunded transaction is this period while it is in force; ensure_credit_period''s REFUND branch then claws it back (196''s arithmetic) whatever the subscriptions row says. Cleared when the period is reinstated. 198.';


--
-- Name: COLUMN subscription_credit_periods.carried_from_period_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscription_credit_periods.carried_from_period_id IS 'For an upgrade period: the period whose leftovers it carried (the carry is capped by that period''s elapsed share). A refund of that period takes the carry back once. 198.';


--
-- Name: COLUMN subscription_credit_periods.carry_revoked; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscription_credit_periods.carry_revoked IS 'How much of this upgrade''s carry revoke_paid_period took back (the latest clawback; 0 is a stamp too). carry_revoked_at is set while it is clawed back and cleared when a reversal gives it back (carry_reinstated_at). 198.';


--
-- Name: COLUMN subscription_credit_periods.revoked_cover; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscription_credit_periods.revoked_cover IS 'Set by ensure_credit_period''s REFUND branch: the spend above the calendar floor that the refunded allocation paid for (the clawback''s write-off), still left to absorb later refunds of charges made in this period — refund_credits moves what it absorbs to revoked_remaining. Cleared when the period is reinstated. NULL on periods clawed back before 200 and on periods revoke_tier_credits claws back (Sandbox / legacy): those keep the old behaviour. 200.';


--
-- Name: COLUMN subscription_credit_periods.revoked_ledger_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscription_credit_periods.revoked_ledger_id IS 'Set by ensure_credit_period''s REFUND branch: the user''s last credit_transactions id when the period was clawed back (0 = none). A debit at or before it, charged inside this period, can be covered by revoked_cover; at reinstatement the granted-pool spend after it is deducted. Cleared when the period is reinstated. No FK on purpose. 200.';


--
-- Name: COLUMN subscription_credit_periods.applied_ledger_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscription_credit_periods.applied_ledger_id IS 'Set by ensure_credit_period when the period starts: the id of its own plan_period ledger row, read under the user_credits lock. refund_credits treats a debit with a later id as charged in this period (ledger order, not transaction start times). NULL on periods started before 200, which keep the applied_at rule. No FK on purpose. 200.';


--
-- Name: subscription_credit_periods_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.subscription_credit_periods_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: subscription_credit_periods_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.subscription_credit_periods_id_seq OWNED BY public.subscription_credit_periods.id;


--
-- Name: subscription_transactions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscription_transactions (
    id bigint NOT NULL,
    environment text NOT NULL,
    transaction_id text NOT NULL,
    original_transaction_id text NOT NULL,
    user_id uuid,
    tier public.user_tier,
    period_end timestamp with time zone,
    revocation_date timestamp with time zone,
    applied_at timestamp with time zone,
    revoked_signed_at timestamp with time zone,
    reversed_signed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT subscription_transactions_ids_nonempty CHECK (((environment <> ''::text) AND (transaction_id <> ''::text) AND (original_transaction_id <> ''::text)))
);


--
-- Name: TABLE subscription_transactions; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.subscription_transactions IS 'One row per Apple subscription transaction iap_service has seen, keyed (environment, transaction_id): applied_at = first written to a lineage row; revoked_signed_at / reversed_signed_at = the latest Apple signedDate of a refund of it and of a reversal of that refund (both only move forward, so arrival order never matters). REFUNDED while revoked_signed_at is set and later than reversed_signed_at. Refuses replays of refunded transactions (even of lineages never bound to an account), lets a reversal through in either arrival order, tells an older period from an unrecorded upgrade, and keeps ensure_credit_period from reinstating a refunded period. Written only by record_subscription_transaction (and purged by the 201 trigger below). user_id = the bound account, or (recorded by the backend deployed with 201) the account an unbound refund''s appAccountToken names, never binding the lineage; NULL = no known owner. Rows go with the account: owned ones by ON DELETE CASCADE, ownerless ones of its lineages by the users trigger users_purge_ownerless_subscription_transactions (201); rows recorded after a deletion stay, holding no account id. SERVICE-ROLE ONLY. 198, 201.';


--
-- Name: subscription_transactions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.subscription_transactions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: subscription_transactions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.subscription_transactions_id_seq OWNED BY public.subscription_transactions.id;


--
-- Name: subscriptions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscriptions (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    tier public.user_tier DEFAULT 'free'::public.user_tier NOT NULL,
    status text DEFAULT 'active'::text NOT NULL,
    store text,
    original_transaction_id text,
    current_period_end timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    last_event_at timestamp with time zone,
    environment text,
    transaction_id text,
    max_period_end timestamp with time zone,
    transaction_reason text
);


--
-- Name: TABLE subscriptions; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.subscriptions IS 'One row per Apple subscription LINEAGE (original_transaction_id, UNIQUE since 198) owned by an account; an account can hold several (a second Apple ID). Written only by iap_service.apply_transaction and the expiry sweep. users.tier mirrors the best entitling row; ensure_credit_period derives the paid credit period from the winning row. SELECT-own for authenticated (RLS). See migrations 100, 114, 196, 198.';


--
-- Name: COLUMN subscriptions.updated_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscriptions.updated_at IS 'When this row was last written. iap_service.apply_transaction FENCES its update on the value it read (WHERE id = ... AND updated_at = ...), so every writer of this table MUST set it: no trigger does (the only trigger, subscriptions_max_period_end, maintains max_period_end and never sets updated_at), and a write that leaves it unchanged is invisible to a concurrent delivery, which would then overwrite it. Also the client ordering fallback for a revoked row with no last_event_at. See migrations 197 and 198.';


--
-- Name: COLUMN subscriptions.last_event_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscriptions.last_event_at IS 'Ordering key for App Store deliveries: Apple''s signedDate (when Apple asserted the state), NOT expiresDate (which period a transaction is about). Holds the LATEST signedDate applied to the row and never moves backwards: an App Store Server Notification or a revocation seen on the client verify path stores its signedDate only when it is later than this value, or this value is NULL. A client payload that is not a revocation stores none. NULL = no such event applied yet. Written only by iap_service.apply_transaction. See migrations 114 and 197.';


--
-- Name: COLUMN subscriptions.environment; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscriptions.environment IS 'Apple environment of the transaction last applied to the row (Production, Sandbox, Xcode, LocalTesting), written by iap_service.apply_transaction. Only a Production row - or NULL, a row written before 196 or by older code - starts a paid credit period: Sandbox / TestFlight renew every few minutes, so their rows keep the calendar allowance sized by users.tier, as every row was before 196. Migration 196.';


--
-- Name: COLUMN subscriptions.transaction_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscriptions.transaction_id IS 'The Apple transactionId last applied to this lineage row (its period''s own id). NULL on rows written before 198 or by older code. Written by iap_service.apply_transaction. 198.';


--
-- Name: COLUMN subscriptions.max_period_end; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscriptions.max_period_end IS 'The latest current_period_end this row has ever held for its lineage (an overlap upgrade moves current_period_end back; this never moves back; a re-point to another lineage restarts it). Maintained by the trigger subscriptions_max_period_end for every writer. Backfilled from current_period_end for rows that entitled when 198 was applied; ''infinity'' = UNKNOWN (a row revoked or expired before 198, whose end may have been rewound). iap_service lets an out-of-order renewal for a LATER period than a KNOWN mark apply over a revoked or expired row. 198.';


--
-- Name: COLUMN subscriptions.transaction_reason; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.subscriptions.transaction_reason IS 'Apple transactionReason of the transaction this row describes: PURCHASE or RENEWAL; NULL when the payload carried none (or another value) or the row predates migration 225. Read by iap_service._downgrade_hold: a lower-tier RENEWAL charged early keeps the higher tier of the paid period in force until that period ends. Never holds anything when NULL. Migration 225.';


--
-- Name: terms_acceptances; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.terms_acceptances (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    terms_version text NOT NULL,
    surface text NOT NULL,
    app_version text,
    platform text,
    accepted_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT terms_acceptances_app_version_check CHECK (((app_version IS NULL) OR ((char_length(app_version) >= 1) AND (char_length(app_version) <= 32)))),
    CONSTRAINT terms_acceptances_platform_check CHECK (((platform IS NULL) OR ((char_length(platform) >= 1) AND (char_length(platform) <= 16)))),
    CONSTRAINT terms_acceptances_surface_check CHECK ((surface = ANY (ARRAY['sign_in'::text, 'sign_up'::text, 'apple'::text, 'google'::text]))),
    CONSTRAINT terms_acceptances_terms_version_check CHECK ((terms_version ~ '^\d{4}-\d{2}-\d{2}$'::text))
);


--
-- Name: TABLE terms_acceptances; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.terms_acceptances IS 'Evidence that a user accepted a version of the Terms of Use: one append-only row per explicit sign-in / sign-up / Apple / Google tap, posted by the app to POST /users/me/terms-acceptance. Account-only; cascades with the account. Service-role-only.';


--
-- Name: COLUMN terms_acceptances.terms_version; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.terms_acceptances.terms_version IS 'The Terms'' "Last updated" date as YYYY-MM-DD (app/legal_versions.py TERMS_VERSION).';


--
-- Name: COLUMN terms_acceptances.surface; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.terms_acceptances.surface IS 'Which acceptance act: sign_in, sign_up, apple or google (the sign-in-wrap line covers all four).';


--
-- Name: COLUMN terms_acceptances.accepted_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.terms_acceptances.accepted_at IS 'Server time the acceptance was recorded (not the client''s clock).';


--
-- Name: terms_acceptances_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.terms_acceptances_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: terms_acceptances_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.terms_acceptances_id_seq OWNED BY public.terms_acceptances.id;


--
-- Name: theme_daily_insights; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.theme_daily_insights (
    slug text NOT NULL,
    as_of date NOT NULL,
    performance jsonb DEFAULT '{}'::jsonb NOT NULL,
    series jsonb DEFAULT '{}'::jsonb NOT NULL,
    summary_headline text,
    summary_text text,
    summary_as_of date,
    drivers jsonb DEFAULT '[]'::jsonb NOT NULL,
    news_fingerprint text,
    model text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE theme_daily_insights; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.theme_daily_insights IS 'Per (theme, US trading day): equal-weight performance of the theme''s CURRENT stocks vs the benchmark ETF (1M / YTD / 1Y + index series) and the dated "why it''s moving" summary. Written once per theme after the close by theme_insights_service; served to iOS through the Home theme endpoints. FMP-derived — service_role only.';


--
-- Name: theme_relevance_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.theme_relevance_cache (
    ticker text NOT NULL,
    slug text NOT NULL,
    prompt_version text NOT NULL,
    definitions_version text NOT NULL,
    description_hash text NOT NULL,
    verdict text NOT NULL,
    pure_play_band text,
    rationale text,
    model text,
    tokens_used integer DEFAULT 0 NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT theme_relevance_cache_verdict_check CHECK ((verdict = ANY (ARRAY['core'::text, 'adjacent'::text, 'not_related'::text])))
);


--
-- Name: TABLE theme_relevance_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.theme_relevance_cache IS 'Tier-2 cache of the AI verdict on whether a company''s own description is on-theme. A verdict can only BLOCK a stock from joining a theme; it never adds points. Failures are never cached. `rationale` is internal audit text and is never shown to users.';


--
-- Name: theme_rotation_decisions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.theme_rotation_decisions (
    id bigint NOT NULL,
    run_id uuid NOT NULL,
    run_month date NOT NULL,
    slug text NOT NULL,
    ticker text NOT NULL,
    action text NOT NULL,
    reason_code text NOT NULL,
    reason_text text,
    score numeric,
    score_parts jsonb DEFAULT '{}'::jsonb NOT NULL,
    rank integer,
    was_member boolean DEFAULT false NOT NULL,
    strike boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT theme_rotation_decisions_action_check CHECK ((action = ANY (ARRAY['kept'::text, 'added'::text, 'returned'::text, 'removed'::text, 'deferred'::text, 'rejected'::text, 'bench'::text])))
);


--
-- Name: TABLE theme_rotation_decisions; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.theme_rotation_decisions IS 'Every (run, theme, ticker) decision of the monthly theme rotation with its reason code and score breakdown. Tenure / strikes / returning-stock history is read ONLY from rows of published live runs.';


--
-- Name: theme_rotation_decisions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.theme_rotation_decisions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: theme_rotation_decisions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.theme_rotation_decisions_id_seq OWNED BY public.theme_rotation_decisions.id;


--
-- Name: theme_rotation_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.theme_rotation_runs (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    run_month date NOT NULL,
    mode text NOT NULL,
    status text DEFAULT 'in_progress'::text NOT NULL,
    attempts integer DEFAULT 1 NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    published_at timestamp with time zone,
    definitions_version text,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    summary jsonb DEFAULT '{}'::jsonb NOT NULL,
    fmp_calls integer DEFAULT 0 NOT NULL,
    llm_tokens integer DEFAULT 0 NOT NULL,
    error text,
    CONSTRAINT theme_rotation_runs_mode_check CHECK ((mode = ANY (ARRAY['live'::text, 'dry_run'::text, 'preview'::text]))),
    CONSTRAINT theme_rotation_runs_run_month_check CHECK ((EXTRACT(day FROM run_month) = (1)::numeric)),
    CONSTRAINT theme_rotation_runs_status_check CHECK ((status = ANY (ARRAY['in_progress'::text, 'computed'::text, 'published'::text, 'failed'::text])))
);


--
-- Name: TABLE theme_rotation_runs; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.theme_rotation_runs IS 'One row per (month, mode) of the monthly Emerging Frontiers theme rotation (services/theme_rotation). Month-level idempotency record; the concurrency claim is notification_job_state (job theme_rotation_monthly). A preview run is never unique and never published.';


--
-- Name: ticker_data_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ticker_data_cache (
    ticker text NOT NULL,
    collected_data jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: ticker_news_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ticker_news_cache (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    ticker text NOT NULL,
    external_id text NOT NULL,
    headline text NOT NULL,
    summary text,
    summary_bullets jsonb DEFAULT '[]'::jsonb,
    sentiment text,
    sentiment_confidence integer DEFAULT 0,
    source_name text,
    source_logo_url text,
    published_at timestamp with time zone,
    thumbnail_url text,
    article_url text,
    related_tickers jsonb DEFAULT '[]'::jsonb,
    ai_processed boolean DEFAULT false,
    ai_model text,
    cached_at timestamp with time zone DEFAULT now(),
    expires_at timestamp with time zone DEFAULT (now() + '06:00:00'::interval),
    CONSTRAINT ticker_news_cache_sentiment_check CHECK ((sentiment = ANY (ARRAY['bullish'::text, 'bearish'::text, 'neutral'::text, 'Positive'::text, 'Negative'::text])))
);


--
-- Name: ticker_report_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ticker_report_cache (
    ticker text NOT NULL,
    persona text NOT NULL,
    ticker_report_data jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: ticker_volatility_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ticker_volatility_cache (
    ticker text NOT NULL,
    sigma_daily double precision,
    sample_size integer DEFAULT 0 NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL
);


--
-- Name: trending_themes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.trending_themes (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    slug text NOT NULL,
    category text NOT NULL,
    title text NOT NULL,
    image_url text,
    accent_hex text DEFAULT '22D3EE'::text NOT NULL,
    tickers text[] DEFAULT '{}'::text[] NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    subtitle text,
    tickers_as_of date,
    rotation_enabled boolean DEFAULT true NOT NULL,
    pinned_tickers text[] DEFAULT '{}'::text[] NOT NULL,
    blocked_tickers text[] DEFAULT '{}'::text[] NOT NULL
);


--
-- Name: TABLE trending_themes; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.trending_themes IS 'Server-driven Home "Emerging Frontiers" theme cards. Edit rows to change cards/tickers/images with no app release.';


--
-- Name: COLUMN trending_themes.category; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trending_themes.category IS 'Editorial grouping (the "boring name", e.g. "AI & Semiconductors"). Not sent to the client.';


--
-- Name: COLUMN trending_themes.accent_hex; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trending_themes.accent_hex IS 'Card accent colour as a 6-digit hex WITHOUT a leading #, e.g. "22D3EE". iOS decodes via Color(hex:).';


--
-- Name: COLUMN trending_themes.tickers; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trending_themes.tickers IS 'Curated constituents. Backend serves ticker_count = cardinality(tickers) and avg daily % change; not sent verbatim.';


--
-- Name: COLUMN trending_themes.subtitle; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trending_themes.subtitle IS 'Editorial tagline shown under the title on the theme detail hero. Editable in Supabase; no app release.';


--
-- Name: COLUMN trending_themes.tickers_as_of; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trending_themes.tickers_as_of IS 'Date the monthly rotation last reviewed this basket (shown as "Updated <date>"). NULL until the first published run.';


--
-- Name: COLUMN trending_themes.rotation_enabled; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trending_themes.rotation_enabled IS 'FALSE = the monthly rotation copies this basket unchanged.';


--
-- Name: COLUMN trending_themes.pinned_tickers; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trending_themes.pinned_tickers IS 'Never rotated out (only a delisting removes one). Editor override.';


--
-- Name: COLUMN trending_themes.blocked_tickers; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trending_themes.blocked_tickers IS 'Never kept or added, and removed on the next run. Editor override; wins over pinned.';


--
-- Name: trillion_club_companies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.trillion_club_companies (
    slug text NOT NULL,
    display_name text NOT NULL,
    ciks text[] DEFAULT '{}'::text[] NOT NULL,
    card_kind text NOT NULL,
    use_13f boolean DEFAULT false NOT NULL,
    cap_symbol text,
    symbol_aliases text[] DEFAULT '{}'::text[] NOT NULL,
    detail_symbol text,
    logo_symbol text,
    home_country text DEFAULT 'US'::text NOT NULL,
    cap_source text NOT NULL,
    manual_cap_usd double precision,
    manual_cap_as_of date,
    manual_cap_source_url text,
    manual_fx_rate double precision,
    manual_fx_source text,
    membership_mode text DEFAULT 'auto'::text NOT NULL,
    is_member boolean DEFAULT false NOT NULL,
    member_since date,
    last_market_cap double precision,
    last_cap_date date,
    closes_at_or_above integer DEFAULT 0 NOT NULL,
    closes_below integer DEFAULT 0 NOT NULL,
    membership_checked_at timestamp with time zone,
    link_whale boolean DEFAULT false NOT NULL,
    published boolean DEFAULT false NOT NULL,
    reviewed_on date,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT trillion_club_13f_needs_cik CHECK (((NOT use_13f) OR ((card_kind = 'thirteen_f'::text) AND (cardinality(ciks) >= 1)))),
    CONSTRAINT trillion_club_companies_cap_source_check CHECK ((cap_source = ANY (ARRAY['fmp_us'::text, 'fmp_adr'::text, 'manual'::text]))),
    CONSTRAINT trillion_club_companies_card_kind_check CHECK ((card_kind = ANY (ARRAY['thirteen_f'::text, 'no_thirteen_f'::text, 'non_us'::text, 'whale_link'::text]))),
    CONSTRAINT trillion_club_companies_ciks_check CHECK (((array_to_string(ciks, ','::text) ~ '^([0-9]{10}(,[0-9]{10})*)?$'::text) AND (array_position(ciks, NULL::text) IS NULL) AND (char_length(array_to_string(ciks, ''::text)) = (10 * cardinality(ciks))))),
    CONSTRAINT trillion_club_companies_closes_at_or_above_check CHECK ((closes_at_or_above >= 0)),
    CONSTRAINT trillion_club_companies_closes_below_check CHECK ((closes_below >= 0)),
    CONSTRAINT trillion_club_companies_display_name_check CHECK (((char_length(display_name) >= 1) AND (char_length(display_name) <= 60))),
    CONSTRAINT trillion_club_companies_home_country_check CHECK ((home_country ~ '^[A-Z]{2}$'::text)),
    CONSTRAINT trillion_club_companies_last_market_cap_check CHECK (((last_market_cap IS NULL) OR (last_market_cap > (0)::double precision))),
    CONSTRAINT trillion_club_companies_manual_cap_source_url_check CHECK (((manual_cap_source_url IS NULL) OR (manual_cap_source_url ~ '^https://'::text))),
    CONSTRAINT trillion_club_companies_manual_cap_usd_check CHECK (((manual_cap_usd IS NULL) OR (manual_cap_usd > (0)::double precision))),
    CONSTRAINT trillion_club_companies_manual_fx_rate_check CHECK (((manual_fx_rate IS NULL) OR (manual_fx_rate > (0)::double precision))),
    CONSTRAINT trillion_club_companies_membership_mode_check CHECK ((membership_mode = ANY (ARRAY['auto'::text, 'force_in'::text, 'force_out'::text]))),
    CONSTRAINT trillion_club_companies_slug_check CHECK ((slug ~ '^[a-z0-9-]{1,40}$'::text)),
    CONSTRAINT trillion_club_fmp_cap_has_symbol CHECK (((cap_source = 'manual'::text) OR (cap_symbol IS NOT NULL))),
    CONSTRAINT trillion_club_manual_cap_is_explicit CHECK (((cap_source <> 'manual'::text) OR ((manual_cap_usd IS NOT NULL) AND (manual_cap_as_of IS NOT NULL) AND (manual_cap_source_url IS NOT NULL) AND (membership_mode = ANY (ARRAY['force_in'::text, 'force_out'::text]))))),
    CONSTRAINT trillion_club_whale_link_kind CHECK ((link_whale = (card_kind = 'whale_link'::text)))
);


--
-- Name: TABLE trillion_club_companies; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.trillion_club_companies IS 'Trillion-Dollar Club Bets registry (Home section): hand-kept identity + editorial controls; membership written daily from dated FMP market-cap closes. 13F ingestion only when use_13f.';


--
-- Name: trillion_club_filings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.trillion_club_filings (
    cik text NOT NULL,
    period text NOT NULL,
    period_end date NOT NULL,
    filed_on date,
    amended_on date,
    accessions text[] DEFAULT '{}'::text[] NOT NULL,
    total_value double precision,
    position_count integer DEFAULT 0 NOT NULL,
    holdings jsonb DEFAULT '[]'::jsonb NOT NULL,
    changes jsonb DEFAULT '{}'::jsonb NOT NULL,
    excluded_rows integer DEFAULT 0 NOT NULL,
    unresolved jsonb DEFAULT '{}'::jsonb NOT NULL,
    raw_hash text NOT NULL,
    build_status text NOT NULL,
    source text DEFAULT 'fmp'::text NOT NULL,
    built_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT trillion_club_filings_build_status_check CHECK ((build_status = ANY (ARRAY['complete'::text, 'degraded'::text]))),
    CONSTRAINT trillion_club_filings_changes_check CHECK ((jsonb_typeof(changes) = 'object'::text)),
    CONSTRAINT trillion_club_filings_cik_check CHECK ((cik ~ '^[0-9]{10}$'::text)),
    CONSTRAINT trillion_club_filings_excluded_rows_check CHECK ((excluded_rows >= 0)),
    CONSTRAINT trillion_club_filings_holdings_check CHECK ((jsonb_typeof(holdings) = 'array'::text)),
    CONSTRAINT trillion_club_filings_period_check CHECK ((period ~ '^[0-9]{4}-Q[1-4]$'::text)),
    CONSTRAINT trillion_club_filings_position_count_check CHECK ((position_count >= 0)),
    CONSTRAINT trillion_club_filings_source_check CHECK ((source = ANY (ARRAY['fmp'::text, 'edgar'::text]))),
    CONSTRAINT trillion_club_filings_total_value_check CHECK (((total_value IS NULL) OR (total_value >= (0)::double precision))),
    CONSTRAINT trillion_club_filings_unresolved_check CHECK ((jsonb_typeof(unresolved) = 'object'::text))
);


--
-- Name: TABLE trillion_club_filings; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.trillion_club_filings IS 'Trillion-Dollar Club Bets: one built 13F snapshot per (CIK, quarter) — holdings + quarter-over-quarter share changes. accessions[] because FMP folds 13F-HR/A into the original quarter.';


--
-- Name: trillion_club_stake_findings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.trillion_club_stake_findings (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    company_slug text NOT NULL,
    source text NOT NULL,
    accession text NOT NULL,
    filer_cik text NOT NULL,
    investee_cik text,
    form text NOT NULL,
    filed_on date NOT NULL,
    document text NOT NULL,
    source_url text NOT NULL,
    tier text NOT NULL,
    outcome text NOT NULL,
    reason text NOT NULL,
    proposed_row jsonb,
    verified_spans jsonb DEFAULT '[]'::jsonb NOT NULL,
    fact_sha text,
    stake_id uuid,
    status text DEFAULT 'new'::text NOT NULL,
    telegram_message_id bigint,
    notified_at timestamp with time zone,
    published_at timestamp with time zone,
    owner_decision text,
    decided_at timestamp with time zone,
    attempts integer DEFAULT 0 NOT NULL,
    last_error text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT trillion_club_stake_findings_accession_check CHECK ((accession ~ '^[0-9]{10}-[0-9]{2}-[0-9]{6}$'::text)),
    CONSTRAINT trillion_club_stake_findings_cik_check CHECK (((filer_cik ~ '^[0-9]{10}$'::text) AND (filer_cik <> '0000000000'::text) AND ((investee_cik IS NULL) OR ((investee_cik ~ '^[0-9]{10}$'::text) AND (investee_cik <> '0000000000'::text))))),
    CONSTRAINT trillion_club_stake_findings_decision_check CHECK (((owner_decision IS NULL) OR (owner_decision = ANY (ARRAY['kept'::text, 'withdrawn'::text, 'published'::text, 'dismissed'::text, 'deleted_in_studio'::text])))),
    CONSTRAINT trillion_club_stake_findings_decision_dated CHECK (((owner_decision IS NULL) = (decided_at IS NULL))),
    CONSTRAINT trillion_club_stake_findings_json_shapes CHECK ((((proposed_row IS NULL) OR ((jsonb_typeof(proposed_row) = 'object'::text) AND (octet_length((proposed_row)::text) <= 16384))) AND
CASE
    WHEN (jsonb_typeof(verified_spans) = 'array'::text) THEN ((jsonb_array_length(verified_spans) <= 100) AND (octet_length((verified_spans)::text) <= 65536))
    ELSE false
END)),
    CONSTRAINT trillion_club_stake_findings_outcome_check CHECK ((outcome = ANY (ARRAY['auto'::text, 'proposal'::text, 'heads_up'::text, 'skipped'::text]))),
    CONSTRAINT trillion_club_stake_findings_ranges CHECK (((attempts >= 0) AND ((telegram_message_id IS NULL) OR (telegram_message_id > 0)))),
    CONSTRAINT trillion_club_stake_findings_reason_check CHECK ((reason = ANY (ARRAY['plain_13dg'::text, 'about_member'::text, 'legacy_schedule'::text, 'schedule_unparseable'::text, 'member_line_missing'::text, 'member_lines_disagree'::text, 'reporting_type'::text, 'group_member'::text, 'shared_power'::text, 'no_dispositive_power'::text, 'ownership_disclaimed'::text, 'derivative_position'::text, 'class_unmapped'::text, 'percent_above_50'::text, 'exit_filing'::text, 'cusip_invalid'::text, 'no_us_listing'::text, 'ambiguous_listing'::text, 't1_closing'::text, 't2_agreement'::text, 't3_indication'::text, 't4_directed'::text, 'instrument'::text, 'member_filed'::text, 'multi_cik'::text, 'exhibit_skipped'::text, 'commercial_only'::text, 'co_investor_only'::text, 'no_template'::text, 'too_large'::text, 's2_name_mismatch'::text, 'name_unusable'::text, 'copy_rule'::text, 'person_name'::text, 'dates_invalid'::text, 'too_old'::text, 'existing_row'::text, 'possible_match'::text, 'tombstone'::text, 'open_proposal'::text, 'validator'::text, 'volume_cap'::text, 'breaker'::text, 'tier_off'::text, 'before_auto_since'::text, 'trial'::text, 'not_enabled'::text, 'fetch_failed'::text, 'update'::text, 'exit'::text, 'deleted_in_studio'::text, 'recheck_negative'::text]))),
    CONSTRAINT trillion_club_stake_findings_sha_check CHECK (((fact_sha IS NULL) OR (fact_sha ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT trillion_club_stake_findings_source_check CHECK ((source = ANY (ARRAY['sch13'::text, 'efts'::text]))),
    CONSTRAINT trillion_club_stake_findings_status_check CHECK ((status = ANY (ARRAY['new'::text, 'staged'::text, 'noted'::text, 'published'::text, 'kept'::text, 'withdrawn'::text, 'proposed'::text, 'publishing'::text, 'dismissed'::text, 'expired'::text, 'superseded'::text, 'closed'::text, 'reported'::text, 'skipped'::text, 'error'::text]))),
    CONSTRAINT trillion_club_stake_findings_text_caps CHECK ((((char_length(form) >= 1) AND (char_length(form) <= 40)) AND ((char_length(document) >= 1) AND (char_length(document) <= 255)) AND (source_url ~ '^https://'::text) AND (char_length(source_url) <= 500) AND ((last_error IS NULL) OR (char_length(last_error) <= 2000)))),
    CONSTRAINT trillion_club_stake_findings_tier_check CHECK ((tier = ANY (ARRAY['13dg'::text, 'sec_closing'::text, 'sec_agreement'::text, 'ioi'::text, 'directed_issuance'::text, 'instrument'::text, 'update'::text, 'other'::text])))
);


--
-- Name: TABLE trillion_club_stake_findings; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.trillion_club_stake_findings IS 'Trillion Club stake finder (migration 205): one row per (member, SEC accession) — the exactly-once claim on a filing (UNIQUE), its classification (tier, outcome auto | proposal | heads_up | skipped, reason), the verified evidence and the proposed stake row, and the Telegram review state (message, owner decision). A terminal finding is never classified again; a withdrawn, dismissed or expired one is a tombstone for its pair. stake_id is ON DELETE SET NULL and no CHECK requires it, so a Studio delete of a stake always succeeds. Written only by the stake finder (app/services/trillion_club/stake_*.py); service_role only.';


--
-- Name: COLUMN trillion_club_stake_findings.reason; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.reason IS 'Why it got its outcome — a stake_contracts.REASONS code (closed set, CHECK); the digest text for each code lives there too.';


--
-- Name: COLUMN trillion_club_stake_findings.proposed_row; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.proposed_row IS 'The pre-filled trillion_club_stakes row (a JSON object of its columns) for an auto or proposal outcome. A heads-up or skipped finding holds only underscore-prefixed digest keys (_investee, _detail, _t3, _old) so its digest line survives a failed send — and an exit filing (the member reporting 5% or less) its event date (_event), against which an older filing of the pair is refused; those are never read as a stake row. At most 16 KiB.';


--
-- Name: COLUMN trillion_club_stake_findings.verified_spans; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.verified_spans IS 'The filing sentences the facts were read from, each verified against the full document text — a JSON array of at most 100 entries and 64 KiB.';


--
-- Name: COLUMN trillion_club_stake_findings.fact_sha; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.fact_sha IS 'sha256 hex of the proposed facts. The Publish tap''s compare-and-swap fences on it and on the message id. The facts of an open proposal (proposed / publishing) never change in place (stake_store refuses the write), so a Publish publishes exactly the row its message showed.';


--
-- Name: COLUMN trillion_club_stake_findings.stake_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.stake_id IS 'The stake row this finding wrote or updated. ON DELETE SET NULL: a Studio delete always succeeds, and the next reconcile records the pair as withdrawn (deleted_in_studio).';


--
-- Name: COLUMN trillion_club_stake_findings.status; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.status IS 'auto: new → staged → noted → published (→ kept | withdrawn | closed); proposal: new → proposed → publishing → published (→ withdrawn), or → dismissed | expired; heads-up: new → reported; also skipped, superseded and error (read again once per ET day while attempts < 3, then a fetch_failed heads-up). Terminal statuses are stake_contracts.TERMINAL_STATUSES. Every change is a compare-and-swap on the observed status.';


--
-- Name: COLUMN trillion_club_stake_findings.telegram_message_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.telegram_message_id IS 'The owner''s Telegram message carrying this finding''s buttons (a note or a proposal). Taps that change a row are fenced on it.';


--
-- Name: COLUMN trillion_club_stake_findings.published_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.published_at IS 'When this finding''s row went live: stamped on every move to published (the auto flip, a reconcile catch-up, the owner''s Publish of a proposal or an update) and never cleared. The auto-publish volume caps (3 a day ET, 10 in 7 days) count auto rows by it — plus every auto finding still new / staged / noted — never by created_at. NULL until then.';


--
-- Name: COLUMN trillion_club_stake_findings.owner_decision; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.owner_decision IS 'kept | withdrawn | published | dismissed | deleted_in_studio, with decided_at (both or neither, CHECK). The auto-publish breaker counts withdrawn decisions by decided_at.';


--
-- Name: COLUMN trillion_club_stake_findings.attempts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stake_findings.attempts IS 'Processing attempts. An error finding is read again at most once per ET day while attempts < 3 (stake_contracts.MAX_ATTEMPTS), then becomes a fetch_failed heads-up (a digest line with its EDGAR link).';


--
-- Name: trillion_club_stakes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.trillion_club_stakes (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    company_slug text NOT NULL,
    kind text NOT NULL,
    investee_name text NOT NULL,
    investee_cusip text,
    investee_us_symbol text,
    local_listing text,
    ownership_pct double precision,
    ownership_basis text,
    disclosed_value_usd double precision,
    value_basis text,
    as_of date NOT NULL,
    source_title text NOT NULL,
    source_url text NOT NULL,
    source_confidence text DEFAULT 'primary'::text NOT NULL,
    material boolean DEFAULT false NOT NULL,
    tied_to_deal boolean DEFAULT false NOT NULL,
    listed_since date,
    background text,
    verified_on date NOT NULL,
    published boolean DEFAULT false NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    origin text DEFAULT 'seed'::text NOT NULL,
    owner_kept_at timestamp with time zone,
    withdrawn_at timestamp with time zone,
    investee_cik text,
    finding_id uuid,
    CONSTRAINT trillion_club_commitment_basis CHECK (((kind <> 'commitment'::text) OR (value_basis IS NULL) OR (value_basis = 'committed_up_to'::text))),
    CONSTRAINT trillion_club_secondary_never_published CHECK ((NOT (published AND (source_confidence = 'secondary'::text)))),
    CONSTRAINT trillion_club_stake_auto_scope CHECK (((origin <> 'auto'::text) OR (owner_kept_at IS NOT NULL) OR ((NOT material) AND (kind = ANY (ARRAY['on_13f_note'::text, 'us_listed_off_13f'::text])) AND (disclosed_value_usd IS NULL) AND (value_basis IS NULL)))),
    CONSTRAINT trillion_club_stake_finding_iff_machine CHECK (((finding_id IS NOT NULL) = (origin = ANY (ARRAY['auto'::text, 'proposal'::text])))),
    CONSTRAINT trillion_club_stake_kept_only_auto CHECK (((owner_kept_at IS NULL) OR (origin = 'auto'::text))),
    CONSTRAINT trillion_club_stake_machine_shape CHECK (((origin <> ALL (ARRAY['auto'::text, 'proposal'::text])) OR ((background IS NULL) AND (NOT tied_to_deal) AND (source_confidence = 'primary'::text) AND (source_url ~ '^https://www\.sec\.gov/Archives/edgar/data/'::text)))),
    CONSTRAINT trillion_club_stake_value_has_basis CHECK (((disclosed_value_usd IS NULL) OR (value_basis IS NOT NULL))),
    CONSTRAINT trillion_club_stake_withdrawn_never_published CHECK ((NOT (published AND (withdrawn_at IS NOT NULL)))),
    CONSTRAINT trillion_club_stakes_background_check CHECK (((background IS NULL) OR (char_length(background) <= 90))),
    CONSTRAINT trillion_club_stakes_disclosed_value_usd_check CHECK (((disclosed_value_usd IS NULL) OR (disclosed_value_usd > (0)::double precision))),
    CONSTRAINT trillion_club_stakes_investee_cik_check CHECK (((investee_cik ~ '^[0-9]{10}$'::text) AND (investee_cik <> '0000000000'::text))),
    CONSTRAINT trillion_club_stakes_investee_cusip_check CHECK (((investee_cusip IS NULL) OR (investee_cusip ~ '^[0-9A-Z]{9}$'::text))),
    CONSTRAINT trillion_club_stakes_investee_name_check CHECK (((char_length(investee_name) >= 1) AND (char_length(investee_name) <= 60))),
    CONSTRAINT trillion_club_stakes_kind_check CHECK ((kind = ANY (ARRAY['private'::text, 'non_us_listed'::text, 'us_listed_off_13f'::text, 'commitment'::text, 'on_13f_note'::text]))),
    CONSTRAINT trillion_club_stakes_origin_check CHECK ((origin = ANY (ARRAY['seed'::text, 'auto'::text, 'proposal'::text]))),
    CONSTRAINT trillion_club_stakes_ownership_pct_check CHECK (((ownership_pct IS NULL) OR ((ownership_pct > (0)::double precision) AND (ownership_pct <= (100)::double precision)))),
    CONSTRAINT trillion_club_stakes_source_confidence_check CHECK ((source_confidence = ANY (ARRAY['primary'::text, 'secondary'::text]))),
    CONSTRAINT trillion_club_stakes_source_title_check CHECK (((char_length(source_title) >= 1) AND (char_length(source_title) <= 120))),
    CONSTRAINT trillion_club_stakes_source_url_check CHECK ((source_url ~ '^https://'::text)),
    CONSTRAINT trillion_club_stakes_value_basis_check CHECK (((value_basis IS NULL) OR (value_basis = ANY (ARRAY['carrying_value'::text, 'fair_value'::text, 'invested'::text, 'committed_up_to'::text]))))
);


--
-- Name: TABLE trillion_club_stakes; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.trillion_club_stakes IS 'Trillion-Dollar Club Bets: stakes outside the 13F (private, non-US, warrants, commitments), hand-kept, or found automatically from SEC filings (migration 205: origin seed | auto | proposal), each with a primary source, as-of date and verified_on. Secondary rows never published; a withdrawn row (withdrawn_at) never again.';


--
-- Name: COLUMN trillion_club_stakes.origin; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stakes.origin IS 'seed = hand-kept (written by scripts/seed_trillion_club.py; every pre-205 row); auto = published by the stake finder with no owner tap (a member''s own plain-share 13D/13G); proposal = built by the finder and published by the owner''s Publish tap. Migration 205.';


--
-- Name: COLUMN trillion_club_stakes.owner_kept_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stakes.owner_kept_at IS 'When the owner tapped Keep on an auto row''s note (auto rows only, CHECK). A kept row is no longer held to the phase-1 auto scope (it may be made material or carry a value); the machine-row rules still apply.';


--
-- Name: COLUMN trillion_club_stakes.withdrawn_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stakes.withdrawn_at IS 'When the owner tapped Withdraw, or the proposal was dismissed or expired: a tombstone. A withdrawn row is never published (CHECK) and the finder never adds the pair again.';


--
-- Name: COLUMN trillion_club_stakes.investee_cik; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stakes.investee_cik IS 'The investee''s SEC CIK (10 digits, never zero) when known — the first identity key the finder''s dedupe matches on, before the CUSIP-6 and the symbol.';


--
-- Name: COLUMN trillion_club_stakes.finding_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.trillion_club_stakes.finding_id IS 'The trillion_club_stake_findings row that wrote this stake: set exactly when origin is auto or proposal (CHECK). A soft pointer — the ledger''s stake_id FK is the enforced edge.';


--
-- Name: updates_insight_state; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.updates_insight_state (
    id bigint NOT NULL,
    scope text NOT NULL,
    watch_count integer DEFAULT 0 NOT NULL,
    last_inputset_id text,
    last_price_band text,
    last_trigger_reason text,
    last_skip_reason text,
    last_evaluated_at timestamp with time zone,
    last_generated_at timestamp with time zone,
    close_cycle timestamp with time zone,
    regen_day date,
    regen_count_today integer DEFAULT 0 NOT NULL,
    attempts_today integer DEFAULT 0 NOT NULL,
    last_failure_at timestamp with time zone,
    last_error text,
    claim_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT updates_insight_state_scope_check CHECK (((char_length(scope) >= 1) AND (char_length(scope) <= 32)))
);


--
-- Name: updates_insight_state_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.updates_insight_state_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: updates_insight_state_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.updates_insight_state_id_seq OWNED BY public.updates_insight_state.id;


--
-- Name: user_credits; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_credits (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    total integer DEFAULT 0 NOT NULL,
    used integer DEFAULT 0 NOT NULL,
    remaining integer GENERATED ALWAYS AS ((total - used)) STORED,
    resets_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    purchased_total integer DEFAULT 0 NOT NULL,
    purchased_used integer DEFAULT 0 NOT NULL,
    spendable integer GENERATED ALWAYS AS (((total - used) + (purchased_total - purchased_used))) STORED,
    tier_alloc integer DEFAULT 0 NOT NULL,
    paid_period_id bigint,
    CONSTRAINT user_credits_purchased_total_nonneg CHECK ((purchased_total >= 0)),
    CONSTRAINT user_credits_purchased_used_le_total CHECK ((purchased_used <= purchased_total)),
    CONSTRAINT user_credits_purchased_used_nonneg CHECK ((purchased_used >= 0)),
    CONSTRAINT user_credits_total_nonneg CHECK ((total >= 0)),
    CONSTRAINT user_credits_used_le_total CHECK ((used <= total)),
    CONSTRAINT user_credits_used_nonneg CHECK ((used >= 0))
);


--
-- Name: TABLE user_credits; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.user_credits IS 'Credit balances, TWO POOLS: granted (total/used, monthly, use-it-or-lose-it) and purchased (purchased_total/purchased_used, from consumable IAP, NEVER expires per App Store Guideline 3.1.1). `spendable` is the sum and the number the API serves. SERVICE-ROLE ONLY: every write goes through a SECURITY DEFINER RPC (e.g. spend_credits / refund_credits / ensure_credit_period / grant_tier_upgrade / revoke_tier_credits / revoke_paid_period / reinstate_paid_carry / add_purchased_credits / revoke_purchased_credits). Do not GRANT to anon or authenticated. `remaining` and `spendable` are generated columns. The ORDERING and pool-selection invariants (spend granted first, refund the recorded split) live in those functions; the non-negativity and used <= total invariants are CHECK constraints on this table (115/117/140), so a direct UPDATE that breaks them fails with 23514 and an RPC that would must handle it. See migrations 115, 117, 139, 140, 166, 198.';


--
-- Name: COLUMN user_credits.remaining; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.user_credits.remaining IS 'Auto-computed: total - used. Never set directly.';


--
-- Name: COLUMN user_credits.purchased_total; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.user_credits.purchased_total IS 'Lifetime credits in the NEVER-EXPIRING pool. NEVER reset by ensure_credit_period / grant_tier_upgrade / revoke_tier_credits / revoke_paid_period / reinstate_paid_carry: App Store Guideline 3.1.1 forbids purchased credits expiring. Writers: add_purchased_credits raises it for a consumable in-app purchase (117); grant_feedback_reward raises it for an issue report the owner confirmed, manual-only (199); scripts/seed_testflight_testers.py raises it for TestFlight accounts (a direct UPDATE, never concurrently with a reward grant); revoke_purchased_credits lowers it on an Apple REFUND (117, 139). Nothing else writes it. See migrations 117, 199.';


--
-- Name: COLUMN user_credits.purchased_used; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.user_credits.purchased_used IS 'Credits spent out of the purchased pool. spend_credits drains the GRANTED pool first and only overflows here, so this stays 0 until the monthly allocation is exhausted.';


--
-- Name: COLUMN user_credits.spendable; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.user_credits.spendable IS 'Auto-computed: (total - used) + (purchased_total - purchased_used). The real balance and the one the API returns. `remaining` deliberately still means the GRANTED half only, so pre-existing SQL readers keep their original semantics. Never set directly.';


--
-- Name: COLUMN user_credits.tier_alloc; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.user_credits.tier_alloc IS 'Allocation granted for the CURRENT period (paid: the plan allocation, excluding any carried credits; calendar: the Free, complimentary or Sandbox allocation). Written by ensure_credit_period and revoke_tier_credits. Read by ensure_credit_period''s calendar branch to top up a raised tier mid-month, and by 196''s backfill. See migrations 139 and 196.';


--
-- Name: COLUMN user_credits.paid_period_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.user_credits.paid_period_id IS 'The subscription_credit_periods row the GRANTED pool belongs to. NULL = calendar mode: Free, complimentary or Sandbox allowance, reset on the ET 1st. Set only by ensure_credit_period (a new or reinstated paid period) and 196''s backfill; cleared on a lapse or a refund. resets_at is the paid period''s end while it is set. Migration 196.';


--
-- Name: user_investor_profile; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_investor_profile (
    user_id uuid NOT NULL,
    experience_level text DEFAULT 'learning'::text NOT NULL,
    explanation_style text DEFAULT 'balanced'::text NOT NULL,
    answer_depth text DEFAULT 'brief'::text NOT NULL,
    topics text[] DEFAULT '{}'::text[] NOT NULL,
    learning_goals text[] DEFAULT '{}'::text[] NOT NULL,
    follow_signals text[] DEFAULT '{}'::text[] NOT NULL,
    profile_version smallint DEFAULT 1 NOT NULL,
    consented_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    answered_fields text[] DEFAULT '{}'::text[] NOT NULL,
    CONSTRAINT user_investor_profile_answer_depth_check CHECK ((answer_depth = ANY (ARRAY['brief'::text, 'standard'::text, 'deep'::text]))),
    CONSTRAINT user_investor_profile_answered_fields_check CHECK ((answered_fields <@ ARRAY['experience_level'::text, 'explanation_style'::text, 'answer_depth'::text, 'topics'::text, 'learning_goals'::text, 'follow_signals'::text])),
    CONSTRAINT user_investor_profile_experience_level_check CHECK ((experience_level = ANY (ARRAY['new'::text, 'learning'::text, 'experienced'::text]))),
    CONSTRAINT user_investor_profile_explanation_style_check CHECK ((explanation_style = ANY (ARRAY['plain_language'::text, 'balanced'::text, 'technical'::text]))),
    CONSTRAINT user_investor_profile_follow_signals_check CHECK ((follow_signals <@ ARRAY['whales'::text, 'congress'::text, 'insiders'::text, 'earnings'::text])),
    CONSTRAINT user_investor_profile_learning_goals_check CHECK ((learning_goals <@ ARRAY['read_financials'::text, 'value_a_business'::text, 'understand_charts'::text, 'understand_macro'::text, 'follow_smart_money'::text])),
    CONSTRAINT user_investor_profile_topics_check CHECK ((topics <@ ARRAY['value'::text, 'growth'::text, 'dividends'::text, 'technology'::text, 'energy'::text, 'healthcare'::text, 'crypto'::text, 'etf_index'::text, 'macro'::text, 'small_cap'::text]))
);


--
-- Name: TABLE user_investor_profile; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.user_investor_profile IS 'How a reader prefers to LEARN (experience level, explanation style, answer depth, topics of interest). Content preferences only — deliberately no finances, risk tolerance, time horizon, tax situation or goals, so output stays impersonal. Closed enums only: the rendered block is injected UNFENCED into the chat system instruction, which is safe only while no user-authored text can reach it. Guest-writable, so user_id has NO FK and may be a synthetic per-install uuid5.';


--
-- Name: COLUMN user_investor_profile.answered_fields; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.user_investor_profile.answered_fields IS 'Which preference fields the reader has explicitly submitted. Distinguishes "chose the default value" from "never answered" — the two are identical in the value columns, which made a reader who picked both middle options read back as having stated nothing. Drives is_empty on the wire and the pre-selected chips in the Settings editor.';


--
-- Name: user_learn_progress; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_learn_progress (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    content_type text NOT NULL,
    item_key text NOT NULL,
    completed_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: user_learn_progress_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.user_learn_progress_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: user_learn_progress_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.user_learn_progress_id_seq OWNED BY public.user_learn_progress.id;


--
-- Name: user_memory_facts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_memory_facts (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    fact_key text NOT NULL,
    fact_value text NOT NULL,
    hit_count integer DEFAULT 1 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT user_memory_facts_fact_key_check CHECK ((fact_key = ANY (ARRAY['ticker_discussed'::text, 'question_theme'::text]))),
    CONSTRAINT user_memory_facts_fact_value_check CHECK (((char_length(fact_value) >= 1) AND (char_length(fact_value) <= 32))),
    CONSTRAINT user_memory_facts_hit_count_check CHECK ((hit_count > 0))
);


--
-- Name: TABLE user_memory_facts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.user_memory_facts IS 'What a reader has been asking about, across sessions — tickers discussed and question themes. Closed vocabulary only (validated ticker symbols; chat specialist keys), because the rendered block is injected UNFENCED into the chat system instruction and must contain no user-authored text. Derived deterministically from the router and the session, so recording costs no LLM call.';


--
-- Name: user_memory_facts_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.user_memory_facts_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: user_memory_facts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.user_memory_facts_id_seq OWNED BY public.user_memory_facts.id;


--
-- Name: user_settings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_settings (
    user_id uuid NOT NULL,
    preferences jsonb DEFAULT '{}'::jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id uuid NOT NULL,
    email text NOT NULL,
    display_name text,
    avatar_url text,
    tier public.user_tier DEFAULT 'free'::public.user_tier NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    password_changed_at timestamp with time zone,
    is_admin boolean DEFAULT false NOT NULL,
    comp_tier public.user_tier,
    sessions_revoked_at timestamp with time zone
);


--
-- Name: TABLE users; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.users IS 'Core user profiles. id = auth.users.id (direct link).';


--
-- Name: COLUMN users.tier; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.users.tier IS 'Effective tier the app gates FEATURES on. Written by iap_service.reconcile_user_tier as max(winning subscriptions tier, users.comp_tier); also set by scripts/seed_testflight_testers.py and scripts/set_comp_tier.py for complimentary accounts. Since migration 196 it never sizes a PRODUCTION paid credit allocation (that comes from the subscription''s paid period); ensure_credit_period reads it only for the calendar allowance of an account with no Production subscriptions row (hand-set testers, Sandbox / TestFlight subscribers).';


--
-- Name: COLUMN users.password_changed_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.users.password_changed_at IS 'When the account password was last changed. Any app JWT whose `iat` predates this is rejected, so a password reset invalidates sessions an attacker may hold. NULL = never changed since signup (no restriction).';


--
-- Name: COLUMN users.is_admin; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.users.is_admin IS 'Grants access to /api/v1/admin/*. Set manually — never by registration, signup trigger, or any application code path. Migration 113''s column-level REVOKE was inert while authenticated held table-level UPDATE; migration 163 revoked the TABLE, which is what actually makes this unwritable through PostgREST.';


--
-- Name: COLUMN users.comp_tier; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.users.comp_tier IS 'Complimentary tier FLOOR (App Review demo account, TestFlight testers). NULL = none. iap_service.reconcile_user_tier writes users.tier = max(winning subscription tier, comp_tier), so a sandbox purchase or its expiry can never demote the account below it. Migration 177.';


--
-- Name: COLUMN users.sessions_revoked_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.users.sessions_revoked_at IS 'Set by "Sign out of all devices" (POST /auth/sign-out-all). Every app token whose iat is before it (whole seconds) is refused, on refresh and on every route that reads this row — the same rule as password_changed_at (migration 105). Migration 214.';


--
-- Name: vector_search_stats; Type: VIEW; Schema: public; Owner: -
--

CREATE VIEW public.vector_search_stats WITH (security_invoker='true') AS
 SELECT 'book_chunks'::text AS table_name,
    count(*) AS total_vectors,
    count(*) FILTER (WHERE (book_chunks.embedding IS NOT NULL)) AS indexed_vectors,
    COALESCE(avg(book_chunks.token_count), (0)::numeric) AS avg_tokens,
    count(DISTINCT book_chunks.book_id) AS unique_sources
   FROM public.book_chunks
UNION ALL
 SELECT 'article_chunks'::text AS table_name,
    count(*) AS total_vectors,
    count(*) FILTER (WHERE (article_chunks.embedding IS NOT NULL)) AS indexed_vectors,
    COALESCE(avg(article_chunks.token_count), (0)::numeric) AS avg_tokens,
    count(DISTINCT article_chunks.article_id) AS unique_sources
   FROM public.article_chunks
UNION ALL
 SELECT 'company_filing_chunks'::text AS table_name,
    count(*) AS total_vectors,
    count(*) FILTER (WHERE (company_filing_chunks.embedding IS NOT NULL)) AS indexed_vectors,
    COALESCE(avg(company_filing_chunks.token_count), (0)::numeric) AS avg_tokens,
    count(DISTINCT company_filing_chunks.ticker) AS unique_sources
   FROM public.company_filing_chunks;


--
-- Name: VIEW vector_search_stats; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON VIEW public.vector_search_stats IS 'Operator dashboard over the three RAG chunk tables. security_invoker since migration 164 so it cannot read them with owner privileges; service_role only. Created by hand in the SQL editor originally — migration 164 is its first provenance.';


--
-- Name: watchlist_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.watchlist_items (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    ticker text NOT NULL,
    company_name text NOT NULL,
    logo_url text,
    added_at timestamp with time zone DEFAULT now() NOT NULL,
    shares numeric(20,4),
    market_value numeric(20,2),
    sector text,
    asset_type text DEFAULT 'Stock'::text,
    country text DEFAULT 'US'::text,
    industry text,
    market_cap numeric(24,2),
    beta numeric(10,4),
    CONSTRAINT watchlist_items_market_value_nonneg CHECK (((market_value IS NULL) OR (market_value >= (0)::numeric))),
    CONSTRAINT watchlist_items_shares_nonneg CHECK (((shares IS NULL) OR (shares >= (0)::numeric)))
);


--
-- Name: TABLE watchlist_items; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.watchlist_items IS 'User watchlist. Price data fetched live from FMP API.';


--
-- Name: COLUMN watchlist_items.user_id; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.watchlist_items.user_id IS 'A real public.users id, OR a per-INSTALL synthetic uuid from guest_user_id_for() for signed-out users. NO foreign key by design (migration 108) — the synthetic id has no users row. Account deletion therefore clears this table EXPLICITLY via _UNLINKED_USER_TABLES, not via a cascade.';


--
-- Name: COLUMN watchlist_items.shares; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.watchlist_items.shares IS 'Optional share count. When set, market_value is recomputed from FMP live price on read.';


--
-- Name: COLUMN watchlist_items.market_value; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.watchlist_items.market_value IS 'Optional dollar amount. Used as the holding value when shares is null, or as the cached value otherwise.';


--
-- Name: whale_alerts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whale_alerts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    title text NOT NULL,
    description text NOT NULL,
    ticker text,
    action_title text DEFAULT 'View Full Alert'::text NOT NULL,
    whale_id uuid,
    is_active boolean DEFAULT true NOT NULL,
    expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE whale_alerts; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.whale_alerts IS 'Whale activity alert banners for the Whales tab';


--
-- Name: whale_filing_snapshots; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whale_filing_snapshots (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    whale_id uuid NOT NULL,
    filing_period text NOT NULL,
    filing_date text NOT NULL,
    total_value numeric(24,2),
    holdings_data jsonb DEFAULT '[]'::jsonb NOT NULL,
    sector_data jsonb DEFAULT '[]'::jsonb NOT NULL,
    trade_group jsonb,
    behavior_summary jsonb,
    sentiment_text text,
    raw_hash text,
    processed_at timestamp with time zone DEFAULT now() NOT NULL,
    logo_cache jsonb DEFAULT '{}'::jsonb NOT NULL
);


--
-- Name: TABLE whale_filing_snapshots; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.whale_filing_snapshots IS 'Cached aggregated 13F/congressional data per whale per period';


--
-- Name: COLUMN whale_filing_snapshots.filing_period; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whale_filing_snapshots.filing_period IS 'e.g. "2025-Q4" (13F) or "2026-02" (congressional monthly)';


--
-- Name: COLUMN whale_filing_snapshots.holdings_data; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whale_filing_snapshots.holdings_data IS 'JSONB array: [{ticker, companyName, shares, value, allocation}]';


--
-- Name: COLUMN whale_filing_snapshots.trade_group; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whale_filing_snapshots.trade_group IS 'JSONB: {tradeCount, netAction, netAmount, summary, insights[], trades[]}';


--
-- Name: COLUMN whale_filing_snapshots.raw_hash; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whale_filing_snapshots.raw_hash IS 'SHA256 of raw FMP response for change detection';


--
-- Name: COLUMN whale_filing_snapshots.logo_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whale_filing_snapshots.logo_cache IS 'Cached {ticker: logo_url} from FMP company profiles';


--
-- Name: whale_follows; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whale_follows (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id uuid NOT NULL,
    whale_id uuid NOT NULL,
    followed_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: whale_holdings; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whale_holdings (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    whale_id uuid NOT NULL,
    ticker text NOT NULL,
    company_name text NOT NULL,
    logo_url text,
    allocation numeric(7,4) NOT NULL,
    change_percent numeric(9,4),
    CONSTRAINT whale_holdings_allocation_range CHECK (((allocation >= (0)::numeric) AND (allocation <= (100)::numeric)))
);


--
-- Name: whale_profile_cache; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whale_profile_cache (
    whale_id uuid NOT NULL,
    profile_json jsonb NOT NULL,
    cached_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: TABLE whale_profile_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.whale_profile_cache IS 'Cache-aside for assembled WhaleProfileResponse JSON. 24h TTL.';


--
-- Name: whale_sector_allocations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whale_sector_allocations (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    whale_id uuid NOT NULL,
    sector text NOT NULL,
    allocation numeric(7,4) NOT NULL,
    CONSTRAINT whale_sector_allocations_allocation_range CHECK (((allocation >= (0)::numeric) AND (allocation <= (100)::numeric)))
);


--
-- Name: whale_trade_groups; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whale_trade_groups (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    whale_id uuid NOT NULL,
    date text NOT NULL,
    trade_count integer NOT NULL,
    net_action text NOT NULL,
    net_amount numeric(24,2) NOT NULL,
    summary text,
    insights jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT whale_trade_groups_net_amount_nonneg CHECK ((net_amount >= (0)::numeric))
);


--
-- Name: COLUMN whale_trade_groups.insights; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whale_trade_groups.insights IS 'JSONB array of insight strings';


--
-- Name: whale_trades; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whale_trades (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    whale_id uuid NOT NULL,
    trade_group_id uuid,
    ticker text NOT NULL,
    company_name text NOT NULL,
    action public.trade_action NOT NULL,
    trade_type public.trade_type NOT NULL,
    amount numeric(24,2) NOT NULL,
    previous_allocation numeric(7,4),
    new_allocation numeric(7,4),
    date text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    amount_range text,
    disclosure_date text,
    CONSTRAINT whale_trades_amount_nonneg CHECK ((amount >= (0)::numeric))
);


--
-- Name: whales; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.whales (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    name text NOT NULL,
    title text,
    description text,
    avatar_url text,
    category public.whale_category DEFAULT 'investors'::public.whale_category NOT NULL,
    risk_profile public.whale_risk_profile,
    portfolio_value numeric(24,2),
    ytd_return numeric(9,4),
    followers_count integer DEFAULT 0 NOT NULL,
    behavior_summary jsonb,
    sentiment_summary text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    cik text,
    data_source text DEFAULT 'manual'::text NOT NULL,
    fmp_name text,
    last_hydrated_at timestamp with time zone,
    associated_ticker text,
    return_source text DEFAULT ''::text,
    return_label text DEFAULT ''::text,
    firm_name text,
    return_window_years integer,
    return_status text DEFAULT ''::text NOT NULL,
    lifecycle_status text DEFAULT ''::text NOT NULL,
    lifecycle_note text,
    last_filing_period text,
    last_activity_date text,
    CONSTRAINT whales_followers_count_nonneg CHECK ((followers_count >= 0)),
    CONSTRAINT whales_portfolio_value_nonneg CHECK (((portfolio_value IS NULL) OR (portfolio_value >= (0)::numeric)))
);


--
-- Name: TABLE whales; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON TABLE public.whales IS 'Notable investors, institutions, and politicians tracked for trades';


--
-- Name: COLUMN whales.behavior_summary; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.behavior_summary IS 'JSONB: {action, primaryFocus, secondaryAction, secondaryFocus}';


--
-- Name: COLUMN whales.cik; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.cik IS 'SEC Central Index Key for 13F institutional filers';


--
-- Name: COLUMN whales.data_source; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.data_source IS 'Routing: 13f | congressional_house | congressional_senate | manual';


--
-- Name: COLUMN whales.fmp_name; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.fmp_name IS 'Exact name for FMP congressional trade lookups';


--
-- Name: COLUMN whales.last_hydrated_at; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.last_hydrated_at IS 'Timestamp of last successful hydration run';


--
-- Name: COLUMN whales.firm_name; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.firm_name IS 'Firm a person-fronted whale runs (e.g. "Bridgewater Associates" for Ray Dalio). NULL for institutions/politicians.';


--
-- Name: COLUMN whales.return_window_years; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.return_window_years IS 'Calendar years compounded into ytd_return. NULL means the figure is not a multi-year CAGR — the client then omits the "· N-yr" suffix rather than implying a window it does not know. See migration 127.';


--
-- Name: COLUMN whales.return_status; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.return_status IS 'ok | insufficient_history | unavailable. Drives whether the Whale Profile draws a percent or an em-dash. Empty string = a row written before migration 127; the serve path treats that as "trust the legacy value" so nothing blanks during rollout. insufficient_history and unavailable are deliberately distinct: only the former is a judgement about the whale, and only the former may clear a stored ytd_return — an upstream fetch failure must never blank good data. See migration 127.';


--
-- Name: COLUMN whales.lifecycle_status; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.lifecycle_status IS 'CURATED, from whale_registry.json: '''' (= active, the default) or ''inactive''. Never inferred — a fund closing or a member retiring is not visible in filing data. When not active, lifecycle_note is required and explains why.';


--
-- Name: COLUMN whales.lifecycle_note; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.lifecycle_note IS 'CURATED prose shown verbatim to the user, e.g. "Scion Asset Management deregistered as an investment adviser in 2025 and no longer files 13F." Overrides the derived label on the profile: a real reason beats an inferred one.';


--
-- Name: COLUMN whales.last_filing_period; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.last_filing_period IS 'DERIVED: newest 13F quarter held for this whale, as YYYY-Qn. NULL for congressional filers, whose snapshots key on a wall-clock month (YYYY-MM) and who never file a 13F. Compared against latest_filed_13f_quarter() to count MISSED QUARTERS.';


--
-- Name: COLUMN whales.last_activity_date; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.whales.last_activity_date IS 'DERIVED: MAX(whale_trade_groups.date) — the newest 13F filing date or congressional disclosure date. The one activity field whose meaning is consistent across both sources. Deliberately NOT last_hydrated_at: the congressional path re-stamps that every month at the snapshot period rollover even when zero trades were disclosed.';


--
-- Name: messages; Type: TABLE; Schema: realtime; Owner: -
--

CREATE TABLE realtime.messages (
    topic text NOT NULL,
    extension text NOT NULL,
    payload jsonb,
    event text,
    private boolean DEFAULT false,
    updated_at timestamp without time zone DEFAULT timezone('utc'::text, clock_timestamp()) NOT NULL,
    inserted_at timestamp without time zone DEFAULT timezone('utc'::text, clock_timestamp()) NOT NULL,
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    binary_payload bytea,
    skip_broadcast boolean DEFAULT false NOT NULL,
    expires_at timestamp without time zone
)
PARTITION BY RANGE (inserted_at);


--
-- Name: schema_migrations; Type: TABLE; Schema: realtime; Owner: -
--

CREATE TABLE realtime.schema_migrations (
    version bigint NOT NULL,
    inserted_at timestamp(0) without time zone
);


--
-- Name: subscription; Type: TABLE; Schema: realtime; Owner: -
--

CREATE TABLE realtime.subscription (
    id bigint NOT NULL,
    subscription_id uuid NOT NULL,
    entity regclass NOT NULL,
    filters realtime.user_defined_filter[] DEFAULT '{}'::realtime.user_defined_filter[] NOT NULL,
    claims jsonb NOT NULL,
    claims_role regrole GENERATED ALWAYS AS (realtime.to_regrole((claims ->> 'role'::text))) STORED NOT NULL,
    created_at timestamp without time zone DEFAULT timezone('utc'::text, now()) NOT NULL,
    action_filter text DEFAULT '*'::text,
    selected_columns text[],
    CONSTRAINT subscription_action_filter_check CHECK ((action_filter = ANY (ARRAY['*'::text, 'INSERT'::text, 'UPDATE'::text, 'DELETE'::text])))
);


--
-- Name: subscription_id_seq; Type: SEQUENCE; Schema: realtime; Owner: -
--

ALTER TABLE realtime.subscription ALTER COLUMN id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME realtime.subscription_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: bucket_lifecycle_states; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.bucket_lifecycle_states (
    bucket_id text NOT NULL,
    generation uuid,
    next_run_at timestamp with time zone,
    claim_id uuid,
    claim_until timestamp with time zone,
    continuation jsonb,
    last_started_at timestamp with time zone,
    last_completed_at timestamp with time zone,
    last_success_at timestamp with time zone,
    last_result jsonb,
    failure_count integer DEFAULT 0 NOT NULL,
    last_error jsonb,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT bucket_lifecycle_continuation_object_check CHECK (((continuation IS NULL) OR (jsonb_typeof(continuation) = 'object'::text))),
    CONSTRAINT bucket_lifecycle_failure_count_check CHECK ((failure_count >= 0)),
    CONSTRAINT bucket_lifecycle_last_result_object_check CHECK (((last_result IS NULL) OR (jsonb_typeof(last_result) = 'object'::text))),
    CONSTRAINT bucket_lifecycle_recovery_due_check CHECK (((next_run_at IS NOT NULL) OR (NOT jsonb_path_exists(COALESCE(continuation, '{}'::jsonb), '$."batch"."inFlight"'::jsonpath))))
);


--
-- Name: buckets; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.buckets (
    id text NOT NULL,
    name text NOT NULL,
    owner uuid,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    public boolean DEFAULT false,
    avif_autodetection boolean DEFAULT false,
    file_size_limit bigint,
    allowed_mime_types text[],
    owner_id text,
    type storage.buckettype DEFAULT 'STANDARD'::storage.buckettype NOT NULL,
    versioning_status text DEFAULT 'DISABLED'::text NOT NULL,
    lifecycle_configuration jsonb,
    lifecycle_configuration_generation uuid,
    CONSTRAINT buckets_lifecycle_configuration_pair_check CHECK (((lifecycle_configuration IS NULL) = (lifecycle_configuration_generation IS NULL))),
    CONSTRAINT buckets_lifecycle_configuration_shape_check CHECK (((lifecycle_configuration IS NULL) OR ((jsonb_typeof(lifecycle_configuration) = 'object'::text) AND (lifecycle_configuration ? 'rules'::text) AND
CASE
    WHEN (jsonb_typeof((lifecycle_configuration -> 'rules'::text)) = 'array'::text) THEN ((jsonb_array_length((lifecycle_configuration -> 'rules'::text)) >= 1) AND (jsonb_array_length((lifecycle_configuration -> 'rules'::text)) <= 1000))
    ELSE false
END))),
    CONSTRAINT buckets_lifecycle_configuration_standard_only_check CHECK (((type = 'STANDARD'::storage.buckettype) OR ((lifecycle_configuration IS NULL) AND (lifecycle_configuration_generation IS NULL)))),
    CONSTRAINT buckets_versioning_standard_only_check CHECK (((type = 'STANDARD'::storage.buckettype) OR (versioning_status = 'DISABLED'::text))),
    CONSTRAINT buckets_versioning_status_check CHECK ((versioning_status = ANY (ARRAY['DISABLED'::text, 'ENABLED'::text, 'SUSPENDED'::text])))
);


--
-- Name: COLUMN buckets.owner; Type: COMMENT; Schema: storage; Owner: -
--

COMMENT ON COLUMN storage.buckets.owner IS 'Field is deprecated, use owner_id instead';


--
-- Name: buckets_analytics; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.buckets_analytics (
    name text NOT NULL,
    type storage.buckettype DEFAULT 'ANALYTICS'::storage.buckettype NOT NULL,
    format text DEFAULT 'ICEBERG'::text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    deleted_at timestamp with time zone
);


--
-- Name: buckets_vectors; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.buckets_vectors (
    id text NOT NULL,
    type storage.buckettype DEFAULT 'VECTOR'::storage.buckettype NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: lifecycle_abandoned_artifacts; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.lifecycle_abandoned_artifacts (
    bucket_id text NOT NULL,
    key text NOT NULL,
    name text NOT NULL,
    version text,
    attempted_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: migrations; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.migrations (
    id integer NOT NULL,
    name character varying(100) NOT NULL,
    hash character varying(40) NOT NULL,
    executed_at timestamp without time zone DEFAULT CURRENT_TIMESTAMP
);


--
-- Name: objects; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.objects (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    bucket_id text,
    name text,
    owner uuid,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    last_accessed_at timestamp with time zone DEFAULT now(),
    metadata jsonb,
    path_tokens text[] GENERATED ALWAYS AS (string_to_array(name, '/'::text)) STORED,
    version text,
    owner_id text,
    user_metadata jsonb,
    archived_at timestamp with time zone,
    is_delete_marker boolean DEFAULT false NOT NULL,
    is_versioned boolean DEFAULT false NOT NULL
);


--
-- Name: COLUMN objects.owner; Type: COMMENT; Schema: storage; Owner: -
--

COMMENT ON COLUMN storage.objects.owner IS 'Field is deprecated, use owner_id instead';


--
-- Name: s3_multipart_uploads; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.s3_multipart_uploads (
    id text NOT NULL,
    in_progress_size bigint DEFAULT 0 NOT NULL,
    upload_signature text NOT NULL,
    bucket_id text NOT NULL,
    key text NOT NULL COLLATE pg_catalog."C",
    version text NOT NULL,
    owner_id text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    user_metadata jsonb,
    metadata jsonb
);


--
-- Name: s3_multipart_uploads_parts; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.s3_multipart_uploads_parts (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    upload_id text NOT NULL,
    size bigint DEFAULT 0 NOT NULL,
    part_number integer NOT NULL,
    bucket_id text NOT NULL,
    key text NOT NULL COLLATE pg_catalog."C",
    etag text NOT NULL,
    owner_id text,
    version text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: vector_indexes; Type: TABLE; Schema: storage; Owner: -
--

CREATE TABLE storage.vector_indexes (
    id text DEFAULT gen_random_uuid() NOT NULL,
    name text NOT NULL COLLATE pg_catalog."C",
    bucket_id text NOT NULL,
    data_type text NOT NULL,
    dimension integer NOT NULL,
    distance_metric text NOT NULL,
    metadata_configuration jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: schema_migrations; Type: TABLE; Schema: supabase_migrations; Owner: -
--

CREATE TABLE supabase_migrations.schema_migrations (
    version text NOT NULL,
    statements text[],
    name text
);


--
-- Name: refresh_tokens id; Type: DEFAULT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.refresh_tokens ALTER COLUMN id SET DEFAULT nextval('auth.refresh_tokens_id_seq'::regclass);


--
-- Name: ai_insight_cache id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_insight_cache ALTER COLUMN id SET DEFAULT nextval('public.ai_insight_cache_id_seq'::regclass);


--
-- Name: analytics_events id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.analytics_events ALTER COLUMN id SET DEFAULT nextval('public.analytics_events_id_seq'::regclass);


--
-- Name: competitor_intel_audit id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.competitor_intel_audit ALTER COLUMN id SET DEFAULT nextval('public.competitor_intel_audit_id_seq'::regclass);


--
-- Name: credit_purchases id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.credit_purchases ALTER COLUMN id SET DEFAULT nextval('public.credit_purchases_id_seq'::regclass);


--
-- Name: credit_transactions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.credit_transactions ALTER COLUMN id SET DEFAULT nextval('public.credit_transactions_id_seq'::regclass);


--
-- Name: dcf_fair_value_history id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dcf_fair_value_history ALTER COLUMN id SET DEFAULT nextval('public.dcf_fair_value_history_id_seq'::regclass);


--
-- Name: device_tokens id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_tokens ALTER COLUMN id SET DEFAULT nextval('public.device_tokens_id_seq'::regclass);


--
-- Name: geopolitical_macro_audit id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geopolitical_macro_audit ALTER COLUMN id SET DEFAULT nextval('public.geopolitical_macro_audit_id_seq'::regclass);


--
-- Name: industry_dossier id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.industry_dossier ALTER COLUMN id SET DEFAULT nextval('public.industry_dossier_id_seq'::regclass);


--
-- Name: industry_moat_benchmarks id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.industry_moat_benchmarks ALTER COLUMN id SET DEFAULT nextval('public.industry_moat_benchmarks_id_seq'::regclass);


--
-- Name: industry_override_audit id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.industry_override_audit ALTER COLUMN id SET DEFAULT nextval('public.industry_override_audit_id_seq'::regclass);


--
-- Name: ip_intel_audit id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ip_intel_audit ALTER COLUMN id SET DEFAULT nextval('public.ip_intel_audit_id_seq'::regclass);


--
-- Name: moat_intel_audit id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.moat_intel_audit ALTER COLUMN id SET DEFAULT nextval('public.moat_intel_audit_id_seq'::regclass);


--
-- Name: portfolio_digest_attempts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_attempts ALTER COLUMN id SET DEFAULT nextval('public.portfolio_digest_attempts_id_seq'::regclass);


--
-- Name: portfolio_digest_cache id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_cache ALTER COLUMN id SET DEFAULT nextval('public.portfolio_digest_cache_id_seq'::regclass);


--
-- Name: price_catalyst_audit id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.price_catalyst_audit ALTER COLUMN id SET DEFAULT nextval('public.price_catalyst_audit_id_seq'::regclass);


--
-- Name: signals_cache id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.signals_cache ALTER COLUMN id SET DEFAULT nextval('public.signals_cache_id_seq'::regclass);


--
-- Name: subscription_credit_periods id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_credit_periods ALTER COLUMN id SET DEFAULT nextval('public.subscription_credit_periods_id_seq'::regclass);


--
-- Name: subscription_transactions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_transactions ALTER COLUMN id SET DEFAULT nextval('public.subscription_transactions_id_seq'::regclass);


--
-- Name: terms_acceptances id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.terms_acceptances ALTER COLUMN id SET DEFAULT nextval('public.terms_acceptances_id_seq'::regclass);


--
-- Name: theme_rotation_decisions id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.theme_rotation_decisions ALTER COLUMN id SET DEFAULT nextval('public.theme_rotation_decisions_id_seq'::regclass);


--
-- Name: updates_insight_state id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.updates_insight_state ALTER COLUMN id SET DEFAULT nextval('public.updates_insight_state_id_seq'::regclass);


--
-- Name: user_learn_progress id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_learn_progress ALTER COLUMN id SET DEFAULT nextval('public.user_learn_progress_id_seq'::regclass);


--
-- Name: user_memory_facts id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_memory_facts ALTER COLUMN id SET DEFAULT nextval('public.user_memory_facts_id_seq'::regclass);


--
-- Name: mfa_amr_claims amr_id_pk; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_amr_claims
    ADD CONSTRAINT amr_id_pk PRIMARY KEY (id);


--
-- Name: audit_log_entries audit_log_entries_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.audit_log_entries
    ADD CONSTRAINT audit_log_entries_pkey PRIMARY KEY (id);


--
-- Name: custom_oauth_providers custom_oauth_providers_identifier_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.custom_oauth_providers
    ADD CONSTRAINT custom_oauth_providers_identifier_key UNIQUE (identifier);


--
-- Name: custom_oauth_providers custom_oauth_providers_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.custom_oauth_providers
    ADD CONSTRAINT custom_oauth_providers_pkey PRIMARY KEY (id);


--
-- Name: flow_state flow_state_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.flow_state
    ADD CONSTRAINT flow_state_pkey PRIMARY KEY (id);


--
-- Name: identities identities_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.identities
    ADD CONSTRAINT identities_pkey PRIMARY KEY (id);


--
-- Name: identities identities_provider_id_provider_unique; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.identities
    ADD CONSTRAINT identities_provider_id_provider_unique UNIQUE (provider_id, provider);


--
-- Name: instances instances_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.instances
    ADD CONSTRAINT instances_pkey PRIMARY KEY (id);


--
-- Name: mfa_amr_claims mfa_amr_claims_session_id_authentication_method_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_amr_claims
    ADD CONSTRAINT mfa_amr_claims_session_id_authentication_method_pkey UNIQUE (session_id, authentication_method);


--
-- Name: mfa_challenges mfa_challenges_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_challenges
    ADD CONSTRAINT mfa_challenges_pkey PRIMARY KEY (id);


--
-- Name: mfa_factors mfa_factors_last_challenged_at_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_factors
    ADD CONSTRAINT mfa_factors_last_challenged_at_key UNIQUE (last_challenged_at);


--
-- Name: mfa_factors mfa_factors_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_factors
    ADD CONSTRAINT mfa_factors_pkey PRIMARY KEY (id);


--
-- Name: mfa_recovery_code_sets mfa_recovery_code_sets_mfa_factor_id_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_recovery_code_sets
    ADD CONSTRAINT mfa_recovery_code_sets_mfa_factor_id_key UNIQUE (mfa_factor_id);


--
-- Name: mfa_recovery_code_sets mfa_recovery_code_sets_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_recovery_code_sets
    ADD CONSTRAINT mfa_recovery_code_sets_pkey PRIMARY KEY (id);


--
-- Name: mfa_recovery_code_sets mfa_recovery_code_sets_user_id_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_recovery_code_sets
    ADD CONSTRAINT mfa_recovery_code_sets_user_id_key UNIQUE (user_id);


--
-- Name: mfa_recovery_codes mfa_recovery_codes_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_recovery_codes
    ADD CONSTRAINT mfa_recovery_codes_pkey PRIMARY KEY (id);


--
-- Name: oauth_authorizations oauth_authorizations_authorization_code_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_authorizations
    ADD CONSTRAINT oauth_authorizations_authorization_code_key UNIQUE (authorization_code);


--
-- Name: oauth_authorizations oauth_authorizations_authorization_id_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_authorizations
    ADD CONSTRAINT oauth_authorizations_authorization_id_key UNIQUE (authorization_id);


--
-- Name: oauth_authorizations oauth_authorizations_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_authorizations
    ADD CONSTRAINT oauth_authorizations_pkey PRIMARY KEY (id);


--
-- Name: oauth_client_states oauth_client_states_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_client_states
    ADD CONSTRAINT oauth_client_states_pkey PRIMARY KEY (id);


--
-- Name: oauth_clients oauth_clients_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_clients
    ADD CONSTRAINT oauth_clients_pkey PRIMARY KEY (id);


--
-- Name: oauth_consents oauth_consents_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_consents
    ADD CONSTRAINT oauth_consents_pkey PRIMARY KEY (id);


--
-- Name: oauth_consents oauth_consents_user_client_unique; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_consents
    ADD CONSTRAINT oauth_consents_user_client_unique UNIQUE (user_id, client_id);


--
-- Name: one_time_tokens one_time_tokens_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.one_time_tokens
    ADD CONSTRAINT one_time_tokens_pkey PRIMARY KEY (id);


--
-- Name: refresh_tokens refresh_tokens_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.refresh_tokens
    ADD CONSTRAINT refresh_tokens_pkey PRIMARY KEY (id);


--
-- Name: refresh_tokens refresh_tokens_token_unique; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.refresh_tokens
    ADD CONSTRAINT refresh_tokens_token_unique UNIQUE (token);


--
-- Name: saml_providers saml_providers_entity_id_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.saml_providers
    ADD CONSTRAINT saml_providers_entity_id_key UNIQUE (entity_id);


--
-- Name: saml_providers saml_providers_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.saml_providers
    ADD CONSTRAINT saml_providers_pkey PRIMARY KEY (id);


--
-- Name: saml_relay_states saml_relay_states_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.saml_relay_states
    ADD CONSTRAINT saml_relay_states_pkey PRIMARY KEY (id);


--
-- Name: schema_migrations schema_migrations_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);


--
-- Name: scim_tokens scim_tokens_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.scim_tokens
    ADD CONSTRAINT scim_tokens_pkey PRIMARY KEY (id);


--
-- Name: scim_users scim_users_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.scim_users
    ADD CONSTRAINT scim_users_pkey PRIMARY KEY (id);


--
-- Name: sessions sessions_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.sessions
    ADD CONSTRAINT sessions_pkey PRIMARY KEY (id);


--
-- Name: sso_domains sso_domains_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.sso_domains
    ADD CONSTRAINT sso_domains_pkey PRIMARY KEY (id);


--
-- Name: sso_providers sso_providers_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.sso_providers
    ADD CONSTRAINT sso_providers_pkey PRIMARY KEY (id);


--
-- Name: users users_phone_key; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.users
    ADD CONSTRAINT users_phone_key UNIQUE (phone);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: webauthn_challenges webauthn_challenges_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.webauthn_challenges
    ADD CONSTRAINT webauthn_challenges_pkey PRIMARY KEY (id);


--
-- Name: webauthn_credentials webauthn_credentials_pkey; Type: CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.webauthn_credentials
    ADD CONSTRAINT webauthn_credentials_pkey PRIMARY KEY (id);


--
-- Name: agent_personas agent_personas_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_personas
    ADD CONSTRAINT agent_personas_key_key UNIQUE (key);


--
-- Name: agent_personas agent_personas_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.agent_personas
    ADD CONSTRAINT agent_personas_pkey PRIMARY KEY (id);


--
-- Name: ai_insight_budget ai_insight_budget_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_insight_budget
    ADD CONSTRAINT ai_insight_budget_pkey PRIMARY KEY (budget_day);


--
-- Name: ai_insight_cache ai_insight_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_insight_cache
    ADD CONSTRAINT ai_insight_cache_pkey PRIMARY KEY (id);


--
-- Name: ai_insight_cache ai_insight_cache_scope_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ai_insight_cache
    ADD CONSTRAINT ai_insight_cache_scope_key UNIQUE (scope);


--
-- Name: analytics_events analytics_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.analytics_events
    ADD CONSTRAINT analytics_events_pkey PRIMARY KEY (id);


--
-- Name: apple_sign_in_grants apple_sign_in_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.apple_sign_in_grants
    ADD CONSTRAINT apple_sign_in_grants_pkey PRIMARY KEY (user_id);


--
-- Name: article_chunks article_chunks_article_id_chunk_index_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.article_chunks
    ADD CONSTRAINT article_chunks_article_id_chunk_index_key UNIQUE (article_id, chunk_index);


--
-- Name: article_chunks article_chunks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.article_chunks
    ADD CONSTRAINT article_chunks_pkey PRIMARY KEY (id);


--
-- Name: auth_refresh_families auth_refresh_families_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_refresh_families
    ADD CONSTRAINT auth_refresh_families_pkey PRIMARY KEY (family_id);


--
-- Name: auth_refresh_tokens auth_refresh_tokens_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_refresh_tokens
    ADD CONSTRAINT auth_refresh_tokens_pkey PRIMARY KEY (jti);


--
-- Name: book_chapters book_chapters_book_id_chapter_number_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_chapters
    ADD CONSTRAINT book_chapters_book_id_chapter_number_key UNIQUE (book_id, chapter_number);


--
-- Name: book_chapters book_chapters_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_chapters
    ADD CONSTRAINT book_chapters_pkey PRIMARY KEY (id);


--
-- Name: book_chunks book_chunks_book_id_chunk_index_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_chunks
    ADD CONSTRAINT book_chunks_book_id_chunk_index_key UNIQUE (book_id, chunk_index);


--
-- Name: book_chunks book_chunks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_chunks
    ADD CONSTRAINT book_chunks_pkey PRIMARY KEY (id);


--
-- Name: books books_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.books
    ADD CONSTRAINT books_pkey PRIMARY KEY (id);


--
-- Name: chat_messages chat_messages_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_pkey PRIMARY KEY (id);


--
-- Name: chat_sessions chat_sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_sessions
    ADD CONSTRAINT chat_sessions_pkey PRIMARY KEY (id);


--
-- Name: chat_starter_answers chat_starter_answers_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_starter_answers
    ADD CONSTRAINT chat_starter_answers_pkey PRIMARY KEY (question_hash, answer_date);


--
-- Name: chat_starters chat_starters_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_starters
    ADD CONSTRAINT chat_starters_pkey PRIMARY KEY (id);


--
-- Name: chat_starters chat_starters_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_starters
    ADD CONSTRAINT chat_starters_slug_key UNIQUE (slug);


--
-- Name: chat_usage_budget chat_usage_budget_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_usage_budget
    ADD CONSTRAINT chat_usage_budget_pkey PRIMARY KEY (user_id, budget_day);


--
-- Name: commodity_cache commodity_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.commodity_cache
    ADD CONSTRAINT commodity_cache_pkey PRIMARY KEY (id);


--
-- Name: company_filing_chunks company_filing_chunks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.company_filing_chunks
    ADD CONSTRAINT company_filing_chunks_pkey PRIMARY KEY (id);


--
-- Name: company_profile_cache company_profile_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.company_profile_cache
    ADD CONSTRAINT company_profile_cache_pkey PRIMARY KEY (ticker);


--
-- Name: competitor_intel_audit competitor_intel_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.competitor_intel_audit
    ADD CONSTRAINT competitor_intel_audit_pkey PRIMARY KEY (id);


--
-- Name: competitor_intel_cache competitor_intel_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.competitor_intel_cache
    ADD CONSTRAINT competitor_intel_cache_pkey PRIMARY KEY (ticker);


--
-- Name: competitor_map_cache competitor_map_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.competitor_map_cache
    ADD CONSTRAINT competitor_map_cache_pkey PRIMARY KEY (ticker);


--
-- Name: corporate_action_cache corporate_action_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.corporate_action_cache
    ADD CONSTRAINT corporate_action_cache_pkey PRIMARY KEY (symbol, kind, from_date, to_date);


--
-- Name: credit_packs credit_packs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.credit_packs
    ADD CONSTRAINT credit_packs_pkey PRIMARY KEY (product_id);


--
-- Name: credit_purchases credit_purchases_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.credit_purchases
    ADD CONSTRAINT credit_purchases_pkey PRIMARY KEY (id);


--
-- Name: credit_transactions credit_transactions_covered_nonneg; Type: CHECK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE public.credit_transactions
    ADD CONSTRAINT credit_transactions_covered_nonneg CHECK ((covered >= 0)) NOT VALID;


--
-- Name: credit_transactions credit_transactions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.credit_transactions
    ADD CONSTRAINT credit_transactions_pkey PRIMARY KEY (id);


--
-- Name: credit_transactions credit_transactions_split_sums; Type: CHECK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE public.credit_transactions
    ADD CONSTRAINT credit_transactions_split_sums CHECK (((delta = (granted_delta + purchased_delta)) OR ((granted_delta = 0) AND (purchased_delta = 0)))) NOT VALID;


--
-- Name: CONSTRAINT credit_transactions_split_sums ON credit_transactions; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON CONSTRAINT credit_transactions_split_sums ON public.credit_transactions IS 'delta must equal granted_delta + purchased_delta, except the pre-117 rows that recorded no split (both zero). refund_credits reverses the RECORDED split, so a row that violates this would refund the wrong pool. Added NOT VALID in 166; VALIDATE once the count in that migration''s header returns 0. The (0,0) escape is HISTORICAL ONLY: no live writer produces it — add_credit_transaction, the last one that could, was dropped in 171 (it had no callers). Tighten to an id cutover once VALIDATE has run.';


--
-- Name: crypto_coin_id_cache crypto_coin_id_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crypto_coin_id_cache
    ADD CONSTRAINT crypto_coin_id_cache_pkey PRIMARY KEY (symbol);


--
-- Name: crypto_fundamentals_cache crypto_fundamentals_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crypto_fundamentals_cache
    ADD CONSTRAINT crypto_fundamentals_cache_pkey PRIMARY KEY (id);


--
-- Name: crypto_fundamentals_cache crypto_fundamentals_cache_symbol_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crypto_fundamentals_cache
    ADD CONSTRAINT crypto_fundamentals_cache_symbol_key UNIQUE (symbol);


--
-- Name: crypto_snapshots crypto_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crypto_snapshots
    ADD CONSTRAINT crypto_snapshots_pkey PRIMARY KEY (id);


--
-- Name: crypto_snapshots crypto_snapshots_symbol_category_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.crypto_snapshots
    ADD CONSTRAINT crypto_snapshots_symbol_category_key UNIQUE (symbol, category);


--
-- Name: dcf_fair_value_cache dcf_fair_value_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dcf_fair_value_cache
    ADD CONSTRAINT dcf_fair_value_cache_pkey PRIMARY KEY (ticker);


--
-- Name: dcf_fair_value_history dcf_fair_value_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dcf_fair_value_history
    ADD CONSTRAINT dcf_fair_value_history_pkey PRIMARY KEY (id);


--
-- Name: dcf_fair_value_history dcf_fair_value_history_ticker_as_of_date_model_version_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.dcf_fair_value_history
    ADD CONSTRAINT dcf_fair_value_history_ticker_as_of_date_model_version_key UNIQUE (ticker, as_of_date, model_version);


--
-- Name: deleted_account_fingerprints deleted_account_fingerprints_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.deleted_account_fingerprints
    ADD CONSTRAINT deleted_account_fingerprints_pkey PRIMARY KEY (fingerprint);


--
-- Name: device_tokens device_tokens_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_tokens
    ADD CONSTRAINT device_tokens_pkey PRIMARY KEY (id);


--
-- Name: device_tokens device_tokens_token_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_tokens
    ADD CONSTRAINT device_tokens_token_key UNIQUE (token);


--
-- Name: earnings_cache earnings_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.earnings_cache
    ADD CONSTRAINT earnings_cache_pkey PRIMARY KEY (id);


--
-- Name: earnings_filing_cache earnings_filing_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.earnings_filing_cache
    ADD CONSTRAINT earnings_filing_cache_pkey PRIMARY KEY (symbol, report_date);


--
-- Name: etf_snapshot_cache etf_snapshot_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.etf_snapshot_cache
    ADD CONSTRAINT etf_snapshot_cache_pkey PRIMARY KEY (id);


--
-- Name: etf_snapshot_cache etf_snapshot_cache_symbol_category_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.etf_snapshot_cache
    ADD CONSTRAINT etf_snapshot_cache_symbol_category_key UNIQUE (symbol, category);


--
-- Name: geopolitical_macro_audit geopolitical_macro_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geopolitical_macro_audit
    ADD CONSTRAINT geopolitical_macro_audit_pkey PRIMARY KEY (id);


--
-- Name: geopolitical_macro_cache geopolitical_macro_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geopolitical_macro_cache
    ADD CONSTRAINT geopolitical_macro_cache_pkey PRIMARY KEY (scope);


--
-- Name: growth_cache growth_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.growth_cache
    ADD CONSTRAINT growth_cache_pkey PRIMARY KEY (id);


--
-- Name: guest_report_budget guest_report_budget_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.guest_report_budget
    ADD CONSTRAINT guest_report_budget_pkey PRIMARY KEY (bucket_key, period_month);


--
-- Name: health_check_cache health_check_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_check_cache
    ADD CONSTRAINT health_check_cache_pkey PRIMARY KEY (id);


--
-- Name: health_check_cache health_check_cache_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.health_check_cache
    ADD CONSTRAINT health_check_cache_ticker_key UNIQUE (ticker);


--
-- Name: hedge_fund_quarters hedge_fund_quarters_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hedge_fund_quarters
    ADD CONSTRAINT hedge_fund_quarters_pkey PRIMARY KEY (id);


--
-- Name: hedge_fund_quarters hedge_fund_quarters_ticker_year_quarter_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.hedge_fund_quarters
    ADD CONSTRAINT hedge_fund_quarters_ticker_year_quarter_key UNIQUE (ticker, year, quarter);


--
-- Name: holders_cache holders_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.holders_cache
    ADD CONSTRAINT holders_cache_pkey PRIMARY KEY (id);


--
-- Name: holders_cache holders_cache_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.holders_cache
    ADD CONSTRAINT holders_cache_ticker_key UNIQUE (ticker);


--
-- Name: index_cache index_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.index_cache
    ADD CONSTRAINT index_cache_pkey PRIMARY KEY (id);


--
-- Name: index_macro_forecast_cache index_macro_forecast_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.index_macro_forecast_cache
    ADD CONSTRAINT index_macro_forecast_cache_pkey PRIMARY KEY (symbol);


--
-- Name: industry_dossier industry_dossier_industry_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.industry_dossier
    ADD CONSTRAINT industry_dossier_industry_key UNIQUE (industry);


--
-- Name: industry_dossier industry_dossier_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.industry_dossier
    ADD CONSTRAINT industry_dossier_pkey PRIMARY KEY (id);


--
-- Name: industry_moat_benchmarks industry_moat_benchmarks_industry_pillar_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.industry_moat_benchmarks
    ADD CONSTRAINT industry_moat_benchmarks_industry_pillar_name_key UNIQUE (industry, pillar_name);


--
-- Name: industry_moat_benchmarks industry_moat_benchmarks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.industry_moat_benchmarks
    ADD CONSTRAINT industry_moat_benchmarks_pkey PRIMARY KEY (id);


--
-- Name: industry_override_audit industry_override_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.industry_override_audit
    ADD CONSTRAINT industry_override_audit_pkey PRIMARY KEY (id);


--
-- Name: ip_intel_audit ip_intel_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ip_intel_audit
    ADD CONSTRAINT ip_intel_audit_pkey PRIMARY KEY (id);


--
-- Name: ip_intel_cache ip_intel_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ip_intel_cache
    ADD CONSTRAINT ip_intel_cache_pkey PRIMARY KEY (ticker);


--
-- Name: learn_narration_jobs learn_narration_jobs_catalog_round; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.learn_narration_jobs
    ADD CONSTRAINT learn_narration_jobs_catalog_round UNIQUE (catalog_slug, round);


--
-- Name: learn_narration_jobs learn_narration_jobs_piece_round; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.learn_narration_jobs
    ADD CONSTRAINT learn_narration_jobs_piece_round UNIQUE (piece_id, round);


--
-- Name: learn_narration_jobs learn_narration_jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.learn_narration_jobs
    ADD CONSTRAINT learn_narration_jobs_pkey PRIMARY KEY (id);


--
-- Name: learn_weekly_pieces learn_weekly_pieces_period_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.learn_weekly_pieces
    ADD CONSTRAINT learn_weekly_pieces_period_key_key UNIQUE (period_key);


--
-- Name: learn_weekly_pieces learn_weekly_pieces_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.learn_weekly_pieces
    ADD CONSTRAINT learn_weekly_pieces_pkey PRIMARY KEY (id);


--
-- Name: learn_weekly_pieces learn_weekly_pieces_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.learn_weekly_pieces
    ADD CONSTRAINT learn_weekly_pieces_slug_key UNIQUE (slug);


--
-- Name: lessons lessons_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.lessons
    ADD CONSTRAINT lessons_pkey PRIMARY KEY (id);


--
-- Name: market_close_snapshot market_close_snapshot_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_close_snapshot
    ADD CONSTRAINT market_close_snapshot_pkey PRIMARY KEY (symbol);


--
-- Name: market_deep_dive_cache market_deep_dive_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.market_deep_dive_cache
    ADD CONSTRAINT market_deep_dive_cache_pkey PRIMARY KEY (symbol, context_hash);


--
-- Name: marketing_assets marketing_assets_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_assets
    ADD CONSTRAINT marketing_assets_pkey PRIMARY KEY (id);


--
-- Name: marketing_assets marketing_assets_storage_path_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_assets
    ADD CONSTRAINT marketing_assets_storage_path_key UNIQUE (storage_path);


--
-- Name: marketing_link_hits marketing_link_hits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_link_hits
    ADD CONSTRAINT marketing_link_hits_pkey PRIMARY KEY (campaign, day);


--
-- Name: marketing_posts marketing_posts_idempotency_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_posts
    ADD CONSTRAINT marketing_posts_idempotency_key_key UNIQUE (idempotency_key);


--
-- Name: marketing_posts marketing_posts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_posts
    ADD CONSTRAINT marketing_posts_pkey PRIMARY KEY (id);


--
-- Name: marketing_posts marketing_posts_run_id_platform_format_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_posts
    ADD CONSTRAINT marketing_posts_run_id_platform_format_key UNIQUE (run_id, platform, format);


--
-- Name: marketing_runs marketing_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_runs
    ADD CONSTRAINT marketing_runs_pkey PRIMARY KEY (id);


--
-- Name: marketing_runs marketing_runs_run_date_lane_replacement_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_runs
    ADD CONSTRAINT marketing_runs_run_date_lane_replacement_key UNIQUE (run_date, lane, replacement);


--
-- Name: marketing_scripts marketing_scripts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_scripts
    ADD CONSTRAINT marketing_scripts_pkey PRIMARY KEY (run_id);


--
-- Name: marketing_studio_items marketing_studio_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_studio_items
    ADD CONSTRAINT marketing_studio_items_pkey PRIMARY KEY (id);


--
-- Name: marketing_studio_state marketing_studio_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_studio_state
    ADD CONSTRAINT marketing_studio_state_pkey PRIMARY KEY (id);


--
-- Name: moat_intel_audit moat_intel_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.moat_intel_audit
    ADD CONSTRAINT moat_intel_audit_pkey PRIMARY KEY (id);


--
-- Name: moat_intel_cache moat_intel_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.moat_intel_cache
    ADD CONSTRAINT moat_intel_cache_pkey PRIMARY KEY (ticker);


--
-- Name: money_move_articles money_move_articles_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.money_move_articles
    ADD CONSTRAINT money_move_articles_pkey PRIMARY KEY (id);


--
-- Name: news_sentiment_backfill news_sentiment_backfill_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.news_sentiment_backfill
    ADD CONSTRAINT news_sentiment_backfill_pkey PRIMARY KEY (scope);


--
-- Name: news_sentiment_log news_sentiment_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.news_sentiment_log
    ADD CONSTRAINT news_sentiment_log_pkey PRIMARY KEY (scope, article_key);


--
-- Name: notification_events notification_events_dedup_unique; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_events
    ADD CONSTRAINT notification_events_dedup_unique UNIQUE (user_id, dedup_key);


--
-- Name: notification_events notification_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_events
    ADD CONSTRAINT notification_events_pkey PRIMARY KEY (id);


--
-- Name: notification_job_state notification_job_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_job_state
    ADD CONSTRAINT notification_job_state_pkey PRIMARY KEY (job);


--
-- Name: plan_credits plan_credits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.plan_credits
    ADD CONSTRAINT plan_credits_pkey PRIMARY KEY (tier);


--
-- Name: podcast_episodes podcast_episodes_guid_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_episodes
    ADD CONSTRAINT podcast_episodes_guid_key UNIQUE (guid);


--
-- Name: podcast_episodes podcast_episodes_mp3_path_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_episodes
    ADD CONSTRAINT podcast_episodes_mp3_path_key UNIQUE (mp3_path);


--
-- Name: podcast_episodes podcast_episodes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_episodes
    ADD CONSTRAINT podcast_episodes_pkey PRIMARY KEY (id);


--
-- Name: portfolio_amount_basis portfolio_amount_basis_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_amount_basis
    ADD CONSTRAINT portfolio_amount_basis_pkey PRIMARY KEY (portfolio_id, ticker);


--
-- Name: portfolio_digest_attempts portfolio_digest_attempts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_attempts
    ADD CONSTRAINT portfolio_digest_attempts_pkey PRIMARY KEY (id);


--
-- Name: portfolio_digest_cache portfolio_digest_cache_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_cache
    ADD CONSTRAINT portfolio_digest_cache_key UNIQUE (portfolio_id, week_label, holdings_hash);


--
-- Name: portfolio_digest_cache portfolio_digest_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_cache
    ADD CONSTRAINT portfolio_digest_cache_pkey PRIMARY KEY (id);


--
-- Name: portfolio_digest_schedule portfolio_digest_schedule_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_schedule
    ADD CONSTRAINT portfolio_digest_schedule_pkey PRIMARY KEY (user_id);


--
-- Name: portfolio_items portfolio_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_items
    ADD CONSTRAINT portfolio_items_pkey PRIMARY KEY (id);


--
-- Name: portfolio_items portfolio_items_portfolio_id_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_items
    ADD CONSTRAINT portfolio_items_portfolio_id_ticker_key UNIQUE (portfolio_id, ticker);


--
-- Name: portfolios portfolios_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolios
    ADD CONSTRAINT portfolios_pkey PRIMARY KEY (id);


--
-- Name: portfolios portfolios_user_id_name_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolios
    ADD CONSTRAINT portfolios_user_id_name_key UNIQUE (user_id, name);


--
-- Name: price_alerts price_alerts_no_dupes; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.price_alerts
    ADD CONSTRAINT price_alerts_no_dupes UNIQUE (user_id, ticker, kind, threshold);


--
-- Name: price_alerts price_alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.price_alerts
    ADD CONSTRAINT price_alerts_pkey PRIMARY KEY (id);


--
-- Name: price_catalyst_audit price_catalyst_audit_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.price_catalyst_audit
    ADD CONSTRAINT price_catalyst_audit_pkey PRIMARY KEY (id);


--
-- Name: price_catalyst_cache price_catalyst_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.price_catalyst_cache
    ADD CONSTRAINT price_catalyst_cache_pkey PRIMARY KEY (ticker);


--
-- Name: profit_power_cache profit_power_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profit_power_cache
    ADD CONSTRAINT profit_power_cache_pkey PRIMARY KEY (id);


--
-- Name: profit_power_cache profit_power_cache_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.profit_power_cache
    ADD CONSTRAINT profit_power_cache_ticker_key UNIQUE (ticker);


--
-- Name: push_send_log push_send_log_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.push_send_log
    ADD CONSTRAINT push_send_log_pkey PRIMARY KEY (user_id, dedup_key);


--
-- Name: research_reports research_reports_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.research_reports
    ADD CONSTRAINT research_reports_pkey PRIMARY KEY (id);


--
-- Name: revenue_breakdown_cache revenue_breakdown_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.revenue_breakdown_cache
    ADD CONSTRAINT revenue_breakdown_cache_pkey PRIMARY KEY (id);


--
-- Name: revenue_breakdown_cache revenue_breakdown_cache_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.revenue_breakdown_cache
    ADD CONSTRAINT revenue_breakdown_cache_ticker_key UNIQUE (ticker);


--
-- Name: search_pick_daily search_pick_daily_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.search_pick_daily
    ADD CONSTRAINT search_pick_daily_pkey PRIMARY KEY (day, ticker, asset_type);


--
-- Name: sec_concept_cache sec_concept_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sec_concept_cache
    ADD CONSTRAINT sec_concept_cache_pkey PRIMARY KEY (cik, concept);


--
-- Name: sector_aggregates sector_aggregates_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sector_aggregates
    ADD CONSTRAINT sector_aggregates_pkey PRIMARY KEY (sector);


--
-- Name: sector_benchmarks sector_benchmarks_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sector_benchmarks
    ADD CONSTRAINT sector_benchmarks_pkey PRIMARY KEY (id);


--
-- Name: share_class_cache share_class_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.share_class_cache
    ADD CONSTRAINT share_class_cache_pkey PRIMARY KEY (symbol);


--
-- Name: short_interest_cache short_interest_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.short_interest_cache
    ADD CONSTRAINT short_interest_cache_pkey PRIMARY KEY (id);


--
-- Name: short_interest_cache short_interest_cache_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.short_interest_cache
    ADD CONSTRAINT short_interest_cache_ticker_key UNIQUE (ticker);


--
-- Name: signal_of_confidence_cache signal_of_confidence_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.signal_of_confidence_cache
    ADD CONSTRAINT signal_of_confidence_cache_pkey PRIMARY KEY (id);


--
-- Name: signal_of_confidence_cache signal_of_confidence_cache_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.signal_of_confidence_cache
    ADD CONSTRAINT signal_of_confidence_cache_ticker_key UNIQUE (ticker);


--
-- Name: signals_cache signals_cache_cache_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.signals_cache
    ADD CONSTRAINT signals_cache_cache_key_key UNIQUE (cache_key);


--
-- Name: signals_cache signals_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.signals_cache
    ADD CONSTRAINT signals_cache_pkey PRIMARY KEY (id);


--
-- Name: snapshot_cache snapshot_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.snapshot_cache
    ADD CONSTRAINT snapshot_cache_pkey PRIMARY KEY (id);


--
-- Name: snapshot_cache snapshot_cache_ticker_category_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.snapshot_cache
    ADD CONSTRAINT snapshot_cache_ticker_category_key UNIQUE (ticker, category);


--
-- Name: social_mentions_history social_mentions_history_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_mentions_history
    ADD CONSTRAINT social_mentions_history_pkey PRIMARY KEY (id);


--
-- Name: social_mentions_history social_mentions_history_ticker_snapshot_date_source_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.social_mentions_history
    ADD CONSTRAINT social_mentions_history_ticker_snapshot_date_source_key UNIQUE (ticker, snapshot_date, source);


--
-- Name: stock_fundamentals_cache stock_fundamentals_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stock_fundamentals_cache
    ADD CONSTRAINT stock_fundamentals_cache_pkey PRIMARY KEY (id);


--
-- Name: stock_fundamentals_cache stock_fundamentals_cache_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.stock_fundamentals_cache
    ADD CONSTRAINT stock_fundamentals_cache_ticker_key UNIQUE (ticker);


--
-- Name: subscription_credit_periods subscription_credit_periods_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_credit_periods
    ADD CONSTRAINT subscription_credit_periods_key UNIQUE (original_transaction_id, period_end);


--
-- Name: subscription_credit_periods subscription_credit_periods_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_credit_periods
    ADD CONSTRAINT subscription_credit_periods_pkey PRIMARY KEY (id);


--
-- Name: subscription_transactions subscription_transactions_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_transactions
    ADD CONSTRAINT subscription_transactions_key UNIQUE (environment, transaction_id);


--
-- Name: subscription_transactions subscription_transactions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_transactions
    ADD CONSTRAINT subscription_transactions_pkey PRIMARY KEY (id);


--
-- Name: subscriptions subscriptions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriptions
    ADD CONSTRAINT subscriptions_pkey PRIMARY KEY (id);


--
-- Name: terms_acceptances terms_acceptances_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.terms_acceptances
    ADD CONSTRAINT terms_acceptances_pkey PRIMARY KEY (id);


--
-- Name: theme_daily_insights theme_daily_insights_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.theme_daily_insights
    ADD CONSTRAINT theme_daily_insights_pkey PRIMARY KEY (slug, as_of);


--
-- Name: theme_relevance_cache theme_relevance_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.theme_relevance_cache
    ADD CONSTRAINT theme_relevance_cache_pkey PRIMARY KEY (ticker, slug, prompt_version, definitions_version, description_hash);


--
-- Name: theme_rotation_decisions theme_rotation_decisions_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.theme_rotation_decisions
    ADD CONSTRAINT theme_rotation_decisions_pkey PRIMARY KEY (id);


--
-- Name: theme_rotation_decisions theme_rotation_decisions_run_id_slug_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.theme_rotation_decisions
    ADD CONSTRAINT theme_rotation_decisions_run_id_slug_ticker_key UNIQUE (run_id, slug, ticker);


--
-- Name: theme_rotation_runs theme_rotation_runs_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.theme_rotation_runs
    ADD CONSTRAINT theme_rotation_runs_pkey PRIMARY KEY (id);


--
-- Name: ticker_data_cache ticker_data_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ticker_data_cache
    ADD CONSTRAINT ticker_data_cache_pkey PRIMARY KEY (ticker);


--
-- Name: ticker_news_cache ticker_news_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ticker_news_cache
    ADD CONSTRAINT ticker_news_cache_pkey PRIMARY KEY (id);


--
-- Name: ticker_news_cache ticker_news_cache_ticker_external_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ticker_news_cache
    ADD CONSTRAINT ticker_news_cache_ticker_external_id_key UNIQUE (ticker, external_id);


--
-- Name: ticker_report_cache ticker_report_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ticker_report_cache
    ADD CONSTRAINT ticker_report_cache_pkey PRIMARY KEY (ticker, persona);


--
-- Name: ticker_volatility_cache ticker_volatility_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ticker_volatility_cache
    ADD CONSTRAINT ticker_volatility_cache_pkey PRIMARY KEY (ticker);


--
-- Name: trending_themes trending_themes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trending_themes
    ADD CONSTRAINT trending_themes_pkey PRIMARY KEY (id);


--
-- Name: trending_themes trending_themes_slug_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trending_themes
    ADD CONSTRAINT trending_themes_slug_key UNIQUE (slug);


--
-- Name: trillion_club_companies trillion_club_companies_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_companies
    ADD CONSTRAINT trillion_club_companies_pkey PRIMARY KEY (slug);


--
-- Name: trillion_club_filings trillion_club_filings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_filings
    ADD CONSTRAINT trillion_club_filings_pkey PRIMARY KEY (cik, period);


--
-- Name: trillion_club_stake_findings trillion_club_stake_findings_company_slug_accession_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_stake_findings
    ADD CONSTRAINT trillion_club_stake_findings_company_slug_accession_key UNIQUE (company_slug, accession);


--
-- Name: trillion_club_stake_findings trillion_club_stake_findings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_stake_findings
    ADD CONSTRAINT trillion_club_stake_findings_pkey PRIMARY KEY (id);


--
-- Name: trillion_club_stakes trillion_club_stake_natural_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_stakes
    ADD CONSTRAINT trillion_club_stake_natural_key UNIQUE (company_slug, investee_name, kind);


--
-- Name: trillion_club_stakes trillion_club_stakes_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_stakes
    ADD CONSTRAINT trillion_club_stakes_pkey PRIMARY KEY (id);


--
-- Name: updates_insight_state updates_insight_state_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.updates_insight_state
    ADD CONSTRAINT updates_insight_state_pkey PRIMARY KEY (id);


--
-- Name: updates_insight_state updates_insight_state_scope_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.updates_insight_state
    ADD CONSTRAINT updates_insight_state_scope_key UNIQUE (scope);


--
-- Name: sector_benchmarks uq_sector_industry_metric_period; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.sector_benchmarks
    ADD CONSTRAINT uq_sector_industry_metric_period UNIQUE (sector, industry, metric_name, period_type, period_label);


--
-- Name: user_credits user_credits_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_credits
    ADD CONSTRAINT user_credits_pkey PRIMARY KEY (id);


--
-- Name: user_credits user_credits_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_credits
    ADD CONSTRAINT user_credits_user_id_key UNIQUE (user_id);


--
-- Name: user_investor_profile user_investor_profile_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_investor_profile
    ADD CONSTRAINT user_investor_profile_pkey PRIMARY KEY (user_id);


--
-- Name: user_learn_progress user_learn_progress_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_learn_progress
    ADD CONSTRAINT user_learn_progress_pkey PRIMARY KEY (id);


--
-- Name: user_learn_progress user_learn_progress_user_id_content_type_item_key_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_learn_progress
    ADD CONSTRAINT user_learn_progress_user_id_content_type_item_key_key UNIQUE (user_id, content_type, item_key);


--
-- Name: user_memory_facts user_memory_facts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_memory_facts
    ADD CONSTRAINT user_memory_facts_pkey PRIMARY KEY (id);


--
-- Name: user_memory_facts user_memory_facts_user_id_fact_key_fact_value_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_memory_facts
    ADD CONSTRAINT user_memory_facts_user_id_fact_key_fact_value_key UNIQUE (user_id, fact_key, fact_value);


--
-- Name: user_settings user_settings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_settings
    ADD CONSTRAINT user_settings_pkey PRIMARY KEY (user_id);


--
-- Name: users users_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);


--
-- Name: watchlist_items watchlist_items_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.watchlist_items
    ADD CONSTRAINT watchlist_items_pkey PRIMARY KEY (id);


--
-- Name: watchlist_items watchlist_items_user_id_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.watchlist_items
    ADD CONSTRAINT watchlist_items_user_id_ticker_key UNIQUE (user_id, ticker);


--
-- Name: whale_alerts whale_alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_alerts
    ADD CONSTRAINT whale_alerts_pkey PRIMARY KEY (id);


--
-- Name: whale_filing_snapshots whale_filing_snapshots_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_filing_snapshots
    ADD CONSTRAINT whale_filing_snapshots_pkey PRIMARY KEY (id);


--
-- Name: whale_filing_snapshots whale_filing_snapshots_whale_id_filing_period_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_filing_snapshots
    ADD CONSTRAINT whale_filing_snapshots_whale_id_filing_period_key UNIQUE (whale_id, filing_period);


--
-- Name: whale_follows whale_follows_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_follows
    ADD CONSTRAINT whale_follows_pkey PRIMARY KEY (id);


--
-- Name: whale_follows whale_follows_user_id_whale_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_follows
    ADD CONSTRAINT whale_follows_user_id_whale_id_key UNIQUE (user_id, whale_id);


--
-- Name: whale_holdings whale_holdings_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_holdings
    ADD CONSTRAINT whale_holdings_pkey PRIMARY KEY (id);


--
-- Name: whale_holdings whale_holdings_whale_id_ticker_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_holdings
    ADD CONSTRAINT whale_holdings_whale_id_ticker_key UNIQUE (whale_id, ticker);


--
-- Name: whale_profile_cache whale_profile_cache_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_profile_cache
    ADD CONSTRAINT whale_profile_cache_pkey PRIMARY KEY (whale_id);


--
-- Name: whale_sector_allocations whale_sector_allocations_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_sector_allocations
    ADD CONSTRAINT whale_sector_allocations_pkey PRIMARY KEY (id);


--
-- Name: whale_sector_allocations whale_sector_allocations_whale_id_sector_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_sector_allocations
    ADD CONSTRAINT whale_sector_allocations_whale_id_sector_key UNIQUE (whale_id, sector);


--
-- Name: whale_trade_groups whale_trade_groups_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_trade_groups
    ADD CONSTRAINT whale_trade_groups_pkey PRIMARY KEY (id);


--
-- Name: whale_trades whale_trades_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_trades
    ADD CONSTRAINT whale_trades_pkey PRIMARY KEY (id);


--
-- Name: whales whales_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whales
    ADD CONSTRAINT whales_pkey PRIMARY KEY (id);


--
-- Name: widget_holdings_grants widget_holdings_grants_key_hash_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.widget_holdings_grants
    ADD CONSTRAINT widget_holdings_grants_key_hash_key UNIQUE (key_hash);


--
-- Name: widget_holdings_grants widget_holdings_grants_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.widget_holdings_grants
    ADD CONSTRAINT widget_holdings_grants_pkey PRIMARY KEY (grant_id);


--
-- Name: messages messages_payload_exclusive; Type: CHECK CONSTRAINT; Schema: realtime; Owner: -
--

ALTER TABLE realtime.messages
    ADD CONSTRAINT messages_payload_exclusive CHECK (((payload IS NULL) OR (binary_payload IS NULL))) NOT VALID;


--
-- Name: messages messages_pkey; Type: CONSTRAINT; Schema: realtime; Owner: -
--

ALTER TABLE ONLY realtime.messages
    ADD CONSTRAINT messages_pkey PRIMARY KEY (id, inserted_at);


--
-- Name: subscription pk_subscription; Type: CONSTRAINT; Schema: realtime; Owner: -
--

ALTER TABLE ONLY realtime.subscription
    ADD CONSTRAINT pk_subscription PRIMARY KEY (id);


--
-- Name: schema_migrations schema_migrations_pkey; Type: CONSTRAINT; Schema: realtime; Owner: -
--

ALTER TABLE ONLY realtime.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);


--
-- Name: bucket_lifecycle_states bucket_lifecycle_states_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.bucket_lifecycle_states
    ADD CONSTRAINT bucket_lifecycle_states_pkey PRIMARY KEY (bucket_id);


--
-- Name: buckets_analytics buckets_analytics_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.buckets_analytics
    ADD CONSTRAINT buckets_analytics_pkey PRIMARY KEY (id);


--
-- Name: buckets buckets_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.buckets
    ADD CONSTRAINT buckets_pkey PRIMARY KEY (id);


--
-- Name: buckets_vectors buckets_vectors_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.buckets_vectors
    ADD CONSTRAINT buckets_vectors_pkey PRIMARY KEY (id);


--
-- Name: lifecycle_abandoned_artifacts lifecycle_abandoned_artifacts_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.lifecycle_abandoned_artifacts
    ADD CONSTRAINT lifecycle_abandoned_artifacts_pkey PRIMARY KEY (bucket_id, key);


--
-- Name: migrations migrations_name_key; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.migrations
    ADD CONSTRAINT migrations_name_key UNIQUE (name);


--
-- Name: migrations migrations_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.migrations
    ADD CONSTRAINT migrations_pkey PRIMARY KEY (id);


--
-- Name: objects objects_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.objects
    ADD CONSTRAINT objects_pkey PRIMARY KEY (id);


--
-- Name: s3_multipart_uploads_parts s3_multipart_uploads_parts_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.s3_multipart_uploads_parts
    ADD CONSTRAINT s3_multipart_uploads_parts_pkey PRIMARY KEY (id);


--
-- Name: s3_multipart_uploads s3_multipart_uploads_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.s3_multipart_uploads
    ADD CONSTRAINT s3_multipart_uploads_pkey PRIMARY KEY (id);


--
-- Name: vector_indexes vector_indexes_pkey; Type: CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.vector_indexes
    ADD CONSTRAINT vector_indexes_pkey PRIMARY KEY (id);


--
-- Name: schema_migrations schema_migrations_pkey; Type: CONSTRAINT; Schema: supabase_migrations; Owner: -
--

ALTER TABLE ONLY supabase_migrations.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);


--
-- Name: audit_logs_instance_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX audit_logs_instance_id_idx ON auth.audit_log_entries USING btree (instance_id);


--
-- Name: confirmation_token_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX confirmation_token_idx ON auth.users USING btree (confirmation_token) WHERE ((confirmation_token)::text !~ '^[0-9 ]*$'::text);


--
-- Name: custom_oauth_providers_created_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX custom_oauth_providers_created_at_idx ON auth.custom_oauth_providers USING btree (created_at);


--
-- Name: custom_oauth_providers_enabled_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX custom_oauth_providers_enabled_idx ON auth.custom_oauth_providers USING btree (enabled);


--
-- Name: custom_oauth_providers_identifier_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX custom_oauth_providers_identifier_idx ON auth.custom_oauth_providers USING btree (identifier);


--
-- Name: custom_oauth_providers_provider_type_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX custom_oauth_providers_provider_type_idx ON auth.custom_oauth_providers USING btree (provider_type);


--
-- Name: email_change_token_current_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX email_change_token_current_idx ON auth.users USING btree (email_change_token_current) WHERE ((email_change_token_current)::text !~ '^[0-9 ]*$'::text);


--
-- Name: email_change_token_new_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX email_change_token_new_idx ON auth.users USING btree (email_change_token_new) WHERE ((email_change_token_new)::text !~ '^[0-9 ]*$'::text);


--
-- Name: factor_id_created_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX factor_id_created_at_idx ON auth.mfa_factors USING btree (user_id, created_at);


--
-- Name: flow_state_created_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX flow_state_created_at_idx ON auth.flow_state USING btree (created_at DESC);


--
-- Name: identities_email_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX identities_email_idx ON auth.identities USING btree (email text_pattern_ops);


--
-- Name: INDEX identities_email_idx; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON INDEX auth.identities_email_idx IS 'Auth: Ensures indexed queries on the email column';


--
-- Name: identities_user_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX identities_user_id_idx ON auth.identities USING btree (user_id);


--
-- Name: idx_auth_code; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX idx_auth_code ON auth.flow_state USING btree (auth_code);


--
-- Name: idx_oauth_client_states_created_at; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX idx_oauth_client_states_created_at ON auth.oauth_client_states USING btree (created_at);


--
-- Name: idx_user_id_auth_method; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX idx_user_id_auth_method ON auth.flow_state USING btree (user_id, authentication_method);


--
-- Name: mfa_challenge_created_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX mfa_challenge_created_at_idx ON auth.mfa_challenges USING btree (created_at DESC);


--
-- Name: mfa_factors_user_friendly_name_unique; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX mfa_factors_user_friendly_name_unique ON auth.mfa_factors USING btree (friendly_name, user_id) WHERE (TRIM(BOTH FROM friendly_name) <> ''::text);


--
-- Name: mfa_factors_user_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX mfa_factors_user_id_idx ON auth.mfa_factors USING btree (user_id);


--
-- Name: mfa_recovery_codes_set_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX mfa_recovery_codes_set_id_idx ON auth.mfa_recovery_codes USING btree (mfa_recovery_code_set_id);


--
-- Name: oauth_auth_pending_exp_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX oauth_auth_pending_exp_idx ON auth.oauth_authorizations USING btree (expires_at) WHERE (status = 'pending'::auth.oauth_authorization_status);


--
-- Name: oauth_clients_deleted_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX oauth_clients_deleted_at_idx ON auth.oauth_clients USING btree (deleted_at);


--
-- Name: oauth_consents_active_client_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX oauth_consents_active_client_idx ON auth.oauth_consents USING btree (client_id) WHERE (revoked_at IS NULL);


--
-- Name: oauth_consents_active_user_client_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX oauth_consents_active_user_client_idx ON auth.oauth_consents USING btree (user_id, client_id) WHERE (revoked_at IS NULL);


--
-- Name: oauth_consents_user_order_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX oauth_consents_user_order_idx ON auth.oauth_consents USING btree (user_id, granted_at DESC);


--
-- Name: one_time_tokens_link_token_hash_hash_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX one_time_tokens_link_token_hash_hash_idx ON auth.one_time_tokens USING hash (link_token_hash);


--
-- Name: one_time_tokens_relates_to_hash_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX one_time_tokens_relates_to_hash_idx ON auth.one_time_tokens USING hash (relates_to);


--
-- Name: one_time_tokens_token_hash_hash_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX one_time_tokens_token_hash_hash_idx ON auth.one_time_tokens USING hash (token_hash);


--
-- Name: one_time_tokens_user_id_token_type_key; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX one_time_tokens_user_id_token_type_key ON auth.one_time_tokens USING btree (user_id, token_type);


--
-- Name: reauthentication_token_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX reauthentication_token_idx ON auth.users USING btree (reauthentication_token) WHERE ((reauthentication_token)::text !~ '^[0-9 ]*$'::text);


--
-- Name: recovery_token_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX recovery_token_idx ON auth.users USING btree (recovery_token) WHERE ((recovery_token)::text !~ '^[0-9 ]*$'::text);


--
-- Name: refresh_tokens_instance_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX refresh_tokens_instance_id_idx ON auth.refresh_tokens USING btree (instance_id);


--
-- Name: refresh_tokens_instance_id_user_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX refresh_tokens_instance_id_user_id_idx ON auth.refresh_tokens USING btree (instance_id, user_id);


--
-- Name: refresh_tokens_parent_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX refresh_tokens_parent_idx ON auth.refresh_tokens USING btree (parent);


--
-- Name: refresh_tokens_session_id_revoked_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX refresh_tokens_session_id_revoked_idx ON auth.refresh_tokens USING btree (session_id, revoked);


--
-- Name: refresh_tokens_updated_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX refresh_tokens_updated_at_idx ON auth.refresh_tokens USING btree (updated_at DESC);


--
-- Name: saml_providers_sso_provider_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX saml_providers_sso_provider_id_idx ON auth.saml_providers USING btree (sso_provider_id);


--
-- Name: saml_relay_states_created_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX saml_relay_states_created_at_idx ON auth.saml_relay_states USING btree (created_at DESC);


--
-- Name: saml_relay_states_for_email_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX saml_relay_states_for_email_idx ON auth.saml_relay_states USING btree (for_email);


--
-- Name: saml_relay_states_sso_provider_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX saml_relay_states_sso_provider_id_idx ON auth.saml_relay_states USING btree (sso_provider_id);


--
-- Name: scim_tokens_expires_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_tokens_expires_at_idx ON auth.scim_tokens USING btree (expires_at);


--
-- Name: scim_tokens_revoked_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_tokens_revoked_at_idx ON auth.scim_tokens USING btree (revoked_at);


--
-- Name: scim_tokens_sso_provider_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_tokens_sso_provider_id_idx ON auth.scim_tokens USING btree (sso_provider_id);


--
-- Name: scim_tokens_token_hash_key; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX scim_tokens_token_hash_key ON auth.scim_tokens USING btree (token_hash);


--
-- Name: scim_users_created_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_users_created_at_idx ON auth.scim_users USING btree (sso_provider_id, created_at, id) WHERE (deleted_at IS NULL);


--
-- Name: scim_users_deleted_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_users_deleted_at_idx ON auth.scim_users USING btree (deleted_at);


--
-- Name: scim_users_external_id_key; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX scim_users_external_id_key ON auth.scim_users USING btree (sso_provider_id, external_id) WHERE ((external_id IS NOT NULL) AND (deleted_at IS NULL));


--
-- Name: scim_users_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_users_id_idx ON auth.scim_users USING btree (sso_provider_id, id) WHERE (deleted_at IS NULL);


--
-- Name: scim_users_sso_provider_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_users_sso_provider_id_idx ON auth.scim_users USING btree (sso_provider_id);


--
-- Name: scim_users_updated_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_users_updated_at_idx ON auth.scim_users USING btree (sso_provider_id, updated_at, id) WHERE (deleted_at IS NULL);


--
-- Name: scim_users_user_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_users_user_id_idx ON auth.scim_users USING btree (user_id);


--
-- Name: scim_users_user_name_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX scim_users_user_name_idx ON auth.scim_users USING btree (sso_provider_id, user_name COLLATE "C", id) WHERE (deleted_at IS NULL);


--
-- Name: scim_users_user_name_key; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX scim_users_user_name_key ON auth.scim_users USING btree (sso_provider_id, user_name) WHERE (deleted_at IS NULL);


--
-- Name: sessions_not_after_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX sessions_not_after_idx ON auth.sessions USING btree (not_after DESC);


--
-- Name: sessions_oauth_client_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX sessions_oauth_client_id_idx ON auth.sessions USING btree (oauth_client_id);


--
-- Name: sessions_user_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX sessions_user_id_idx ON auth.sessions USING btree (user_id);


--
-- Name: sso_domains_domain_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX sso_domains_domain_idx ON auth.sso_domains USING btree (lower(domain));


--
-- Name: sso_domains_sso_provider_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX sso_domains_sso_provider_id_idx ON auth.sso_domains USING btree (sso_provider_id);


--
-- Name: sso_providers_resource_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX sso_providers_resource_id_idx ON auth.sso_providers USING btree (lower(resource_id));


--
-- Name: sso_providers_resource_id_pattern_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX sso_providers_resource_id_pattern_idx ON auth.sso_providers USING btree (resource_id text_pattern_ops);


--
-- Name: unique_phone_factor_per_user; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX unique_phone_factor_per_user ON auth.mfa_factors USING btree (user_id, phone);


--
-- Name: user_id_created_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX user_id_created_at_idx ON auth.sessions USING btree (user_id, created_at);


--
-- Name: users_email_partial_key; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX users_email_partial_key ON auth.users USING btree (email) WHERE (is_sso_user = false);


--
-- Name: INDEX users_email_partial_key; Type: COMMENT; Schema: auth; Owner: -
--

COMMENT ON INDEX auth.users_email_partial_key IS 'Auth: A partial unique index that applies only when is_sso_user is false';


--
-- Name: users_instance_id_email_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX users_instance_id_email_idx ON auth.users USING btree (instance_id, lower((email)::text));


--
-- Name: users_instance_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX users_instance_id_idx ON auth.users USING btree (instance_id);


--
-- Name: users_is_anonymous_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX users_is_anonymous_idx ON auth.users USING btree (is_anonymous);


--
-- Name: webauthn_challenges_expires_at_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX webauthn_challenges_expires_at_idx ON auth.webauthn_challenges USING btree (expires_at);


--
-- Name: webauthn_challenges_user_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX webauthn_challenges_user_id_idx ON auth.webauthn_challenges USING btree (user_id);


--
-- Name: webauthn_credentials_credential_id_key; Type: INDEX; Schema: auth; Owner: -
--

CREATE UNIQUE INDEX webauthn_credentials_credential_id_key ON auth.webauthn_credentials USING btree (credential_id);


--
-- Name: webauthn_credentials_user_id_idx; Type: INDEX; Schema: auth; Owner: -
--

CREATE INDEX webauthn_credentials_user_id_idx ON auth.webauthn_credentials USING btree (user_id);


--
-- Name: idx_agent_personas_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_agent_personas_active ON public.agent_personas USING btree (is_active) WHERE (is_active = true);


--
-- Name: idx_agent_personas_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_agent_personas_key ON public.agent_personas USING btree (key);


--
-- Name: idx_ai_insight_cache_expiry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ai_insight_cache_expiry ON public.ai_insight_cache USING btree (hard_expires_at);


--
-- Name: idx_analytics_events_event_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_analytics_events_event_time ON public.analytics_events USING btree (event, server_ts DESC);


--
-- Name: idx_analytics_events_identity_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_analytics_events_identity_time ON public.analytics_events USING btree (identity_key, server_ts DESC);


--
-- Name: idx_analytics_events_server_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_analytics_events_server_ts ON public.analytics_events USING btree (server_ts);


--
-- Name: idx_article_chunks_article; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_article_chunks_article ON public.article_chunks USING btree (article_id);


--
-- Name: idx_article_chunks_embedding_hnsw; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_article_chunks_embedding_hnsw ON public.article_chunks USING hnsw (embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');


--
-- Name: idx_auth_refresh_families_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_auth_refresh_families_user ON public.auth_refresh_families USING btree (user_id);


--
-- Name: idx_auth_refresh_tokens_family; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_auth_refresh_tokens_family ON public.auth_refresh_tokens USING btree (family_id);


--
-- Name: idx_auth_refresh_tokens_user_expiry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_auth_refresh_tokens_user_expiry ON public.auth_refresh_tokens USING btree (user_id, expires_at);


--
-- Name: idx_book_chapters_book; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_chapters_book ON public.book_chapters USING btree (book_id, chapter_number);


--
-- Name: idx_book_chunks_book; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_chunks_book ON public.book_chunks USING btree (book_id);


--
-- Name: idx_book_chunks_embedding_hnsw; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_book_chunks_embedding_hnsw ON public.book_chunks USING hnsw (embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');


--
-- Name: idx_books_level; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_books_level ON public.books USING btree (level);


--
-- Name: idx_books_rating; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_books_rating ON public.books USING btree (rating DESC);


--
-- Name: idx_chat_messages_session; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_messages_session ON public.chat_messages USING btree (session_id, created_at);


--
-- Name: idx_chat_sessions_free_followup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_sessions_free_followup ON public.chat_sessions USING btree (id) WHERE (free_followup_until IS NOT NULL);


--
-- Name: idx_chat_sessions_saved; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_sessions_saved ON public.chat_sessions USING btree (user_id, is_saved) WHERE (is_saved = true);


--
-- Name: idx_chat_sessions_type; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_sessions_type ON public.chat_sessions USING btree (session_type);


--
-- Name: idx_chat_sessions_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_sessions_user ON public.chat_sessions USING btree (user_id, last_message_at DESC);


--
-- Name: idx_chat_starter_answers_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_starter_answers_day ON public.chat_starter_answers USING btree (answer_date);


--
-- Name: idx_chat_starters_active_scope; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_starters_active_scope ON public.chat_starters USING btree (is_active, scope);


--
-- Name: idx_chat_usage_budget_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_chat_usage_budget_day ON public.chat_usage_budget USING btree (budget_day);


--
-- Name: idx_commodity_cache_symbol; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_commodity_cache_symbol ON public.commodity_cache USING btree (symbol);


--
-- Name: idx_competitor_intel_audit_computed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_competitor_intel_audit_computed_at ON public.competitor_intel_audit USING btree (computed_at DESC);


--
-- Name: idx_competitor_intel_audit_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_competitor_intel_audit_run_id ON public.competitor_intel_audit USING btree (run_id);


--
-- Name: idx_competitor_intel_audit_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_competitor_intel_audit_ticker ON public.competitor_intel_audit USING btree (ticker, computed_at DESC);


--
-- Name: idx_competitor_intel_cache_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_competitor_intel_cache_expires ON public.competitor_intel_cache USING btree (expires_at);


--
-- Name: idx_corporate_action_cache_symbol; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_corporate_action_cache_symbol ON public.corporate_action_cache USING btree (symbol, kind);


--
-- Name: idx_credit_purchases_original_txn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_credit_purchases_original_txn ON public.credit_purchases USING btree (original_transaction_id);


--
-- Name: idx_credit_purchases_txn; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_credit_purchases_txn ON public.credit_purchases USING btree (environment, transaction_id);


--
-- Name: idx_credit_purchases_txn_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_credit_purchases_txn_lookup ON public.credit_purchases USING btree (transaction_id);


--
-- Name: INDEX idx_credit_purchases_txn_lookup; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON INDEX public.idx_credit_purchases_txn_lookup IS 'Serves IAPService.user_id_for_transaction, which looks up a refunded consumable by transaction_id alone. The unique (environment, transaction_id) index cannot serve it — wrong leading column. See migration 121.';


--
-- Name: idx_credit_purchases_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_credit_purchases_user ON public.credit_purchases USING btree (user_id, created_at DESC);


--
-- Name: idx_credit_transactions_feedback_reward_ref; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_credit_transactions_feedback_reward_ref ON public.credit_transactions USING btree (user_id, ref_id) WHERE (reason = 'feedback_reward'::text);


--
-- Name: idx_credit_transactions_reverses; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_credit_transactions_reverses ON public.credit_transactions USING btree (reverses_id) WHERE (reverses_id IS NOT NULL);


--
-- Name: idx_credit_transactions_spend_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_credit_transactions_spend_lookup ON public.credit_transactions USING btree (user_id, ref_id, id DESC) WHERE (delta < 0);


--
-- Name: idx_credit_transactions_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_credit_transactions_user ON public.credit_transactions USING btree (user_id, created_at DESC);


--
-- Name: idx_credit_transactions_user_id_desc; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_credit_transactions_user_id_desc ON public.credit_transactions USING btree (user_id, id DESC);


--
-- Name: idx_crypto_fundamentals_cache_symbol; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crypto_fundamentals_cache_symbol ON public.crypto_fundamentals_cache USING btree (symbol);


--
-- Name: idx_crypto_snapshots_symbol; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_crypto_snapshots_symbol ON public.crypto_snapshots USING btree (symbol);


--
-- Name: idx_dcf_fair_value_history_ticker_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_dcf_fair_value_history_ticker_date ON public.dcf_fair_value_history USING btree (ticker, as_of_date DESC);


--
-- Name: idx_deleted_account_fingerprints_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_deleted_account_fingerprints_expires ON public.deleted_account_fingerprints USING btree (expires_at);


--
-- Name: idx_device_tokens_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_device_tokens_user ON public.device_tokens USING btree (user_id);


--
-- Name: idx_earnings_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_earnings_cache_ticker ON public.earnings_cache USING btree (ticker);


--
-- Name: idx_earnings_filing_cache_report_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_earnings_filing_cache_report_date ON public.earnings_filing_cache USING btree (report_date);


--
-- Name: idx_etf_snapshot_cache_symbol; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_etf_snapshot_cache_symbol ON public.etf_snapshot_cache USING btree (symbol);


--
-- Name: idx_filing_chunks_embedding_hnsw; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_filing_chunks_embedding_hnsw ON public.company_filing_chunks USING hnsw (embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');


--
-- Name: idx_filing_chunks_filing; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_filing_chunks_filing ON public.company_filing_chunks USING btree (ticker, filing_type, fiscal_year);


--
-- Name: idx_filing_chunks_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_filing_chunks_ticker ON public.company_filing_chunks USING btree (ticker);


--
-- Name: idx_filing_chunks_unique; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_filing_chunks_unique ON public.company_filing_chunks USING btree (ticker, filing_type, fiscal_year, COALESCE(fiscal_quarter, 0), chunk_index);


--
-- Name: idx_filing_snapshots_whale; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_filing_snapshots_whale ON public.whale_filing_snapshots USING btree (whale_id, processed_at DESC);


--
-- Name: idx_geopolitical_macro_audit_computed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_geopolitical_macro_audit_computed ON public.geopolitical_macro_audit USING btree (computed_at DESC);


--
-- Name: idx_geopolitical_macro_audit_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_geopolitical_macro_audit_run_id ON public.geopolitical_macro_audit USING btree (run_id);


--
-- Name: idx_geopolitical_macro_cache_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_geopolitical_macro_cache_expires ON public.geopolitical_macro_cache USING btree (expires_at);


--
-- Name: idx_growth_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_growth_cache_ticker ON public.growth_cache USING btree (ticker);


--
-- Name: idx_guest_report_budget_period; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_guest_report_budget_period ON public.guest_report_budget USING btree (period_month);


--
-- Name: idx_health_check_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_health_check_cache_ticker ON public.health_check_cache USING btree (ticker);


--
-- Name: idx_hfq_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_hfq_ticker ON public.hedge_fund_quarters USING btree (ticker);


--
-- Name: idx_holders_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_holders_cache_ticker ON public.holders_cache USING btree (ticker);


--
-- Name: idx_index_cache_symbol; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_index_cache_symbol ON public.index_cache USING btree (symbol);


--
-- Name: idx_industry_dossier_computed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_industry_dossier_computed_at ON public.industry_dossier USING btree (computed_at DESC);


--
-- Name: idx_industry_dossier_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_industry_dossier_lookup ON public.industry_dossier USING btree (industry, expires_at);


--
-- Name: idx_industry_dossier_sector; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_industry_dossier_sector ON public.industry_dossier USING btree (sector);


--
-- Name: idx_industry_moat_benchmarks_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_industry_moat_benchmarks_lookup ON public.industry_moat_benchmarks USING btree (industry);


--
-- Name: idx_industry_override_audit_computed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_industry_override_audit_computed_at ON public.industry_override_audit USING btree (computed_at DESC);


--
-- Name: idx_industry_override_audit_industry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_industry_override_audit_industry ON public.industry_override_audit USING btree (industry, computed_at DESC);


--
-- Name: idx_industry_override_audit_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_industry_override_audit_run_id ON public.industry_override_audit USING btree (run_id);


--
-- Name: idx_ip_intel_audit_computed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ip_intel_audit_computed_at ON public.ip_intel_audit USING btree (computed_at DESC);


--
-- Name: idx_ip_intel_audit_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ip_intel_audit_run_id ON public.ip_intel_audit USING btree (run_id);


--
-- Name: idx_ip_intel_audit_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ip_intel_audit_ticker ON public.ip_intel_audit USING btree (ticker, computed_at DESC);


--
-- Name: idx_ip_intel_cache_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ip_intel_cache_expires ON public.ip_intel_cache USING btree (expires_at);


--
-- Name: idx_learn_narration_jobs_status_lease; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_learn_narration_jobs_status_lease ON public.learn_narration_jobs USING btree (status, lease_until);


--
-- Name: idx_learn_weekly_pieces_kind_published; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_learn_weekly_pieces_kind_published ON public.learn_weekly_pieces USING btree (kind, published_at DESC);


--
-- Name: idx_learn_weekly_pieces_status_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_learn_weekly_pieces_status_due ON public.learn_weekly_pieces USING btree (status, scheduled_publish_at);


--
-- Name: idx_lessons_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_lessons_category ON public.lessons USING btree (category);


--
-- Name: idx_lessons_level; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_lessons_level ON public.lessons USING btree (level, sort_order);


--
-- Name: idx_market_close_snapshot_trade_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_market_close_snapshot_trade_date ON public.market_close_snapshot USING btree (trade_date);


--
-- Name: idx_marketing_assets_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_marketing_assets_run ON public.marketing_assets USING btree (run_id, kind);


--
-- Name: idx_marketing_posts_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_marketing_posts_run ON public.marketing_posts USING btree (run_id);


--
-- Name: idx_marketing_posts_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_marketing_posts_status ON public.marketing_posts USING btree (status, created_at);


--
-- Name: idx_marketing_runs_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_marketing_runs_status ON public.marketing_runs USING btree (status, run_date DESC);


--
-- Name: idx_marketing_scripts_run_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_marketing_scripts_run_date ON public.marketing_scripts USING btree (run_date);


--
-- Name: idx_marketing_studio_items_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_marketing_studio_items_due ON public.marketing_studio_items USING btree (status, run_date);


--
-- Name: idx_moat_intel_audit_computed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_moat_intel_audit_computed_at ON public.moat_intel_audit USING btree (computed_at DESC);


--
-- Name: idx_moat_intel_audit_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_moat_intel_audit_run_id ON public.moat_intel_audit USING btree (run_id);


--
-- Name: idx_moat_intel_audit_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_moat_intel_audit_ticker ON public.moat_intel_audit USING btree (ticker, computed_at DESC);


--
-- Name: idx_moat_intel_cache_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_moat_intel_cache_expires ON public.moat_intel_cache USING btree (expires_at);


--
-- Name: idx_money_move_articles_missing_art; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_money_move_articles_missing_art ON public.money_move_articles USING btree (sort_order) WHERE (image_url IS NULL);


--
-- Name: idx_money_move_articles_slug; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_money_move_articles_slug ON public.money_move_articles USING btree (slug);


--
-- Name: idx_money_move_articles_sort; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_money_move_articles_sort ON public.money_move_articles USING btree (sort_order);


--
-- Name: idx_money_move_articles_title_lower; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_money_move_articles_title_lower ON public.money_move_articles USING btree (lower(title));


--
-- Name: idx_money_moves_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_money_moves_category ON public.money_move_articles USING btree (category);


--
-- Name: idx_news_sentiment_backfill_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_news_sentiment_backfill_due ON public.news_sentiment_backfill USING btree (next_run_at);


--
-- Name: idx_news_sentiment_log_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_news_sentiment_log_day ON public.news_sentiment_log USING btree (et_day);


--
-- Name: idx_news_sentiment_log_scope_day; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_news_sentiment_log_scope_day ON public.news_sentiment_log USING btree (scope, et_day DESC);


--
-- Name: idx_news_sentiment_log_scope_title; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_news_sentiment_log_scope_title ON public.news_sentiment_log USING btree (scope, title_hash) WHERE (title_hash IS NOT NULL);


--
-- Name: idx_notification_events_category_sent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_events_category_sent ON public.notification_events USING btree (user_id, category, sent_at) WHERE (sent_at IS NOT NULL);


--
-- Name: idx_notification_events_claimed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_events_claimed_at ON public.notification_events USING btree (claimed_at);


--
-- Name: idx_notification_events_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_events_due ON public.notification_events USING btree (deliver_after) WHERE (push_state = 'deferred'::text);


--
-- Name: idx_notification_events_inbox; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_events_inbox ON public.notification_events USING btree (user_id, claimed_at DESC);


--
-- Name: idx_notification_events_unread; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_notification_events_unread ON public.notification_events USING btree (user_id) WHERE (read_at IS NULL);


--
-- Name: idx_podcast_episodes_published; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_podcast_episodes_published ON public.podcast_episodes USING btree (published_at DESC);


--
-- Name: idx_portfolio_digest_attempts_portfolio_week; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_portfolio_digest_attempts_portfolio_week ON public.portfolio_digest_attempts USING btree (portfolio_id, week_label);


--
-- Name: idx_portfolio_digest_attempts_user_week; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_portfolio_digest_attempts_user_week ON public.portfolio_digest_attempts USING btree (user_id, week_label);


--
-- Name: idx_portfolio_digest_cache_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_portfolio_digest_cache_lookup ON public.portfolio_digest_cache USING btree (portfolio_id, user_id, computed_at DESC);


--
-- Name: idx_portfolio_digest_cache_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_portfolio_digest_cache_user ON public.portfolio_digest_cache USING btree (user_id);


--
-- Name: idx_portfolio_items_portfolio; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_portfolio_items_portfolio ON public.portfolio_items USING btree (portfolio_id, "position");


--
-- Name: idx_portfolios_one_active_per_user; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_portfolios_one_active_per_user ON public.portfolios USING btree (user_id) WHERE is_active;


--
-- Name: idx_portfolios_user_sort; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_portfolios_user_sort ON public.portfolios USING btree (user_id, sort_order);


--
-- Name: idx_price_alerts_active_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_price_alerts_active_ticker ON public.price_alerts USING btree (ticker) WHERE is_active;


--
-- Name: idx_price_alerts_eval; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_price_alerts_eval ON public.price_alerts USING btree (ticker, is_active, armed);


--
-- Name: idx_price_alerts_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_price_alerts_user ON public.price_alerts USING btree (user_id, created_at DESC);


--
-- Name: idx_price_catalyst_audit_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_price_catalyst_audit_run_id ON public.price_catalyst_audit USING btree (run_id);


--
-- Name: idx_price_catalyst_audit_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_price_catalyst_audit_ticker ON public.price_catalyst_audit USING btree (ticker, computed_at DESC);


--
-- Name: idx_price_catalyst_cache_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_price_catalyst_cache_expires ON public.price_catalyst_cache USING btree (expires_at);


--
-- Name: idx_profit_power_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_profit_power_cache_ticker ON public.profit_power_cache USING btree (ticker);


--
-- Name: idx_push_send_log_sent_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_push_send_log_sent_at ON public.push_send_log USING btree (sent_at);


--
-- Name: idx_reports_completed_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reports_completed_created ON public.research_reports USING btree (created_at DESC) WHERE (status = 'completed'::public.report_status);


--
-- Name: idx_reports_persona; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reports_persona ON public.research_reports USING btree (investor_persona);


--
-- Name: idx_reports_status_pending; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reports_status_pending ON public.research_reports USING btree (status, created_at) WHERE (status = ANY (ARRAY['pending'::public.report_status, 'processing'::public.report_status]));


--
-- Name: idx_reports_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reports_ticker ON public.research_reports USING btree (ticker);


--
-- Name: idx_reports_ticker_persona_completed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reports_ticker_persona_completed ON public.research_reports USING btree (ticker, investor_persona, completed_at DESC) WHERE (status = 'completed'::public.report_status);


--
-- Name: idx_reports_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reports_user ON public.research_reports USING btree (user_id, created_at DESC);


--
-- Name: idx_reports_user_completed; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reports_user_completed ON public.research_reports USING btree (user_id, created_at DESC) WHERE (status = 'completed'::public.report_status);


--
-- Name: idx_reports_user_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_reports_user_status ON public.research_reports USING btree (user_id, status);


--
-- Name: idx_research_reports_cache; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_research_reports_cache ON public.research_reports USING btree (ticker, investor_persona, completed_at DESC) WHERE ((status = 'completed'::public.report_status) AND (ticker_report_data IS NOT NULL));


--
-- Name: INDEX idx_research_reports_cache; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON INDEX public.idx_research_reports_cache IS 'Partial index for ticker report cache lookups. Covers completed reports with stored TickerReportResponse data.';


--
-- Name: idx_research_reports_refund_retry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_research_reports_refund_retry ON public.research_reports USING btree (created_at) WHERE (is_refunded AND ((refund_outcome IS NULL) OR (refund_outcome = 'rpc_failed'::text)));


--
-- Name: idx_revenue_breakdown_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_revenue_breakdown_cache_ticker ON public.revenue_breakdown_cache USING btree (ticker);


--
-- Name: idx_sector_benchmarks_computed_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sector_benchmarks_computed_at ON public.sector_benchmarks USING btree (computed_at);


--
-- Name: idx_sector_benchmarks_industry_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sector_benchmarks_industry_lookup ON public.sector_benchmarks USING btree (industry, metric_name, period_type);


--
-- Name: idx_sector_benchmarks_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_sector_benchmarks_lookup ON public.sector_benchmarks USING btree (sector, metric_name, period_type);


--
-- Name: idx_short_interest_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_short_interest_cache_ticker ON public.short_interest_cache USING btree (ticker);


--
-- Name: idx_signal_of_confidence_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_signal_of_confidence_cache_ticker ON public.signal_of_confidence_cache USING btree (ticker);


--
-- Name: idx_signals_cache_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_signals_cache_lookup ON public.signals_cache USING btree (cache_key, expires_at);


--
-- Name: idx_social_mentions_ticker_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_social_mentions_ticker_date ON public.social_mentions_history USING btree (ticker, snapshot_date DESC);


--
-- Name: idx_stock_fundamentals_cache_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_stock_fundamentals_cache_ticker ON public.stock_fundamentals_cache USING btree (ticker);


--
-- Name: idx_subscription_credit_periods_carried_from; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscription_credit_periods_carried_from ON public.subscription_credit_periods USING btree (carried_from_period_id) WHERE (carried_from_period_id IS NOT NULL);


--
-- Name: idx_subscription_credit_periods_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscription_credit_periods_user ON public.subscription_credit_periods USING btree (user_id, period_end DESC);


--
-- Name: idx_subscription_transactions_lineage; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscription_transactions_lineage ON public.subscription_transactions USING btree (original_transaction_id, period_end);


--
-- Name: idx_subscription_transactions_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscription_transactions_user ON public.subscription_transactions USING btree (user_id) WHERE (user_id IS NOT NULL);


--
-- Name: idx_subscriptions_expiry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscriptions_expiry ON public.subscriptions USING btree (status, current_period_end);


--
-- Name: idx_subscriptions_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_subscriptions_user ON public.subscriptions USING btree (user_id);


--
-- Name: idx_terms_acceptances_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_terms_acceptances_user ON public.terms_acceptances USING btree (user_id, accepted_at DESC);


--
-- Name: idx_theme_daily_insights_latest; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_theme_daily_insights_latest ON public.theme_daily_insights USING btree (slug, as_of DESC);


--
-- Name: idx_theme_rotation_decisions_history; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_theme_rotation_decisions_history ON public.theme_rotation_decisions USING btree (slug, ticker, run_month DESC);


--
-- Name: idx_theme_rotation_decisions_run; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_theme_rotation_decisions_run ON public.theme_rotation_decisions USING btree (run_id);


--
-- Name: idx_theme_rotation_runs_mode_status_month; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_theme_rotation_runs_mode_status_month ON public.theme_rotation_runs USING btree (mode, status, run_month DESC);


--
-- Name: idx_ticker_data_cache_cached_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ticker_data_cache_cached_at ON public.ticker_data_cache USING btree (cached_at DESC);


--
-- Name: idx_ticker_news_cache_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ticker_news_cache_expires ON public.ticker_news_cache USING btree (expires_at);


--
-- Name: idx_ticker_news_cache_ticker_expires; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ticker_news_cache_ticker_expires ON public.ticker_news_cache USING btree (ticker, expires_at DESC);


--
-- Name: idx_ticker_report_cache_cached_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ticker_report_cache_cached_at ON public.ticker_report_cache USING btree (cached_at DESC);


--
-- Name: idx_ticker_volatility_cache_expiry; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_ticker_volatility_cache_expiry ON public.ticker_volatility_cache USING btree (expires_at);


--
-- Name: idx_trending_themes_active_sort; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_trending_themes_active_sort ON public.trending_themes USING btree (is_active, sort_order);


--
-- Name: idx_trending_themes_slug; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX idx_trending_themes_slug ON public.trending_themes USING btree (slug);


--
-- Name: idx_trillion_club_companies_published; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_trillion_club_companies_published ON public.trillion_club_companies USING btree (published, is_member);


--
-- Name: idx_trillion_club_filings_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_trillion_club_filings_recent ON public.trillion_club_filings USING btree (cik, period DESC);


--
-- Name: idx_trillion_club_stake_findings_company_investee; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_trillion_club_stake_findings_company_investee ON public.trillion_club_stake_findings USING btree (company_slug, investee_cik);


--
-- Name: idx_trillion_club_stake_findings_status_notified; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_trillion_club_stake_findings_status_notified ON public.trillion_club_stake_findings USING btree (status, notified_at);


--
-- Name: idx_trillion_club_stakes_company; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_trillion_club_stakes_company ON public.trillion_club_stakes USING btree (company_slug, published, sort_order);


--
-- Name: idx_updates_insight_state_due; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_updates_insight_state_due ON public.updates_insight_state USING btree (last_evaluated_at) WHERE (claim_at IS NULL);


--
-- Name: idx_updates_insight_state_watch; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_updates_insight_state_watch ON public.updates_insight_state USING btree (watch_count DESC);


--
-- Name: idx_user_credits_paid_period; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_credits_paid_period ON public.user_credits USING btree (paid_period_id) WHERE (paid_period_id IS NOT NULL);


--
-- Name: idx_user_credits_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_credits_user ON public.user_credits USING btree (user_id);


--
-- Name: idx_user_learn_progress_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_learn_progress_lookup ON public.user_learn_progress USING btree (user_id, content_type);


--
-- Name: idx_user_memory_facts_recent; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_user_memory_facts_recent ON public.user_memory_facts USING btree (user_id, updated_at DESC);


--
-- Name: idx_users_canonical_email; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_users_canonical_email ON public.users USING btree (public.canonical_account_email(email));


--
-- Name: idx_users_email; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_users_email ON public.users USING btree (email);


--
-- Name: idx_users_is_admin; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_users_is_admin ON public.users USING btree (id) WHERE is_admin;


--
-- Name: idx_users_tier; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_users_tier ON public.users USING btree (tier);


--
-- Name: idx_watchlist_items_added_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_watchlist_items_added_at ON public.watchlist_items USING btree (added_at DESC);


--
-- Name: idx_watchlist_items_needs_enrich; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_watchlist_items_needs_enrich ON public.watchlist_items USING btree (user_id) WHERE (sector IS NULL);


--
-- Name: idx_watchlist_items_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_watchlist_items_ticker ON public.watchlist_items USING btree (ticker);


--
-- Name: idx_watchlist_items_ticker_norm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_watchlist_items_ticker_norm ON public.watchlist_items USING btree (upper(btrim(ticker)));


--
-- Name: idx_watchlist_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_watchlist_user ON public.watchlist_items USING btree (user_id);


--
-- Name: idx_watchlist_user_added; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_watchlist_user_added ON public.watchlist_items USING btree (user_id, added_at DESC);


--
-- Name: idx_whale_alerts_active; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_alerts_active ON public.whale_alerts USING btree (is_active, created_at DESC) WHERE (is_active = true);


--
-- Name: idx_whale_alerts_expires_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_alerts_expires_at ON public.whale_alerts USING btree (expires_at) WHERE (expires_at IS NOT NULL);


--
-- Name: idx_whale_alerts_whale; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_alerts_whale ON public.whale_alerts USING btree (whale_id) WHERE (whale_id IS NOT NULL);


--
-- Name: idx_whale_follows_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_follows_user ON public.whale_follows USING btree (user_id);


--
-- Name: idx_whale_follows_whale; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_follows_whale ON public.whale_follows USING btree (whale_id);


--
-- Name: idx_whale_holdings_ticker; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_holdings_ticker ON public.whale_holdings USING btree (ticker);


--
-- Name: idx_whale_holdings_whale; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_holdings_whale ON public.whale_holdings USING btree (whale_id);


--
-- Name: idx_whale_profile_cache_ts; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_profile_cache_ts ON public.whale_profile_cache USING btree (cached_at DESC);


--
-- Name: idx_whale_sectors_whale; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_sectors_whale ON public.whale_sector_allocations USING btree (whale_id);


--
-- Name: idx_whale_trade_groups_whale; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_trade_groups_whale ON public.whale_trade_groups USING btree (whale_id, created_at DESC);


--
-- Name: idx_whale_trades_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_trades_created_at ON public.whale_trades USING btree (created_at DESC);


--
-- Name: idx_whale_trades_group; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_trades_group ON public.whale_trades USING btree (trade_group_id);


--
-- Name: idx_whale_trades_ticker_created; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_trades_ticker_created ON public.whale_trades USING btree (ticker, created_at DESC);


--
-- Name: idx_whale_trades_whale; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whale_trades_whale ON public.whale_trades USING btree (whale_id, created_at DESC);


--
-- Name: idx_whales_category; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whales_category ON public.whales USING btree (category);


--
-- Name: idx_whales_last_activity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whales_last_activity ON public.whales USING btree (last_activity_date NULLS FIRST);


--
-- Name: idx_whales_last_hydrated_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whales_last_hydrated_at ON public.whales USING btree (last_hydrated_at NULLS FIRST);


--
-- Name: idx_whales_name; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_whales_name ON public.whales USING btree (name);


--
-- Name: idx_widget_holdings_grants_dead_since; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_widget_holdings_grants_dead_since ON public.widget_holdings_grants USING btree (COALESCE(revoked_at, expires_at));


--
-- Name: idx_widget_holdings_grants_push_head; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_widget_holdings_grants_push_head ON public.widget_holdings_grants USING btree (last_head_ticker) WHERE ((push_token IS NOT NULL) AND (revoked_at IS NULL));


--
-- Name: idx_widget_holdings_grants_sid_live; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_widget_holdings_grants_sid_live ON public.widget_holdings_grants USING btree (sid) WHERE (revoked_at IS NULL);


--
-- Name: idx_widget_holdings_grants_superseded_live; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_widget_holdings_grants_superseded_live ON public.widget_holdings_grants USING btree (superseded_by) WHERE ((superseded_by IS NOT NULL) AND (revoked_at IS NULL));


--
-- Name: idx_widget_holdings_grants_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_widget_holdings_grants_user ON public.widget_holdings_grants USING btree (user_id);


--
-- Name: idx_widget_holdings_grants_user_live; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_widget_holdings_grants_user_live ON public.widget_holdings_grants USING btree (user_id, created_at DESC) WHERE (revoked_at IS NULL);


--
-- Name: subscriptions_original_transaction_id_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX subscriptions_original_transaction_id_key ON public.subscriptions USING btree (original_transaction_id);


--
-- Name: uq_commodity_cache_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_commodity_cache_key ON public.commodity_cache USING btree (cache_key);


--
-- Name: uq_index_cache_key; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_index_cache_key ON public.index_cache USING btree (cache_key);


--
-- Name: uq_marketing_studio_items_slot; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_marketing_studio_items_slot ON public.marketing_studio_items USING btree (run_date, lane) WHERE ((status <> 'cancelled'::text) OR (run_id IS NOT NULL));


--
-- Name: uq_theme_rotation_runs_month_mode; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_theme_rotation_runs_month_mode ON public.theme_rotation_runs USING btree (run_month, mode) WHERE (mode = ANY (ARRAY['live'::text, 'dry_run'::text]));


--
-- Name: uq_whale_trade_groups_whale_date; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_whale_trade_groups_whale_date ON public.whale_trade_groups USING btree (whale_id, date);


--
-- Name: uq_whale_trades_group_ticker_action_date; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_whale_trades_group_ticker_action_date ON public.whale_trades USING btree (trade_group_id, ticker, action, date);


--
-- Name: INDEX uq_whale_trades_group_ticker_action_date; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON INDEX public.uq_whale_trades_group_ticker_action_date IS 'Natural identity of a whale trade. Deliberately NOT partial: a partial unique index cannot be inferred by ON CONFLICT (cols), which is the only form PostgREST can emit.';


--
-- Name: uq_whales_cik; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_whales_cik ON public.whales USING btree (cik) WHERE (cik IS NOT NULL);


--
-- Name: uq_widget_holdings_grants_push_token; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_widget_holdings_grants_push_token ON public.widget_holdings_grants USING btree (push_token) WHERE (push_token IS NOT NULL);


--
-- Name: ix_realtime_subscription_entity; Type: INDEX; Schema: realtime; Owner: -
--

CREATE INDEX ix_realtime_subscription_entity ON realtime.subscription USING btree (entity);


--
-- Name: messages_replay_index; Type: INDEX; Schema: realtime; Owner: -
--

CREATE INDEX messages_replay_index ON ONLY realtime.messages USING btree (topic, inserted_at DESC, COALESCE(expires_at, 'infinity'::timestamp without time zone)) WHERE ((extension = 'broadcast'::text) AND (private = true));


--
-- Name: subscription_subscription_id_entity_filters_hash_key; Type: INDEX; Schema: realtime; Owner: -
--

CREATE UNIQUE INDEX subscription_subscription_id_entity_filters_hash_key ON realtime.subscription USING btree (subscription_id, entity, realtime.filters_hash(filters), action_filter, COALESCE(selected_columns, '{}'::text[]));


--
-- Name: bname; Type: INDEX; Schema: storage; Owner: -
--

CREATE UNIQUE INDEX bname ON storage.buckets USING btree (name);


--
-- Name: bucket_lifecycle_states_due_idx; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX bucket_lifecycle_states_due_idx ON storage.bucket_lifecycle_states USING btree (next_run_at, bucket_id) WHERE (next_run_at IS NOT NULL);


--
-- Name: buckets_analytics_unique_name_idx; Type: INDEX; Schema: storage; Owner: -
--

CREATE UNIQUE INDEX buckets_analytics_unique_name_idx ON storage.buckets_analytics USING btree (name) WHERE (deleted_at IS NULL);


--
-- Name: idx_multipart_uploads_list; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX idx_multipart_uploads_list ON storage.s3_multipart_uploads USING btree (bucket_id, key, created_at);


--
-- Name: idx_multipart_uploads_parts_upload_part; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX idx_multipart_uploads_parts_upload_part ON storage.s3_multipart_uploads_parts USING btree (upload_id, part_number);


--
-- Name: idx_objects_bucket_id_name; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX idx_objects_bucket_id_name ON storage.objects USING btree (bucket_id, name COLLATE "C");


--
-- Name: idx_objects_bucket_id_name_lower; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX idx_objects_bucket_id_name_lower ON storage.objects USING btree (bucket_id, lower(name) COLLATE "C");


--
-- Name: idx_objects_current_version; Type: INDEX; Schema: storage; Owner: -
--

CREATE UNIQUE INDEX idx_objects_current_version ON storage.objects USING btree (bucket_id, name COLLATE "C") WHERE (archived_at IS NULL);


--
-- Name: idx_objects_delete_markers; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX idx_objects_delete_markers ON storage.objects USING btree (bucket_id, name COLLATE "C") WHERE is_delete_marker;


--
-- Name: idx_objects_null_version; Type: INDEX; Schema: storage; Owner: -
--

CREATE UNIQUE INDEX idx_objects_null_version ON storage.objects USING btree (bucket_id, name COLLATE "C") WHERE (NOT is_versioned);


--
-- Name: lifecycle_abandoned_artifacts_attempted_at_idx; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX lifecycle_abandoned_artifacts_attempted_at_idx ON storage.lifecycle_abandoned_artifacts USING btree (attempted_at);


--
-- Name: name_prefix_search; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX name_prefix_search ON storage.objects USING btree (name text_pattern_ops);


--
-- Name: objects_archived_due_idx; Type: INDEX; Schema: storage; Owner: -
--

CREATE INDEX objects_archived_due_idx ON storage.objects USING btree (bucket_id, archived_at, name COLLATE "C") INCLUDE (id, version, is_delete_marker) WHERE (archived_at IS NOT NULL);


--
-- Name: objects_archived_order_uq; Type: INDEX; Schema: storage; Owner: -
--

CREATE UNIQUE INDEX objects_archived_order_uq ON storage.objects USING btree (bucket_id, name COLLATE "C", archived_at) WHERE (archived_at IS NOT NULL);


--
-- Name: objects_bucket_id_name_version_key; Type: INDEX; Schema: storage; Owner: -
--

CREATE UNIQUE INDEX objects_bucket_id_name_version_key ON storage.objects USING btree (bucket_id, name COLLATE "C", version) NULLS NOT DISTINCT;


--
-- Name: vector_indexes_name_bucket_id_idx; Type: INDEX; Schema: storage; Owner: -
--

CREATE UNIQUE INDEX vector_indexes_name_bucket_id_idx ON storage.vector_indexes USING btree (name, bucket_id);


--
-- Name: users on_auth_user_created; Type: TRIGGER; Schema: auth; Owner: -
--

CREATE TRIGGER on_auth_user_created AFTER INSERT ON auth.users FOR EACH ROW EXECUTE FUNCTION public.handle_new_auth_user();


--
-- Name: users on_auth_user_email_changed; Type: TRIGGER; Schema: auth; Owner: -
--

CREATE TRIGGER on_auth_user_email_changed AFTER UPDATE OF email ON auth.users FOR EACH ROW WHEN (((old.email)::text IS DISTINCT FROM (new.email)::text)) EXECUTE FUNCTION public.sync_public_user_email();


--
-- Name: users trg_withhold_returning_welcome; Type: TRIGGER; Schema: auth; Owner: -
--

CREATE CONSTRAINT TRIGGER trg_withhold_returning_welcome AFTER INSERT ON auth.users DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION public.withhold_returning_welcome_credits();


--
-- Name: subscriptions subscriptions_max_period_end; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER subscriptions_max_period_end BEFORE INSERT OR UPDATE ON public.subscriptions FOR EACH ROW EXECUTE FUNCTION public.subscriptions_keep_max_period_end();


--
-- Name: agent_personas trg_agent_personas_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_agent_personas_updated_at BEFORE UPDATE ON public.agent_personas FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();


--
-- Name: auth_refresh_families trg_auth_refresh_families_revoke_widget_grants; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_auth_refresh_families_revoke_widget_grants AFTER UPDATE OF revoked_at ON public.auth_refresh_families FOR EACH ROW WHEN (((old.revoked_at IS NULL) AND (new.revoked_at IS NOT NULL))) EXECUTE FUNCTION public._revoke_widget_grants_for_session();


--
-- Name: chat_messages trg_chat_message_count; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_chat_message_count AFTER INSERT ON public.chat_messages FOR EACH ROW EXECUTE FUNCTION public.increment_chat_message_count();


--
-- Name: users trg_create_user_credits; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_create_user_credits AFTER INSERT ON public.users FOR EACH ROW EXECUTE FUNCTION public.create_user_credits();


--
-- Name: user_credits trg_user_credits_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_user_credits_updated_at BEFORE UPDATE ON public.user_credits FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();


--
-- Name: users trg_users_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_users_updated_at BEFORE UPDATE ON public.users FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();


--
-- Name: whale_follows trg_whale_follow_decrement; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_whale_follow_decrement AFTER DELETE ON public.whale_follows FOR EACH ROW EXECUTE FUNCTION public.update_whale_followers_count();


--
-- Name: whale_follows trg_whale_follow_increment; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_whale_follow_increment AFTER INSERT ON public.whale_follows FOR EACH ROW EXECUTE FUNCTION public.update_whale_followers_count();


--
-- Name: whale_filing_snapshots trg_whale_snapshot_touch; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_whale_snapshot_touch BEFORE UPDATE ON public.whale_filing_snapshots FOR EACH ROW EXECUTE FUNCTION public.touch_whale_snapshot_processed_at();


--
-- Name: whales trg_whales_updated_at; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_whales_updated_at BEFORE UPDATE ON public.whales FOR EACH ROW EXECUTE FUNCTION public.update_updated_at_column();


--
-- Name: users users_purge_ownerless_subscription_transactions; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER users_purge_ownerless_subscription_transactions BEFORE DELETE ON public.users FOR EACH ROW EXECUTE FUNCTION public.purge_ownerless_subscription_transactions();


--
-- Name: subscription tr_check_filters; Type: TRIGGER; Schema: realtime; Owner: -
--

CREATE TRIGGER tr_check_filters BEFORE INSERT OR UPDATE ON realtime.subscription FOR EACH ROW EXECUTE FUNCTION realtime.subscription_check_filters();


--
-- Name: buckets enforce_bucket_name_length_trigger; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER enforce_bucket_name_length_trigger BEFORE INSERT OR UPDATE OF name ON storage.buckets FOR EACH ROW EXECUTE FUNCTION storage.enforce_bucket_name_length();


--
-- Name: buckets enforce_versioning_status_transition; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER enforce_versioning_status_transition BEFORE UPDATE OF versioning_status ON storage.buckets FOR EACH ROW EXECUTE FUNCTION storage.enforce_versioning_status_transition();


--
-- Name: buckets protect_active_lifecycle_states; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER protect_active_lifecycle_states BEFORE DELETE ON storage.buckets FOR EACH ROW EXECUTE FUNCTION storage.protect_active_lifecycle_states();


--
-- Name: buckets protect_bucket_control_insert; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER protect_bucket_control_insert BEFORE INSERT ON storage.buckets FOR EACH ROW EXECUTE FUNCTION storage.protect_bucket_control_columns('service_role');


--
-- Name: buckets protect_bucket_control_update; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER protect_bucket_control_update BEFORE UPDATE OF lifecycle_configuration, lifecycle_configuration_generation ON storage.buckets FOR EACH ROW EXECUTE FUNCTION storage.protect_bucket_control_columns();


--
-- Name: buckets protect_bucket_control_update_role; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER protect_bucket_control_update_role AFTER UPDATE OF lifecycle_configuration, lifecycle_configuration_generation ON storage.buckets FOR EACH ROW EXECUTE FUNCTION storage.enforce_bucket_lifecycle_service_role('service_role');


--
-- Name: buckets protect_buckets_delete; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER protect_buckets_delete BEFORE DELETE ON storage.buckets FOR EACH STATEMENT EXECUTE FUNCTION storage.protect_delete();


--
-- Name: objects protect_objects_delete; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER protect_objects_delete BEFORE DELETE ON storage.objects FOR EACH STATEMENT EXECUTE FUNCTION storage.protect_delete();


--
-- Name: objects update_objects_updated_at; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER update_objects_updated_at BEFORE UPDATE ON storage.objects FOR EACH ROW EXECUTE FUNCTION storage.update_updated_at_column();


--
-- Name: buckets wake_lifecycle_on_policy_write; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER wake_lifecycle_on_policy_write AFTER INSERT OR UPDATE OF lifecycle_configuration_generation ON storage.buckets FOR EACH ROW EXECUTE FUNCTION storage.wake_lifecycle_state();


--
-- Name: buckets wake_lifecycle_on_versioning_enable; Type: TRIGGER; Schema: storage; Owner: -
--

CREATE TRIGGER wake_lifecycle_on_versioning_enable AFTER UPDATE OF versioning_status ON storage.buckets FOR EACH ROW WHEN ((new.lifecycle_configuration IS NOT NULL)) EXECUTE FUNCTION storage.wake_lifecycle_state();


--
-- Name: identities identities_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.identities
    ADD CONSTRAINT identities_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: mfa_amr_claims mfa_amr_claims_session_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_amr_claims
    ADD CONSTRAINT mfa_amr_claims_session_id_fkey FOREIGN KEY (session_id) REFERENCES auth.sessions(id) ON DELETE CASCADE;


--
-- Name: mfa_challenges mfa_challenges_auth_factor_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_challenges
    ADD CONSTRAINT mfa_challenges_auth_factor_id_fkey FOREIGN KEY (factor_id) REFERENCES auth.mfa_factors(id) ON DELETE CASCADE;


--
-- Name: mfa_factors mfa_factors_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_factors
    ADD CONSTRAINT mfa_factors_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: mfa_recovery_code_sets mfa_recovery_code_sets_mfa_factor_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_recovery_code_sets
    ADD CONSTRAINT mfa_recovery_code_sets_mfa_factor_id_fkey FOREIGN KEY (mfa_factor_id) REFERENCES auth.mfa_factors(id) ON DELETE CASCADE;


--
-- Name: mfa_recovery_code_sets mfa_recovery_code_sets_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_recovery_code_sets
    ADD CONSTRAINT mfa_recovery_code_sets_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: mfa_recovery_codes mfa_recovery_codes_mfa_recovery_code_set_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.mfa_recovery_codes
    ADD CONSTRAINT mfa_recovery_codes_mfa_recovery_code_set_id_fkey FOREIGN KEY (mfa_recovery_code_set_id) REFERENCES auth.mfa_recovery_code_sets(id) ON DELETE CASCADE;


--
-- Name: oauth_authorizations oauth_authorizations_client_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_authorizations
    ADD CONSTRAINT oauth_authorizations_client_id_fkey FOREIGN KEY (client_id) REFERENCES auth.oauth_clients(id) ON DELETE CASCADE;


--
-- Name: oauth_authorizations oauth_authorizations_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_authorizations
    ADD CONSTRAINT oauth_authorizations_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: oauth_consents oauth_consents_client_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_consents
    ADD CONSTRAINT oauth_consents_client_id_fkey FOREIGN KEY (client_id) REFERENCES auth.oauth_clients(id) ON DELETE CASCADE;


--
-- Name: oauth_consents oauth_consents_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.oauth_consents
    ADD CONSTRAINT oauth_consents_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: one_time_tokens one_time_tokens_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.one_time_tokens
    ADD CONSTRAINT one_time_tokens_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: refresh_tokens refresh_tokens_session_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.refresh_tokens
    ADD CONSTRAINT refresh_tokens_session_id_fkey FOREIGN KEY (session_id) REFERENCES auth.sessions(id) ON DELETE CASCADE;


--
-- Name: saml_providers saml_providers_sso_provider_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.saml_providers
    ADD CONSTRAINT saml_providers_sso_provider_id_fkey FOREIGN KEY (sso_provider_id) REFERENCES auth.sso_providers(id) ON DELETE CASCADE;


--
-- Name: saml_relay_states saml_relay_states_flow_state_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.saml_relay_states
    ADD CONSTRAINT saml_relay_states_flow_state_id_fkey FOREIGN KEY (flow_state_id) REFERENCES auth.flow_state(id) ON DELETE CASCADE;


--
-- Name: saml_relay_states saml_relay_states_sso_provider_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.saml_relay_states
    ADD CONSTRAINT saml_relay_states_sso_provider_id_fkey FOREIGN KEY (sso_provider_id) REFERENCES auth.sso_providers(id) ON DELETE CASCADE;


--
-- Name: scim_tokens scim_tokens_sso_provider_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.scim_tokens
    ADD CONSTRAINT scim_tokens_sso_provider_id_fkey FOREIGN KEY (sso_provider_id) REFERENCES auth.sso_providers(id) ON DELETE CASCADE;


--
-- Name: scim_users scim_users_sso_provider_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.scim_users
    ADD CONSTRAINT scim_users_sso_provider_id_fkey FOREIGN KEY (sso_provider_id) REFERENCES auth.sso_providers(id) ON DELETE CASCADE;


--
-- Name: scim_users scim_users_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.scim_users
    ADD CONSTRAINT scim_users_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE SET NULL;


--
-- Name: sessions sessions_oauth_client_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.sessions
    ADD CONSTRAINT sessions_oauth_client_id_fkey FOREIGN KEY (oauth_client_id) REFERENCES auth.oauth_clients(id) ON DELETE CASCADE;


--
-- Name: sessions sessions_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.sessions
    ADD CONSTRAINT sessions_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: sso_domains sso_domains_sso_provider_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.sso_domains
    ADD CONSTRAINT sso_domains_sso_provider_id_fkey FOREIGN KEY (sso_provider_id) REFERENCES auth.sso_providers(id) ON DELETE CASCADE;


--
-- Name: webauthn_challenges webauthn_challenges_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.webauthn_challenges
    ADD CONSTRAINT webauthn_challenges_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: webauthn_credentials webauthn_credentials_user_id_fkey; Type: FK CONSTRAINT; Schema: auth; Owner: -
--

ALTER TABLE ONLY auth.webauthn_credentials
    ADD CONSTRAINT webauthn_credentials_user_id_fkey FOREIGN KEY (user_id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: apple_sign_in_grants apple_sign_in_grants_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.apple_sign_in_grants
    ADD CONSTRAINT apple_sign_in_grants_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: auth_refresh_families auth_refresh_families_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_refresh_families
    ADD CONSTRAINT auth_refresh_families_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: auth_refresh_tokens auth_refresh_tokens_family_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_refresh_tokens
    ADD CONSTRAINT auth_refresh_tokens_family_id_fkey FOREIGN KEY (family_id) REFERENCES public.auth_refresh_families(family_id) ON DELETE CASCADE;


--
-- Name: auth_refresh_tokens auth_refresh_tokens_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.auth_refresh_tokens
    ADD CONSTRAINT auth_refresh_tokens_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: book_chapters book_chapters_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_chapters
    ADD CONSTRAINT book_chapters_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.books(id) ON DELETE CASCADE;


--
-- Name: book_chunks book_chunks_book_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.book_chunks
    ADD CONSTRAINT book_chunks_book_id_fkey FOREIGN KEY (book_id) REFERENCES public.books(id) ON DELETE CASCADE;


--
-- Name: chat_messages chat_messages_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chat_messages
    ADD CONSTRAINT chat_messages_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.chat_sessions(id) ON DELETE CASCADE;


--
-- Name: credit_purchases credit_purchases_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.credit_purchases
    ADD CONSTRAINT credit_purchases_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: device_tokens device_tokens_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_tokens
    ADD CONSTRAINT device_tokens_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: learn_narration_jobs learn_narration_jobs_piece_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.learn_narration_jobs
    ADD CONSTRAINT learn_narration_jobs_piece_id_fkey FOREIGN KEY (piece_id) REFERENCES public.learn_weekly_pieces(id) ON DELETE CASCADE;


--
-- Name: marketing_assets marketing_assets_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_assets
    ADD CONSTRAINT marketing_assets_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.marketing_runs(id) ON DELETE RESTRICT;


--
-- Name: marketing_posts marketing_posts_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_posts
    ADD CONSTRAINT marketing_posts_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.marketing_runs(id) ON DELETE RESTRICT;


--
-- Name: marketing_runs marketing_runs_replaces_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_runs
    ADD CONSTRAINT marketing_runs_replaces_run_id_fkey FOREIGN KEY (replaces_run_id) REFERENCES public.marketing_runs(id) ON DELETE RESTRICT;


--
-- Name: marketing_scripts marketing_scripts_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_scripts
    ADD CONSTRAINT marketing_scripts_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.marketing_runs(id) ON DELETE RESTRICT;


--
-- Name: marketing_studio_items marketing_studio_items_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.marketing_studio_items
    ADD CONSTRAINT marketing_studio_items_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.marketing_runs(id) ON DELETE RESTRICT;


--
-- Name: notification_events notification_events_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notification_events
    ADD CONSTRAINT notification_events_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: podcast_episodes podcast_episodes_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.podcast_episodes
    ADD CONSTRAINT podcast_episodes_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.marketing_runs(id) ON DELETE SET NULL;


--
-- Name: portfolio_amount_basis portfolio_amount_basis_portfolio_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_amount_basis
    ADD CONSTRAINT portfolio_amount_basis_portfolio_id_fkey FOREIGN KEY (portfolio_id) REFERENCES public.portfolios(id) ON DELETE CASCADE;


--
-- Name: portfolio_digest_attempts portfolio_digest_attempts_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_attempts
    ADD CONSTRAINT portfolio_digest_attempts_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: portfolio_digest_cache portfolio_digest_cache_portfolio_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_cache
    ADD CONSTRAINT portfolio_digest_cache_portfolio_id_fkey FOREIGN KEY (portfolio_id) REFERENCES public.portfolios(id) ON DELETE CASCADE;


--
-- Name: portfolio_digest_cache portfolio_digest_cache_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_cache
    ADD CONSTRAINT portfolio_digest_cache_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: portfolio_digest_schedule portfolio_digest_schedule_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_digest_schedule
    ADD CONSTRAINT portfolio_digest_schedule_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: portfolio_items portfolio_items_portfolio_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.portfolio_items
    ADD CONSTRAINT portfolio_items_portfolio_id_fkey FOREIGN KEY (portfolio_id) REFERENCES public.portfolios(id) ON DELETE CASCADE;


--
-- Name: price_alerts price_alerts_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.price_alerts
    ADD CONSTRAINT price_alerts_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: subscription_credit_periods subscription_credit_periods_carried_from_period_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_credit_periods
    ADD CONSTRAINT subscription_credit_periods_carried_from_period_id_fkey FOREIGN KEY (carried_from_period_id) REFERENCES public.subscription_credit_periods(id) ON DELETE SET NULL;


--
-- Name: subscription_credit_periods subscription_credit_periods_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_credit_periods
    ADD CONSTRAINT subscription_credit_periods_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: subscription_transactions subscription_transactions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscription_transactions
    ADD CONSTRAINT subscription_transactions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: subscriptions subscriptions_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriptions
    ADD CONSTRAINT subscriptions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: terms_acceptances terms_acceptances_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.terms_acceptances
    ADD CONSTRAINT terms_acceptances_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: theme_rotation_decisions theme_rotation_decisions_run_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.theme_rotation_decisions
    ADD CONSTRAINT theme_rotation_decisions_run_id_fkey FOREIGN KEY (run_id) REFERENCES public.theme_rotation_runs(id) ON DELETE CASCADE;


--
-- Name: trillion_club_stake_findings trillion_club_stake_findings_company_slug_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_stake_findings
    ADD CONSTRAINT trillion_club_stake_findings_company_slug_fkey FOREIGN KEY (company_slug) REFERENCES public.trillion_club_companies(slug) ON UPDATE CASCADE ON DELETE CASCADE;


--
-- Name: trillion_club_stake_findings trillion_club_stake_findings_stake_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_stake_findings
    ADD CONSTRAINT trillion_club_stake_findings_stake_id_fkey FOREIGN KEY (stake_id) REFERENCES public.trillion_club_stakes(id) ON DELETE SET NULL;


--
-- Name: trillion_club_stakes trillion_club_stakes_company_slug_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.trillion_club_stakes
    ADD CONSTRAINT trillion_club_stakes_company_slug_fkey FOREIGN KEY (company_slug) REFERENCES public.trillion_club_companies(slug) ON UPDATE CASCADE ON DELETE CASCADE;


--
-- Name: user_credits user_credits_paid_period_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_credits
    ADD CONSTRAINT user_credits_paid_period_id_fkey FOREIGN KEY (paid_period_id) REFERENCES public.subscription_credit_periods(id) ON DELETE SET NULL;


--
-- Name: user_credits user_credits_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_credits
    ADD CONSTRAINT user_credits_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: user_memory_facts user_memory_facts_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_memory_facts
    ADD CONSTRAINT user_memory_facts_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: user_settings user_settings_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_settings
    ADD CONSTRAINT user_settings_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: users users_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_id_fkey FOREIGN KEY (id) REFERENCES auth.users(id) ON DELETE CASCADE;


--
-- Name: whale_alerts whale_alerts_whale_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_alerts
    ADD CONSTRAINT whale_alerts_whale_id_fkey FOREIGN KEY (whale_id) REFERENCES public.whales(id) ON DELETE CASCADE;


--
-- Name: whale_filing_snapshots whale_filing_snapshots_whale_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_filing_snapshots
    ADD CONSTRAINT whale_filing_snapshots_whale_id_fkey FOREIGN KEY (whale_id) REFERENCES public.whales(id) ON DELETE CASCADE;


--
-- Name: whale_follows whale_follows_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_follows
    ADD CONSTRAINT whale_follows_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: whale_follows whale_follows_whale_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_follows
    ADD CONSTRAINT whale_follows_whale_id_fkey FOREIGN KEY (whale_id) REFERENCES public.whales(id) ON DELETE CASCADE;


--
-- Name: whale_holdings whale_holdings_whale_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_holdings
    ADD CONSTRAINT whale_holdings_whale_id_fkey FOREIGN KEY (whale_id) REFERENCES public.whales(id) ON DELETE CASCADE;


--
-- Name: whale_profile_cache whale_profile_cache_whale_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_profile_cache
    ADD CONSTRAINT whale_profile_cache_whale_id_fkey FOREIGN KEY (whale_id) REFERENCES public.whales(id) ON DELETE CASCADE;


--
-- Name: whale_sector_allocations whale_sector_allocations_whale_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_sector_allocations
    ADD CONSTRAINT whale_sector_allocations_whale_id_fkey FOREIGN KEY (whale_id) REFERENCES public.whales(id) ON DELETE CASCADE;


--
-- Name: whale_trade_groups whale_trade_groups_whale_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_trade_groups
    ADD CONSTRAINT whale_trade_groups_whale_id_fkey FOREIGN KEY (whale_id) REFERENCES public.whales(id) ON DELETE CASCADE;


--
-- Name: whale_trades whale_trades_trade_group_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_trades
    ADD CONSTRAINT whale_trades_trade_group_id_fkey FOREIGN KEY (trade_group_id) REFERENCES public.whale_trade_groups(id) ON DELETE SET NULL;


--
-- Name: whale_trades whale_trades_whale_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.whale_trades
    ADD CONSTRAINT whale_trades_whale_id_fkey FOREIGN KEY (whale_id) REFERENCES public.whales(id) ON DELETE CASCADE;


--
-- Name: widget_holdings_grants widget_holdings_grants_user_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.widget_holdings_grants
    ADD CONSTRAINT widget_holdings_grants_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: bucket_lifecycle_states bucket_lifecycle_states_bucket_id_fkey; Type: FK CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.bucket_lifecycle_states
    ADD CONSTRAINT bucket_lifecycle_states_bucket_id_fkey FOREIGN KEY (bucket_id) REFERENCES storage.buckets(id) ON DELETE CASCADE;


--
-- Name: objects objects_bucketId_fkey; Type: FK CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.objects
    ADD CONSTRAINT "objects_bucketId_fkey" FOREIGN KEY (bucket_id) REFERENCES storage.buckets(id);


--
-- Name: s3_multipart_uploads s3_multipart_uploads_bucket_id_fkey; Type: FK CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.s3_multipart_uploads
    ADD CONSTRAINT s3_multipart_uploads_bucket_id_fkey FOREIGN KEY (bucket_id) REFERENCES storage.buckets(id);


--
-- Name: s3_multipart_uploads_parts s3_multipart_uploads_parts_bucket_id_fkey; Type: FK CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.s3_multipart_uploads_parts
    ADD CONSTRAINT s3_multipart_uploads_parts_bucket_id_fkey FOREIGN KEY (bucket_id) REFERENCES storage.buckets(id);


--
-- Name: s3_multipart_uploads_parts s3_multipart_uploads_parts_upload_id_fkey; Type: FK CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.s3_multipart_uploads_parts
    ADD CONSTRAINT s3_multipart_uploads_parts_upload_id_fkey FOREIGN KEY (upload_id) REFERENCES storage.s3_multipart_uploads(id) ON DELETE CASCADE;


--
-- Name: vector_indexes vector_indexes_bucket_id_fkey; Type: FK CONSTRAINT; Schema: storage; Owner: -
--

ALTER TABLE ONLY storage.vector_indexes
    ADD CONSTRAINT vector_indexes_bucket_id_fkey FOREIGN KEY (bucket_id) REFERENCES storage.buckets_vectors(id);


--
-- Name: audit_log_entries; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.audit_log_entries ENABLE ROW LEVEL SECURITY;

--
-- Name: flow_state; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.flow_state ENABLE ROW LEVEL SECURITY;

--
-- Name: identities; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.identities ENABLE ROW LEVEL SECURITY;

--
-- Name: instances; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.instances ENABLE ROW LEVEL SECURITY;

--
-- Name: mfa_amr_claims; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.mfa_amr_claims ENABLE ROW LEVEL SECURITY;

--
-- Name: mfa_challenges; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.mfa_challenges ENABLE ROW LEVEL SECURITY;

--
-- Name: mfa_factors; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.mfa_factors ENABLE ROW LEVEL SECURITY;

--
-- Name: one_time_tokens; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.one_time_tokens ENABLE ROW LEVEL SECURITY;

--
-- Name: refresh_tokens; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.refresh_tokens ENABLE ROW LEVEL SECURITY;

--
-- Name: saml_providers; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.saml_providers ENABLE ROW LEVEL SECURITY;

--
-- Name: saml_relay_states; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.saml_relay_states ENABLE ROW LEVEL SECURITY;

--
-- Name: schema_migrations; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.schema_migrations ENABLE ROW LEVEL SECURITY;

--
-- Name: sessions; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.sessions ENABLE ROW LEVEL SECURITY;

--
-- Name: sso_domains; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.sso_domains ENABLE ROW LEVEL SECURITY;

--
-- Name: sso_providers; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.sso_providers ENABLE ROW LEVEL SECURITY;

--
-- Name: users; Type: ROW SECURITY; Schema: auth; Owner: -
--

ALTER TABLE auth.users ENABLE ROW LEVEL SECURITY;

--
-- Name: sector_benchmarks Allow service_role full access; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY "Allow service_role full access" ON public.sector_benchmarks TO service_role USING (true) WITH CHECK (true);


--
-- Name: portfolio_items Service role full access on portfolio_items; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY "Service role full access on portfolio_items" ON public.portfolio_items TO service_role USING (true) WITH CHECK (true);


--
-- Name: portfolios Service role full access on portfolios; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY "Service role full access on portfolios" ON public.portfolios TO service_role USING (true) WITH CHECK (true);


--
-- Name: watchlist_items Service role full access on watchlist; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY "Service role full access on watchlist" ON public.watchlist_items TO service_role USING (true) WITH CHECK (true);


--
-- Name: agent_personas; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.agent_personas ENABLE ROW LEVEL SECURITY;

--
-- Name: ai_insight_budget; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ai_insight_budget ENABLE ROW LEVEL SECURITY;

--
-- Name: ai_insight_budget ai_insight_budget_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY ai_insight_budget_service_all ON public.ai_insight_budget TO service_role USING (true) WITH CHECK (true);


--
-- Name: ai_insight_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ai_insight_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: ai_insight_cache ai_insight_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY ai_insight_cache_service_write ON public.ai_insight_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: analytics_events; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.analytics_events ENABLE ROW LEVEL SECURITY;

--
-- Name: analytics_events analytics_events_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY analytics_events_service_all ON public.analytics_events TO service_role USING (true) WITH CHECK (true);


--
-- Name: apple_sign_in_grants; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.apple_sign_in_grants ENABLE ROW LEVEL SECURITY;

--
-- Name: apple_sign_in_grants apple_sign_in_grants_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY apple_sign_in_grants_service_all ON public.apple_sign_in_grants TO service_role USING (true) WITH CHECK (true);


--
-- Name: article_chunks; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.article_chunks ENABLE ROW LEVEL SECURITY;

--
-- Name: article_chunks article_chunks_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY article_chunks_service_all ON public.article_chunks USING ((auth.role() = 'service_role'::text));


--
-- Name: auth_refresh_families; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.auth_refresh_families ENABLE ROW LEVEL SECURITY;

--
-- Name: auth_refresh_families auth_refresh_families_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY auth_refresh_families_service_all ON public.auth_refresh_families TO service_role USING (true) WITH CHECK (true);


--
-- Name: auth_refresh_tokens; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.auth_refresh_tokens ENABLE ROW LEVEL SECURITY;

--
-- Name: auth_refresh_tokens auth_refresh_tokens_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY auth_refresh_tokens_service_all ON public.auth_refresh_tokens TO service_role USING (true) WITH CHECK (true);


--
-- Name: book_chapters; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.book_chapters ENABLE ROW LEVEL SECURITY;

--
-- Name: book_chapters book_chapters_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY book_chapters_service_all ON public.book_chapters USING ((auth.role() = 'service_role'::text));


--
-- Name: book_chunks; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.book_chunks ENABLE ROW LEVEL SECURITY;

--
-- Name: book_chunks book_chunks_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY book_chunks_service_all ON public.book_chunks USING ((auth.role() = 'service_role'::text));


--
-- Name: books; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.books ENABLE ROW LEVEL SECURITY;

--
-- Name: books books_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY books_service_all ON public.books USING ((auth.role() = 'service_role'::text));


--
-- Name: chat_messages; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.chat_messages ENABLE ROW LEVEL SECURITY;

--
-- Name: chat_messages chat_messages_service_insert; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY chat_messages_service_insert ON public.chat_messages USING ((auth.role() = 'service_role'::text));


--
-- Name: chat_sessions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.chat_sessions ENABLE ROW LEVEL SECURITY;

--
-- Name: chat_sessions chat_sessions_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY chat_sessions_service_all ON public.chat_sessions USING ((auth.role() = 'service_role'::text));


--
-- Name: chat_starter_answers; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.chat_starter_answers ENABLE ROW LEVEL SECURITY;

--
-- Name: chat_starter_answers chat_starter_answers_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY chat_starter_answers_service_all ON public.chat_starter_answers TO service_role USING (true) WITH CHECK (true);


--
-- Name: chat_starters; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.chat_starters ENABLE ROW LEVEL SECURITY;

--
-- Name: chat_starters chat_starters_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY chat_starters_service_all ON public.chat_starters TO service_role USING (true) WITH CHECK (true);


--
-- Name: chat_usage_budget; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.chat_usage_budget ENABLE ROW LEVEL SECURITY;

--
-- Name: chat_usage_budget chat_usage_budget_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY chat_usage_budget_service_all ON public.chat_usage_budget TO service_role USING (true) WITH CHECK (true);


--
-- Name: commodity_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.commodity_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: commodity_cache commodity_cache_service_role_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY commodity_cache_service_role_all ON public.commodity_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: company_filing_chunks; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.company_filing_chunks ENABLE ROW LEVEL SECURITY;

--
-- Name: company_profile_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.company_profile_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: company_profile_cache company_profile_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY company_profile_cache_service_write ON public.company_profile_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: competitor_intel_audit; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.competitor_intel_audit ENABLE ROW LEVEL SECURITY;

--
-- Name: competitor_intel_audit competitor_intel_audit_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY competitor_intel_audit_service_write ON public.competitor_intel_audit TO service_role USING (true) WITH CHECK (true);


--
-- Name: competitor_intel_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.competitor_intel_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: competitor_intel_cache competitor_intel_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY competitor_intel_cache_service_write ON public.competitor_intel_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: competitor_map_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.competitor_map_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: competitor_map_cache competitor_map_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY competitor_map_cache_service_all ON public.competitor_map_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: corporate_action_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.corporate_action_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: corporate_action_cache corporate_action_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY corporate_action_cache_service_all ON public.corporate_action_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: credit_packs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.credit_packs ENABLE ROW LEVEL SECURITY;

--
-- Name: credit_packs credit_packs_public_read; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY credit_packs_public_read ON public.credit_packs FOR SELECT TO authenticated, anon USING (true);


--
-- Name: credit_packs credit_packs_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY credit_packs_service_all ON public.credit_packs TO service_role USING (true) WITH CHECK (true);


--
-- Name: credit_purchases; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.credit_purchases ENABLE ROW LEVEL SECURITY;

--
-- Name: credit_purchases credit_purchases_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY credit_purchases_service_all ON public.credit_purchases TO service_role USING (true) WITH CHECK (true);


--
-- Name: credit_transactions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.credit_transactions ENABLE ROW LEVEL SECURITY;

--
-- Name: credit_transactions credit_transactions_select_own; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY credit_transactions_select_own ON public.credit_transactions FOR SELECT TO authenticated USING ((auth.uid() = user_id));


--
-- Name: credit_transactions credit_transactions_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY credit_transactions_service_all ON public.credit_transactions TO service_role USING (true) WITH CHECK (true);


--
-- Name: user_credits credits_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY credits_service_all ON public.user_credits USING ((auth.role() = 'service_role'::text));


--
-- Name: crypto_coin_id_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.crypto_coin_id_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: crypto_coin_id_cache crypto_coin_id_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY crypto_coin_id_cache_service_write ON public.crypto_coin_id_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: crypto_fundamentals_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.crypto_fundamentals_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: crypto_fundamentals_cache crypto_fundamentals_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY crypto_fundamentals_cache_service_write ON public.crypto_fundamentals_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: crypto_snapshots; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.crypto_snapshots ENABLE ROW LEVEL SECURITY;

--
-- Name: crypto_snapshots crypto_snapshots_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY crypto_snapshots_service_write ON public.crypto_snapshots TO service_role USING (true) WITH CHECK (true);


--
-- Name: dcf_fair_value_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.dcf_fair_value_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: dcf_fair_value_cache dcf_fair_value_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY dcf_fair_value_cache_service_all ON public.dcf_fair_value_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: dcf_fair_value_history; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.dcf_fair_value_history ENABLE ROW LEVEL SECURITY;

--
-- Name: dcf_fair_value_history dcf_fair_value_history_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY dcf_fair_value_history_service_all ON public.dcf_fair_value_history TO service_role USING (true) WITH CHECK (true);


--
-- Name: deleted_account_fingerprints; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.deleted_account_fingerprints ENABLE ROW LEVEL SECURITY;

--
-- Name: deleted_account_fingerprints deleted_account_fingerprints_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY deleted_account_fingerprints_service_all ON public.deleted_account_fingerprints TO service_role USING (true) WITH CHECK (true);


--
-- Name: device_tokens; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.device_tokens ENABLE ROW LEVEL SECURITY;

--
-- Name: device_tokens device_tokens_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY device_tokens_service_all ON public.device_tokens TO service_role USING (true) WITH CHECK (true);


--
-- Name: earnings_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.earnings_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: earnings_cache earnings_cache_service_role_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY earnings_cache_service_role_all ON public.earnings_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: earnings_filing_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.earnings_filing_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: earnings_filing_cache earnings_filing_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY earnings_filing_cache_service_all ON public.earnings_filing_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: etf_snapshot_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.etf_snapshot_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: etf_snapshot_cache etf_snapshot_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY etf_snapshot_cache_service_write ON public.etf_snapshot_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: company_filing_chunks filing_chunks_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY filing_chunks_service_all ON public.company_filing_chunks USING ((auth.role() = 'service_role'::text));


--
-- Name: geopolitical_macro_audit; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.geopolitical_macro_audit ENABLE ROW LEVEL SECURITY;

--
-- Name: geopolitical_macro_audit geopolitical_macro_audit_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY geopolitical_macro_audit_service_all ON public.geopolitical_macro_audit TO service_role USING (true) WITH CHECK (true);


--
-- Name: geopolitical_macro_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.geopolitical_macro_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: geopolitical_macro_cache geopolitical_macro_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY geopolitical_macro_cache_service_write ON public.geopolitical_macro_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: growth_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.growth_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: growth_cache growth_cache_service_role_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY growth_cache_service_role_all ON public.growth_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: guest_report_budget; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.guest_report_budget ENABLE ROW LEVEL SECURITY;

--
-- Name: guest_report_budget guest_report_budget_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY guest_report_budget_service_all ON public.guest_report_budget TO service_role USING (true) WITH CHECK (true);


--
-- Name: health_check_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.health_check_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: health_check_cache health_check_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY health_check_cache_service_all ON public.health_check_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: hedge_fund_quarters; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.hedge_fund_quarters ENABLE ROW LEVEL SECURITY;

--
-- Name: hedge_fund_quarters hedge_fund_quarters_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY hedge_fund_quarters_service_all ON public.hedge_fund_quarters TO service_role USING (true) WITH CHECK (true);


--
-- Name: holders_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.holders_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: holders_cache holders_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY holders_cache_service_all ON public.holders_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: index_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.index_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: index_cache index_cache_service_role_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY index_cache_service_role_all ON public.index_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: index_macro_forecast_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.index_macro_forecast_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: index_macro_forecast_cache index_macro_forecast_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY index_macro_forecast_cache_service_write ON public.index_macro_forecast_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: industry_dossier; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.industry_dossier ENABLE ROW LEVEL SECURITY;

--
-- Name: industry_dossier industry_dossier_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY industry_dossier_service_write ON public.industry_dossier TO service_role USING (true) WITH CHECK (true);


--
-- Name: industry_moat_benchmarks; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.industry_moat_benchmarks ENABLE ROW LEVEL SECURITY;

--
-- Name: industry_moat_benchmarks industry_moat_benchmarks_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY industry_moat_benchmarks_service_write ON public.industry_moat_benchmarks TO service_role USING (true) WITH CHECK (true);


--
-- Name: industry_override_audit; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.industry_override_audit ENABLE ROW LEVEL SECURITY;

--
-- Name: industry_override_audit industry_override_audit_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY industry_override_audit_service_write ON public.industry_override_audit TO service_role USING (true) WITH CHECK (true);


--
-- Name: ip_intel_audit; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ip_intel_audit ENABLE ROW LEVEL SECURITY;

--
-- Name: ip_intel_audit ip_intel_audit_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY ip_intel_audit_service_write ON public.ip_intel_audit TO service_role USING (true) WITH CHECK (true);


--
-- Name: ip_intel_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ip_intel_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: ip_intel_cache ip_intel_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY ip_intel_cache_service_write ON public.ip_intel_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: learn_narration_jobs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.learn_narration_jobs ENABLE ROW LEVEL SECURITY;

--
-- Name: learn_narration_jobs learn_narration_jobs_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY learn_narration_jobs_service_all ON public.learn_narration_jobs TO service_role USING (true) WITH CHECK (true);


--
-- Name: learn_weekly_pieces; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.learn_weekly_pieces ENABLE ROW LEVEL SECURITY;

--
-- Name: learn_weekly_pieces learn_weekly_pieces_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY learn_weekly_pieces_service_all ON public.learn_weekly_pieces TO service_role USING (true) WITH CHECK (true);


--
-- Name: lessons; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.lessons ENABLE ROW LEVEL SECURITY;

--
-- Name: lessons lessons_select_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY lessons_select_all ON public.lessons FOR SELECT USING (true);


--
-- Name: lessons lessons_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY lessons_service_all ON public.lessons USING ((auth.role() = 'service_role'::text));


--
-- Name: market_close_snapshot; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.market_close_snapshot ENABLE ROW LEVEL SECURITY;

--
-- Name: market_close_snapshot market_close_snapshot_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY market_close_snapshot_service_all ON public.market_close_snapshot TO service_role USING (true) WITH CHECK (true);


--
-- Name: market_deep_dive_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.market_deep_dive_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: market_deep_dive_cache market_deep_dive_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY market_deep_dive_cache_service_write ON public.market_deep_dive_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: marketing_assets; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.marketing_assets ENABLE ROW LEVEL SECURITY;

--
-- Name: marketing_assets marketing_assets_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY marketing_assets_service_all ON public.marketing_assets TO service_role USING (true) WITH CHECK (true);


--
-- Name: marketing_link_hits; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.marketing_link_hits ENABLE ROW LEVEL SECURITY;

--
-- Name: marketing_link_hits marketing_link_hits_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY marketing_link_hits_service_all ON public.marketing_link_hits TO service_role USING (true) WITH CHECK (true);


--
-- Name: marketing_posts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.marketing_posts ENABLE ROW LEVEL SECURITY;

--
-- Name: marketing_posts marketing_posts_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY marketing_posts_service_all ON public.marketing_posts TO service_role USING (true) WITH CHECK (true);


--
-- Name: marketing_runs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.marketing_runs ENABLE ROW LEVEL SECURITY;

--
-- Name: marketing_runs marketing_runs_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY marketing_runs_service_all ON public.marketing_runs TO service_role USING (true) WITH CHECK (true);


--
-- Name: marketing_scripts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.marketing_scripts ENABLE ROW LEVEL SECURITY;

--
-- Name: marketing_scripts marketing_scripts_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY marketing_scripts_service_all ON public.marketing_scripts TO service_role USING (true) WITH CHECK (true);


--
-- Name: marketing_studio_items; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.marketing_studio_items ENABLE ROW LEVEL SECURITY;

--
-- Name: marketing_studio_items marketing_studio_items_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY marketing_studio_items_service_all ON public.marketing_studio_items TO service_role USING (true) WITH CHECK (true);


--
-- Name: marketing_studio_state; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.marketing_studio_state ENABLE ROW LEVEL SECURITY;

--
-- Name: marketing_studio_state marketing_studio_state_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY marketing_studio_state_service_all ON public.marketing_studio_state TO service_role USING (true) WITH CHECK (true);


--
-- Name: moat_intel_audit; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.moat_intel_audit ENABLE ROW LEVEL SECURITY;

--
-- Name: moat_intel_audit moat_intel_audit_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY moat_intel_audit_service_write ON public.moat_intel_audit TO service_role USING (true) WITH CHECK (true);


--
-- Name: moat_intel_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.moat_intel_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: moat_intel_cache moat_intel_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY moat_intel_cache_service_write ON public.moat_intel_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: money_move_articles; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.money_move_articles ENABLE ROW LEVEL SECURITY;

--
-- Name: money_move_articles money_moves_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY money_moves_service_all ON public.money_move_articles TO service_role USING (true) WITH CHECK (true);


--
-- Name: news_sentiment_backfill; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.news_sentiment_backfill ENABLE ROW LEVEL SECURITY;

--
-- Name: news_sentiment_backfill news_sentiment_backfill_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY news_sentiment_backfill_service_all ON public.news_sentiment_backfill TO service_role USING (true) WITH CHECK (true);


--
-- Name: news_sentiment_log; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.news_sentiment_log ENABLE ROW LEVEL SECURITY;

--
-- Name: news_sentiment_log news_sentiment_log_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY news_sentiment_log_service_all ON public.news_sentiment_log TO service_role USING (true) WITH CHECK (true);


--
-- Name: notification_events; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.notification_events ENABLE ROW LEVEL SECURITY;

--
-- Name: notification_events notification_events_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY notification_events_service_all ON public.notification_events TO service_role USING (true) WITH CHECK (true);


--
-- Name: notification_job_state; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.notification_job_state ENABLE ROW LEVEL SECURITY;

--
-- Name: notification_job_state notification_job_state_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY notification_job_state_service_all ON public.notification_job_state TO service_role USING (true) WITH CHECK (true);


--
-- Name: agent_personas personas_select_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY personas_select_all ON public.agent_personas FOR SELECT USING (true);


--
-- Name: agent_personas personas_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY personas_service_all ON public.agent_personas USING ((auth.role() = 'service_role'::text));


--
-- Name: plan_credits; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.plan_credits ENABLE ROW LEVEL SECURITY;

--
-- Name: plan_credits plan_credits_public_read; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY plan_credits_public_read ON public.plan_credits FOR SELECT TO authenticated, anon USING (true);


--
-- Name: plan_credits plan_credits_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY plan_credits_service_all ON public.plan_credits TO service_role USING (true) WITH CHECK (true);


--
-- Name: podcast_episodes; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.podcast_episodes ENABLE ROW LEVEL SECURITY;

--
-- Name: podcast_episodes podcast_episodes_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY podcast_episodes_service_all ON public.podcast_episodes TO service_role USING (true) WITH CHECK (true);


--
-- Name: portfolio_amount_basis; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.portfolio_amount_basis ENABLE ROW LEVEL SECURITY;

--
-- Name: portfolio_amount_basis portfolio_amount_basis_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY portfolio_amount_basis_service_all ON public.portfolio_amount_basis TO service_role USING (true) WITH CHECK (true);


--
-- Name: portfolio_digest_attempts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.portfolio_digest_attempts ENABLE ROW LEVEL SECURITY;

--
-- Name: portfolio_digest_attempts portfolio_digest_attempts_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY portfolio_digest_attempts_service_all ON public.portfolio_digest_attempts TO service_role USING (true) WITH CHECK (true);


--
-- Name: portfolio_digest_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.portfolio_digest_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: portfolio_digest_cache portfolio_digest_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY portfolio_digest_cache_service_all ON public.portfolio_digest_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: portfolio_digest_schedule; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.portfolio_digest_schedule ENABLE ROW LEVEL SECURITY;

--
-- Name: portfolio_digest_schedule portfolio_digest_schedule_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY portfolio_digest_schedule_service_all ON public.portfolio_digest_schedule TO service_role USING (true) WITH CHECK (true);


--
-- Name: portfolio_items; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.portfolio_items ENABLE ROW LEVEL SECURITY;

--
-- Name: portfolios; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.portfolios ENABLE ROW LEVEL SECURITY;

--
-- Name: price_alerts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.price_alerts ENABLE ROW LEVEL SECURITY;

--
-- Name: price_alerts price_alerts_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY price_alerts_service_all ON public.price_alerts TO service_role USING (true) WITH CHECK (true);


--
-- Name: price_catalyst_audit; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.price_catalyst_audit ENABLE ROW LEVEL SECURITY;

--
-- Name: price_catalyst_audit price_catalyst_audit_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY price_catalyst_audit_service_all ON public.price_catalyst_audit TO service_role USING (true) WITH CHECK (true);


--
-- Name: price_catalyst_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.price_catalyst_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: price_catalyst_cache price_catalyst_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY price_catalyst_cache_service_write ON public.price_catalyst_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: profit_power_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.profit_power_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: profit_power_cache profit_power_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY profit_power_cache_service_all ON public.profit_power_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: push_send_log; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.push_send_log ENABLE ROW LEVEL SECURITY;

--
-- Name: push_send_log push_send_log_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY push_send_log_service_all ON public.push_send_log TO service_role USING (true) WITH CHECK (true);


--
-- Name: research_reports reports_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY reports_service_all ON public.research_reports USING ((auth.role() = 'service_role'::text));


--
-- Name: research_reports; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.research_reports ENABLE ROW LEVEL SECURITY;

--
-- Name: revenue_breakdown_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.revenue_breakdown_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: revenue_breakdown_cache revenue_breakdown_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY revenue_breakdown_cache_service_all ON public.revenue_breakdown_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: search_pick_daily; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.search_pick_daily ENABLE ROW LEVEL SECURITY;

--
-- Name: search_pick_daily search_pick_daily_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY search_pick_daily_service_all ON public.search_pick_daily TO service_role USING (true) WITH CHECK (true);


--
-- Name: sec_concept_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.sec_concept_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: sec_concept_cache sec_concept_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY sec_concept_cache_service_all ON public.sec_concept_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: sector_aggregates; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.sector_aggregates ENABLE ROW LEVEL SECURITY;

--
-- Name: sector_aggregates sector_aggregates_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY sector_aggregates_service_all ON public.sector_aggregates TO service_role USING (true) WITH CHECK (true);


--
-- Name: sector_benchmarks; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.sector_benchmarks ENABLE ROW LEVEL SECURITY;

--
-- Name: share_class_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.share_class_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: share_class_cache share_class_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY share_class_cache_service_all ON public.share_class_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: short_interest_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.short_interest_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: short_interest_cache short_interest_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY short_interest_cache_service_write ON public.short_interest_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: signal_of_confidence_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.signal_of_confidence_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: signal_of_confidence_cache signal_of_confidence_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY signal_of_confidence_cache_service_all ON public.signal_of_confidence_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: signals_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.signals_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: signals_cache signals_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY signals_cache_service_write ON public.signals_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: snapshot_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.snapshot_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: snapshot_cache snapshot_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY snapshot_cache_service_write ON public.snapshot_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: social_mentions_history; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.social_mentions_history ENABLE ROW LEVEL SECURITY;

--
-- Name: social_mentions_history social_mentions_history_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY social_mentions_history_service_all ON public.social_mentions_history TO service_role USING (true) WITH CHECK (true);


--
-- Name: stock_fundamentals_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.stock_fundamentals_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: stock_fundamentals_cache stock_fundamentals_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY stock_fundamentals_cache_service_write ON public.stock_fundamentals_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: subscription_credit_periods; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.subscription_credit_periods ENABLE ROW LEVEL SECURITY;

--
-- Name: subscription_credit_periods subscription_credit_periods_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY subscription_credit_periods_service_all ON public.subscription_credit_periods TO service_role USING (true) WITH CHECK (true);


--
-- Name: subscription_transactions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.subscription_transactions ENABLE ROW LEVEL SECURITY;

--
-- Name: subscription_transactions subscription_transactions_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY subscription_transactions_service_all ON public.subscription_transactions TO service_role USING (true) WITH CHECK (true);


--
-- Name: subscriptions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.subscriptions ENABLE ROW LEVEL SECURITY;

--
-- Name: subscriptions subscriptions_select_own; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY subscriptions_select_own ON public.subscriptions FOR SELECT TO authenticated USING ((auth.uid() = user_id));


--
-- Name: subscriptions subscriptions_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY subscriptions_service_all ON public.subscriptions TO service_role USING (true) WITH CHECK (true);


--
-- Name: terms_acceptances; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.terms_acceptances ENABLE ROW LEVEL SECURITY;

--
-- Name: terms_acceptances terms_acceptances_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY terms_acceptances_service_all ON public.terms_acceptances TO service_role USING (true) WITH CHECK (true);


--
-- Name: theme_daily_insights; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.theme_daily_insights ENABLE ROW LEVEL SECURITY;

--
-- Name: theme_daily_insights theme_daily_insights_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY theme_daily_insights_service_all ON public.theme_daily_insights TO service_role USING (true) WITH CHECK (true);


--
-- Name: theme_relevance_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.theme_relevance_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: theme_relevance_cache theme_relevance_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY theme_relevance_cache_service_all ON public.theme_relevance_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: theme_rotation_decisions; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.theme_rotation_decisions ENABLE ROW LEVEL SECURITY;

--
-- Name: theme_rotation_decisions theme_rotation_decisions_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY theme_rotation_decisions_service_all ON public.theme_rotation_decisions TO service_role USING (true) WITH CHECK (true);


--
-- Name: theme_rotation_runs; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.theme_rotation_runs ENABLE ROW LEVEL SECURITY;

--
-- Name: theme_rotation_runs theme_rotation_runs_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY theme_rotation_runs_service_all ON public.theme_rotation_runs TO service_role USING (true) WITH CHECK (true);


--
-- Name: ticker_data_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ticker_data_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: ticker_data_cache ticker_data_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY ticker_data_cache_service_all ON public.ticker_data_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: ticker_news_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ticker_news_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: ticker_news_cache ticker_news_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY ticker_news_cache_service_all ON public.ticker_news_cache USING ((auth.role() = 'service_role'::text));


--
-- Name: ticker_report_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ticker_report_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: ticker_report_cache ticker_report_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY ticker_report_cache_service_write ON public.ticker_report_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: ticker_volatility_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.ticker_volatility_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: ticker_volatility_cache ticker_volatility_cache_service_write; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY ticker_volatility_cache_service_write ON public.ticker_volatility_cache TO service_role USING (true) WITH CHECK (true);


--
-- Name: trending_themes; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.trending_themes ENABLE ROW LEVEL SECURITY;

--
-- Name: trending_themes trending_themes_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY trending_themes_service_all ON public.trending_themes TO service_role USING (true) WITH CHECK (true);


--
-- Name: trillion_club_companies; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.trillion_club_companies ENABLE ROW LEVEL SECURITY;

--
-- Name: trillion_club_companies trillion_club_companies_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY trillion_club_companies_service_all ON public.trillion_club_companies TO service_role USING (true) WITH CHECK (true);


--
-- Name: trillion_club_filings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.trillion_club_filings ENABLE ROW LEVEL SECURITY;

--
-- Name: trillion_club_filings trillion_club_filings_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY trillion_club_filings_service_all ON public.trillion_club_filings TO service_role USING (true) WITH CHECK (true);


--
-- Name: trillion_club_stake_findings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.trillion_club_stake_findings ENABLE ROW LEVEL SECURITY;

--
-- Name: trillion_club_stake_findings trillion_club_stake_findings_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY trillion_club_stake_findings_service_all ON public.trillion_club_stake_findings TO service_role USING (true) WITH CHECK (true);


--
-- Name: trillion_club_stakes; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.trillion_club_stakes ENABLE ROW LEVEL SECURITY;

--
-- Name: trillion_club_stakes trillion_club_stakes_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY trillion_club_stakes_service_all ON public.trillion_club_stakes TO service_role USING (true) WITH CHECK (true);


--
-- Name: updates_insight_state; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.updates_insight_state ENABLE ROW LEVEL SECURITY;

--
-- Name: updates_insight_state updates_insight_state_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY updates_insight_state_service_all ON public.updates_insight_state TO service_role USING (true) WITH CHECK (true);


--
-- Name: user_credits; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.user_credits ENABLE ROW LEVEL SECURITY;

--
-- Name: user_investor_profile; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.user_investor_profile ENABLE ROW LEVEL SECURITY;

--
-- Name: user_investor_profile user_investor_profile_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY user_investor_profile_service_all ON public.user_investor_profile TO service_role USING (true) WITH CHECK (true);


--
-- Name: user_learn_progress; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.user_learn_progress ENABLE ROW LEVEL SECURITY;

--
-- Name: user_learn_progress user_learn_progress_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY user_learn_progress_service_all ON public.user_learn_progress TO service_role USING (true) WITH CHECK (true);


--
-- Name: user_memory_facts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.user_memory_facts ENABLE ROW LEVEL SECURITY;

--
-- Name: user_memory_facts user_memory_facts_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY user_memory_facts_service_all ON public.user_memory_facts TO service_role USING (true) WITH CHECK (true);


--
-- Name: user_settings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.user_settings ENABLE ROW LEVEL SECURITY;

--
-- Name: user_settings user_settings_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY user_settings_service_all ON public.user_settings TO service_role USING (true) WITH CHECK (true);


--
-- Name: users; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.users ENABLE ROW LEVEL SECURITY;

--
-- Name: users users_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY users_service_all ON public.users USING ((auth.role() = 'service_role'::text));


--
-- Name: watchlist_items; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.watchlist_items ENABLE ROW LEVEL SECURITY;

--
-- Name: watchlist_items watchlist_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY watchlist_service_all ON public.watchlist_items USING ((auth.role() = 'service_role'::text));


--
-- Name: whale_alerts; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whale_alerts ENABLE ROW LEVEL SECURITY;

--
-- Name: whale_alerts whale_alerts_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whale_alerts_service_all ON public.whale_alerts USING ((auth.role() = 'service_role'::text));


--
-- Name: whale_filing_snapshots; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whale_filing_snapshots ENABLE ROW LEVEL SECURITY;

--
-- Name: whale_filing_snapshots whale_filing_snapshots_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whale_filing_snapshots_service_all ON public.whale_filing_snapshots USING ((auth.role() = 'service_role'::text));


--
-- Name: whale_follows; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whale_follows ENABLE ROW LEVEL SECURITY;

--
-- Name: whale_follows whale_follows_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whale_follows_service_all ON public.whale_follows TO service_role USING (true) WITH CHECK (true);


--
-- Name: whale_holdings; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whale_holdings ENABLE ROW LEVEL SECURITY;

--
-- Name: whale_holdings whale_holdings_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whale_holdings_service_all ON public.whale_holdings USING ((auth.role() = 'service_role'::text));


--
-- Name: whale_profile_cache; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whale_profile_cache ENABLE ROW LEVEL SECURITY;

--
-- Name: whale_profile_cache whale_profile_cache_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whale_profile_cache_service_all ON public.whale_profile_cache USING ((auth.role() = 'service_role'::text));


--
-- Name: whale_sector_allocations; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whale_sector_allocations ENABLE ROW LEVEL SECURITY;

--
-- Name: whale_sector_allocations whale_sectors_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whale_sectors_service_all ON public.whale_sector_allocations USING ((auth.role() = 'service_role'::text));


--
-- Name: whale_trade_groups; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whale_trade_groups ENABLE ROW LEVEL SECURITY;

--
-- Name: whale_trade_groups whale_trade_groups_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whale_trade_groups_service_all ON public.whale_trade_groups USING ((auth.role() = 'service_role'::text));


--
-- Name: whale_trades; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whale_trades ENABLE ROW LEVEL SECURITY;

--
-- Name: whale_trades whale_trades_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whale_trades_service_all ON public.whale_trades USING ((auth.role() = 'service_role'::text));


--
-- Name: whales; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.whales ENABLE ROW LEVEL SECURITY;

--
-- Name: whales whales_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY whales_service_all ON public.whales USING ((auth.role() = 'service_role'::text));


--
-- Name: widget_holdings_grants; Type: ROW SECURITY; Schema: public; Owner: -
--

ALTER TABLE public.widget_holdings_grants ENABLE ROW LEVEL SECURITY;

--
-- Name: widget_holdings_grants widget_holdings_grants_service_all; Type: POLICY; Schema: public; Owner: -
--

CREATE POLICY widget_holdings_grants_service_all ON public.widget_holdings_grants TO service_role USING (true) WITH CHECK (true);


--
-- Name: messages; Type: ROW SECURITY; Schema: realtime; Owner: -
--

ALTER TABLE realtime.messages ENABLE ROW LEVEL SECURITY;

--
-- Name: objects book_covers_service_write; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY book_covers_service_write ON storage.objects TO service_role USING ((bucket_id = 'book-covers'::text)) WITH CHECK ((bucket_id = 'book-covers'::text));


--
-- Name: objects book_media_service_write; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY book_media_service_write ON storage.objects TO service_role USING ((bucket_id = 'book-media'::text)) WITH CHECK ((bucket_id = 'book-media'::text));


--
-- Name: bucket_lifecycle_states; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.bucket_lifecycle_states ENABLE ROW LEVEL SECURITY;

--
-- Name: buckets; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.buckets ENABLE ROW LEVEL SECURITY;

--
-- Name: buckets_analytics; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.buckets_analytics ENABLE ROW LEVEL SECURITY;

--
-- Name: buckets_vectors; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.buckets_vectors ENABLE ROW LEVEL SECURITY;

--
-- Name: objects home_theme_media_service_write; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY home_theme_media_service_write ON storage.objects TO service_role USING ((bucket_id = 'home-theme-media'::text)) WITH CHECK ((bucket_id = 'home-theme-media'::text));


--
-- Name: objects journey_images_service_write; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY journey_images_service_write ON storage.objects TO service_role USING ((bucket_id = 'journey-images'::text)) WITH CHECK ((bucket_id = 'journey-images'::text));


--
-- Name: objects journey_media_service_write; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY journey_media_service_write ON storage.objects TO service_role USING ((bucket_id = 'journey-media'::text)) WITH CHECK ((bucket_id = 'journey-media'::text));


--
-- Name: lifecycle_abandoned_artifacts; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.lifecycle_abandoned_artifacts ENABLE ROW LEVEL SECURITY;

--
-- Name: objects marketing_media_service_write; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY marketing_media_service_write ON storage.objects TO service_role USING ((bucket_id = 'marketing-media'::text)) WITH CHECK ((bucket_id = 'marketing-media'::text));


--
-- Name: migrations; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.migrations ENABLE ROW LEVEL SECURITY;

--
-- Name: objects money_moves_images_service_write; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY money_moves_images_service_write ON storage.objects TO service_role USING ((bucket_id = 'money-moves-images'::text)) WITH CHECK ((bucket_id = 'money-moves-images'::text));


--
-- Name: objects money_moves_media_service_write; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY money_moves_media_service_write ON storage.objects TO service_role USING ((bucket_id = 'money-moves-media'::text)) WITH CHECK ((bucket_id = 'money-moves-media'::text));


--
-- Name: objects; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;

--
-- Name: objects research_pdfs_service_all; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY research_pdfs_service_all ON storage.objects TO service_role USING ((bucket_id = 'research-pdfs'::text)) WITH CHECK ((bucket_id = 'research-pdfs'::text));


--
-- Name: s3_multipart_uploads; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.s3_multipart_uploads ENABLE ROW LEVEL SECURITY;

--
-- Name: s3_multipart_uploads_parts; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.s3_multipart_uploads_parts ENABLE ROW LEVEL SECURITY;

--
-- Name: objects user_avatars_service_all; Type: POLICY; Schema: storage; Owner: -
--

CREATE POLICY user_avatars_service_all ON storage.objects TO service_role USING ((bucket_id = 'user-avatars'::text)) WITH CHECK ((bucket_id = 'user-avatars'::text));


--
-- Name: POLICY user_avatars_service_all ON objects; Type: COMMENT; Schema: storage; Owner: -
--

COMMENT ON POLICY user_avatars_service_all ON storage.objects IS 'Profile pictures. Service-role only; reads go out as short-lived signed URLs minted by avatar_service.';


--
-- Name: vector_indexes; Type: ROW SECURITY; Schema: storage; Owner: -
--

ALTER TABLE storage.vector_indexes ENABLE ROW LEVEL SECURITY;

--
-- Name: supabase_realtime; Type: PUBLICATION; Schema: -; Owner: -
--

CREATE PUBLICATION supabase_realtime WITH (publish = 'insert, update, delete, truncate');


--
-- Name: SCHEMA auth; Type: ACL; Schema: -; Owner: -
--

GRANT USAGE ON SCHEMA auth TO anon;
GRANT USAGE ON SCHEMA auth TO authenticated;
GRANT USAGE ON SCHEMA auth TO service_role;
GRANT ALL ON SCHEMA auth TO supabase_auth_admin;
GRANT ALL ON SCHEMA auth TO dashboard_user;
GRANT USAGE ON SCHEMA auth TO postgres;


--
-- Name: SCHEMA extensions; Type: ACL; Schema: -; Owner: -
--

GRANT USAGE ON SCHEMA extensions TO anon;
GRANT USAGE ON SCHEMA extensions TO authenticated;
GRANT USAGE ON SCHEMA extensions TO service_role;
GRANT ALL ON SCHEMA extensions TO dashboard_user;


--
-- Name: SCHEMA public; Type: ACL; Schema: -; Owner: -
--

REVOKE USAGE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO anon;
GRANT USAGE ON SCHEMA public TO authenticated;
GRANT ALL ON SCHEMA public TO service_role;


--
-- Name: SCHEMA realtime; Type: ACL; Schema: -; Owner: -
--

GRANT USAGE ON SCHEMA realtime TO postgres WITH GRANT OPTION;
GRANT USAGE ON SCHEMA realtime TO anon;
GRANT USAGE ON SCHEMA realtime TO authenticated;
GRANT USAGE ON SCHEMA realtime TO service_role;
GRANT ALL ON SCHEMA realtime TO supabase_realtime_admin;


--
-- Name: SCHEMA storage; Type: ACL; Schema: -; Owner: -
--

GRANT USAGE ON SCHEMA storage TO postgres WITH GRANT OPTION;
GRANT USAGE ON SCHEMA storage TO anon;
GRANT USAGE ON SCHEMA storage TO authenticated;
GRANT USAGE ON SCHEMA storage TO service_role;
GRANT ALL ON SCHEMA storage TO supabase_storage_admin WITH GRANT OPTION;
GRANT ALL ON SCHEMA storage TO dashboard_user;


--
-- Name: SCHEMA vault; Type: ACL; Schema: -; Owner: -
--

GRANT USAGE ON SCHEMA vault TO postgres WITH GRANT OPTION;
GRANT USAGE ON SCHEMA vault TO service_role;


--
-- Name: FUNCTION email(); Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON FUNCTION auth.email() TO dashboard_user;


--
-- Name: FUNCTION jwt(); Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON FUNCTION auth.jwt() TO postgres;
GRANT ALL ON FUNCTION auth.jwt() TO dashboard_user;


--
-- Name: FUNCTION role(); Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON FUNCTION auth.role() TO dashboard_user;


--
-- Name: FUNCTION uid(); Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON FUNCTION auth.uid() TO dashboard_user;


--
-- Name: FUNCTION armor(bytea); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.armor(bytea) FROM postgres;
GRANT ALL ON FUNCTION extensions.armor(bytea) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.armor(bytea) TO dashboard_user;


--
-- Name: FUNCTION armor(bytea, text[], text[]); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.armor(bytea, text[], text[]) FROM postgres;
GRANT ALL ON FUNCTION extensions.armor(bytea, text[], text[]) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.armor(bytea, text[], text[]) TO dashboard_user;


--
-- Name: FUNCTION crypt(text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.crypt(text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.crypt(text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.crypt(text, text) TO dashboard_user;


--
-- Name: FUNCTION dearmor(text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.dearmor(text) FROM postgres;
GRANT ALL ON FUNCTION extensions.dearmor(text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.dearmor(text) TO dashboard_user;


--
-- Name: FUNCTION decrypt(bytea, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.decrypt(bytea, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.decrypt(bytea, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.decrypt(bytea, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION decrypt_iv(bytea, bytea, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.decrypt_iv(bytea, bytea, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.decrypt_iv(bytea, bytea, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.decrypt_iv(bytea, bytea, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION digest(bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.digest(bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.digest(bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.digest(bytea, text) TO dashboard_user;


--
-- Name: FUNCTION digest(text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.digest(text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.digest(text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.digest(text, text) TO dashboard_user;


--
-- Name: FUNCTION encrypt(bytea, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.encrypt(bytea, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.encrypt(bytea, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.encrypt(bytea, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION encrypt_iv(bytea, bytea, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.encrypt_iv(bytea, bytea, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.encrypt_iv(bytea, bytea, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.encrypt_iv(bytea, bytea, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION gen_random_bytes(integer); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.gen_random_bytes(integer) FROM postgres;
GRANT ALL ON FUNCTION extensions.gen_random_bytes(integer) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.gen_random_bytes(integer) TO dashboard_user;


--
-- Name: FUNCTION gen_random_uuid(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.gen_random_uuid() FROM postgres;
GRANT ALL ON FUNCTION extensions.gen_random_uuid() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.gen_random_uuid() TO dashboard_user;


--
-- Name: FUNCTION gen_salt(text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.gen_salt(text) FROM postgres;
GRANT ALL ON FUNCTION extensions.gen_salt(text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.gen_salt(text) TO dashboard_user;


--
-- Name: FUNCTION gen_salt(text, integer); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.gen_salt(text, integer) FROM postgres;
GRANT ALL ON FUNCTION extensions.gen_salt(text, integer) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.gen_salt(text, integer) TO dashboard_user;


--
-- Name: FUNCTION grant_pg_cron_access(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.grant_pg_cron_access() FROM supabase_admin;
GRANT ALL ON FUNCTION extensions.grant_pg_cron_access() TO supabase_admin WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.grant_pg_cron_access() TO dashboard_user;


--
-- Name: FUNCTION grant_pg_graphql_access(); Type: ACL; Schema: extensions; Owner: -
--

GRANT ALL ON FUNCTION extensions.grant_pg_graphql_access() TO postgres WITH GRANT OPTION;


--
-- Name: FUNCTION grant_pg_net_access(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.grant_pg_net_access() FROM supabase_admin;
GRANT ALL ON FUNCTION extensions.grant_pg_net_access() TO supabase_admin WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.grant_pg_net_access() TO dashboard_user;


--
-- Name: FUNCTION hmac(bytea, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.hmac(bytea, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.hmac(bytea, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.hmac(bytea, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION hmac(text, text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.hmac(text, text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.hmac(text, text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.hmac(text, text, text) TO dashboard_user;


--
-- Name: FUNCTION pg_stat_statements(showtext boolean, OUT userid oid, OUT dbid oid, OUT toplevel boolean, OUT queryid bigint, OUT query text, OUT plans bigint, OUT total_plan_time double precision, OUT min_plan_time double precision, OUT max_plan_time double precision, OUT mean_plan_time double precision, OUT stddev_plan_time double precision, OUT calls bigint, OUT total_exec_time double precision, OUT min_exec_time double precision, OUT max_exec_time double precision, OUT mean_exec_time double precision, OUT stddev_exec_time double precision, OUT rows bigint, OUT shared_blks_hit bigint, OUT shared_blks_read bigint, OUT shared_blks_dirtied bigint, OUT shared_blks_written bigint, OUT local_blks_hit bigint, OUT local_blks_read bigint, OUT local_blks_dirtied bigint, OUT local_blks_written bigint, OUT temp_blks_read bigint, OUT temp_blks_written bigint, OUT shared_blk_read_time double precision, OUT shared_blk_write_time double precision, OUT local_blk_read_time double precision, OUT local_blk_write_time double precision, OUT temp_blk_read_time double precision, OUT temp_blk_write_time double precision, OUT wal_records bigint, OUT wal_fpi bigint, OUT wal_bytes numeric, OUT jit_functions bigint, OUT jit_generation_time double precision, OUT jit_inlining_count bigint, OUT jit_inlining_time double precision, OUT jit_optimization_count bigint, OUT jit_optimization_time double precision, OUT jit_emission_count bigint, OUT jit_emission_time double precision, OUT jit_deform_count bigint, OUT jit_deform_time double precision, OUT stats_since timestamp with time zone, OUT minmax_stats_since timestamp with time zone); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pg_stat_statements(showtext boolean, OUT userid oid, OUT dbid oid, OUT toplevel boolean, OUT queryid bigint, OUT query text, OUT plans bigint, OUT total_plan_time double precision, OUT min_plan_time double precision, OUT max_plan_time double precision, OUT mean_plan_time double precision, OUT stddev_plan_time double precision, OUT calls bigint, OUT total_exec_time double precision, OUT min_exec_time double precision, OUT max_exec_time double precision, OUT mean_exec_time double precision, OUT stddev_exec_time double precision, OUT rows bigint, OUT shared_blks_hit bigint, OUT shared_blks_read bigint, OUT shared_blks_dirtied bigint, OUT shared_blks_written bigint, OUT local_blks_hit bigint, OUT local_blks_read bigint, OUT local_blks_dirtied bigint, OUT local_blks_written bigint, OUT temp_blks_read bigint, OUT temp_blks_written bigint, OUT shared_blk_read_time double precision, OUT shared_blk_write_time double precision, OUT local_blk_read_time double precision, OUT local_blk_write_time double precision, OUT temp_blk_read_time double precision, OUT temp_blk_write_time double precision, OUT wal_records bigint, OUT wal_fpi bigint, OUT wal_bytes numeric, OUT jit_functions bigint, OUT jit_generation_time double precision, OUT jit_inlining_count bigint, OUT jit_inlining_time double precision, OUT jit_optimization_count bigint, OUT jit_optimization_time double precision, OUT jit_emission_count bigint, OUT jit_emission_time double precision, OUT jit_deform_count bigint, OUT jit_deform_time double precision, OUT stats_since timestamp with time zone, OUT minmax_stats_since timestamp with time zone) FROM postgres;
GRANT ALL ON FUNCTION extensions.pg_stat_statements(showtext boolean, OUT userid oid, OUT dbid oid, OUT toplevel boolean, OUT queryid bigint, OUT query text, OUT plans bigint, OUT total_plan_time double precision, OUT min_plan_time double precision, OUT max_plan_time double precision, OUT mean_plan_time double precision, OUT stddev_plan_time double precision, OUT calls bigint, OUT total_exec_time double precision, OUT min_exec_time double precision, OUT max_exec_time double precision, OUT mean_exec_time double precision, OUT stddev_exec_time double precision, OUT rows bigint, OUT shared_blks_hit bigint, OUT shared_blks_read bigint, OUT shared_blks_dirtied bigint, OUT shared_blks_written bigint, OUT local_blks_hit bigint, OUT local_blks_read bigint, OUT local_blks_dirtied bigint, OUT local_blks_written bigint, OUT temp_blks_read bigint, OUT temp_blks_written bigint, OUT shared_blk_read_time double precision, OUT shared_blk_write_time double precision, OUT local_blk_read_time double precision, OUT local_blk_write_time double precision, OUT temp_blk_read_time double precision, OUT temp_blk_write_time double precision, OUT wal_records bigint, OUT wal_fpi bigint, OUT wal_bytes numeric, OUT jit_functions bigint, OUT jit_generation_time double precision, OUT jit_inlining_count bigint, OUT jit_inlining_time double precision, OUT jit_optimization_count bigint, OUT jit_optimization_time double precision, OUT jit_emission_count bigint, OUT jit_emission_time double precision, OUT jit_deform_count bigint, OUT jit_deform_time double precision, OUT stats_since timestamp with time zone, OUT minmax_stats_since timestamp with time zone) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pg_stat_statements(showtext boolean, OUT userid oid, OUT dbid oid, OUT toplevel boolean, OUT queryid bigint, OUT query text, OUT plans bigint, OUT total_plan_time double precision, OUT min_plan_time double precision, OUT max_plan_time double precision, OUT mean_plan_time double precision, OUT stddev_plan_time double precision, OUT calls bigint, OUT total_exec_time double precision, OUT min_exec_time double precision, OUT max_exec_time double precision, OUT mean_exec_time double precision, OUT stddev_exec_time double precision, OUT rows bigint, OUT shared_blks_hit bigint, OUT shared_blks_read bigint, OUT shared_blks_dirtied bigint, OUT shared_blks_written bigint, OUT local_blks_hit bigint, OUT local_blks_read bigint, OUT local_blks_dirtied bigint, OUT local_blks_written bigint, OUT temp_blks_read bigint, OUT temp_blks_written bigint, OUT shared_blk_read_time double precision, OUT shared_blk_write_time double precision, OUT local_blk_read_time double precision, OUT local_blk_write_time double precision, OUT temp_blk_read_time double precision, OUT temp_blk_write_time double precision, OUT wal_records bigint, OUT wal_fpi bigint, OUT wal_bytes numeric, OUT jit_functions bigint, OUT jit_generation_time double precision, OUT jit_inlining_count bigint, OUT jit_inlining_time double precision, OUT jit_optimization_count bigint, OUT jit_optimization_time double precision, OUT jit_emission_count bigint, OUT jit_emission_time double precision, OUT jit_deform_count bigint, OUT jit_deform_time double precision, OUT stats_since timestamp with time zone, OUT minmax_stats_since timestamp with time zone) TO dashboard_user;


--
-- Name: FUNCTION pg_stat_statements_info(OUT dealloc bigint, OUT stats_reset timestamp with time zone); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pg_stat_statements_info(OUT dealloc bigint, OUT stats_reset timestamp with time zone) FROM postgres;
GRANT ALL ON FUNCTION extensions.pg_stat_statements_info(OUT dealloc bigint, OUT stats_reset timestamp with time zone) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pg_stat_statements_info(OUT dealloc bigint, OUT stats_reset timestamp with time zone) TO dashboard_user;


--
-- Name: FUNCTION pg_stat_statements_reset(userid oid, dbid oid, queryid bigint, minmax_only boolean); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pg_stat_statements_reset(userid oid, dbid oid, queryid bigint, minmax_only boolean) FROM postgres;
GRANT ALL ON FUNCTION extensions.pg_stat_statements_reset(userid oid, dbid oid, queryid bigint, minmax_only boolean) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pg_stat_statements_reset(userid oid, dbid oid, queryid bigint, minmax_only boolean) TO dashboard_user;


--
-- Name: FUNCTION pgp_armor_headers(text, OUT key text, OUT value text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_armor_headers(text, OUT key text, OUT value text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_armor_headers(text, OUT key text, OUT value text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_armor_headers(text, OUT key text, OUT value text) TO dashboard_user;


--
-- Name: FUNCTION pgp_key_id(bytea); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_key_id(bytea) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_key_id(bytea) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_key_id(bytea) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_decrypt(bytea, bytea); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_decrypt(bytea, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_decrypt(bytea, bytea, text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea, text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea, text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt(bytea, bytea, text, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_decrypt_bytea(bytea, bytea); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_decrypt_bytea(bytea, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_decrypt_bytea(bytea, bytea, text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea, text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea, text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_decrypt_bytea(bytea, bytea, text, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_encrypt(text, bytea); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_encrypt(text, bytea) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_encrypt(text, bytea) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_encrypt(text, bytea) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_encrypt(text, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_encrypt(text, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_encrypt(text, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_encrypt(text, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_encrypt_bytea(bytea, bytea); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_encrypt_bytea(bytea, bytea) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_encrypt_bytea(bytea, bytea) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_encrypt_bytea(bytea, bytea) TO dashboard_user;


--
-- Name: FUNCTION pgp_pub_encrypt_bytea(bytea, bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_pub_encrypt_bytea(bytea, bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_pub_encrypt_bytea(bytea, bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_pub_encrypt_bytea(bytea, bytea, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_sym_decrypt(bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_sym_decrypt(bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_sym_decrypt(bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_sym_decrypt(bytea, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_sym_decrypt(bytea, text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_sym_decrypt(bytea, text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_sym_decrypt(bytea, text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_sym_decrypt(bytea, text, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_sym_decrypt_bytea(bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_sym_decrypt_bytea(bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_sym_decrypt_bytea(bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_sym_decrypt_bytea(bytea, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_sym_decrypt_bytea(bytea, text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_sym_decrypt_bytea(bytea, text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_sym_decrypt_bytea(bytea, text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_sym_decrypt_bytea(bytea, text, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_sym_encrypt(text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_sym_encrypt(text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_sym_encrypt(text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_sym_encrypt(text, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_sym_encrypt(text, text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_sym_encrypt(text, text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_sym_encrypt(text, text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_sym_encrypt(text, text, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_sym_encrypt_bytea(bytea, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_sym_encrypt_bytea(bytea, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_sym_encrypt_bytea(bytea, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_sym_encrypt_bytea(bytea, text) TO dashboard_user;


--
-- Name: FUNCTION pgp_sym_encrypt_bytea(bytea, text, text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.pgp_sym_encrypt_bytea(bytea, text, text) FROM postgres;
GRANT ALL ON FUNCTION extensions.pgp_sym_encrypt_bytea(bytea, text, text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.pgp_sym_encrypt_bytea(bytea, text, text) TO dashboard_user;


--
-- Name: FUNCTION pgrst_ddl_watch(); Type: ACL; Schema: extensions; Owner: -
--

GRANT ALL ON FUNCTION extensions.pgrst_ddl_watch() TO postgres WITH GRANT OPTION;


--
-- Name: FUNCTION pgrst_drop_watch(); Type: ACL; Schema: extensions; Owner: -
--

GRANT ALL ON FUNCTION extensions.pgrst_drop_watch() TO postgres WITH GRANT OPTION;


--
-- Name: FUNCTION set_graphql_placeholder(); Type: ACL; Schema: extensions; Owner: -
--

GRANT ALL ON FUNCTION extensions.set_graphql_placeholder() TO postgres WITH GRANT OPTION;


--
-- Name: FUNCTION uuid_generate_v1(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_generate_v1() FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_generate_v1() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_generate_v1() TO dashboard_user;


--
-- Name: FUNCTION uuid_generate_v1mc(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_generate_v1mc() FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_generate_v1mc() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_generate_v1mc() TO dashboard_user;


--
-- Name: FUNCTION uuid_generate_v3(namespace uuid, name text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_generate_v3(namespace uuid, name text) FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_generate_v3(namespace uuid, name text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_generate_v3(namespace uuid, name text) TO dashboard_user;


--
-- Name: FUNCTION uuid_generate_v4(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_generate_v4() FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_generate_v4() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_generate_v4() TO dashboard_user;


--
-- Name: FUNCTION uuid_generate_v5(namespace uuid, name text); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_generate_v5(namespace uuid, name text) FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_generate_v5(namespace uuid, name text) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_generate_v5(namespace uuid, name text) TO dashboard_user;


--
-- Name: FUNCTION uuid_nil(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_nil() FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_nil() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_nil() TO dashboard_user;


--
-- Name: FUNCTION uuid_ns_dns(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_ns_dns() FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_ns_dns() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_ns_dns() TO dashboard_user;


--
-- Name: FUNCTION uuid_ns_oid(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_ns_oid() FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_ns_oid() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_ns_oid() TO dashboard_user;


--
-- Name: FUNCTION uuid_ns_url(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_ns_url() FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_ns_url() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_ns_url() TO dashboard_user;


--
-- Name: FUNCTION uuid_ns_x500(); Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON FUNCTION extensions.uuid_ns_x500() FROM postgres;
GRANT ALL ON FUNCTION extensions.uuid_ns_x500() TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION extensions.uuid_ns_x500() TO dashboard_user;


--
-- Name: FUNCTION graphql("operationName" text, query text, variables jsonb, extensions jsonb); Type: ACL; Schema: graphql_public; Owner: -
--

GRANT ALL ON FUNCTION graphql_public.graphql("operationName" text, query text, variables jsonb, extensions jsonb) TO postgres;
GRANT ALL ON FUNCTION graphql_public.graphql("operationName" text, query text, variables jsonb, extensions jsonb) TO anon;
GRANT ALL ON FUNCTION graphql_public.graphql("operationName" text, query text, variables jsonb, extensions jsonb) TO authenticated;
GRANT ALL ON FUNCTION graphql_public.graphql("operationName" text, query text, variables jsonb, extensions jsonb) TO service_role;


--
-- Name: FUNCTION pg_reload_conf(); Type: ACL; Schema: pg_catalog; Owner: -
--

GRANT ALL ON FUNCTION pg_catalog.pg_reload_conf() TO postgres WITH GRANT OPTION;


--
-- Name: FUNCTION get_auth(p_usename text); Type: ACL; Schema: pgbouncer; Owner: -
--

REVOKE ALL ON FUNCTION pgbouncer.get_auth(p_usename text) FROM PUBLIC;
GRANT ALL ON FUNCTION pgbouncer.get_auth(p_usename text) TO pgbouncer;


--
-- Name: FUNCTION _account_fingerprint(p_kind text, p_value text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public._account_fingerprint(p_kind text, p_value text) FROM PUBLIC;


--
-- Name: FUNCTION _account_fingerprints(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public._account_fingerprints(p_user_id uuid) FROM PUBLIC;


--
-- Name: FUNCTION _lock_refresh_sessions(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public._lock_refresh_sessions(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public._lock_refresh_sessions(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION _prune_refresh_sessions(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public._prune_refresh_sessions(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public._prune_refresh_sessions(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION _revoke_widget_grants_for_session(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public._revoke_widget_grants_for_session() FROM PUBLIC;


--
-- Name: FUNCTION account_auth_methods(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.account_auth_methods(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.account_auth_methods(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION account_has_identity(p_user_id uuid, p_provider text, p_subject text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.account_has_identity(p_user_id uuid, p_provider text, p_subject text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.account_has_identity(p_user_id uuid, p_provider text, p_subject text) TO service_role;


--
-- Name: FUNCTION add_chat_tokens(p_user_id uuid, p_day date, p_tokens integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.add_chat_tokens(p_user_id uuid, p_day date, p_tokens integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.add_chat_tokens(p_user_id uuid, p_day date, p_tokens integer) TO service_role;


--
-- Name: FUNCTION add_purchased_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text, p_original_transaction_id text, p_price_cents integer, p_app_account_token uuid, p_purchased_at timestamp with time zone); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.add_purchased_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text, p_original_transaction_id text, p_price_cents integer, p_app_account_token uuid, p_purchased_at timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.add_purchased_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text, p_original_transaction_id text, p_price_cents integer, p_app_account_token uuid, p_purchased_at timestamp with time zone) TO service_role;


--
-- Name: FUNCTION add_sandbox_pack_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text, p_original_transaction_id text, p_price_cents integer, p_app_account_token uuid, p_purchased_at timestamp with time zone); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.add_sandbox_pack_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text, p_original_transaction_id text, p_price_cents integer, p_app_account_token uuid, p_purchased_at timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.add_sandbox_pack_credits(p_transaction_id text, p_user_id uuid, p_product_id text, p_credits integer, p_environment text, p_original_transaction_id text, p_price_cents integer, p_app_account_token uuid, p_purchased_at timestamp with time zone) TO service_role;


--
-- Name: FUNCTION canonical_account_email(p_email text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.canonical_account_email(p_email text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.canonical_account_email(p_email text) TO service_role;


--
-- Name: FUNCTION charge_user_credits(p_user_id uuid, p_amount integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.charge_user_credits(p_user_id uuid, p_amount integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.charge_user_credits(p_user_id uuid, p_amount integer) TO service_role;


--
-- Name: FUNCTION check_widget_holdings_grant(p_key_hash text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.check_widget_holdings_grant(p_key_hash text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.check_widget_holdings_grant(p_key_hash text) TO service_role;


--
-- Name: FUNCTION claim_chat_turn(p_user_id uuid, p_day date, p_turn_limit integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_chat_turn(p_user_id uuid, p_day date, p_turn_limit integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_chat_turn(p_user_id uuid, p_day date, p_turn_limit integer) TO service_role;


--
-- Name: TABLE notification_events; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.notification_events TO service_role;


--
-- Name: FUNCTION claim_due_notifications(p_now timestamp with time zone, p_limit integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_due_notifications(p_now timestamp with time zone, p_limit integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_due_notifications(p_now timestamp with time zone, p_limit integer) TO service_role;


--
-- Name: FUNCTION claim_free_followup(p_session_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_free_followup(p_session_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_free_followup(p_session_id uuid) TO service_role;


--
-- Name: FUNCTION claim_guest_report(p_bucket_key uuid, p_period date, p_limit integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_guest_report(p_bucket_key uuid, p_period date, p_limit integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_guest_report(p_bucket_key uuid, p_period date, p_limit integer) TO service_role;


--
-- Name: FUNCTION claim_notification_job(p_job text, p_now timestamp with time zone, p_stale_seconds integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_notification_job(p_job text, p_now timestamp with time zone, p_stale_seconds integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_notification_job(p_job text, p_now timestamp with time zone, p_stale_seconds integer) TO service_role;


--
-- Name: FUNCTION claim_portfolio_digest_attempt(p_user_id uuid, p_portfolio_id uuid, p_week_label text, p_max_per_portfolio integer, p_max_per_user integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_portfolio_digest_attempt(p_user_id uuid, p_portfolio_id uuid, p_week_label text, p_max_per_portfolio integer, p_max_per_user integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_portfolio_digest_attempt(p_user_id uuid, p_portfolio_id uuid, p_week_label text, p_max_per_portfolio integer, p_max_per_user integer) TO service_role;


--
-- Name: FUNCTION claim_scheduled_job(p_job text, p_now timestamp with time zone, p_stale_seconds integer, p_timezone text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_scheduled_job(p_job text, p_now timestamp with time zone, p_stale_seconds integer, p_timezone text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_scheduled_job(p_job text, p_now timestamp with time zone, p_stale_seconds integer, p_timezone text) TO service_role;


--
-- Name: TABLE news_sentiment_backfill; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.news_sentiment_backfill TO service_role;


--
-- Name: FUNCTION claim_sentiment_backfill(p_token uuid, p_limit integer, p_lease_seconds integer, p_max_attempts integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_sentiment_backfill(p_token uuid, p_limit integer, p_lease_seconds integer, p_max_attempts integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_sentiment_backfill(p_token uuid, p_limit integer, p_lease_seconds integer, p_max_attempts integer) TO service_role;


--
-- Name: FUNCTION claim_updates_insight_scope(p_scope text, p_now timestamp with time zone, p_stale_seconds integer, p_attempt_cap integer, p_daily_cap integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.claim_updates_insight_scope(p_scope text, p_now timestamp with time zone, p_stale_seconds integer, p_attempt_cap integer, p_daily_cap integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.claim_updates_insight_scope(p_scope text, p_now timestamp with time zone, p_stale_seconds integer, p_attempt_cap integer, p_daily_cap integer) TO service_role;


--
-- Name: FUNCTION cleanup_expired_news_cache(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.cleanup_expired_news_cache() FROM PUBLIC;
GRANT ALL ON FUNCTION public.cleanup_expired_news_cache() TO service_role;


--
-- Name: FUNCTION cleanup_old_social_mentions(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.cleanup_old_social_mentions() FROM PUBLIC;
GRANT ALL ON FUNCTION public.cleanup_old_social_mentions() TO service_role;


--
-- Name: FUNCTION create_user_credits(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.create_user_credits() FROM PUBLIC;


--
-- Name: FUNCTION discover_sentiment_backfill(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.discover_sentiment_backfill() FROM PUBLIC;
GRANT ALL ON FUNCTION public.discover_sentiment_backfill() TO service_role;


--
-- Name: FUNCTION enqueue_sentiment_backfill(p_scopes text[]); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.enqueue_sentiment_backfill(p_scopes text[]) FROM PUBLIC;
GRANT ALL ON FUNCTION public.enqueue_sentiment_backfill(p_scopes text[]) TO service_role;


--
-- Name: FUNCTION ensure_active_portfolio(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.ensure_active_portfolio(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.ensure_active_portfolio(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION ensure_credit_period(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.ensure_credit_period(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.ensure_credit_period(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION finish_notification_job(p_job text, p_now timestamp with time zone, p_success boolean, p_notified integer, p_cursor timestamp with time zone, p_error text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.finish_notification_job(p_job text, p_now timestamp with time zone, p_success boolean, p_notified integer, p_cursor timestamp with time zone, p_error text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.finish_notification_job(p_job text, p_now timestamp with time zone, p_success boolean, p_notified integer, p_cursor timestamp with time zone, p_error text) TO service_role;


--
-- Name: FUNCTION finish_scheduled_job(p_job text, p_now timestamp with time zone, p_success boolean, p_items integer, p_error text, p_timezone text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.finish_scheduled_job(p_job text, p_now timestamp with time zone, p_success boolean, p_items integer, p_error text, p_timezone text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.finish_scheduled_job(p_job text, p_now timestamp with time zone, p_success boolean, p_items integer, p_error text, p_timezone text) TO service_role;


--
-- Name: FUNCTION finish_sentiment_backfill(p_scope text, p_token uuid, p_status text, p_next_run_at timestamp with time zone, p_covered_from date, p_covered_to date, p_articles integer, p_labels integer, p_error text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.finish_sentiment_backfill(p_scope text, p_token uuid, p_status text, p_next_run_at timestamp with time zone, p_covered_from date, p_covered_to date, p_articles integer, p_labels integer, p_error text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.finish_sentiment_backfill(p_scope text, p_token uuid, p_status text, p_next_run_at timestamp with time zone, p_covered_from date, p_covered_to date, p_articles integer, p_labels integer, p_error text) TO service_role;


--
-- Name: FUNCTION get_most_added_tickers(p_since timestamp with time zone, p_min_users integer, p_limit integer, p_min_account_age_hours integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.get_most_added_tickers(p_since timestamp with time zone, p_min_users integer, p_limit integer, p_min_account_age_hours integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.get_most_added_tickers(p_since timestamp with time zone, p_min_users integer, p_limit integer, p_min_account_age_hours integer) TO service_role;


--
-- Name: FUNCTION get_search_trending(p_since date, p_min_picks integer, p_limit integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.get_search_trending(p_since date, p_min_picks integer, p_limit integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.get_search_trending(p_since date, p_min_picks integer, p_limit integer) TO service_role;


--
-- Name: FUNCTION get_top_watchlist_tickers(n integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.get_top_watchlist_tickers(n integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.get_top_watchlist_tickers(n integer) TO service_role;


--
-- Name: FUNCTION grant_feedback_reward(p_user_id uuid, p_credits integer, p_ref_id text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.grant_feedback_reward(p_user_id uuid, p_credits integer, p_ref_id text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.grant_feedback_reward(p_user_id uuid, p_credits integer, p_ref_id text) TO service_role;


--
-- Name: FUNCTION grant_free_followup(p_session_id uuid, p_seconds integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.grant_free_followup(p_session_id uuid, p_seconds integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.grant_free_followup(p_session_id uuid, p_seconds integer) TO service_role;


--
-- Name: FUNCTION grant_tier_upgrade(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.grant_tier_upgrade(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.grant_tier_upgrade(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION guest_bucket_has_data(p_bucket uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.guest_bucket_has_data(p_bucket uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.guest_bucket_has_data(p_bucket uuid) TO service_role;


--
-- Name: FUNCTION handle_new_auth_user(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.handle_new_auth_user() FROM PUBLIC;


--
-- Name: FUNCTION increment_ai_insight_budget(p_day date, p_limit integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.increment_ai_insight_budget(p_day date, p_limit integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.increment_ai_insight_budget(p_day date, p_limit integer) TO service_role;


--
-- Name: FUNCTION increment_chat_message_count(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.increment_chat_message_count() FROM PUBLIC;


--
-- Name: FUNCTION increment_marketing_link_hits(p_campaign text, p_day date, p_count integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.increment_marketing_link_hits(p_campaign text, p_day date, p_count integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.increment_marketing_link_hits(p_campaign text, p_day date, p_count integer) TO service_role;


--
-- Name: FUNCTION increment_search_pick(p_day date, p_ticker text, p_asset_type text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.increment_search_pick(p_day date, p_ticker text, p_asset_type text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.increment_search_pick(p_day date, p_ticker text, p_asset_type text) TO service_role;


--
-- Name: FUNCTION increment_updates_insight_success(p_scope text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.increment_updates_insight_success(p_scope text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.increment_updates_insight_success(p_scope text) TO service_role;


--
-- Name: FUNCTION marketing_request_replacement(p_run_id uuid, p_by text, p_not_after timestamp with time zone); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.marketing_request_replacement(p_run_id uuid, p_by text, p_not_after timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.marketing_request_replacement(p_run_id uuid, p_by text, p_not_after timestamp with time zone) TO service_role;


--
-- Name: FUNCTION marketing_restore_replaced(p_run_id uuid, p_by text, p_now timestamp with time zone); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.marketing_restore_replaced(p_run_id uuid, p_by text, p_now timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.marketing_restore_replaced(p_run_id uuid, p_by text, p_now timestamp with time zone) TO service_role;


--
-- Name: FUNCTION mint_widget_holdings_grant(p_user_id uuid, p_sid uuid, p_minted_iat bigint, p_key_hash text, p_ttl_days integer, p_max_live integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.mint_widget_holdings_grant(p_user_id uuid, p_sid uuid, p_minted_iat bigint, p_key_hash text, p_ttl_days integer, p_max_live integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.mint_widget_holdings_grant(p_user_id uuid, p_sid uuid, p_minted_iat bigint, p_key_hash text, p_ttl_days integer, p_max_live integer) TO service_role;


--
-- Name: FUNCTION news_sentiment_daily(p_scope text, p_since date); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.news_sentiment_daily(p_scope text, p_since date) FROM PUBLIC;
GRANT ALL ON FUNCTION public.news_sentiment_daily(p_scope text, p_since date) TO service_role;


--
-- Name: FUNCTION note_widget_holdings_head(p_grant_id uuid, p_ticker text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.note_widget_holdings_head(p_grant_id uuid, p_ticker text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.note_widget_holdings_head(p_grant_id uuid, p_ticker text) TO service_role;


--
-- Name: FUNCTION publish_theme_rotation(p_run_id uuid, p_baskets jsonb, p_as_of date); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.publish_theme_rotation(p_run_id uuid, p_baskets jsonb, p_as_of date) FROM PUBLIC;
GRANT ALL ON FUNCTION public.publish_theme_rotation(p_run_id uuid, p_baskets jsonb, p_as_of date) TO service_role;


--
-- Name: FUNCTION purge_ownerless_subscription_transactions(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.purge_ownerless_subscription_transactions() FROM PUBLIC;


--
-- Name: FUNCTION record_deleted_account(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.record_deleted_account(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.record_deleted_account(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION record_subscription_transaction(p_environment text, p_transaction_id text, p_original_transaction_id text, p_user_id uuid, p_tier text, p_period_end timestamp with time zone, p_revocation_date timestamp with time zone, p_kind text, p_signed_at timestamp with time zone); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.record_subscription_transaction(p_environment text, p_transaction_id text, p_original_transaction_id text, p_user_id uuid, p_tier text, p_period_end timestamp with time zone, p_revocation_date timestamp with time zone, p_kind text, p_signed_at timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.record_subscription_transaction(p_environment text, p_transaction_id text, p_original_transaction_id text, p_user_id uuid, p_tier text, p_period_end timestamp with time zone, p_revocation_date timestamp with time zone, p_kind text, p_signed_at timestamp with time zone) TO service_role;


--
-- Name: FUNCTION refund_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.refund_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.refund_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text) TO service_role;


--
-- Name: FUNCTION refund_user_credits(p_user_id uuid, p_amount integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.refund_user_credits(p_user_id uuid, p_amount integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.refund_user_credits(p_user_id uuid, p_amount integer) TO service_role;


--
-- Name: FUNCTION reinstate_paid_carry(p_user_id uuid, p_original_transaction_id text, p_period_end timestamp with time zone); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.reinstate_paid_carry(p_user_id uuid, p_original_transaction_id text, p_period_end timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.reinstate_paid_carry(p_user_id uuid, p_original_transaction_id text, p_period_end timestamp with time zone) TO service_role;


--
-- Name: FUNCTION release_chat_turn(p_user_id uuid, p_day date); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.release_chat_turn(p_user_id uuid, p_day date) FROM PUBLIC;
GRANT ALL ON FUNCTION public.release_chat_turn(p_user_id uuid, p_day date) TO service_role;


--
-- Name: FUNCTION release_guest_report(p_bucket_key uuid, p_period date); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.release_guest_report(p_bucket_key uuid, p_period date) FROM PUBLIC;
GRANT ALL ON FUNCTION public.release_guest_report(p_bucket_key uuid, p_period date) TO service_role;


--
-- Name: FUNCTION renew_sentiment_backfill(p_scope text, p_token uuid, p_lease_seconds integer, p_covered_from date, p_covered_to date); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.renew_sentiment_backfill(p_scope text, p_token uuid, p_lease_seconds integer, p_covered_from date, p_covered_to date) FROM PUBLIC;
GRANT ALL ON FUNCTION public.renew_sentiment_backfill(p_scope text, p_token uuid, p_lease_seconds integer, p_covered_from date, p_covered_to date) TO service_role;


--
-- Name: FUNCTION revoke_all_refresh_sessions(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.revoke_all_refresh_sessions(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.revoke_all_refresh_sessions(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION revoke_paid_period(p_user_id uuid, p_environment text, p_transaction_id text, p_original_transaction_id text, p_period_end timestamp with time zone); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.revoke_paid_period(p_user_id uuid, p_environment text, p_transaction_id text, p_original_transaction_id text, p_period_end timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.revoke_paid_period(p_user_id uuid, p_environment text, p_transaction_id text, p_original_transaction_id text, p_period_end timestamp with time zone) TO service_role;


--
-- Name: FUNCTION revoke_purchased_credits(p_transaction_id text, p_environment text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.revoke_purchased_credits(p_transaction_id text, p_environment text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.revoke_purchased_credits(p_transaction_id text, p_environment text) TO service_role;


--
-- Name: FUNCTION revoke_refresh_family(p_user_id uuid, p_family_id uuid, p_reason text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.revoke_refresh_family(p_user_id uuid, p_family_id uuid, p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.revoke_refresh_family(p_user_id uuid, p_family_id uuid, p_reason text) TO service_role;


--
-- Name: FUNCTION revoke_tier_credits(p_user_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.revoke_tier_credits(p_user_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.revoke_tier_credits(p_user_id uuid) TO service_role;


--
-- Name: FUNCTION revoke_widget_holdings_grant(p_grant_id uuid, p_user_id uuid, p_reason text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.revoke_widget_holdings_grant(p_grant_id uuid, p_user_id uuid, p_reason text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.revoke_widget_holdings_grant(p_grant_id uuid, p_user_id uuid, p_reason text) TO service_role;


--
-- Name: FUNCTION rotate_refresh_token(p_user_id uuid, p_jti uuid, p_token_iat bigint, p_token_exp bigint, p_legacy boolean, p_new_jti uuid, p_new_family_id uuid, p_new_expires_at timestamp with time zone, p_grace_seconds integer, p_max_children integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.rotate_refresh_token(p_user_id uuid, p_jti uuid, p_token_iat bigint, p_token_exp bigint, p_legacy boolean, p_new_jti uuid, p_new_family_id uuid, p_new_expires_at timestamp with time zone, p_grace_seconds integer, p_max_children integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.rotate_refresh_token(p_user_id uuid, p_jti uuid, p_token_iat bigint, p_token_exp bigint, p_legacy boolean, p_new_jti uuid, p_new_family_id uuid, p_new_expires_at timestamp with time zone, p_grace_seconds integer, p_max_children integer) TO service_role;


--
-- Name: FUNCTION search_all_chunks(query_embedding public.vector, match_threshold double precision, match_count integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.search_all_chunks(query_embedding public.vector, match_threshold double precision, match_count integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.search_all_chunks(query_embedding public.vector, match_threshold double precision, match_count integer) TO service_role;


--
-- Name: FUNCTION search_article_chunks(query_embedding public.vector, match_threshold double precision, match_count integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.search_article_chunks(query_embedding public.vector, match_threshold double precision, match_count integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.search_article_chunks(query_embedding public.vector, match_threshold double precision, match_count integer) TO service_role;


--
-- Name: FUNCTION search_book_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_book_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.search_book_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_book_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.search_book_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_book_id uuid) TO service_role;


--
-- Name: FUNCTION search_filing_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_ticker text, filter_filing_type text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.search_filing_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_ticker text, filter_filing_type text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.search_filing_chunks(query_embedding public.vector, match_threshold double precision, match_count integer, filter_ticker text, filter_filing_type text) TO service_role;


--
-- Name: FUNCTION set_active_portfolio(p_user_id uuid, p_portfolio_id uuid); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.set_active_portfolio(p_user_id uuid, p_portfolio_id uuid) FROM PUBLIC;
GRANT ALL ON FUNCTION public.set_active_portfolio(p_user_id uuid, p_portfolio_id uuid) TO service_role;


--
-- Name: FUNCTION spend_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.spend_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.spend_credits(p_user_id uuid, p_amount integer, p_reason text, p_ref_id text) TO service_role;


--
-- Name: FUNCTION start_refresh_family(p_user_id uuid, p_family_id uuid, p_jti uuid, p_expires_at timestamp with time zone, p_auth_time timestamp with time zone); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.start_refresh_family(p_user_id uuid, p_family_id uuid, p_jti uuid, p_expires_at timestamp with time zone, p_auth_time timestamp with time zone) FROM PUBLIC;
GRANT ALL ON FUNCTION public.start_refresh_family(p_user_id uuid, p_family_id uuid, p_jti uuid, p_expires_at timestamp with time zone, p_auth_time timestamp with time zone) TO service_role;


--
-- Name: FUNCTION subscriptions_keep_max_period_end(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.subscriptions_keep_max_period_end() FROM PUBLIC;


--
-- Name: FUNCTION sync_public_user_email(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.sync_public_user_email() FROM PUBLIC;


--
-- Name: FUNCTION touch_whale_snapshot_processed_at(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.touch_whale_snapshot_processed_at() FROM PUBLIC;


--
-- Name: FUNCTION update_updated_at_column(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.update_updated_at_column() FROM PUBLIC;


--
-- Name: FUNCTION update_whale_followers_count(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.update_whale_followers_count() FROM PUBLIC;


--
-- Name: TABLE widget_holdings_grants; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.widget_holdings_grants TO service_role;


--
-- Name: FUNCTION widget_holdings_grant_is_live(g public.widget_holdings_grants); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.widget_holdings_grant_is_live(g public.widget_holdings_grants) FROM PUBLIC;
GRANT ALL ON FUNCTION public.widget_holdings_grant_is_live(g public.widget_holdings_grants) TO service_role;


--
-- Name: FUNCTION widget_push_register(p_user_id uuid, p_grant_id uuid, p_token text, p_environment text); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.widget_push_register(p_user_id uuid, p_grant_id uuid, p_token text, p_environment text) FROM PUBLIC;
GRANT ALL ON FUNCTION public.widget_push_register(p_user_id uuid, p_grant_id uuid, p_token text, p_environment text) TO service_role;


--
-- Name: FUNCTION widget_push_settle(p_outcomes jsonb); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.widget_push_settle(p_outcomes jsonb) FROM PUBLIC;
GRANT ALL ON FUNCTION public.widget_push_settle(p_outcomes jsonb) TO service_role;


--
-- Name: FUNCTION widget_push_targets(p_scopes text[], p_all boolean, p_grant_ids uuid[], p_after uuid, p_limit integer); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.widget_push_targets(p_scopes text[], p_all boolean, p_grant_ids uuid[], p_after uuid, p_limit integer) FROM PUBLIC;
GRANT ALL ON FUNCTION public.widget_push_targets(p_scopes text[], p_all boolean, p_grant_ids uuid[], p_after uuid, p_limit integer) TO service_role;


--
-- Name: FUNCTION withhold_returning_welcome_credits(); Type: ACL; Schema: public; Owner: -
--

REVOKE ALL ON FUNCTION public.withhold_returning_welcome_credits() FROM PUBLIC;


--
-- Name: FUNCTION apply_rls(wal jsonb, max_record_bytes integer); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.apply_rls(wal jsonb, max_record_bytes integer) TO postgres;
GRANT ALL ON FUNCTION realtime.apply_rls(wal jsonb, max_record_bytes integer) TO dashboard_user;
GRANT ALL ON FUNCTION realtime.apply_rls(wal jsonb, max_record_bytes integer) TO anon;
GRANT ALL ON FUNCTION realtime.apply_rls(wal jsonb, max_record_bytes integer) TO authenticated;
GRANT ALL ON FUNCTION realtime.apply_rls(wal jsonb, max_record_bytes integer) TO service_role;


--
-- Name: FUNCTION authorize(role_name text, topic_name text, claims text, sub text, headers text, read_extensions text[], write_extensions text[], OUT read_allowed boolean[], OUT write_allowed boolean[]); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.authorize(role_name text, topic_name text, claims text, sub text, headers text, read_extensions text[], write_extensions text[], OUT read_allowed boolean[], OUT write_allowed boolean[]) TO postgres;
GRANT ALL ON FUNCTION realtime.authorize(role_name text, topic_name text, claims text, sub text, headers text, read_extensions text[], write_extensions text[], OUT read_allowed boolean[], OUT write_allowed boolean[]) TO dashboard_user;


--
-- Name: FUNCTION broadcast_changes(topic_name text, event_name text, operation text, table_name text, table_schema text, new record, old record, level text); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.broadcast_changes(topic_name text, event_name text, operation text, table_name text, table_schema text, new record, old record, level text) TO postgres;
GRANT ALL ON FUNCTION realtime.broadcast_changes(topic_name text, event_name text, operation text, table_name text, table_schema text, new record, old record, level text) TO dashboard_user;


--
-- Name: FUNCTION build_prepared_statement_sql(prepared_statement_name text, entity regclass, columns realtime.wal_column[]); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.build_prepared_statement_sql(prepared_statement_name text, entity regclass, columns realtime.wal_column[]) TO postgres;
GRANT ALL ON FUNCTION realtime.build_prepared_statement_sql(prepared_statement_name text, entity regclass, columns realtime.wal_column[]) TO dashboard_user;
GRANT ALL ON FUNCTION realtime.build_prepared_statement_sql(prepared_statement_name text, entity regclass, columns realtime.wal_column[]) TO anon;
GRANT ALL ON FUNCTION realtime.build_prepared_statement_sql(prepared_statement_name text, entity regclass, columns realtime.wal_column[]) TO authenticated;
GRANT ALL ON FUNCTION realtime.build_prepared_statement_sql(prepared_statement_name text, entity regclass, columns realtime.wal_column[]) TO service_role;


--
-- Name: FUNCTION "cast"(val text, type_ regtype); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime."cast"(val text, type_ regtype) TO postgres;
GRANT ALL ON FUNCTION realtime."cast"(val text, type_ regtype) TO dashboard_user;
GRANT ALL ON FUNCTION realtime."cast"(val text, type_ regtype) TO anon;
GRANT ALL ON FUNCTION realtime."cast"(val text, type_ regtype) TO authenticated;
GRANT ALL ON FUNCTION realtime."cast"(val text, type_ regtype) TO service_role;


--
-- Name: FUNCTION check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text) TO postgres;
GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text) TO dashboard_user;
GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text) TO anon;
GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text) TO authenticated;
GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text) TO service_role;


--
-- Name: FUNCTION check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text, negate boolean); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text, negate boolean) TO postgres;
GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text, negate boolean) TO dashboard_user;
GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text, negate boolean) TO anon;
GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text, negate boolean) TO authenticated;
GRANT ALL ON FUNCTION realtime.check_equality_op(op realtime.equality_op, type_ regtype, val_1 text, val_2 text, negate boolean) TO service_role;


--
-- Name: FUNCTION filters_hash(filters realtime.user_defined_filter[]); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.filters_hash(filters realtime.user_defined_filter[]) TO postgres;
GRANT ALL ON FUNCTION realtime.filters_hash(filters realtime.user_defined_filter[]) TO dashboard_user;
GRANT ALL ON FUNCTION realtime.filters_hash(filters realtime.user_defined_filter[]) TO anon;
GRANT ALL ON FUNCTION realtime.filters_hash(filters realtime.user_defined_filter[]) TO authenticated;
GRANT ALL ON FUNCTION realtime.filters_hash(filters realtime.user_defined_filter[]) TO service_role;


--
-- Name: FUNCTION is_visible_through_filters(columns realtime.wal_column[], filters realtime.user_defined_filter[]); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.is_visible_through_filters(columns realtime.wal_column[], filters realtime.user_defined_filter[]) TO postgres;
GRANT ALL ON FUNCTION realtime.is_visible_through_filters(columns realtime.wal_column[], filters realtime.user_defined_filter[]) TO dashboard_user;
GRANT ALL ON FUNCTION realtime.is_visible_through_filters(columns realtime.wal_column[], filters realtime.user_defined_filter[]) TO anon;
GRANT ALL ON FUNCTION realtime.is_visible_through_filters(columns realtime.wal_column[], filters realtime.user_defined_filter[]) TO authenticated;
GRANT ALL ON FUNCTION realtime.is_visible_through_filters(columns realtime.wal_column[], filters realtime.user_defined_filter[]) TO service_role;


--
-- Name: FUNCTION list_changes(publication name, slot_name name, max_changes integer, max_record_bytes integer); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.list_changes(publication name, slot_name name, max_changes integer, max_record_bytes integer) TO postgres;
GRANT ALL ON FUNCTION realtime.list_changes(publication name, slot_name name, max_changes integer, max_record_bytes integer) TO dashboard_user;


--
-- Name: FUNCTION list_changes_sync(publication name, slot_name name, max_changes integer, max_record_bytes integer); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.list_changes_sync(publication name, slot_name name, max_changes integer, max_record_bytes integer) TO postgres;
GRANT ALL ON FUNCTION realtime.list_changes_sync(publication name, slot_name name, max_changes integer, max_record_bytes integer) TO dashboard_user;


--
-- Name: FUNCTION quote_wal2json(entity regclass); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.quote_wal2json(entity regclass) TO postgres;
GRANT ALL ON FUNCTION realtime.quote_wal2json(entity regclass) TO dashboard_user;
GRANT ALL ON FUNCTION realtime.quote_wal2json(entity regclass) TO anon;
GRANT ALL ON FUNCTION realtime.quote_wal2json(entity regclass) TO authenticated;
GRANT ALL ON FUNCTION realtime.quote_wal2json(entity regclass) TO service_role;


--
-- Name: FUNCTION send(payload jsonb, event text, topic text, private boolean); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.send(payload jsonb, event text, topic text, private boolean) TO postgres;
GRANT ALL ON FUNCTION realtime.send(payload jsonb, event text, topic text, private boolean) TO dashboard_user;


--
-- Name: FUNCTION send_binary(payload bytea, event text, topic text, private boolean); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.send_binary(payload bytea, event text, topic text, private boolean) TO postgres;
GRANT ALL ON FUNCTION realtime.send_binary(payload bytea, event text, topic text, private boolean) TO dashboard_user;


--
-- Name: FUNCTION settled_changes(slot_name name, max_changes integer, VARIADIC opts text[]); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.settled_changes(slot_name name, max_changes integer, VARIADIC opts text[]) TO postgres;
GRANT ALL ON FUNCTION realtime.settled_changes(slot_name name, max_changes integer, VARIADIC opts text[]) TO dashboard_user;


--
-- Name: FUNCTION subscription_check_filters(); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.subscription_check_filters() TO postgres;
GRANT ALL ON FUNCTION realtime.subscription_check_filters() TO dashboard_user;
GRANT ALL ON FUNCTION realtime.subscription_check_filters() TO anon;
GRANT ALL ON FUNCTION realtime.subscription_check_filters() TO authenticated;
GRANT ALL ON FUNCTION realtime.subscription_check_filters() TO service_role;


--
-- Name: FUNCTION to_regrole(role_name text); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.to_regrole(role_name text) TO postgres;
GRANT ALL ON FUNCTION realtime.to_regrole(role_name text) TO dashboard_user;
GRANT ALL ON FUNCTION realtime.to_regrole(role_name text) TO anon;
GRANT ALL ON FUNCTION realtime.to_regrole(role_name text) TO authenticated;
GRANT ALL ON FUNCTION realtime.to_regrole(role_name text) TO service_role;


--
-- Name: FUNCTION topic(); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.topic() TO postgres;
GRANT ALL ON FUNCTION realtime.topic() TO dashboard_user;


--
-- Name: FUNCTION wal2json_escape_identifier(name text); Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON FUNCTION realtime.wal2json_escape_identifier(name text) TO postgres;
GRANT ALL ON FUNCTION realtime.wal2json_escape_identifier(name text) TO dashboard_user;


--
-- Name: FUNCTION delete_lifecycle_objects(object_ids uuid[]); Type: ACL; Schema: storage; Owner: -
--

REVOKE ALL ON FUNCTION storage.delete_lifecycle_objects(object_ids uuid[]) FROM PUBLIC;
GRANT ALL ON FUNCTION storage.delete_lifecycle_objects(object_ids uuid[]) TO service_role;


--
-- Name: FUNCTION protect_active_lifecycle_states(); Type: ACL; Schema: storage; Owner: -
--

REVOKE ALL ON FUNCTION storage.protect_active_lifecycle_states() FROM PUBLIC;


--
-- Name: FUNCTION reconcile_lifecycle_state(target_bucket_id text, policy_changed boolean); Type: ACL; Schema: storage; Owner: -
--

REVOKE ALL ON FUNCTION storage.reconcile_lifecycle_state(target_bucket_id text, policy_changed boolean) FROM PUBLIC;
GRANT ALL ON FUNCTION storage.reconcile_lifecycle_state(target_bucket_id text, policy_changed boolean) TO service_role;


--
-- Name: FUNCTION wake_lifecycle_state(); Type: ACL; Schema: storage; Owner: -
--

REVOKE ALL ON FUNCTION storage.wake_lifecycle_state() FROM PUBLIC;


--
-- Name: FUNCTION _crypto_aead_det_decrypt(message bytea, additional bytea, key_id bigint, context bytea, nonce bytea); Type: ACL; Schema: vault; Owner: -
--

GRANT ALL ON FUNCTION vault._crypto_aead_det_decrypt(message bytea, additional bytea, key_id bigint, context bytea, nonce bytea) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION vault._crypto_aead_det_decrypt(message bytea, additional bytea, key_id bigint, context bytea, nonce bytea) TO service_role;


--
-- Name: FUNCTION create_secret(new_secret text, new_name text, new_description text, new_key_id uuid); Type: ACL; Schema: vault; Owner: -
--

GRANT ALL ON FUNCTION vault.create_secret(new_secret text, new_name text, new_description text, new_key_id uuid) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION vault.create_secret(new_secret text, new_name text, new_description text, new_key_id uuid) TO service_role;


--
-- Name: FUNCTION update_secret(secret_id uuid, new_secret text, new_name text, new_description text, new_key_id uuid); Type: ACL; Schema: vault; Owner: -
--

GRANT ALL ON FUNCTION vault.update_secret(secret_id uuid, new_secret text, new_name text, new_description text, new_key_id uuid) TO postgres WITH GRANT OPTION;
GRANT ALL ON FUNCTION vault.update_secret(secret_id uuid, new_secret text, new_name text, new_description text, new_key_id uuid) TO service_role;


--
-- Name: TABLE audit_log_entries; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.audit_log_entries TO dashboard_user;
GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.audit_log_entries TO postgres;
GRANT SELECT ON TABLE auth.audit_log_entries TO postgres WITH GRANT OPTION;


--
-- Name: TABLE custom_oauth_providers; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.custom_oauth_providers TO postgres;
GRANT ALL ON TABLE auth.custom_oauth_providers TO dashboard_user;


--
-- Name: TABLE flow_state; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.flow_state TO postgres;
GRANT SELECT ON TABLE auth.flow_state TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.flow_state TO dashboard_user;


--
-- Name: TABLE identities; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.identities TO postgres;
GRANT SELECT ON TABLE auth.identities TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.identities TO dashboard_user;


--
-- Name: TABLE instances; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.instances TO dashboard_user;
GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.instances TO postgres;
GRANT SELECT ON TABLE auth.instances TO postgres WITH GRANT OPTION;


--
-- Name: TABLE mfa_amr_claims; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.mfa_amr_claims TO postgres;
GRANT SELECT ON TABLE auth.mfa_amr_claims TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.mfa_amr_claims TO dashboard_user;


--
-- Name: TABLE mfa_challenges; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.mfa_challenges TO postgres;
GRANT SELECT ON TABLE auth.mfa_challenges TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.mfa_challenges TO dashboard_user;


--
-- Name: TABLE mfa_factors; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.mfa_factors TO postgres;
GRANT SELECT ON TABLE auth.mfa_factors TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.mfa_factors TO dashboard_user;


--
-- Name: TABLE mfa_recovery_code_sets; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.mfa_recovery_code_sets TO postgres;
GRANT ALL ON TABLE auth.mfa_recovery_code_sets TO dashboard_user;


--
-- Name: TABLE mfa_recovery_codes; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.mfa_recovery_codes TO postgres;
GRANT ALL ON TABLE auth.mfa_recovery_codes TO dashboard_user;


--
-- Name: TABLE oauth_authorizations; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.oauth_authorizations TO postgres;
GRANT ALL ON TABLE auth.oauth_authorizations TO dashboard_user;


--
-- Name: TABLE oauth_client_states; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.oauth_client_states TO postgres;
GRANT ALL ON TABLE auth.oauth_client_states TO dashboard_user;


--
-- Name: TABLE oauth_clients; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.oauth_clients TO postgres;
GRANT ALL ON TABLE auth.oauth_clients TO dashboard_user;


--
-- Name: TABLE oauth_consents; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.oauth_consents TO postgres;
GRANT ALL ON TABLE auth.oauth_consents TO dashboard_user;


--
-- Name: TABLE one_time_tokens; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.one_time_tokens TO postgres;
GRANT SELECT ON TABLE auth.one_time_tokens TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.one_time_tokens TO dashboard_user;


--
-- Name: TABLE refresh_tokens; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.refresh_tokens TO dashboard_user;
GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.refresh_tokens TO postgres;
GRANT SELECT ON TABLE auth.refresh_tokens TO postgres WITH GRANT OPTION;


--
-- Name: SEQUENCE refresh_tokens_id_seq; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON SEQUENCE auth.refresh_tokens_id_seq TO dashboard_user;
GRANT ALL ON SEQUENCE auth.refresh_tokens_id_seq TO postgres;


--
-- Name: TABLE saml_providers; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.saml_providers TO postgres;
GRANT SELECT ON TABLE auth.saml_providers TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.saml_providers TO dashboard_user;


--
-- Name: TABLE saml_relay_states; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.saml_relay_states TO postgres;
GRANT SELECT ON TABLE auth.saml_relay_states TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.saml_relay_states TO dashboard_user;


--
-- Name: TABLE schema_migrations; Type: ACL; Schema: auth; Owner: -
--

GRANT SELECT ON TABLE auth.schema_migrations TO postgres WITH GRANT OPTION;


--
-- Name: TABLE scim_tokens; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.scim_tokens TO postgres;
GRANT ALL ON TABLE auth.scim_tokens TO dashboard_user;


--
-- Name: TABLE scim_users; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.scim_users TO postgres;
GRANT ALL ON TABLE auth.scim_users TO dashboard_user;


--
-- Name: TABLE sessions; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.sessions TO postgres;
GRANT SELECT ON TABLE auth.sessions TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.sessions TO dashboard_user;


--
-- Name: TABLE sso_domains; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.sso_domains TO postgres;
GRANT SELECT ON TABLE auth.sso_domains TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.sso_domains TO dashboard_user;


--
-- Name: TABLE sso_providers; Type: ACL; Schema: auth; Owner: -
--

GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.sso_providers TO postgres;
GRANT SELECT ON TABLE auth.sso_providers TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE auth.sso_providers TO dashboard_user;


--
-- Name: TABLE users; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.users TO dashboard_user;
GRANT INSERT,REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE auth.users TO postgres;
GRANT SELECT ON TABLE auth.users TO postgres WITH GRANT OPTION;


--
-- Name: TABLE webauthn_challenges; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.webauthn_challenges TO postgres;
GRANT ALL ON TABLE auth.webauthn_challenges TO dashboard_user;


--
-- Name: TABLE webauthn_credentials; Type: ACL; Schema: auth; Owner: -
--

GRANT ALL ON TABLE auth.webauthn_credentials TO postgres;
GRANT ALL ON TABLE auth.webauthn_credentials TO dashboard_user;


--
-- Name: TABLE pg_stat_statements; Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON TABLE extensions.pg_stat_statements FROM postgres;
GRANT ALL ON TABLE extensions.pg_stat_statements TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE extensions.pg_stat_statements TO dashboard_user;


--
-- Name: TABLE pg_stat_statements_info; Type: ACL; Schema: extensions; Owner: -
--

REVOKE ALL ON TABLE extensions.pg_stat_statements_info FROM postgres;
GRANT ALL ON TABLE extensions.pg_stat_statements_info TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE extensions.pg_stat_statements_info TO dashboard_user;


--
-- Name: TABLE agent_personas; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.agent_personas TO service_role;


--
-- Name: TABLE ai_insight_budget; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.ai_insight_budget TO service_role;


--
-- Name: TABLE ai_insight_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.ai_insight_cache TO service_role;


--
-- Name: SEQUENCE ai_insight_cache_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.ai_insight_cache_id_seq TO service_role;


--
-- Name: TABLE analytics_events; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.analytics_events TO service_role;


--
-- Name: SEQUENCE analytics_events_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.analytics_events_id_seq TO service_role;


--
-- Name: TABLE apple_sign_in_grants; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.apple_sign_in_grants TO service_role;


--
-- Name: TABLE article_chunks; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.article_chunks TO service_role;


--
-- Name: TABLE auth_refresh_families; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.auth_refresh_families TO service_role;


--
-- Name: TABLE auth_refresh_tokens; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.auth_refresh_tokens TO service_role;


--
-- Name: TABLE book_chapters; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.book_chapters TO service_role;


--
-- Name: TABLE book_chunks; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.book_chunks TO service_role;


--
-- Name: TABLE books; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.books TO service_role;


--
-- Name: TABLE chat_messages; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.chat_messages TO service_role;


--
-- Name: TABLE chat_sessions; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.chat_sessions TO service_role;


--
-- Name: TABLE chat_starter_answers; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.chat_starter_answers TO service_role;


--
-- Name: TABLE chat_starters; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.chat_starters TO service_role;


--
-- Name: TABLE chat_usage_budget; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.chat_usage_budget TO service_role;


--
-- Name: TABLE commodity_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.commodity_cache TO service_role;


--
-- Name: TABLE company_filing_chunks; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.company_filing_chunks TO service_role;


--
-- Name: TABLE company_profile_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.company_profile_cache TO service_role;


--
-- Name: TABLE competitor_intel_audit; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.competitor_intel_audit TO service_role;


--
-- Name: SEQUENCE competitor_intel_audit_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.competitor_intel_audit_id_seq TO service_role;


--
-- Name: TABLE competitor_intel_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.competitor_intel_cache TO service_role;


--
-- Name: TABLE competitor_map_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.competitor_map_cache TO service_role;


--
-- Name: TABLE corporate_action_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.corporate_action_cache TO service_role;


--
-- Name: TABLE credit_packs; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT ON TABLE public.credit_packs TO anon;
GRANT SELECT ON TABLE public.credit_packs TO authenticated;
GRANT ALL ON TABLE public.credit_packs TO service_role;


--
-- Name: TABLE credit_purchases; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.credit_purchases TO service_role;


--
-- Name: SEQUENCE credit_purchases_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.credit_purchases_id_seq TO service_role;


--
-- Name: TABLE credit_transactions; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT ON TABLE public.credit_transactions TO authenticated;
GRANT ALL ON TABLE public.credit_transactions TO service_role;


--
-- Name: SEQUENCE credit_transactions_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.credit_transactions_id_seq TO service_role;


--
-- Name: TABLE crypto_coin_id_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.crypto_coin_id_cache TO service_role;


--
-- Name: TABLE crypto_fundamentals_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.crypto_fundamentals_cache TO service_role;


--
-- Name: TABLE crypto_snapshots; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.crypto_snapshots TO service_role;


--
-- Name: TABLE dcf_fair_value_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.dcf_fair_value_cache TO service_role;


--
-- Name: TABLE dcf_fair_value_history; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.dcf_fair_value_history TO service_role;


--
-- Name: SEQUENCE dcf_fair_value_history_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.dcf_fair_value_history_id_seq TO service_role;


--
-- Name: TABLE deleted_account_fingerprints; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.deleted_account_fingerprints TO service_role;


--
-- Name: TABLE device_tokens; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.device_tokens TO service_role;


--
-- Name: SEQUENCE device_tokens_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.device_tokens_id_seq TO service_role;


--
-- Name: TABLE earnings_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.earnings_cache TO service_role;


--
-- Name: TABLE earnings_filing_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.earnings_filing_cache TO service_role;


--
-- Name: TABLE etf_snapshot_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.etf_snapshot_cache TO service_role;


--
-- Name: TABLE geopolitical_macro_audit; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.geopolitical_macro_audit TO service_role;


--
-- Name: SEQUENCE geopolitical_macro_audit_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.geopolitical_macro_audit_id_seq TO service_role;


--
-- Name: TABLE geopolitical_macro_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.geopolitical_macro_cache TO service_role;


--
-- Name: TABLE growth_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.growth_cache TO service_role;


--
-- Name: TABLE guest_report_budget; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.guest_report_budget TO service_role;


--
-- Name: TABLE health_check_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.health_check_cache TO service_role;


--
-- Name: TABLE hedge_fund_quarters; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.hedge_fund_quarters TO service_role;


--
-- Name: TABLE holders_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.holders_cache TO service_role;


--
-- Name: TABLE index_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.index_cache TO service_role;


--
-- Name: TABLE index_macro_forecast_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.index_macro_forecast_cache TO service_role;


--
-- Name: TABLE industry_dossier; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.industry_dossier TO service_role;


--
-- Name: SEQUENCE industry_dossier_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.industry_dossier_id_seq TO service_role;


--
-- Name: TABLE industry_moat_benchmarks; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.industry_moat_benchmarks TO service_role;


--
-- Name: SEQUENCE industry_moat_benchmarks_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.industry_moat_benchmarks_id_seq TO service_role;


--
-- Name: TABLE industry_override_audit; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.industry_override_audit TO service_role;


--
-- Name: SEQUENCE industry_override_audit_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.industry_override_audit_id_seq TO service_role;


--
-- Name: TABLE ip_intel_audit; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.ip_intel_audit TO service_role;


--
-- Name: SEQUENCE ip_intel_audit_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.ip_intel_audit_id_seq TO service_role;


--
-- Name: TABLE ip_intel_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.ip_intel_cache TO service_role;


--
-- Name: TABLE learn_narration_jobs; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.learn_narration_jobs TO service_role;


--
-- Name: TABLE learn_weekly_pieces; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.learn_weekly_pieces TO service_role;


--
-- Name: TABLE lessons; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT ON TABLE public.lessons TO anon;
GRANT SELECT ON TABLE public.lessons TO authenticated;
GRANT ALL ON TABLE public.lessons TO service_role;


--
-- Name: TABLE market_close_snapshot; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.market_close_snapshot TO service_role;


--
-- Name: TABLE market_deep_dive_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.market_deep_dive_cache TO service_role;


--
-- Name: TABLE marketing_assets; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.marketing_assets TO service_role;


--
-- Name: TABLE marketing_link_hits; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.marketing_link_hits TO service_role;


--
-- Name: TABLE marketing_posts; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.marketing_posts TO service_role;


--
-- Name: TABLE marketing_runs; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.marketing_runs TO service_role;


--
-- Name: TABLE marketing_scripts; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.marketing_scripts TO service_role;


--
-- Name: TABLE marketing_studio_items; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.marketing_studio_items TO service_role;


--
-- Name: TABLE marketing_studio_state; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.marketing_studio_state TO service_role;


--
-- Name: TABLE moat_intel_audit; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.moat_intel_audit TO service_role;


--
-- Name: SEQUENCE moat_intel_audit_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.moat_intel_audit_id_seq TO service_role;


--
-- Name: TABLE moat_intel_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.moat_intel_cache TO service_role;


--
-- Name: TABLE money_move_articles; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.money_move_articles TO service_role;


--
-- Name: TABLE news_sentiment_log; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.news_sentiment_log TO service_role;


--
-- Name: TABLE notification_job_state; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.notification_job_state TO service_role;


--
-- Name: TABLE plan_credits; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT ON TABLE public.plan_credits TO anon;
GRANT SELECT ON TABLE public.plan_credits TO authenticated;
GRANT ALL ON TABLE public.plan_credits TO service_role;


--
-- Name: TABLE podcast_episodes; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.podcast_episodes TO service_role;


--
-- Name: TABLE portfolio_amount_basis; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.portfolio_amount_basis TO service_role;


--
-- Name: TABLE portfolio_digest_attempts; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.portfolio_digest_attempts TO service_role;


--
-- Name: SEQUENCE portfolio_digest_attempts_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.portfolio_digest_attempts_id_seq TO service_role;


--
-- Name: TABLE portfolio_digest_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.portfolio_digest_cache TO service_role;


--
-- Name: SEQUENCE portfolio_digest_cache_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.portfolio_digest_cache_id_seq TO service_role;


--
-- Name: TABLE portfolio_digest_schedule; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.portfolio_digest_schedule TO service_role;


--
-- Name: TABLE portfolio_items; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.portfolio_items TO service_role;


--
-- Name: TABLE portfolios; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.portfolios TO service_role;


--
-- Name: TABLE price_alerts; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.price_alerts TO service_role;


--
-- Name: TABLE price_catalyst_audit; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.price_catalyst_audit TO service_role;


--
-- Name: SEQUENCE price_catalyst_audit_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.price_catalyst_audit_id_seq TO service_role;


--
-- Name: TABLE price_catalyst_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.price_catalyst_cache TO service_role;


--
-- Name: TABLE profit_power_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.profit_power_cache TO service_role;


--
-- Name: TABLE push_send_log; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.push_send_log TO service_role;


--
-- Name: TABLE research_reports; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.research_reports TO service_role;


--
-- Name: TABLE revenue_breakdown_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.revenue_breakdown_cache TO service_role;


--
-- Name: TABLE search_pick_daily; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.search_pick_daily TO service_role;


--
-- Name: TABLE sec_concept_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.sec_concept_cache TO service_role;


--
-- Name: TABLE sector_aggregates; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.sector_aggregates TO service_role;


--
-- Name: TABLE sector_benchmarks; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.sector_benchmarks TO service_role;


--
-- Name: SEQUENCE sector_benchmarks_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.sector_benchmarks_id_seq TO service_role;


--
-- Name: TABLE share_class_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.share_class_cache TO service_role;


--
-- Name: TABLE short_interest_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.short_interest_cache TO service_role;


--
-- Name: TABLE signal_of_confidence_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.signal_of_confidence_cache TO service_role;


--
-- Name: TABLE signals_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.signals_cache TO service_role;


--
-- Name: SEQUENCE signals_cache_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.signals_cache_id_seq TO service_role;


--
-- Name: TABLE snapshot_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.snapshot_cache TO service_role;


--
-- Name: TABLE social_mentions_history; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.social_mentions_history TO service_role;


--
-- Name: TABLE stock_fundamentals_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.stock_fundamentals_cache TO service_role;


--
-- Name: TABLE subscription_credit_periods; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.subscription_credit_periods TO service_role;


--
-- Name: SEQUENCE subscription_credit_periods_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.subscription_credit_periods_id_seq TO service_role;


--
-- Name: TABLE subscription_transactions; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.subscription_transactions TO service_role;


--
-- Name: SEQUENCE subscription_transactions_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.subscription_transactions_id_seq TO service_role;


--
-- Name: TABLE subscriptions; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT ON TABLE public.subscriptions TO authenticated;
GRANT ALL ON TABLE public.subscriptions TO service_role;


--
-- Name: TABLE terms_acceptances; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.terms_acceptances TO service_role;


--
-- Name: SEQUENCE terms_acceptances_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.terms_acceptances_id_seq TO service_role;


--
-- Name: TABLE theme_daily_insights; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.theme_daily_insights TO service_role;


--
-- Name: TABLE theme_relevance_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.theme_relevance_cache TO service_role;


--
-- Name: TABLE theme_rotation_decisions; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.theme_rotation_decisions TO service_role;


--
-- Name: SEQUENCE theme_rotation_decisions_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.theme_rotation_decisions_id_seq TO service_role;


--
-- Name: TABLE theme_rotation_runs; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.theme_rotation_runs TO service_role;


--
-- Name: TABLE ticker_data_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.ticker_data_cache TO service_role;


--
-- Name: TABLE ticker_news_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.ticker_news_cache TO service_role;


--
-- Name: TABLE ticker_report_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.ticker_report_cache TO service_role;


--
-- Name: TABLE ticker_volatility_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.ticker_volatility_cache TO service_role;


--
-- Name: TABLE trending_themes; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.trending_themes TO service_role;


--
-- Name: TABLE trillion_club_companies; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.trillion_club_companies TO service_role;


--
-- Name: TABLE trillion_club_filings; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.trillion_club_filings TO service_role;


--
-- Name: TABLE trillion_club_stake_findings; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.trillion_club_stake_findings TO service_role;


--
-- Name: TABLE trillion_club_stakes; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.trillion_club_stakes TO service_role;


--
-- Name: TABLE updates_insight_state; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.updates_insight_state TO service_role;


--
-- Name: SEQUENCE updates_insight_state_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.updates_insight_state_id_seq TO service_role;


--
-- Name: TABLE user_credits; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.user_credits TO service_role;


--
-- Name: TABLE user_investor_profile; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.user_investor_profile TO service_role;


--
-- Name: TABLE user_learn_progress; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.user_learn_progress TO service_role;


--
-- Name: SEQUENCE user_learn_progress_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.user_learn_progress_id_seq TO service_role;


--
-- Name: TABLE user_memory_facts; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.user_memory_facts TO service_role;


--
-- Name: SEQUENCE user_memory_facts_id_seq; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT,USAGE ON SEQUENCE public.user_memory_facts_id_seq TO service_role;


--
-- Name: TABLE user_settings; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.user_settings TO service_role;


--
-- Name: TABLE users; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.users TO service_role;


--
-- Name: TABLE vector_search_stats; Type: ACL; Schema: public; Owner: -
--

GRANT SELECT ON TABLE public.vector_search_stats TO service_role;


--
-- Name: TABLE watchlist_items; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.watchlist_items TO service_role;


--
-- Name: TABLE whale_alerts; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whale_alerts TO service_role;


--
-- Name: TABLE whale_filing_snapshots; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whale_filing_snapshots TO service_role;


--
-- Name: TABLE whale_follows; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whale_follows TO service_role;


--
-- Name: TABLE whale_holdings; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whale_holdings TO service_role;


--
-- Name: TABLE whale_profile_cache; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whale_profile_cache TO service_role;


--
-- Name: TABLE whale_sector_allocations; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whale_sector_allocations TO service_role;


--
-- Name: TABLE whale_trade_groups; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whale_trade_groups TO service_role;


--
-- Name: TABLE whale_trades; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whale_trades TO service_role;


--
-- Name: TABLE whales; Type: ACL; Schema: public; Owner: -
--

GRANT ALL ON TABLE public.whales TO service_role;


--
-- Name: TABLE messages; Type: ACL; Schema: realtime; Owner: -
--

GRANT REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLE realtime.messages TO postgres;
GRANT SELECT,INSERT ON TABLE realtime.messages TO postgres WITH GRANT OPTION;
GRANT ALL ON TABLE realtime.messages TO dashboard_user;
GRANT SELECT,INSERT,UPDATE ON TABLE realtime.messages TO anon;
GRANT SELECT,INSERT,UPDATE ON TABLE realtime.messages TO authenticated;
GRANT SELECT,INSERT,UPDATE ON TABLE realtime.messages TO service_role;


--
-- Name: TABLE subscription; Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON TABLE realtime.subscription TO postgres;
GRANT ALL ON TABLE realtime.subscription TO dashboard_user;
GRANT SELECT ON TABLE realtime.subscription TO anon;
GRANT SELECT ON TABLE realtime.subscription TO authenticated;
GRANT SELECT ON TABLE realtime.subscription TO service_role;


--
-- Name: SEQUENCE subscription_id_seq; Type: ACL; Schema: realtime; Owner: -
--

GRANT ALL ON SEQUENCE realtime.subscription_id_seq TO postgres;
GRANT ALL ON SEQUENCE realtime.subscription_id_seq TO dashboard_user;
GRANT USAGE ON SEQUENCE realtime.subscription_id_seq TO anon;
GRANT USAGE ON SEQUENCE realtime.subscription_id_seq TO authenticated;
GRANT USAGE ON SEQUENCE realtime.subscription_id_seq TO service_role;


--
-- Name: TABLE bucket_lifecycle_states; Type: ACL; Schema: storage; Owner: -
--

GRANT ALL ON TABLE storage.bucket_lifecycle_states TO service_role;
GRANT SELECT ON TABLE storage.bucket_lifecycle_states TO postgres;


--
-- Name: TABLE buckets; Type: ACL; Schema: storage; Owner: -
--

REVOKE ALL ON TABLE storage.buckets FROM supabase_storage_admin;
GRANT ALL ON TABLE storage.buckets TO supabase_storage_admin WITH GRANT OPTION;
GRANT ALL ON TABLE storage.buckets TO service_role;
GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE storage.buckets TO authenticated;
GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE storage.buckets TO anon;
GRANT ALL ON TABLE storage.buckets TO postgres WITH GRANT OPTION;


--
-- Name: TABLE buckets_analytics; Type: ACL; Schema: storage; Owner: -
--

GRANT ALL ON TABLE storage.buckets_analytics TO service_role;
GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE storage.buckets_analytics TO authenticated;
GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE storage.buckets_analytics TO anon;


--
-- Name: TABLE buckets_vectors; Type: ACL; Schema: storage; Owner: -
--

GRANT SELECT ON TABLE storage.buckets_vectors TO service_role;
GRANT SELECT ON TABLE storage.buckets_vectors TO anon;
GRANT SELECT ON TABLE storage.buckets_vectors TO authenticated;


--
-- Name: TABLE lifecycle_abandoned_artifacts; Type: ACL; Schema: storage; Owner: -
--

GRANT ALL ON TABLE storage.lifecycle_abandoned_artifacts TO service_role;
GRANT SELECT ON TABLE storage.lifecycle_abandoned_artifacts TO postgres;


--
-- Name: TABLE objects; Type: ACL; Schema: storage; Owner: -
--

REVOKE ALL ON TABLE storage.objects FROM supabase_storage_admin;
GRANT ALL ON TABLE storage.objects TO supabase_storage_admin WITH GRANT OPTION;
GRANT ALL ON TABLE storage.objects TO service_role;
GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE storage.objects TO authenticated;
GRANT SELECT,INSERT,DELETE,UPDATE ON TABLE storage.objects TO anon;
GRANT ALL ON TABLE storage.objects TO postgres WITH GRANT OPTION;


--
-- Name: TABLE s3_multipart_uploads; Type: ACL; Schema: storage; Owner: -
--

GRANT ALL ON TABLE storage.s3_multipart_uploads TO service_role;
GRANT SELECT ON TABLE storage.s3_multipart_uploads TO authenticated;
GRANT SELECT ON TABLE storage.s3_multipart_uploads TO anon;


--
-- Name: TABLE s3_multipart_uploads_parts; Type: ACL; Schema: storage; Owner: -
--

GRANT ALL ON TABLE storage.s3_multipart_uploads_parts TO service_role;
GRANT SELECT ON TABLE storage.s3_multipart_uploads_parts TO authenticated;
GRANT SELECT ON TABLE storage.s3_multipart_uploads_parts TO anon;


--
-- Name: TABLE vector_indexes; Type: ACL; Schema: storage; Owner: -
--

GRANT SELECT ON TABLE storage.vector_indexes TO service_role;
GRANT SELECT ON TABLE storage.vector_indexes TO anon;
GRANT SELECT ON TABLE storage.vector_indexes TO authenticated;


--
-- Name: TABLE secrets; Type: ACL; Schema: vault; Owner: -
--

GRANT SELECT,REFERENCES,DELETE,TRUNCATE ON TABLE vault.secrets TO postgres WITH GRANT OPTION;
GRANT SELECT,DELETE ON TABLE vault.secrets TO service_role;


--
-- Name: TABLE decrypted_secrets; Type: ACL; Schema: vault; Owner: -
--

GRANT SELECT,REFERENCES,DELETE,TRUNCATE ON TABLE vault.decrypted_secrets TO postgres WITH GRANT OPTION;
GRANT SELECT,DELETE ON TABLE vault.decrypted_secrets TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR SEQUENCES; Type: DEFAULT ACL; Schema: auth; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_auth_admin IN SCHEMA auth GRANT ALL ON SEQUENCES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_auth_admin IN SCHEMA auth GRANT ALL ON SEQUENCES TO dashboard_user;


--
-- Name: DEFAULT PRIVILEGES FOR FUNCTIONS; Type: DEFAULT ACL; Schema: auth; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_auth_admin IN SCHEMA auth GRANT ALL ON FUNCTIONS TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_auth_admin IN SCHEMA auth GRANT ALL ON FUNCTIONS TO dashboard_user;


--
-- Name: DEFAULT PRIVILEGES FOR TABLES; Type: DEFAULT ACL; Schema: auth; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_auth_admin IN SCHEMA auth GRANT ALL ON TABLES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_auth_admin IN SCHEMA auth GRANT ALL ON TABLES TO dashboard_user;


--
-- Name: DEFAULT PRIVILEGES FOR SEQUENCES; Type: DEFAULT ACL; Schema: extensions; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA extensions GRANT ALL ON SEQUENCES TO postgres WITH GRANT OPTION;


--
-- Name: DEFAULT PRIVILEGES FOR FUNCTIONS; Type: DEFAULT ACL; Schema: extensions; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA extensions GRANT ALL ON FUNCTIONS TO postgres WITH GRANT OPTION;


--
-- Name: DEFAULT PRIVILEGES FOR TABLES; Type: DEFAULT ACL; Schema: extensions; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA extensions GRANT ALL ON TABLES TO postgres WITH GRANT OPTION;


--
-- Name: DEFAULT PRIVILEGES FOR SEQUENCES; Type: DEFAULT ACL; Schema: graphql; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON SEQUENCES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON SEQUENCES TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON SEQUENCES TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON SEQUENCES TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR FUNCTIONS; Type: DEFAULT ACL; Schema: graphql; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON FUNCTIONS TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON FUNCTIONS TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON FUNCTIONS TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON FUNCTIONS TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR TABLES; Type: DEFAULT ACL; Schema: graphql; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON TABLES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON TABLES TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON TABLES TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql GRANT ALL ON TABLES TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR SEQUENCES; Type: DEFAULT ACL; Schema: graphql_public; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON SEQUENCES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON SEQUENCES TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON SEQUENCES TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON SEQUENCES TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR FUNCTIONS; Type: DEFAULT ACL; Schema: graphql_public; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON FUNCTIONS TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON FUNCTIONS TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON FUNCTIONS TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON FUNCTIONS TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR TABLES; Type: DEFAULT ACL; Schema: graphql_public; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON TABLES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON TABLES TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON TABLES TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA graphql_public GRANT ALL ON TABLES TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR SEQUENCES; Type: DEFAULT ACL; Schema: realtime; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA realtime GRANT ALL ON SEQUENCES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA realtime GRANT ALL ON SEQUENCES TO dashboard_user;


--
-- Name: DEFAULT PRIVILEGES FOR FUNCTIONS; Type: DEFAULT ACL; Schema: realtime; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA realtime GRANT ALL ON FUNCTIONS TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA realtime GRANT ALL ON FUNCTIONS TO dashboard_user;


--
-- Name: DEFAULT PRIVILEGES FOR TABLES; Type: DEFAULT ACL; Schema: realtime; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA realtime GRANT REFERENCES,DELETE,TRIGGER,TRUNCATE,MAINTAIN,UPDATE ON TABLES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA realtime GRANT SELECT,INSERT ON TABLES TO postgres WITH GRANT OPTION;
ALTER DEFAULT PRIVILEGES FOR ROLE supabase_admin IN SCHEMA realtime GRANT ALL ON TABLES TO dashboard_user;


--
-- Name: DEFAULT PRIVILEGES FOR SEQUENCES; Type: DEFAULT ACL; Schema: storage; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON SEQUENCES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON SEQUENCES TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON SEQUENCES TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON SEQUENCES TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR FUNCTIONS; Type: DEFAULT ACL; Schema: storage; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON FUNCTIONS TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON FUNCTIONS TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON FUNCTIONS TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON FUNCTIONS TO service_role;


--
-- Name: DEFAULT PRIVILEGES FOR TABLES; Type: DEFAULT ACL; Schema: storage; Owner: -
--

ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON TABLES TO postgres;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON TABLES TO anon;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON TABLES TO authenticated;
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA storage GRANT ALL ON TABLES TO service_role;


--
-- Name: issue_graphql_placeholder; Type: EVENT TRIGGER; Schema: -; Owner: -
--

CREATE EVENT TRIGGER issue_graphql_placeholder ON sql_drop
         WHEN TAG IN ('DROP EXTENSION')
   EXECUTE FUNCTION extensions.set_graphql_placeholder();


--
-- Name: issue_pg_cron_access; Type: EVENT TRIGGER; Schema: -; Owner: -
--

CREATE EVENT TRIGGER issue_pg_cron_access ON ddl_command_end
         WHEN TAG IN ('CREATE EXTENSION')
   EXECUTE FUNCTION extensions.grant_pg_cron_access();


--
-- Name: issue_pg_graphql_access; Type: EVENT TRIGGER; Schema: -; Owner: -
--

CREATE EVENT TRIGGER issue_pg_graphql_access ON ddl_command_end
         WHEN TAG IN ('CREATE FUNCTION')
   EXECUTE FUNCTION extensions.grant_pg_graphql_access();


--
-- Name: issue_pg_net_access; Type: EVENT TRIGGER; Schema: -; Owner: -
--

CREATE EVENT TRIGGER issue_pg_net_access ON ddl_command_end
         WHEN TAG IN ('CREATE EXTENSION')
   EXECUTE FUNCTION extensions.grant_pg_net_access();


--
-- Name: pgrst_ddl_watch; Type: EVENT TRIGGER; Schema: -; Owner: -
--

CREATE EVENT TRIGGER pgrst_ddl_watch ON ddl_command_end
   EXECUTE FUNCTION extensions.pgrst_ddl_watch();


--
-- Name: pgrst_drop_watch; Type: EVENT TRIGGER; Schema: -; Owner: -
--

CREATE EVENT TRIGGER pgrst_drop_watch ON sql_drop
   EXECUTE FUNCTION extensions.pgrst_drop_watch();


--
-- PostgreSQL database dump complete
--

\unrestrict PKY16HrmLndW29IVirOILPhCDBgSijIxmr5eFVgGqzDL2dLXVjgotMn1TvIouPh

