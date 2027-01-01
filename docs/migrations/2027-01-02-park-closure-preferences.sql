-- Выполнить после 2027-01-01-pending-delivery.sql до обновления сайта и планировщика.
-- Последнее сохранение в парке задаёт режим его очереди. Личные настройки
-- закрытия читаются по паре (park, user_id). saved_at хранит время Unix в наносекундах.
CREATE TABLE IF NOT EXISTS park_closure_preferences (
    park VARCHAR(50) NOT NULL,
    user_id INT NOT NULL,
    incontrol BOOLEAN NOT NULL,
    yandex_mail BOOLEAN NOT NULL,
    automatic BOOLEAN NOT NULL,
    saved_at BIGINT NOT NULL,
    PRIMARY KEY (park, user_id),
    KEY ix_park_closure_latest (park, saved_at, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
