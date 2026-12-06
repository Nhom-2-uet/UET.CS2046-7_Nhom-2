-- 1.TẠO DATABASE
CREATE DATABASE IF NOT EXISTS chi_tieu_sinh_vien
    CHARACTER SET utf8mb4
    COLLATE utf8mb4_unicode_ci;
-- Chọn database
USE chi_tieu_sinh_vien;

-- 2.NGƯỜI DÙNG
CREATE TABLE IF NOT EXISTS users (
    user_id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    display_name VARCHAR(100) NOT NULL,
    username VARCHAR(100) NULL UNIQUE,
    password_hash VARCHAR(255) NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
) ENGINE=InnoDB;

-- 3.DANH MỤC THU CHI
CREATE TABLE IF NOT EXISTS categories (
    category_id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    name VARCHAR(100) NOT NULL,
    type ENUM('income', 'expense') NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,

    -- Không cho tạo trùng tên danh mục trong cùng loại thu hoặc chi
    UNIQUE KEY uq_categories_name_type (name, type),
    UNIQUE KEY uq_categories_id_type (category_id, type)
) ENGINE=InnoDB;

-- 4. Giao dịch thu chi
CREATE TABLE IF NOT EXISTS transactions (
    transaction_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id INT UNSIGNED NOT NULL,
    category_id INT UNSIGNED NOT NULL,
    transaction_type ENUM('income', 'expense') NOT NULL,
    amount_vnd BIGINT UNSIGNED NOT NULL,
    description VARCHAR(500),
    transaction_date DATE NOT NULL,
    input_source ENUM('manual', 'natural_language')
        NOT NULL DEFAULT 'manual',
    exclude_from_saving BOOLEAN NOT NULL DEFAULT FALSE,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    CONSTRAINT fk_transactions_user
        FOREIGN KEY (user_id) REFERENCES users(user_id)
        ON DELETE CASCADE,

    CONSTRAINT fk_transactions_category_type
        FOREIGN KEY (category_id, transaction_type)
        REFERENCES categories(category_id, type)
        ON DELETE RESTRICT,

    INDEX idx_transactions_user_date (user_id, transaction_date),
    INDEX idx_transactions_category (category_id)
) ENGINE=InnoDB;


-- 5. Thiết lập ngân sách của người dùng
CREATE TABLE IF NOT EXISTS budget_settings (
    setting_id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id INT UNSIGNED NOT NULL,
    monthly_budget_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0,
    weekday_daily_limit_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0,
    weekend_daily_limit_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0,
    payday TINYINT UNSIGNED,
    reserve_rate DECIMAL(5, 4) NOT NULL DEFAULT 0.1000,
    monthly_net_income_vnd BIGINT UNSIGNED,
    current_reserve_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0,
    wallet_deduction_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0,
    lifestyle_description VARCHAR(1000),
    income_is_recurring BOOLEAN NOT NULL DEFAULT FALSE,
    monthly_budget_percent TINYINT UNSIGNED NOT NULL DEFAULT 70,
    updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
        ON UPDATE CURRENT_TIMESTAMP,

    -- Mỗi người dùng có một thiết lập ngân sách
    UNIQUE KEY uq_budget_settings_user (user_id),

    CONSTRAINT fk_budget_settings_user
        FOREIGN KEY (user_id) REFERENCES users(user_id)
        ON DELETE CASCADE
) ENGINE=InnoDB;


-- 6. Các khoản chi bắt buộc, ví dụ tiền trọ hoặc học phí
CREATE TABLE IF NOT EXISTS required_expenses (
    expense_id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id INT UNSIGNED NOT NULL,
    name VARCHAR(150) NOT NULL,
    goal_type ENUM('purchase', 'accumulate') NOT NULL DEFAULT 'accumulate',
    amount_vnd BIGINT UNSIGNED NOT NULL,
    due_date DATE NOT NULL,
    status ENUM('unpaid', 'paid', 'cancelled')
        NOT NULL DEFAULT 'unpaid',
    paid_transaction_id BIGINT UNSIGNED,

    CONSTRAINT fk_required_expenses_user
        FOREIGN KEY (user_id) REFERENCES users(user_id)
        ON DELETE CASCADE,

    -- Có thể liên kết khoản bắt buộc đã trả với giao dịch thực tế
    CONSTRAINT fk_required_expenses_paid_transaction
        FOREIGN KEY (paid_transaction_id)
        REFERENCES transactions(transaction_id)
        ON DELETE SET NULL,

    INDEX idx_required_expenses_user_due (user_id, due_date),
    UNIQUE KEY uq_required_expenses_paid_transaction (paid_transaction_id)
) ENGINE=InnoDB;


-- 7. Mục tiêu tiết kiệm
CREATE TABLE IF NOT EXISTS saving_goals (
    goal_id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id INT UNSIGNED NOT NULL,
    name VARCHAR(150) NOT NULL,
    target_amount_vnd BIGINT UNSIGNED NOT NULL,
    deadline DATE NOT NULL,
    -- Tiến độ có thể âm nếu chi vượt quá số dư quỹ đệm
    progress_vnd BIGINT NOT NULL DEFAULT 0,

    -- Quỹ đệm không âm; chi vượt sẽ trừ quỹ này về 0 trước
    buffer_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0,

    -- failed dùng khi hết hạn mà mục tiêu vẫn chưa hoàn thành
    status ENUM('active', 'finished', 'failed', 'cancelled')
        NOT NULL DEFAULT 'active',

    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_saving_goals_user
        FOREIGN KEY (user_id) REFERENCES users(user_id)
        ON DELETE CASCADE,

    INDEX idx_saving_goals_user_status (user_id, status)
) ENGINE=InnoDB;


-- 8. Mức chi nền theo danh mục tại thời điểm đặt mục tiêu tiết kiệm
CREATE TABLE IF NOT EXISTS goal_baselines (
    baseline_id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    goal_id INT UNSIGNED NOT NULL,
    category_id INT UNSIGNED NOT NULL,
    daily_baseline_vnd BIGINT UNSIGNED NOT NULL,

    -- Mỗi mục tiêu chỉ có một mức chi nền cho mỗi danh mục
    UNIQUE KEY uq_goal_baselines_goal_category (goal_id, category_id),

    CONSTRAINT fk_goal_baselines_goal
        FOREIGN KEY (goal_id) REFERENCES saving_goals(goal_id)
        ON DELETE CASCADE,

    CONSTRAINT fk_goal_baselines_category
        FOREIGN KEY (category_id) REFERENCES categories(category_id)
        ON DELETE RESTRICT
) ENGINE=InnoDB;


-- 9. Lịch sử tiến trình tiết kiệm theo ngày
CREATE TABLE IF NOT EXISTS saving_goal_daily_progress (
    progress_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    goal_id INT UNSIGNED NOT NULL,

    -- Mỗi mục tiêu lưu tối đa một bản tổng kết cho một ngày
    progress_date DATE NOT NULL,

    -- Hạn mức chi và số tiền thực tế đã chi trong ngày
    planned_spending_limit_vnd BIGINT UNSIGNED NOT NULL,
    actual_spending_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0,

    -- Khoản tiết kiệm cơ bản theo kế hoạch trong ngày
    planned_saving_vnd BIGINT UNSIGNED NOT NULL DEFAULT 0,

    -- Mức thay đổi trong ngày; số âm biểu thị bị trừ
    progress_change_vnd BIGINT NOT NULL DEFAULT 0,
    buffer_change_vnd BIGINT NOT NULL DEFAULT 0,

    -- Số dư sau khi kết thúc ngày; tiến độ có thể âm, quỹ đệm không âm
    progress_after_vnd BIGINT NOT NULL,
    buffer_after_vnd BIGINT UNSIGNED NOT NULL,

    -- Ghi lại cách xử lý khoản dư trong ngày
    surplus_action ENUM('to_goal', 'to_buffer', 'none')
        NOT NULL DEFAULT 'none',

    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,

    UNIQUE KEY uq_goal_daily_progress_goal_date (goal_id, progress_date),

    CONSTRAINT fk_goal_daily_progress_goal
        FOREIGN KEY (goal_id) REFERENCES saving_goals(goal_id)
        ON DELETE CASCADE,

    INDEX idx_goal_daily_progress_date (progress_date)
) ENGINE=InnoDB;


-- 10. Thêm các danh mục ban đầu
CREATE TABLE IF NOT EXISTS notification_events (
    event_id BIGINT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
    user_id INT UNSIGNED NOT NULL,
    event_key VARCHAR(255) NOT NULL,
    event_type VARCHAR(40) NOT NULL,
    entity_id BIGINT UNSIGNED NOT NULL,
    title VARCHAR(200) NOT NULL,
    body VARCHAR(1000) NOT NULL,
    payload JSON NULL,
    tone ENUM('low', 'medium', 'high') NOT NULL DEFAULT 'low',
    action_state ENUM('pending', 'accepted', 'dismissed', 'read')
        NOT NULL DEFAULT 'pending',
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    resolved_at DATETIME NULL,
    UNIQUE KEY uq_notification_user_event (user_id, event_key),
    INDEX idx_notification_user_state_created (user_id, action_state, created_at),
    CONSTRAINT fk_notification_events_user FOREIGN KEY (user_id)
        REFERENCES users(user_id) ON DELETE CASCADE
) ENGINE=InnoDB;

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

INSERT IGNORE INTO categories (name, type) VALUES
    ('Ăn uống', 'expense'),
    ('Cà phê', 'expense'),
    ('Đi lại', 'expense'),
    ('Tiền trọ', 'expense'),
    ('Học tập', 'expense'),
    ('Giải trí', 'expense'),
    ('Mua sắm', 'expense'),
    ('Sức khỏe', 'expense'),
    ('Khác', 'expense'),
    ('Gia đình gửi', 'income'),
    ('Làm thêm', 'income'),
    ('Học bổng', 'income'),
    ('Khác', 'income');
