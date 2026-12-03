-- 患者与康复师的站内消息，只在 care_links 的有效关联内可读写。
CREATE TABLE IF NOT EXISTS care_messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  patient_id INTEGER NOT NULL REFERENCES patients(id),
  therapist_id INTEGER NOT NULL REFERENCES users(id),
  sender_id INTEGER NOT NULL REFERENCES users(id),
  sender_role TEXT NOT NULL CHECK(sender_role IN ('patient','therapist')),
  body TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  read_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_care_messages_thread ON care_messages(patient_id,therapist_id,id);
