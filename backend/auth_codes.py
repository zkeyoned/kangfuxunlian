"""注册与找回密码验证码、登录失败限流。

验证码发送方式可通过环境变量 REHAB_CODE_SENDER 替换，默认 console 只写日志。
注册是否强制验证码由 REHAB_REQUIRE_VERIFY 控制，默认 0。
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import math
import os
import re
import secrets
import time
from datetime import datetime, timedelta
from typing import Optional

from fastapi import Depends, HTTPException, Request
from pydantic import BaseModel

import db

CODE_TTL_SECONDS = int(os.environ.get("REHAB_CODE_TTL") or 600)   # 验证码有效期（秒），默认 10 分钟
CODE_MAX_ATTEMPTS = 5             # 错 5 次作废
SEND_INTERVAL_SECONDS = 60        # 同一账号 60 秒内只能发一次
SEND_HOURLY_LIMIT = 5             # 同一账号一小时最多 5 次
LOGIN_WINDOW_SECONDS = 600        # 登录失败统计窗口 10 分钟
LOGIN_LOCK_SECONDS = 600          # 锁 10 分钟
ACCOUNT_MAX_FAILURES = 5          # 同一账号连错 5 次
IP_MAX_FAILURES = 20              # 同一 IP 连错 20 次

_LOG = logging.getLogger("rehabtrack")
_ACCOUNT_RE = re.compile(r"1[3-9]\d{9}$")
_EMAIL_RE = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+$")

# ---------- 可替换的发送器 ----------
SENDERS = {}


def register_sender(name: str):
    def wrap(fn):
        SENDERS[name] = fn
        return fn
    return wrap


@register_sender("console")
def _console_sender(account: str, code: str, purpose: str) -> None:
    # 只写服务器日志，不真正发送。验收时从日志里取验证码。
    _LOG.warning("验证码 code=%s account=%s purpose=%s（console 发送器，仅记录日志）", code, account, purpose)


@register_sender("aliyun")
def _aliyun_sender(account: str, code: str, purpose: str) -> None:
    """阿里云号码认证服务「短信认证」SendSmsVerifyCode。只能发手机号，签名和模板必须用控制台赠送的那套。
    环境变量：REHAB_ALIYUN_AK_ID / REHAB_ALIYUN_AK_SECRET（只给号码认证权限的 RAM 用户）、
    REHAB_SMS_SIGN（赠送签名名称）、REHAB_SMS_TPL_REGISTER / REHAB_SMS_TPL_RESET（赠送模板 Code）。
    验证码由我们生成后直接传给阿里云（TemplateParam 传具体值），校验仍在本服务里做。不加新依赖，自己签名请求。"""
    import base64, json, urllib.parse, urllib.request, uuid
    if not _ACCOUNT_RE.fullmatch(account):
        raise ValueError("阿里云短信认证只能发手机号")
    ak, sk = os.environ.get("REHAB_ALIYUN_AK_ID", ""), os.environ.get("REHAB_ALIYUN_AK_SECRET", "")
    tpl = os.environ.get("REHAB_SMS_TPL_RESET" if purpose == "reset" else "REHAB_SMS_TPL_REGISTER", "")
    sign = os.environ.get("REHAB_SMS_SIGN", "")
    if not (ak and sk and tpl and sign):
        raise RuntimeError("阿里云短信认证缺少配置（AK/签名/模板）")
    params = {
        "Action": "SendSmsVerifyCode", "Version": "2017-05-25", "Format": "JSON", "AccessKeyId": ak,
        "SignatureMethod": "HMAC-SHA1", "SignatureVersion": "1.0", "SignatureNonce": uuid.uuid4().hex,
        "Timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "PhoneNumber": account, "SignName": sign, "TemplateCode": tpl, "CountryCode": "86",
        "TemplateParam": json.dumps({"code": code, "min": str(max(1, CODE_TTL_SECONDS // 60))}, ensure_ascii=False),
        "ValidTime": str(CODE_TTL_SECONDS), "Interval": str(SEND_INTERVAL_SECONDS),
    }
    enc = lambda v: urllib.parse.quote(str(v), safe="-_.~")
    canon = "&".join(f"{enc(k)}={enc(params[k])}" for k in sorted(params))
    to_sign = "GET&%2F&" + enc(canon)
    params["Signature"] = base64.b64encode(hmac.new((sk + "&").encode(), to_sign.encode(), hashlib.sha1).digest()).decode()
    url = "https://dypnsapi.aliyuncs.com/?" + "&".join(f"{enc(k)}={enc(v)}" for k, v in params.items())
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:   # 阿里云出错时也回 JSON
        data = json.loads(e.read().decode("utf-8", "replace") or "{}")
    if data.get("Code") != "OK":
        raise RuntimeError(f"阿里云短信认证发送失败：{data.get('Code')} {data.get('Message')}")
    _LOG.info("验证码短信已发出 account=%s****%s purpose=%s", account[:3], account[-4:], purpose)


def sender_name() -> str:
    return (os.environ.get("REHAB_CODE_SENDER") or "console").strip() or "console"


def sms_only() -> bool:
    """用短信发验证码时只能收手机号（邮箱收不到）。"""
    return sender_name() == "aliyun"


def _send(account: str, code: str, purpose: str) -> bool:
    """真正发送验证码，返回是否成功。失败只写日志，不把底层异常抛给用户。"""
    name = sender_name()
    sender = SENDERS.get(name)
    if not sender:
        _LOG.warning("未知验证码发送器 %s，回退 console", name)
        sender = SENDERS["console"]
    try:
        sender(account, code, purpose)
        return True
    except Exception:
        _LOG.exception("验证码发送失败 account=%s purpose=%s", account, purpose)
        return False


# ---------- 小工具 ----------
def require_verify() -> bool:
    return (os.environ.get("REHAB_REQUIRE_VERIFY") or "0").strip() == "1"


def normalize_account(account: str) -> str:
    value = (account or "").strip()
    return value.lower() if "@" in value else value


def valid_account(account: str) -> bool:
    return bool(_ACCOUNT_RE.fullmatch(account) or _EMAIL_RE.fullmatch(account))


def valid_password(value: str) -> bool:
    return 5 <= len(value) <= 15 and bool(re.search(r"[A-Za-z]", value)) and bool(re.search(r"[0-9]", value))


def _hash_code(code: str) -> str:
    salt = secrets.token_hex(8)
    digest = hmac.new(salt.encode(), code.encode(), hashlib.sha256).hexdigest()
    return f"sha256${salt}${digest}"


def _check_code(code: str, stored: str) -> bool:
    try:
        algo, salt, digest = stored.split("$")
        if algo != "sha256":
            return False
        got = hmac.new(salt.encode(), code.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(got, digest)
    except Exception:
        return False


def _now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _parse_text(value: str) -> Optional[datetime]:
    try:
        return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


# ---------- 发码频率 ----------
def send_wait_seconds(con, account: str) -> int:
    row = con.execute("SELECT MAX(created_at) AS t FROM verify_codes WHERE account=?", (account,)).fetchone()
    last = _parse_text(row["t"]) if row and row["t"] else None
    if not last:
        return 0
    elapsed = (datetime.now() - last).total_seconds()
    return max(0, math.ceil(SEND_INTERVAL_SECONDS - elapsed))


def sends_last_hour(con, account: str) -> int:
    since = (datetime.now() - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    return con.execute(
        "SELECT COUNT(*) FROM verify_codes WHERE account=? AND created_at>=?", (account, since)
    ).fetchone()[0]


def issue_code(con, account: str, purpose: str) -> tuple[str, int]:
    """生成并保存验证码，返回 (明文验证码, 记录 id)。"""
    code = f"{secrets.randbelow(1_000_000):06d}"
    expires = (datetime.now() + timedelta(seconds=CODE_TTL_SECONDS)).strftime("%Y-%m-%d %H:%M:%S")
    con.execute("UPDATE verify_codes SET used=1 WHERE account=? AND purpose=? AND used=0", (account, purpose))
    row_id = con.execute(
        "INSERT INTO verify_codes(account,purpose,code_hash,expires_at) VALUES(?,?,?,?)",
        (account, purpose, _hash_code(code), expires),
    ).lastrowid
    con.commit()
    return code, row_id


# ---------- 校验 ----------
def verify_code(con, account: str, purpose: str, code: str) -> tuple[bool, str, Optional[int]]:
    """返回 (是否通过, 原因, 记录 id)。错误尝试会立即落库，避免被回滚绕过。"""
    row = con.execute(
        "SELECT * FROM verify_codes WHERE account=? AND purpose=? AND used=0 ORDER BY id DESC LIMIT 1",
        (account, purpose),
    ).fetchone()
    if not row:
        return False, "missing", None
    expires = _parse_text(row["expires_at"])
    if not expires or expires <= datetime.now():
        con.execute("UPDATE verify_codes SET used=1 WHERE id=?", (row["id"],))
        con.commit()
        return False, "expired", row["id"]
    if not _check_code((code or "").strip(), row["code_hash"]):
        attempts = row["attempts"] + 1
        used = 1 if attempts >= CODE_MAX_ATTEMPTS else 0
        con.execute("UPDATE verify_codes SET attempts=?,used=? WHERE id=?", (attempts, used, row["id"]))
        con.commit()
        return False, "invalidated" if used else "wrong", row["id"]
    return True, "ok", row["id"]


# ---------- 登录限流 ----------
_login_failures: dict[str, list[float]] = {}
_login_locks: dict[str, float] = {}


def _clock() -> float:
    return time.time()


def _account_key(account: str) -> str:
    return "account:" + (account or "").strip().lower()


def _ip_key(ip: Optional[str]) -> str:
    return "ip:" + (ip or "-")


def login_locked_seconds(account: str, ip: Optional[str] = None) -> int:
    now = _clock()
    remaining = 0
    for key in (_account_key(account), _ip_key(ip)):
        until = _login_locks.get(key)
        if until is None:
            continue
        if until > now:
            remaining = max(remaining, math.ceil(until - now))
        else:
            _login_locks.pop(key, None)
    return remaining


def record_login_failure(account: str, ip: Optional[str] = None) -> int:
    now = _clock()
    for key, limit in ((_account_key(account), ACCOUNT_MAX_FAILURES), (_ip_key(ip), IP_MAX_FAILURES)):
        stamps = [t for t in _login_failures.get(key, []) if now - t < LOGIN_WINDOW_SECONDS]
        stamps.append(now)
        if len(stamps) >= limit:
            _login_locks[key] = now + LOGIN_LOCK_SECONDS
            _login_failures[key] = []
        else:
            _login_failures[key] = stamps
    return login_locked_seconds(account, ip)


def clear_login_failures(account: str, ip: Optional[str] = None) -> None:
    _login_failures.pop(_account_key(account), None)
    _login_failures.pop(_ip_key(ip), None)
    _login_locks.pop(_account_key(account), None)


def lock_message(seconds: int) -> str:
    seconds = max(1, int(seconds))
    if seconds < 60:
        return f"登录失败次数过多，请 {seconds} 秒后再试"
    return f"登录失败次数过多，请 {math.ceil(seconds / 60)} 分钟后再试"


def reset_login_state() -> None:
    """测试用：清空内存里的失败计数。"""
    _login_failures.clear()
    _login_locks.clear()


def login_security_snapshot() -> dict:
    """开发者后台用：当前仍生效的登录锁定，以及内存里各账号/IP 的近期失败次数。"""
    now = _clock()
    locked = []
    for key, until in list(_login_locks.items()):
        if until > now:
            kind, _, target = key.partition(":")
            locked.append({"type": kind, "target": target, "remaining_seconds": math.ceil(until - now)})
        else:
            _login_locks.pop(key, None)
    failures = []
    for key, stamps in list(_login_failures.items()):
        recent = [t for t in stamps if now - t < LOGIN_WINDOW_SECONDS]
        if recent:
            kind, _, target = key.partition(":")
            failures.append({"type": kind, "target": target, "count": len(recent)})
        else:
            _login_failures.pop(key, None)
    failures.sort(key=lambda item: item["count"], reverse=True)
    return {"locked": locked, "failures_window": failures, "window_seconds": LOGIN_WINDOW_SECONDS}


# ---------- 接口 ----------
class SendCodeIn(BaseModel):
    account: str
    purpose: str = "reset"


class VerifyCodeIn(BaseModel):
    account: str
    purpose: str = "reset"
    code: str


class ResetPasswordIn(BaseModel):
    account: str
    code: str
    new_password: str


def install_routes(app, get_con, current_user):
    def _validate(account: str, purpose: str) -> tuple[str, str]:
        account = normalize_account(account)
        if purpose not in ("register", "reset"):
            raise HTTPException(400, "不支持的验证码用途")
        if not valid_account(account):
            raise HTTPException(400, "请输入有效的手机号或邮箱")
        return account, purpose

    @app.get("/api/v1/auth/config")
    def auth_config():
        return {"require_verify": require_verify(), "code_expires_in": CODE_TTL_SECONDS,
                "sms_only": sms_only(), "sms_sign": os.environ.get("REHAB_SMS_SIGN", "") if sms_only() else ""}

    @app.post("/api/v1/auth/codes/send")
    def send_code(body: SendCodeIn, con=Depends(get_con)):
        account, purpose = _validate(body.account, body.purpose)
        if sms_only() and not _ACCOUNT_RE.fullmatch(account):
            raise HTTPException(400, "验证码目前只能发到手机号，请填写手机号")
        # 已注册 / 没注册直接说清楚：注册接口本来就会回「已注册」，这里再遮掩只会让人干等收不到短信（12/3 实测）。
        exists = bool(con.execute("SELECT 1 FROM users WHERE username=? AND is_active=1", (account,)).fetchone())
        if purpose == "register" and exists:
            raise HTTPException(409, "这个手机号已经注册过了，请直接登录；忘了密码点「忘记密码」")
        if purpose == "reset" and not exists:
            raise HTTPException(404, "这个手机号还没注册，请先注册")
        wait = send_wait_seconds(con, account)
        if wait:
            raise HTTPException(429, f"发送太频繁，请 {wait} 秒后再试")
        if sends_last_hour(con, account) >= SEND_HOURLY_LIMIT:
            raise HTTPException(429, "一小时内验证码发送次数过多，请稍后再试")
        code, code_id = issue_code(con, account, purpose)
        sent = _send(account, code, purpose)
        con.execute("UPDATE verify_codes SET send_status=? WHERE id=?", ("success" if sent else "failed", code_id))
        con.commit()
        message = "验证码已发送"
        sign = os.environ.get("REHAB_SMS_SIGN", "")
        if sms_only() and sign:
            message += f"到 {account[:3]}****{account[-4:]}，短信署名【{sign}】是康师复的短信服务商，{max(1, CODE_TTL_SECONDS // 60)} 分钟内有效"
        else:
            message += f"，{max(1, CODE_TTL_SECONDS // 60)} 分钟内有效"
        return {"ok": True, "message": message, "expires_in": CODE_TTL_SECONDS}

    @app.post("/api/v1/auth/codes/verify")
    def check_code(body: VerifyCodeIn, con=Depends(get_con)):
        account, purpose = _validate(body.account, body.purpose)
        ok, _reason, _row = verify_code(con, account, purpose, body.code)
        if not ok:
            raise HTTPException(400, "验证码错误或已过期，请重新获取")
        return {"ok": True}

    @app.post("/api/v1/auth/password/reset")
    def reset_password(body: ResetPasswordIn, request: Request, con=Depends(get_con)):
        account, _purpose = _validate(body.account, "reset")
        if not valid_password(body.new_password):
            raise HTTPException(422, "密码须为5–15位，且同时包含字母和数字")
        user = db.one(con.execute("SELECT * FROM users WHERE username=? AND is_active=1", (account,)))
        ok, _reason, row_id = verify_code(con, account, "reset", body.code)
        if not ok or not user:
            raise HTTPException(400, "验证码错误或已过期，请重新获取")
        with con:
            con.execute("BEGIN IMMEDIATE")
            con.execute("UPDATE users SET password_hash=? WHERE id=?", (db.hash_password(body.new_password), user["id"]))
            # 重置后让所有已登录会话失效。
            con.execute("DELETE FROM tokens WHERE user_id=?", (user["id"],))
            if row_id:
                con.execute("UPDATE verify_codes SET used=1 WHERE id=?", (row_id,))
            con.execute(
                "INSERT INTO audit_logs(user_id,action,target,ip) VALUES(?,?,?,?)",
                (user["id"], "password.reset", f"user:{user['id']}", request.client.host if request.client else None),
            )
        return {"ok": True}
