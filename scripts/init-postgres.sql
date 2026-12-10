-- ============================================================
--  Smart Aviation — Initialisation PostgreSQL
-- ============================================================

CREATE DATABASE airflow_db;
CREATE DATABASE mlflow_db;
CREATE DATABASE superset_db;

\c smart_aviation;

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS embeddings (
    id          SERIAL PRIMARY KEY,
    content     TEXT NOT NULL,
    embedding   vector(384),
    source      VARCHAR(100),
    metadata    JSONB DEFAULT '{}',
    created_at  TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_embeddings_vector
    ON embeddings USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS conversations (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    role        VARCHAR(20) NOT NULL,
    content     TEXT NOT NULL,
    created_at  TIMESTAMP DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_conv_user ON conversations(user_id, created_at DESC);
ALTER TABLE conversations ADD COLUMN IF NOT EXISTS meta JSONB;   -- offres, réservation, sources (site)

CREATE TABLE IF NOT EXISTS notifications (
    id              SERIAL PRIMARY KEY,
    vol_id          VARCHAR(20),
    passager_id     INTEGER,
    message         TEXT,
    type            VARCHAR(50) DEFAULT 'retard',
    envoye          BOOLEAN DEFAULT FALSE,
    idempotency_key VARCHAR(100) UNIQUE,
    created_at      TIMESTAMP DEFAULT NOW(),
    envoye_at       TIMESTAMP
);

-- Métriques de surveillance des modèles (DAG dag_drift_monitoring, lues par Grafana)
CREATE TABLE IF NOT EXISTS model_monitoring (
    id          SERIAL PRIMARY KEY,
    run_date    DATE NOT NULL,
    model_name  VARCHAR(100) NOT NULL,
    metric      VARCHAR(100) NOT NULL,
    value       DOUBLE PRECISION,
    details     JSONB DEFAULT '{}',
    created_at  TIMESTAMP DEFAULT NOW(),
    UNIQUE (run_date, model_name, metric)
);

CREATE TABLE IF NOT EXISTS passagers (
    id          SERIAL PRIMARY KEY,
    nom         VARCHAR(100),
    prenom      VARCHAR(100),
    email       VARCHAR(150) UNIQUE,
    telephone   VARCHAR(20),
    created_at  TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS vols (
    id              SERIAL PRIMARY KEY,
    numero_vol      VARCHAR(20),
    compagnie       VARCHAR(100),
    aeroport_dep    VARCHAR(10),
    aeroport_arr    VARCHAR(10),
    heure_dep       TIMESTAMP,
    heure_arr       TIMESTAMP,
    statut          VARCHAR(30) DEFAULT 'ON_TIME',
    retard_minutes  INTEGER DEFAULT 0,
    updated_at      TIMESTAMP DEFAULT NOW(),
    -- un numéro de vol revient chaque jour : unique par départ (Phase 6, programme des vols)
    CONSTRAINT vols_numero_vol_dep_key UNIQUE (numero_vol, heure_dep)
);

CREATE TABLE IF NOT EXISTS reservations (
    id              SERIAL PRIMARY KEY,
    passager_id     INTEGER REFERENCES passagers(id),
    vol_id          INTEGER REFERENCES vols(id),
    classe          VARCHAR(20) DEFAULT 'ECONOMY',
    siege           VARCHAR(10),
    statut          VARCHAR(30) DEFAULT 'CONFIRMED',
    prix            DECIMAL(10,2),
    created_at      TIMESTAMP DEFAULT NOW()
);

-- Debezium a besoin de l'image complète des lignes pour les UPDATE/DELETE
ALTER TABLE reservations REPLICA IDENTITY FULL;
ALTER TABLE vols REPLICA IDENTITY FULL;
ALTER TABLE passagers REPLICA IDENTITY FULL;

INSERT INTO passagers (nom, prenom, email, telephone) VALUES
  ('Test', 'Passager1', 'passager1@example.com', '+212600000001'),
  ('Martin', 'Alice', 'alice@example.com', '+33600000002'),
  ('Dupont', 'Bob', 'bob@example.com', '+33600000003')
ON CONFLICT DO NOTHING;

INSERT INTO vols (numero_vol, compagnie, aeroport_dep, aeroport_arr, heure_dep, heure_arr, statut) VALUES
  ('AT204', 'Royal Air Maroc', 'CMN', 'CDG', NOW() + INTERVAL '2 hours', NOW() + INTERVAL '5 hours', 'ON_TIME'),
  ('AT501', 'Royal Air Maroc', 'CDG', 'CMN', NOW() + INTERVAL '8 hours', NOW() + INTERVAL '11 hours', 'ON_TIME'),
  ('AF123', 'Air France', 'CMN', 'ORY', NOW() + INTERVAL '4 hours', NOW() + INTERVAL '7 hours', 'DELAYED')
ON CONFLICT DO NOTHING;

INSERT INTO reservations (passager_id, vol_id, classe, siege, prix) VALUES
  (1, 1, 'ECONOMY', '12A', 1850.00),
  (2, 1, 'BUSINESS', '2C', 6200.00),
  (3, 3, 'ECONOMY', '24F', 1400.00);

-- Notifications de risque de retard envoyées par l'assistant (src/api/notifier.py, aussi créé au démarrage de l'API)
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS reservation_id INTEGER;
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS probability DOUBLE PRECISION;
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS niveau VARCHAR(10);
ALTER TABLE notifications ADD COLUMN IF NOT EXISTS lu_at TIMESTAMP;
CREATE INDEX IF NOT EXISTS idx_notifications_passager ON notifications (passager_id, created_at DESC);

-- Comptes clients du site (src/api/auth.py) : hors de Debezium, les empreintes de mot de passe ne vont pas dans Kafka
CREATE TABLE IF NOT EXISTS comptes (
    passager_id   INTEGER PRIMARY KEY REFERENCES passagers(id),
    password_hash TEXT NOT NULL,
    preferences   JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at    TIMESTAMP NOT NULL DEFAULT timezone('UTC', now()),
    last_login_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash   CHAR(64) PRIMARY KEY,
    passager_id  INTEGER NOT NULL REFERENCES passagers(id),
    created_at   TIMESTAMP NOT NULL DEFAULT timezone('UTC', now()),
    expires_at   TIMESTAMP NOT NULL,
    user_agent   VARCHAR(200)
);
CREATE INDEX IF NOT EXISTS idx_sessions_passager ON sessions (passager_id);
