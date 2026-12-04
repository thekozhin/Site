CREATE TABLE IF NOT EXISTS integration_sync_status (
    service VARCHAR(24) NOT NULL PRIMARY KEY,
    successful_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
