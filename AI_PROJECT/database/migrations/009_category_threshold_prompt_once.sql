-- Run once against an existing chi_tieu_sinh_vien database after migration 008.
CREATE TABLE IF NOT EXISTS category_threshold_prompts (
    user_id INT UNSIGNED NOT NULL,
    category_id INT UNSIGNED NOT NULL,
    budget_month DATE NOT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, category_id, budget_month),
    CONSTRAINT fk_category_threshold_prompt_user
        FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE,
    CONSTRAINT fk_category_threshold_prompt_category
        FOREIGN KEY (category_id) REFERENCES categories(category_id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Preserve the one-time state for existing over-150% notification events.
INSERT IGNORE INTO category_threshold_prompts (user_id, category_id, budget_month)
SELECT user_id, entity_id,
       STR_TO_DATE(CONCAT(
           SUBSTRING_INDEX(SUBSTRING_INDEX(event_key, ':', 2), ':', -1), '-01'
       ), '%Y-%m-%d')
FROM notification_events
WHERE event_type = 'category_rebalance'
  AND event_key LIKE 'category-rebalance:%';
