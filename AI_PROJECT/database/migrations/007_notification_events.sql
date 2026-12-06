-- Run once against an existing chi_tieu_sinh_vien database.
CREATE TABLE IF NOT EXISTS notification_events (
    event_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id INT UNSIGNED NOT NULL,
    event_key VARCHAR(255) NOT NULL,
    event_type VARCHAR(40) NOT NULL,
    entity_id BIGINT UNSIGNED NOT NULL,
    title VARCHAR(200) NOT NULL,
    body VARCHAR(1000) NOT NULL,
    tone ENUM('low', 'medium', 'high') NOT NULL DEFAULT 'low',
    action_state ENUM('pending', 'accepted', 'dismissed', 'read')
        NOT NULL DEFAULT 'pending',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at DATETIME NULL,
    UNIQUE KEY uq_notification_user_event (user_id, event_key),
    INDEX idx_notification_user_state_created (user_id, action_state, created_at),
    CONSTRAINT fk_notification_events_user
        FOREIGN KEY (user_id) REFERENCES users(user_id)
        ON DELETE CASCADE
) ENGINE=InnoDB;
