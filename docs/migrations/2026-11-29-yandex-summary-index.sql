CREATE TABLE IF NOT EXISTS yandex_summary_cursor (
    `key` VARCHAR(64) NOT NULL PRIMARY KEY,
    uid_validity BIGINT NOT NULL,
    last_uid BIGINT NOT NULL,
    covered_from DATETIME NOT NULL,
    covered_until DATETIME NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS yandex_summary_original (
    `key` VARCHAR(64) NOT NULL PRIMARY KEY,
    scope VARCHAR(64) NOT NULL,
    parent_key VARCHAR(64) NOT NULL,
    board_number VARCHAR(20) NOT NULL,
    ticket_number VARCHAR(40) NOT NULL,
    description TEXT NOT NULL,
    received_at DATETIME NOT NULL,
    INDEX ix_summary_original_scope (scope, board_number, received_at),
    INDEX ix_summary_original_age (received_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE IF NOT EXISTS yandex_summary_reply (
    `key` VARCHAR(64) NOT NULL PRIMARY KEY,
    parent_key VARCHAR(64) NOT NULL,
    sent_at DATETIME NOT NULL,
    INDEX ix_summary_reply_parent (parent_key, sent_at),
    INDEX ix_summary_reply_age (sent_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
