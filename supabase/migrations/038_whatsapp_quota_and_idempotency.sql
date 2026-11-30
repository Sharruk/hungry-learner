-- =============================================================================
-- Migration 038 — WhatsApp Quota, Durable Events & Multi-Outbound Tracking
-- TN State Board Student Portal — Hungry Learner
-- =============================================================================
-- Prerequisites:
--   • Requires Migration 037 (whatsapp_sessions) to be applied first.
--
-- Purpose:
--   1. Extends whatsapp_sessions with warning tracking, 24h window timestamp,
--      multi-PDF study material selection, and per-student daily rate limiting.
--   2. Adds whatsapp_monthly_usage with hard DB-level CHECK (outbound_count <= 950).
--   3. Adds whatsapp_webhook_events for durable ingestion, lease-based recovery,
--      and PII-minimizing retention cleanup.
--   4. Adds whatsapp_outbound_messages for independent tracking of Warning,
--      PDF_DOCUMENT, INTERACTIVE_MENU, and TEXT dispatches.
--   5. Adds whatsapp_unmatched_statuses with idempotency protection for
--      out-of-order / early Meta delivery-status webhooks.
-- =============================================================================

-- ── 1. Extend whatsapp_sessions (compatible with 037) ─────────────────────────
ALTER TABLE whatsapp_sessions
    ADD COLUMN IF NOT EXISTS last_warned_month      VARCHAR(7),
    ADD COLUMN IF NOT EXISTS last_inbound_at        TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS material_id            UUID,
    ADD COLUMN IF NOT EXISTS daily_outbound_count   INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS daily_count_date       DATE,
    ADD COLUMN IF NOT EXISTS last_invalid_reply_at  TIMESTAMPTZ;

COMMENT ON COLUMN whatsapp_sessions.last_warned_month     IS 'Calendar month (YYYY-MM in WABA timezone) when student last received the monthly-limit warning.';
COMMENT ON COLUMN whatsapp_sessions.last_inbound_at       IS 'Timestamp of most recent inbound student message; governs 24-hour customer service window.';
COMMENT ON COLUMN whatsapp_sessions.material_id           IS 'Selected study_materials UUID while student picks among multiple attached PDFs.';
COMMENT ON COLUMN whatsapp_sessions.daily_outbound_count  IS 'Outbound messages sent to this student on daily_count_date.';
COMMENT ON COLUMN whatsapp_sessions.daily_count_date      IS 'Calendar date (in WABA timezone) for daily_outbound_count reset.';
COMMENT ON COLUMN whatsapp_sessions.last_invalid_reply_at IS 'Timestamp of last invalid-input fallback reply; used for spam cooldown.';

-- ── 2. Monthly Outbound Usage Counter (Hard Ceiling = 950) ────────────────────
CREATE TABLE IF NOT EXISTS whatsapp_monthly_usage (
    year_month      VARCHAR(7)  PRIMARY KEY,
    outbound_count  INTEGER     NOT NULL DEFAULT 0
                                CHECK (outbound_count >= 0 AND outbound_count <= 950),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

COMMENT ON TABLE whatsapp_monthly_usage IS 'Tracks total attempted outbound WhatsApp messages per calendar month (WABA timezone). Hard-capped at 950.';

-- ── 3. Durable Inbound Webhook Events ─────────────────────────────────────────
CREATE TABLE IF NOT EXISTS whatsapp_webhook_events (
    message_id      VARCHAR(128) PRIMARY KEY,
    phone_number    VARCHAR(30)  NOT NULL,
    raw_payload     JSONB        NOT NULL DEFAULT '{}'::jsonb,
    status          VARCHAR(30)  NOT NULL DEFAULT 'RECEIVED'
                                 CHECK (status IN (
                                     'RECEIVED',
                                     'QUOTA_RESERVED',
                                     'PROCESSING_OUTBOUND',
                                     'COMPLETED',
                                     'FAILED_PRE_DISPATCH',
                                     'AMBIGUOUS_PARTIAL',
                                     'DROPPED_QUOTA',
                                     'DROPPED_WINDOW',
                                     'DROPPED_COOLDOWN',
                                     'DROPPED_DAILY_LIMIT'
                                 )),
    locked_until    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    last_error      TEXT,
    created_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ  NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_wa_events_pending
    ON whatsapp_webhook_events (status, locked_until);

CREATE INDEX IF NOT EXISTS idx_wa_events_retention
    ON whatsapp_webhook_events (status, created_at);

COMMENT ON TABLE whatsapp_webhook_events IS 'Durable queue and idempotency log for incoming Meta WhatsApp webhooks (keyed by inbound wamid).';

-- ── 4. Independent Outbound Message Tracking ──────────────────────────────────
CREATE TABLE IF NOT EXISTS whatsapp_outbound_messages (
    id                  BIGSERIAL    PRIMARY KEY,
    inbound_message_id  VARCHAR(128) NOT NULL REFERENCES whatsapp_webhook_events(message_id) ON DELETE CASCADE,
    phone_number        VARCHAR(30)  NOT NULL,
    message_kind        VARCHAR(30)  NOT NULL
                                     CHECK (message_kind IN ('WARNING', 'PDF_DOCUMENT', 'INTERACTIVE_MENU', 'TEXT')),
    sequence_order      SMALLINT     NOT NULL DEFAULT 1,
    payload             JSONB        NOT NULL,
    dispatch_status     VARCHAR(30)  NOT NULL DEFAULT 'PENDING'
                                     CHECK (dispatch_status IN (
                                         'PENDING',
                                         'DISPATCH_STARTED',
                                         'META_ACCEPTED',
                                         'DELIVERED',
                                         'READ',
                                         'FAILED_REJECTED',
                                         'FAILED_DELIVERY',
                                         'AMBIGUOUS'
                                     )),
    outbound_wamid      VARCHAR(128) UNIQUE,
    api_response        JSONB,
    error_detail        TEXT,
    created_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    updated_at          TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (inbound_message_id, sequence_order)
);

CREATE INDEX IF NOT EXISTS idx_wa_outbound_pending
    ON whatsapp_outbound_messages (inbound_message_id, sequence_order)
    WHERE dispatch_status = 'PENDING';

COMMENT ON TABLE whatsapp_outbound_messages IS 'Independent dispatch & delivery-status tracking for every outbound WhatsApp message (warning, PDF, menu, text).';

-- ── 5. Unmatched Delivery Status Staging (Race-Condition & Idempotency Safe) ──
CREATE TABLE IF NOT EXISTS whatsapp_unmatched_statuses (
    id                BIGSERIAL    PRIMARY KEY,
    outbound_wamid    VARCHAR(128) NOT NULL,
    meta_status       VARCHAR(30)  NOT NULL,
    status_timestamp  TIMESTAMPTZ,
    error_detail      TEXT,
    raw_status        JSONB        NOT NULL DEFAULT '{}'::jsonb,
    reconciled        BOOLEAN      NOT NULL DEFAULT FALSE,
    created_at        TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    UNIQUE (outbound_wamid, meta_status)
);

CREATE INDEX IF NOT EXISTS idx_wa_unmatched_wamid
    ON whatsapp_unmatched_statuses (outbound_wamid)
    WHERE reconciled = FALSE;

COMMENT ON TABLE whatsapp_unmatched_statuses IS 'Temporarily stores Meta delivery-status webhooks arriving before outbound_wamid is committed; deduplicated by (outbound_wamid, meta_status).';
