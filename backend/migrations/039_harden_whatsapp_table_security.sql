-- =============================================================================
-- Migration 039 — WhatsApp Tables RLS & Privilege Hardening (Candidate)
-- =============================================================================
-- Prerequisites:
--   • Migration 037 (whatsapp_sessions)
--   • Migration 038 (whatsapp_monthly_usage, whatsapp_webhook_events,
--                    whatsapp_outbound_messages, whatsapp_unmatched_statuses)
--
-- Security Model:
--   1. Enable Row-Level Security (RLS) on all five WhatsApp tables.
--      No permissive policies are created -> PostgreSQL default-deny for all
--      non-owner, non-BYPASSRLS roles.
--   2. Explicitly REVOKE ALL table privileges from PUBLIC.
--      Covers SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER.
--      (TRUNCATE is not controlled by RLS, so explicit REVOKE is mandatory.)
--   3. Conditionally REVOKE ALL table privileges from anon and authenticated
--      if those roles exist (using DO $$ ... $$).
--   4. Conditionally REVOKE ALL sequence privileges on
--      whatsapp_outbound_messages_id_seq and whatsapp_unmatched_statuses_id_seq
--      from PUBLIC, and from anon / authenticated if those roles exist.
--   5. Preserve backend access: trusted owner / BYPASSRLS role (postgres)
--      is not revoked and FORCE ROW LEVEL SECURITY is not enabled.
--
-- Transaction & Failure Safety:
--   Wrapped in explicit BEGIN; ... COMMIT; so execution via Supabase SQL Editor
--   or psql is atomic. IF EXISTS is intentionally omitted on ALTER TABLE so
--   missing prerequisite tables fail loudly and roll back the transaction.
-- =============================================================================

BEGIN;

-- ── 1. Enable Row-Level Security on all five WhatsApp tables ─────────────────
-- Fail loudly if any required table is missing.
ALTER TABLE public.whatsapp_sessions           ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.whatsapp_monthly_usage      ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.whatsapp_webhook_events     ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.whatsapp_outbound_messages  ENABLE ROW LEVEL SECURITY;
ALTER TABLE public.whatsapp_unmatched_statuses ENABLE ROW LEVEL SECURITY;

-- ── 2. Revoke all table privileges from PUBLIC ───────────────────────────────
-- Closes inherited PUBLIC access, including TRUNCATE (not governed by RLS).
REVOKE ALL ON TABLE public.whatsapp_sessions           FROM PUBLIC;
REVOKE ALL ON TABLE public.whatsapp_monthly_usage      FROM PUBLIC;
REVOKE ALL ON TABLE public.whatsapp_webhook_events     FROM PUBLIC;
REVOKE ALL ON TABLE public.whatsapp_outbound_messages  FROM PUBLIC;
REVOKE ALL ON TABLE public.whatsapp_unmatched_statuses FROM PUBLIC;

-- ── 3. Conditionally revoke table privileges from Supabase client roles ──────
DO $$
DECLARE
    v_role  TEXT;
    v_table TEXT;
    v_tables TEXT[] := ARRAY[
        'whatsapp_sessions',
        'whatsapp_monthly_usage',
        'whatsapp_webhook_events',
        'whatsapp_outbound_messages',
        'whatsapp_unmatched_statuses'
    ];
BEGIN
    FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = v_role) THEN
            FOREACH v_table IN ARRAY v_tables LOOP
                EXECUTE format('REVOKE ALL ON TABLE public.%I FROM %I', v_table, v_role);
            END LOOP;
        END IF;
    END LOOP;
END $$;

-- ── 4. Conditionally revoke sequence privileges from PUBLIC & client roles ───
DO $$
DECLARE
    v_seq  TEXT;
    v_role TEXT;
    v_seqs TEXT[] := ARRAY[
        'whatsapp_outbound_messages_id_seq',
        'whatsapp_unmatched_statuses_id_seq'
    ];
BEGIN
    FOREACH v_seq IN ARRAY v_seqs LOOP
        IF EXISTS (
            SELECT 1
            FROM pg_sequences
            WHERE schemaname = 'public'
              AND sequencename = v_seq
        ) THEN
            EXECUTE format('REVOKE ALL ON SEQUENCE public.%I FROM PUBLIC', v_seq);

            FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = v_role) THEN
                    EXECUTE format('REVOKE ALL ON SEQUENCE public.%I FROM %I', v_seq, v_role);
                END IF;
            END LOOP;
        END IF;
    END LOOP;
END $$;

COMMIT;
