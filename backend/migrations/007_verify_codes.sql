-- 注册与找回密码共用的验证码。只存哈希，不存明文。
CREATE TABLE IF NOT EXISTS verify_codes (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  account     TEXT NOT NULL,                       -- 手机号或邮箱，邮箱统一小写
  purpose     TEXT NOT NULL CHECK (purpose IN ('register','reset')),
  code_hash   TEXT NOT NULL,                       -- sha256$salt$digest
  expires_at  TEXT NOT NULL,                       -- 本地时间，10 分钟有效
  attempts    INTEGER NOT NULL DEFAULT 0,
  used        INTEGER NOT NULL DEFAULT 0,
  send_status TEXT,                                -- success / failed，发送结果（008 新增列；旧库由 db.ensure_columns 补）
  created_at  TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);
CREATE INDEX IF NOT EXISTS ix_verify_codes_account ON verify_codes(account, purpose, used, id);
