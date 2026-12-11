-- Применён в рабочей базе 12.11.2026: ix_task_status_park_completed.
-- ПОВТОРНО НА ЭТОЙ БАЗЕ НЕ ВЫПОЛНЯТЬ. SQL сохранён для истории и других окружений.
-- До запуска проверить SHOW INDEX FROM task: эквивалентного индекса быть не должно.
-- Эффект оценить повторным EXPLAIN и замерами после создания.
-- Текстовый поиск LIKE '%строка%' этим индексом полностью не решается.
ALTER TABLE task
    ADD INDEX ix_task_status_park_completed (status, park, completed_at),
    ALGORITHM=INPLACE, LOCK=NONE;
