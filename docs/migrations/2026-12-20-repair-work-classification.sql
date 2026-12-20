CREATE TABLE IF NOT EXISTS repair_work_classification (
    fault_key VARCHAR(64) NOT NULL PRIMARY KEY,
    group_name VARCHAR(100) NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
