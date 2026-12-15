-- db/schema.sql - Thanh vien 4 - Tao bang fund, transactions va lock_state theo docs/TECHS.md muc 7

-- Bang gom: gom cac giao dich cua toan he thong (co mot dong duy nhat).
CREATE TABLE IF NOT EXISTS fund (
    id BIGSERIAL PRIMARY KEY,
    balance BIGINT NOT NULL DEFAULT 10000000,
    fencing_token BIGINT NOT NULL DEFAULT 0,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Tao san ban duy nhat (so du ban dau).
INSERT INTO fund (id, balance, fencing_token, updated_at) VALUES (1, 10000000, 0, now()) ON CONFLICT (id) DO NOTHING;

-- Bang ghi vet giao dich: node, loai (DEPOSIT/WITHDRAW), so tien, thoi gian.
CREATE TABLE IF NOT EXISTS transactions (
    id BIGSERIAL PRIMARY KEY,
    node_id INT NOT NULL,
    type VARCHAR(20) NOT NULL CHECK (type IN ('DEPOSIT', 'WITHDRAW')),
    amount BIGINT NOT NULL CHECK (amount > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Bang luu trang thai khoa loai tru tuong ho (phuc hoi khi doi coordinator).
CREATE TABLE IF NOT EXISTS lock_state (
    id INT PRIMARY KEY DEFAULT 1,
    holder_id INT,
    queue_json TEXT NOT NULL DEFAULT '[]',
    fencing_token BIGINT NOT NULL DEFAULT 0,
    lease_expires_at DOUBLE PRECISION,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO lock_state (id, holder_id, queue_json, fencing_token, lease_expires_at, updated_at)
VALUES (1, NULL, '[]', 0, NULL, now())
ON CONFLICT (id) DO NOTHING;
