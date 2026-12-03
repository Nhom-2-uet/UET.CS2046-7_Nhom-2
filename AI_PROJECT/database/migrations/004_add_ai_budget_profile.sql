-- Run once against an existing chi_tieu_sinh_vien database.
ALTER TABLE budget_settings
    ADD COLUMN monthly_net_income_vnd BIGINT UNSIGNED NULL
        AFTER reserve_rate,
    ADD COLUMN lifestyle_description VARCHAR(1000) NULL
        AFTER monthly_net_income_vnd,
    ADD COLUMN income_is_recurring BOOLEAN NOT NULL DEFAULT FALSE
        AFTER lifestyle_description;
