-- MySQL. Выполнить перед обновлением импорта. Убираем индекс короткого VARCHAR, если он есть.
SET @drop_comment_index = IF(EXISTS (
    SELECT 1 FROM information_schema.statistics
    WHERE table_schema = DATABASE() AND table_name = 'task' AND index_name = 'ix_task_comment'
), 'DROP INDEX ix_task_comment, ', '');
SET @change_comment = CONCAT('ALTER TABLE task ', @drop_comment_index, 'MODIFY COLUMN `comment` TEXT NULL');
PREPARE change_comment FROM @change_comment;
EXECUTE change_comment;
DEALLOCATE PREPARE change_comment;
