-- Run once against an existing chi_tieu_sinh_vien database.
ALTER TABLE notification_events
    ADD COLUMN payload JSON NULL AFTER body;
