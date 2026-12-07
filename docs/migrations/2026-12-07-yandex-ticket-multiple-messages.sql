ALTER TABLE yandex_mail_request
    DROP INDEX uq_yandex_mail_ticket,
    ADD INDEX ix_yandex_mail_ticket (mailbox, park, ticket_number);
