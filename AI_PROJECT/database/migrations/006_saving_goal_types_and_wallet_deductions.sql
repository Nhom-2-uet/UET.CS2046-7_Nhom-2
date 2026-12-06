-- Run once against an existing chi_tieu_sinh_vien database.
ALTER TABLE budget_settings
    ADD COLUMN wallet_deduction_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0
        AFTER current_reserve_vnd;

ALTER TABLE saving_goals
    ADD COLUMN goal_type ENUM('purchase', 'accumulate') NOT NULL DEFAULT 'accumulate'
        AFTER name;
