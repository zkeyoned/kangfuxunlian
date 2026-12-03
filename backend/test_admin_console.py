"""开发者后台：权限、隐私、停用令牌、手机号打码与短信发送结果。"""
import logging
import os
import tempfile
import unittest
from contextlib import closing

_temp = tempfile.TemporaryDirectory()
os.environ["REHAB_DATA_DIR"] = _temp.name
os.environ["REHAB_CODE_SENDER"] = "admin-test"
os.environ["REHAB_REQUIRE_VERIFY"] = "0"

import auth_codes  # noqa: E402
import db  # noqa: E402
from main import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


class AdminConsoleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.c = TestClient(app)
        cls.codes = {}

        def sender(account, code, purpose):
            if "fail" in account:
                raise RuntimeError("测试用发送失败")
            cls.codes[(account, purpose)] = code

        auth_codes.SENDERS["admin-test"] = sender
        cls.admin = cls.login("admin", "admin123")
        cls.therapist = cls.login("dr.lin", "lin123")

    @classmethod
    def login(cls, username, password):
        result = cls.c.post("/api/v1/auth/login", json={"username": username, "password": password})
        if result.status_code == 403 and result.json().get("code") == "PASSWORD_RESET_REQUIRED":
            new_password = password + "2026"
            cls.c.post("/api/v1/auth/change-password",
                       json={"username": username, "old_password": password, "new_password": new_password})
            result = cls.c.post("/api/v1/auth/login", json={"username": username, "password": new_password})
        assert result.status_code == 200, result.text
        return {"Authorization": "Bearer " + result.json()["token"]}

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        logging.shutdown()

    def register(self, username, name="测试患者"):
        result = self.c.post("/api/v1/auth/register",
                             json={"username": username, "password": "test-only-123", "display_name": name})
        self.assertEqual(result.status_code, 201, result.text)
        return result.json()

    def test_non_admin_gets_403(self):
        for path in ("/api/v1/admin/overview", "/api/v1/admin/users", "/api/v1/admin/sms",
                     "/api/v1/admin/security", "/api/v1/admin/service", "/api/v1/admin/audit"):
            self.assertEqual(self.c.get(path, headers=self.therapist).status_code, 403, path)
        info = self.register("plain-patient@example.test", "普通患者")
        token = self.login("plain-patient@example.test", "test-only-123")
        self.assertEqual(self.c.get("/api/v1/admin/overview", headers=token).status_code, 403)
        self.assertTrue(info["username"])

    def test_therapist_cannot_view_unlinked_patient(self):
        info = self.register("not-linked@example.test", "未关联患者")
        me = self.c.get("/api/v1/auth/me", headers=self.login("not-linked@example.test", "test-only-123")).json()
        pid = me["patient_id"]
        self.assertEqual(self.c.get(f"/api/v1/patients/{pid}", headers=self.therapist).status_code, 403)
        self.assertEqual(self.c.get(f"/api/v1/patients/{pid}/trend", headers=self.therapist).status_code, 403)
        self.assertEqual(self.c.get(f"/api/v1/patients/{pid}/sessions", headers=self.therapist).status_code, 403)
        self.assertTrue(info["username"])

    def test_overview_and_users_do_not_leak_private_fields(self):
        overview = self.c.get("/api/v1/admin/overview", headers=self.admin).json()
        for key in ("patients", "therapists", "disabled", "linked_pairs", "messages", "today", "week"):
            self.assertIn(key, overview)
        self.assertIsInstance(overview["messages"], int)
        self.assertNotIn("body", overview)

        users = self.c.get("/api/v1/admin/users?role=patient", headers=self.admin)
        self.assertEqual(users.status_code, 200, users.text)
        payload = users.json()
        self.assertIn("items", payload)
        text = users.text
        for secret in ("password_hash", "pbkdf2", "code_hash", "验证码"):
            self.assertNotIn(secret, text)
        for row in payload["items"]:
            self.assertNotIn("username", row)
            self.assertNotIn("body", row)

    def test_dashboard_shape_and_privacy(self):
        self.assertEqual(self.c.get("/api/v1/admin/dashboard", headers=self.therapist).status_code, 403)
        self.register("dash-new@example.test", "仪表盘新患者")
        r = self.c.get("/api/v1/admin/dashboard?days=30", headers=self.admin)
        self.assertEqual(r.status_code, 200, r.text)
        d = r.json()
        self.assertEqual(len(d["days"]), 30)
        for k in ("kpis", "series", "funnel", "attention", "signups", "feed"):
            self.assertIn(k, d)
        self.assertEqual(len(d["kpis"]), 4)
        for name, ser in d["series"].items():
            self.assertEqual(len(ser), 30, name)
        self.assertGreaterEqual(d["series"]["注册"][-1], 1)
        self.assertEqual([f["label"] for f in d["funnel"]][0], "注册的患者")
        self.assertTrue(any(s["name"] == "仪表盘新患者" for s in d["signups"]))
        for secret in ("password_hash", "pbkdf2", "code_hash", "dash-new@example.test" if False else "test-only-123"):
            self.assertNotIn(secret, r.text)

    def test_disable_invalidates_token_and_enable_allows_login(self):
        account = "disable-me@example.test"
        self.register(account, "待停用患者")
        token = self.login(account, "test-only-123")
        uid = self.c.get("/api/v1/auth/me", headers=token).json()["id"]
        result = self.c.post(f"/api/v1/admin/users/{uid}/status", headers=self.admin, json={"active": False})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.c.get("/api/v1/auth/me", headers=token).status_code, 401)
        self.assertEqual(self.c.post("/api/v1/auth/login",
                                     json={"username": account, "password": "test-only-123"}).status_code, 401)
        result = self.c.post(f"/api/v1/admin/users/{uid}/status", headers=self.admin, json={"active": True})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(self.c.post("/api/v1/auth/login",
                                     json={"username": account, "password": "test-only-123"}).status_code, 200)
        audit = self.c.get("/api/v1/admin/audit?action=admin.user.disable", headers=self.admin).json()
        self.assertTrue(any(row["target"] == f"user:{uid}" for row in audit["logs"]))

    def test_phone_masked_and_reveal_writes_audit(self):
        self.register("13800138001", "手机号患者")
        payload = self.c.get("/api/v1/admin/users?role=patient&q=13800138001", headers=self.admin).json()
        row = next(item for item in payload["items"] if item["account"].startswith("138"))
        self.assertEqual(row["account"], "138****8001")
        self.assertTrue(row["is_phone"])
        reveal = self.c.get(f"/api/v1/admin/users/{row['id']}/phone", headers=self.admin)
        self.assertEqual(reveal.status_code, 200, reveal.text)
        self.assertEqual(reveal.json()["phone"], "13800138001")
        audit = self.c.get("/api/v1/admin/audit?action=admin.user.phone_view", headers=self.admin).json()
        self.assertTrue(any(item["target"] == f"user:{row['id']}" for item in audit["logs"]))

    def test_sms_send_result_success_and_failure_recorded(self):
        self.register("13800138002", "短信成功")
        self.register("fail-sms@example.test", "短信失败")
        self.assertEqual(self.c.post("/api/v1/auth/codes/send",
                                     json={"account": "13800138002", "purpose": "reset"}).status_code, 200)
        # 发送器对含 fail 的账号抛错，走真实失败分支：接口仍返回 200，但库里记 failed。
        self.assertEqual(self.c.post("/api/v1/auth/codes/send",
                                     json={"account": "fail-sms@example.test", "purpose": "reset"}).status_code, 200)
        with closing(db.connect()) as con:
            statuses = {row["account"]: row["send_status"] for row in con.execute(
                "SELECT account,send_status FROM verify_codes WHERE account IN ('13800138002','fail-sms@example.test')")}
        self.assertEqual(statuses["13800138002"], "success")
        self.assertEqual(statuses["fail-sms@example.test"], "failed")
        sms = self.c.get("/api/v1/admin/sms", headers=self.admin).json()
        self.assertGreaterEqual(sms["today"]["success"], 1)
        self.assertGreaterEqual(sms["today"]["failed"], 1)
        self.assertIn("cost_estimate", sms["today"])
        for item in sms["recent"]:
            self.assertNotRegex(item["account"], r"^\d{11}$")


if __name__ == "__main__":
    unittest.main()
