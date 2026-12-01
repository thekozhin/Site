-- Сначала добавляем ключ, который также обслуживает внешний ключ task_id.
ALTER TABLE incontrol_rejection_run
    ADD UNIQUE KEY uq_incontrol_rejection_task_user (task_id, user_id);

ALTER TABLE incontrol_rejection_run
    DROP INDEX uq_incontrol_rejection_task;
