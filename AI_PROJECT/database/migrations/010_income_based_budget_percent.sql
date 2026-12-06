-- Run once on existing databases after migration 009.
-- A monthly spending budget is the chosen share of income; wallet reserve is separate.
ALTER TABLE budget_settings
    ADD COLUMN monthly_budget_percent TINYINT UNSIGNED NOT NULL DEFAULT 70
    AFTER income_is_recurring;

UPDATE budget_settings
SET monthly_budget_vnd = FLOOR(COALESCE(monthly_net_income_vnd, 0) * monthly_budget_percent / 100);
