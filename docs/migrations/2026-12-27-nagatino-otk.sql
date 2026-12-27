-- Выполнить перед обновлением сайта.
CREATE TABLE IF NOT EXISTS task_otk (
    task_id INT NOT NULL PRIMARY KEY,
    mileage INT NOT NULL,
    decisions JSON NOT NULL,
    document MEDIUMBLOB NOT NULL,
    FOREIGN KEY (task_id) REFERENCES task(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
