"""开发者后台：只给 role=admin 使用的只读监测与账号停用接口。

所有路由都在 /api/v1/admin/ 下，install_routes 写法照 care_links.py。
隐私边界：不返回消息正文、训练录像、密码哈希、验证码，手机号默认打码。
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from datetime import date, datetime, timedelta

from fastapi import Depends, HTTPException
from pydantic import BaseModel

import auth_codes
import db

STARTED_AT = db.now()
PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
SMS_UNIT_PRICE = 0.06


def mask_phone(account: str) -> str:
    """手机号打码成 138****1234，邮箱或其他账号原样返回。"""
    if account and PHONE_RE.fullmatch(account):
        return account[:3] + "****" + account[-4:]
    return account


class UserStatusIn(BaseModel):
    active: bool


def install_routes(app, get_con, current_user):
    app_version = getattr(app, "version", "")

    def admin(user=Depends(current_user)):
        if user["role"] != "admin":
            raise HTTPException(403, "仅限开发者")
        return user

    def count(con, sql: str, args=()) -> int:
        return db.one(con.execute(sql, args))["n"]

    def day_stats(con, since: str) -> dict:
        return {
            "registrations": count(con, "SELECT COUNT(*) AS n FROM users WHERE created_at>=?", (since,)),
            "logins": count(con, "SELECT COUNT(DISTINCT user_id) AS n FROM audit_logs WHERE action='login' AND created_at>=?", (since,)),
            "sessions": count(con, "SELECT COUNT(*) AS n FROM sessions WHERE status='finished' AND started_at>=?", (since,)),
            "reports": count(con, "SELECT COUNT(*) AS n FROM training_reports WHERE created_at>=?", (since,)),
        }

    @app.get("/api/v1/admin/overview")
    def overview(user=Depends(admin), con=Depends(get_con)):
        today = date.today().isoformat()
        since7 = (date.today() - timedelta(days=6)).isoformat()
        return {
            "patients": count(con, "SELECT COUNT(*) AS n FROM users WHERE role='patient'"),
            "therapists": count(con, "SELECT COUNT(*) AS n FROM users WHERE role='therapist'"),
            "disabled": count(con, "SELECT COUNT(*) AS n FROM users WHERE is_active=0"),
            "linked_pairs": count(con, "SELECT COUNT(*) AS n FROM patients WHERE therapist_id IS NOT NULL"),
            "messages": count(con, "SELECT COUNT(*) AS n FROM care_messages"),
            "today": day_stats(con, today),
            "week": day_stats(con, since7),
            "time": db.now(),
        }

    @app.get("/api/v1/admin/users")
    def users(role: str = "patient", q: str = "", page: int = 1, user=Depends(admin), con=Depends(get_con)):
        if role not in ("patient", "therapist"):
            raise HTTPException(400, "只支持 patient 或 therapist")
        page = max(1, page)
        limit = 20
        where = "u.role=?"
        args: list = [role]
        keyword = (q or "").strip()
        if keyword:
            where += " AND (u.display_name LIKE ? OR u.username LIKE ?)"
            like = f"%{keyword}%"
            args += [like, like]
        total = count(con, f"SELECT COUNT(*) AS n FROM users u WHERE {where}", tuple(args))
        rows = db.rows(con.execute(
            "SELECT u.id,u.username,u.display_name,u.role,u.is_active,u.created_at,"
            "(SELECT MAX(a.created_at) FROM audit_logs a WHERE a.action='login' AND a.user_id=u.id) AS last_login_at,"
            "(SELECT COUNT(*) FROM sessions s JOIN patients p ON p.id=s.patient_id "
            " WHERE p.user_id=u.id AND s.status='finished') AS training_count,"
            "(SELECT t.display_name FROM patients p JOIN users t ON t.id=p.therapist_id "
            " WHERE p.user_id=u.id) AS therapist_name,"
            "(SELECT COUNT(*) FROM patients p WHERE p.therapist_id=u.id) AS patient_count "
            "FROM users u WHERE " + where + " ORDER BY u.id DESC LIMIT ? OFFSET ?",
            (*args, limit, (page - 1) * limit)))
        for row in rows:
            phone = bool(row["username"] and PHONE_RE.fullmatch(row["username"]))
            row["account"] = mask_phone(row["username"])
            row["is_phone"] = phone
            row.pop("username", None)
        return {"items": rows, "total": total, "page": page, "pages": max(1, (total + limit - 1) // limit),
                "limit": limit}

    @app.get("/api/v1/admin/users/{uid}/phone")
    def user_phone(uid: int, user=Depends(admin), con=Depends(get_con)):
        target = db.one(con.execute("SELECT username FROM users WHERE id=?", (uid,)))
        if not target:
            raise HTTPException(404, "账号不存在")
        if not PHONE_RE.fullmatch(target["username"] or ""):
            raise HTTPException(400, "该账号不是手机号")
        con.execute("INSERT INTO audit_logs(user_id,action,target,detail_json) VALUES(?,?,?,?)",
                    (user["id"], "admin.user.phone_view", f"user:{uid}", json.dumps({"field": "phone"})))
        con.commit()
        return {"phone": target["username"]}

    @app.post("/api/v1/admin/users/{uid}/status")
    def user_status(uid: int, body: UserStatusIn, user=Depends(admin), con=Depends(get_con)):
        target = db.one(con.execute("SELECT id,role,is_active FROM users WHERE id=?", (uid,)))
        if not target:
            raise HTTPException(404, "账号不存在")
        if target["role"] == "admin":
            raise HTTPException(400, "不能停用开发者账号")
        with con:
            con.execute("UPDATE users SET is_active=? WHERE id=?", (1 if body.active else 0, uid))
            if not body.active:
                # 不删除令牌行，直接把过期时间调到当前时刻，旧令牌立即失效。
                con.execute("UPDATE tokens SET expires_at=? WHERE user_id=?", (db.now(), uid))
            con.execute("INSERT INTO audit_logs(user_id,action,target,detail_json) VALUES(?,?,?,?)",
                        (user["id"], "admin.user.enable" if body.active else "admin.user.disable",
                         f"user:{uid}", json.dumps({"is_active": body.active})))
        return {"ok": True, "is_active": 1 if body.active else 0}

    @app.get("/api/v1/admin/sms")
    def sms(user=Depends(admin), con=Depends(get_con)):
        today = date.today().isoformat()
        month_start = date.today().replace(day=1).isoformat()

        def sc(status: str) -> int:
            return count(con, "SELECT COUNT(*) AS n FROM verify_codes WHERE created_at>=? AND send_status=?",
                         (today, status))

        today_total = count(con, "SELECT COUNT(*) AS n FROM verify_codes WHERE created_at>=?", (today,))
        success, failed = sc("success"), sc("failed")
        month_total = count(con, "SELECT COUNT(*) AS n FROM verify_codes WHERE created_at>=?", (month_start,))
        recent = db.rows(con.execute(
            "SELECT id,account,purpose,created_at,send_status FROM verify_codes ORDER BY id DESC LIMIT 20"))
        for row in recent:
            row["account"] = mask_phone(row["account"])
        return {
            "unit_price": SMS_UNIT_PRICE,
            "today": {"total": today_total, "success": success, "failed": failed,
                      "unknown": max(0, today_total - success - failed),
                      "cost_estimate": round(today_total * SMS_UNIT_PRICE, 2)},
            "month": {"total": month_total, "cost_estimate": round(month_total * SMS_UNIT_PRICE, 2)},
            "recent": recent,
        }

    @app.get("/api/v1/admin/security")
    def security(user=Depends(admin), con=Depends(get_con)):
        snapshot = auth_codes.login_security_snapshot()
        for item in snapshot["locked"] + snapshot["failures_window"]:
            if item["type"] == "account":
                item["target"] = mask_phone(item["target"])
        since = (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
        return {
            "locked": snapshot["locked"],
            "failures_window": snapshot["failures_window"],
            "window_seconds": snapshot["window_seconds"],
            "failed_24h": count(con, "SELECT COUNT(*) AS n FROM audit_logs WHERE action='login.fail' AND created_at>=?", (since,)),
        }

    @app.get("/api/v1/admin/service")
    def service(user=Depends(admin), con=Depends(get_con)):
        size = db.DB_PATH.stat().st_size if db.DB_PATH.exists() else 0
        vision_url = os.environ.get("REHAB_VISION_HEALTH_URL", "http://127.0.0.1:8803/healthz")
        vision = {"url": "127.0.0.1:8803", "reachable": False, "sessions": None, "max_sessions": None,
                  "status": "未连接"}
        try:
            with urllib.request.urlopen(vision_url, timeout=1.5) as response:
                payload = json.loads(response.read().decode("utf-8"))
            vision.update(reachable=True, status="正常", sessions=payload.get("sessions", payload.get("session_count")),
                          max_sessions=payload.get("max_sessions", payload.get("session_limit")))
        except Exception:
            pass
        started = datetime.strptime(STARTED_AT, "%Y-%m-%d %H:%M:%S")
        return {
            "healthz": {"ok": True, "version": app_version, "time": db.now()},
            "vision": vision,
            "database": {"size_bytes": size, "size_text": f"{size / 1024 / 1024:.2f} MB"},
            "started_at": STARTED_AT,
            "uptime_seconds": max(0, int((datetime.now() - started).total_seconds())),
        }

    @app.get("/api/v1/admin/audit")
    def audit(action: str = "", limit: int = 100, user=Depends(admin), con=Depends(get_con)):
        limit = min(max(int(limit), 1), 200)
        sql = ("SELECT a.id,a.action,a.target,a.detail_json,a.ip,a.created_at,u.display_name "
               "FROM audit_logs a LEFT JOIN users u ON u.id=a.user_id")
        args: list = []
        if (action or "").strip():
            sql += " WHERE a.action=?"
            args.append(action.strip())
        sql += " ORDER BY a.id DESC LIMIT ?"
        args.append(limit)
        actions = [row["action"] for row in db.rows(con.execute(
            "SELECT DISTINCT action FROM audit_logs ORDER BY action"))]
        return {"logs": db.rows(con.execute(sql, args)), "actions": actions}
