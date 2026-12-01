CREATE TABLE IF NOT EXISTS task_repair_note (
    task_id INT NOT NULL PRIMARY KEY,
    note TEXT NOT NULL,
    author VARCHAR(100) NOT NULL,
    saved_at DATETIME NOT NULL,
    ready BOOLEAN NOT NULL DEFAULT TRUE,
    source_tag VARCHAR(20) NULL,
    CONSTRAINT fk_task_repair_note_task FOREIGN KEY (task_id) REFERENCES task (id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
