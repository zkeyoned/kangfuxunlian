"""验证码、找回密码与登录限流。使用临时库和假账号，不接触本机数据。"""
import logging
import os
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

_temp = tempfile.TemporaryDirectory()
os.environ["REHAB_DATA_DIR"] = _temp.name
os.environ["REHAB_CODE_SENDER"] = "test"
os.environ["REHAB_REQUIRE_VERIFY"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent))

import auth_codes  # noqa: E402
import db  # noqa: E402
from main import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


class AuthCodeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.c = TestClient(app)
        cls.codes = {}

        def capture(account, code, purpose):
            cls.codes[(account, purpose)] = code

        auth_codes.SENDERS["test"] = capture

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        logging.shutdown()

    def setUp(self):
        os.environ["REHAB_REQUIRE_VERIFY"] = "0"
        auth_codes.reset_login_state()
        auth_codes._clock = time.time

    def tearDown(self):
        os.environ["REHAB_REQUIRE_VERIFY"] = "0"
        auth_codes._clock = time.time

    # ---------- 小工具 ----------
    def register(self, account, password="test-only-1234", verify_code=None):
        body = {"username": account, "password": password, "display_name": "测试患者", "role": "patient"}
        if verify_code is not None:
            body["verify_code"] = verify_code
        return self.c.post("/api/v1/auth/register", json=body)

    def login(self, account, password):
        return self.c.post("/api/v1/auth/login", json={"username": account, "password": password})

    def send(self, account, purpose="reset"):
        return self.c.post("/api/v1/auth/codes/send", json={"account": account, "purpose": purpose})

    def code_for(self, account, purpose="reset"):
        return self.codes[(account, purpose)]

    def backdate_sends(self, account):
        with closing(db.connect()) as con, con:
            con.execute(
                "UPDATE verify_codes SET created_at=datetime('now','localtime','-2 minutes') WHERE account=?",
                (account,),
            )

    # ---------- 发码 ----------
    def test_send_rate_limit_and_no_plaintext(self):
        account = "ratelimit@example.test"
        self.assertEqual(self.register(account).status_code, 201)
        self.assertEqual(self.send(account).status_code, 200)
        second = self.send(account)
        self.assertEqual(second.status_code, 429, second.text)
        self.assertIn("发送太频繁", second.json()["error"])
        code = self.code_for(account)
        with closing(db.connect()) as con:
            stored = con.execute(
                "SELECT code_hash FROM verify_codes WHERE account=? ORDER BY id DESC LIMIT 1", (account,)
            ).fetchone()["code_hash"]
        self.assertNotIn(code, stored)

        # 把时间拨回 2 分钟，继续发到一小时 5 次上限。
        for _ in range(4):
            self.backdate_sends(account)
            self.assertEqual(self.send(account).status_code, 200)
        self.backdate_sends(account)
        blocked = self.send(account)
        self.assertEqual(blocked.status_code, 429, blocked.text)
        self.assertIn("一小时", blocked.json()["error"])

    def test_existing_and_missing_accounts_get_clear_answers(self):
        existing = "enum-exists@example.test"
        missing = "enum-missing@example.test"
        self.assertEqual(self.register(existing).status_code, 201)
        self.assertEqual(self.send(existing).status_code, 200)
        self.assertIn((existing, "reset"), self.codes)
        r = self.send(missing)
        self.assertEqual(r.status_code, 404)
        self.assertIn("还没注册", r.text)
        self.assertNotIn((missing, "reset"), self.codes)
        r = self.send(existing, purpose="register")
        self.assertEqual(r.status_code, 409)
        self.assertIn("已经注册过", r.text)

    # ---------- 校验 ----------
    def test_wrong_code_invalidates_after_five(self):
        account = "wrongcode@example.test"
        self.assertEqual(self.register(account).status_code, 201)
        self.assertEqual(self.send(account).status_code, 200)
        real = self.code_for(account)
        wrong = "000000" if real != "000000" else "111111"
        for _ in range(4):
            self.assertEqual(self.c.post("/api/v1/auth/codes/verify", json={
                "account": account, "purpose": "reset", "code": wrong}).status_code, 400)
        self.assertEqual(self.c.post("/api/v1/auth/codes/verify", json={
            "account": account, "purpose": "reset", "code": wrong}).status_code, 400)
        self.assertEqual(self.c.post("/api/v1/auth/codes/verify", json={
            "account": account, "purpose": "reset", "code": real}).status_code, 400)
        with closing(db.connect()) as con:
            row = con.execute(
                "SELECT attempts,used FROM verify_codes WHERE account=? ORDER BY id DESC LIMIT 1", (account,)
            ).fetchone()
        self.assertEqual((row["attempts"], row["used"]), (5, 1))

        # 重新发一枚新码，仍可正常使用。
        self.backdate_sends(account)
        self.assertEqual(self.send(account).status_code, 200)
        self.assertEqual(self.c.post("/api/v1/auth/codes/verify", json={
            "account": account, "purpose": "reset", "code": self.code_for(account)}).status_code, 200)

    def test_expired_code_rejected(self):
        account = "expired@example.test"
        self.assertEqual(self.register(account).status_code, 201)
        self.assertEqual(self.send(account).status_code, 200)
        code = self.code_for(account)
        with closing(db.connect()) as con, con:
            con.execute(
                "UPDATE verify_codes SET expires_at=datetime('now','localtime','-1 minute') WHERE account=?",
                (account,),
            )
        self.assertEqual(self.c.post("/api/v1/auth/codes/verify", json={
            "account": account, "purpose": "reset", "code": code}).status_code, 400)
        reset = self.c.post("/api/v1/auth/password/reset", json={
            "account": account, "code": code, "new_password": "Newpass123"})
        self.assertEqual(reset.status_code, 400, reset.text)

    # ---------- 找回密码 ----------
    def test_reset_password_invalidates_old_password_and_sessions(self):
        account = "resetflow@example.test"
        self.assertEqual(self.register(account).status_code, 201)
        first = self.login(account, "test-only-1234")
        second = self.login(account, "test-only-1234")
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(second.status_code, 200, second.text)
        tokens = [first.json()["token"], second.json()["token"]]

        self.assertEqual(self.send(account).status_code, 200)
        reset = self.c.post("/api/v1/auth/password/reset", json={
            "account": account, "code": self.code_for(account), "new_password": "Newpass123"})
        self.assertEqual(reset.status_code, 200, reset.text)

        self.assertEqual(self.login(account, "test-only-1234").status_code, 401)
        ok = self.login(account, "Newpass123")
        self.assertEqual(ok.status_code, 200, ok.text)
        for token in tokens:
            self.assertEqual(self.c.get("/api/v1/auth/me", headers={"Authorization": "Bearer " + token}).status_code, 401)
        with closing(db.connect()) as con:
            n = con.execute("SELECT COUNT(*) FROM audit_logs WHERE action='password.reset'").fetchone()[0]
        self.assertGreaterEqual(n, 1)

    def test_reset_rejects_weak_password(self):
        account = "weakreset@example.test"
        self.assertEqual(self.register(account).status_code, 201)
        self.assertEqual(self.send(account).status_code, 200)
        r = self.c.post("/api/v1/auth/password/reset", json={
            "account": account, "code": self.code_for(account), "new_password": "12345678"})
        self.assertEqual(r.status_code, 422, r.text)
        # 弱密码没有消耗验证码，改成合规密码仍可重置。
        r = self.c.post("/api/v1/auth/password/reset", json={
            "account": account, "code": self.code_for(account), "new_password": "Goodpass123"})
        self.assertEqual(r.status_code, 200, r.text)

    # ---------- 登录限流 ----------
    def test_login_lockout_then_unlock(self):
        account = "lockme@example.test"
        self.assertEqual(self.register(account).status_code, 201)
        clock = [1_000.0]
        auth_codes._clock = lambda: clock[0]
        try:
            for i in range(4):
                self.assertEqual(self.login(account, "bad-pass1").status_code, 401, i)
            fifth = self.login(account, "bad-pass1")
            self.assertEqual(fifth.status_code, 429, fifth.text)
            self.assertEqual(fifth.json()["code"], "LOGIN_LOCKED")
            self.assertGreater(fifth.json()["retry_after_seconds"], 0)
            self.assertIn("分钟", fifth.json()["error"])
            self.assertEqual(self.login(account, "test-only-1234").status_code, 429)
            clock[0] += auth_codes.LOGIN_LOCK_SECONDS + 1
            self.assertEqual(self.login(account, "test-only-1234").status_code, 200)
        finally:
            auth_codes._clock = time.time

    def test_success_clears_failure_counter(self):
        account = "clearfail@example.test"
        self.assertEqual(self.register(account).status_code, 201)
        for _ in range(4):
            self.assertEqual(self.login(account, "bad-pass1").status_code, 401)
        self.assertEqual(self.login(account, "test-only-1234").status_code, 200)
        self.assertEqual(self.login(account, "bad-pass1").status_code, 401)

    def test_ip_lockout(self):
        clock = [2_000.0]
        auth_codes._clock = lambda: clock[0]
        try:
            last = None
            for i in range(auth_codes.IP_MAX_FAILURES):
                last = self.login(f"ip-{i}@example.test", "bad-pass1")
            self.assertEqual(last.status_code, 429, last.text)
            self.assertEqual(last.json()["code"], "LOGIN_LOCKED")
            self.assertEqual(self.login("ip-final@example.test", "bad-pass1").status_code, 429)
        finally:
            auth_codes._clock = time.time

    # ---------- 开关 ----------
    def test_require_verify_switch(self):
        os.environ["REHAB_REQUIRE_VERIFY"] = "0"
        self.assertEqual(self.c.get("/api/v1/auth/config").json()["require_verify"], False)
        self.assertEqual(self.register("noverify@example.test").status_code, 201)

        os.environ["REHAB_REQUIRE_VERIFY"] = "1"
        self.assertEqual(self.c.get("/api/v1/auth/config").json()["require_verify"], True)
        rejected = self.register("needcode@example.test")
        self.assertEqual(rejected.status_code, 400, rejected.text)
        self.assertIn("验证码", rejected.json()["error"])

        self.assertEqual(self.send("needcode@example.test", "register").status_code, 200)
        ok = self.register("needcode@example.test", verify_code=self.code_for("needcode@example.test", "register"))
        self.assertEqual(ok.status_code, 201, ok.text)

        self.assertEqual(self.send("badcode@example.test", "register").status_code, 200)
        real = self.code_for("badcode@example.test", "register")
        wrong = "000000" if real != "000000" else "111111"
        self.assertEqual(self.register("badcode@example.test", verify_code=wrong).status_code, 400)
        self.assertEqual(self.register("badcode@example.test", verify_code=real).status_code, 201)


if __name__ == "__main__":
    unittest.main()
