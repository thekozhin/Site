-- MySQL. Выполнить один раз перед запуском новой версии сайта и планировщика.
CREATE TABLE closure_preferences (
    user_id INT NOT NULL PRIMARY KEY,
    incontrol BOOLEAN NOT NULL DEFAULT TRUE,
    yandex_mail BOOLEAN NOT NULL DEFAULT TRUE,
    automatic BOOLEAN NOT NULL DEFAULT TRUE,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- Старым записям нельзя назначать личный аккаунт по одному ФИО.
ALTER TABLE incontrol_pending_closure
    ADD COLUMN owner_id INT NULL,
    ADD COLUMN payload_encrypted TEXT NULL,
    ADD COLUMN delivery VARCHAR(16) NOT NULL DEFAULT 'waiting',
    ADD COLUMN delivery_note VARCHAR(255) NULL,
    ADD COLUMN attempted_at DATETIME NULL,
    ADD COLUMN claim VARCHAR(32) NULL,
    ADD FOREIGN KEY (owner_id) REFERENCES users(id) ON DELETE SET NULL;
