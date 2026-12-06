-- Run once against an existing chi_tieu_sinh_vien database.
ALTER TABLE budget_settings
    ADD COLUMN current_reserve_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0
        AFTER monthly_net_income_vnd;
