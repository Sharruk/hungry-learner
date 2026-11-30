-- =============================================================================
-- Migration 037 — WhatsApp Bot Sessions Persistence
-- TN State Board Student Portal — Hungry Learner
-- =============================================================================
-- Purpose:
--   Persists conversation state for the WhatsApp Bot across stateless/serverless
--   invocations (Vercel and container microVMs).
--
-- Features:
--   • Stores user dialog state, selected class, resource type, subject, exam/category
--   • Indexed by last_interaction_at for efficient TTL cleanup
--   • Foreign keys to classes, subjects, and categories are ON DELETE SET NULL
--     to preserve session stability if an entity is archived
--   • Completely isolated from users and student community authentication
-- =============================================================================

CREATE TABLE IF NOT EXISTS whatsapp_sessions (
    phone_number        VARCHAR(30)     PRIMARY KEY,
    current_state       VARCHAR(50)     NOT NULL DEFAULT 'INITIAL',
    class_id            INTEGER         REFERENCES classes(id) ON DELETE SET NULL,
    resource_type       VARCHAR(30),
    subject_id          INTEGER         REFERENCES subjects(id) ON DELETE SET NULL,
    exam_type           VARCHAR(100),
    category_id         INTEGER         REFERENCES material_categories(id) ON DELETE SET NULL,
    last_interaction_at TIMESTAMPTZ     NOT NULL DEFAULT NOW(),
    metadata            JSONB           DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS idx_whatsapp_sessions_last_active 
    ON whatsapp_sessions (last_interaction_at DESC);

COMMENT ON TABLE  whatsapp_sessions                     IS 'Stores conversation state and user selections for the Hungry Learner WhatsApp Bot.';
COMMENT ON COLUMN whatsapp_sessions.phone_number        IS 'Student WhatsApp E.164 phone number (e.g. 919876543210).';
COMMENT ON COLUMN whatsapp_sessions.current_state       IS 'Current FSM step (INITIAL, AWAITING_CLASS, AWAITING_RESOURCE_TYPE, etc.).';
COMMENT ON COLUMN whatsapp_sessions.resource_type       IS 'Chosen resource: question, answer_key, or study_material.';
COMMENT ON COLUMN whatsapp_sessions.last_interaction_at IS 'Timestamp of last incoming message; used for 15-minute inactivity timeout.';
