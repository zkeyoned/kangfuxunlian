"""阿里云短信认证发送器：用假的阿里云接口测请求签名和参数、只收手机号、页面提示。不发真短信，不用真密钥。"""
import base64
import hashlib
import hmac
import io
import json
import logging
import os
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

_temp = tempfile.TemporaryDirectory()
os.environ["REHAB_DATA_DIR"] = _temp.name
os.environ["REHAB_CODE_SENDER"] = "aliyun"
os.environ["REHAB_REQUIRE_VERIFY"] = "1"
os.environ["REHAB_CODE_TTL"] = "300"
os.environ.update({"REHAB_ALIYUN_AK_ID": "test-ak", "REHAB_ALIYUN_AK_SECRET": "test-secret",
                   "REHAB_SMS_SIGN": "测试签名", "REHAB_SMS_TPL_REGISTER": "100001", "REHAB_SMS_TPL_RESET": "100003"})
sys.path.insert(0, str(Path(__file__).resolve().parent))

import auth_codes  # noqa: E402
import db  # noqa: E402
from main import app  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class AliyunSenderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.c = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        logging.shutdown()

    def setUp(self):
        auth_codes.reset_login_state()
        self.calls = []

        def fake_urlopen(url, timeout=None):
            self.calls.append(url)
            return FakeResp(json.dumps({"Code": "OK", "Success": True}).encode())

        p = mock.patch("urllib.request.urlopen", fake_urlopen)
        p.start()
        self.addCleanup(p.stop)

    def params(self, url):
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))

    def test_request_is_signed_and_uses_gift_template(self):
        auth_codes._aliyun_sender("13800138001", "123456", "register")
        q = self.params(self.calls[0])
        self.assertEqual(q["Action"], "SendSmsVerifyCode")
        self.assertEqual(q["TemplateCode"], "100001")
        self.assertEqual(q["SignName"], "测试签名")
        self.assertEqual(json.loads(q["TemplateParam"]), {"code": "123456", "min": "5"})
        sig = q.pop("Signature")
        enc = lambda v: urllib.parse.quote(str(v), safe="-_.~")
        canon = "&".join(f"{enc(k)}={enc(q[k])}" for k in sorted(q))
        want = base64.b64encode(hmac.new(b"test-secret&", ("GET&%2F&" + enc(canon)).encode(), hashlib.sha1).digest()).decode()
        self.assertEqual(sig, want)
        auth_codes._aliyun_sender("13800138001", "654321", "reset")
        self.assertEqual(self.params(self.calls[1])["TemplateCode"], "100003")

    def test_email_rejected_and_aliyun_error_raises(self):
        with self.assertRaises(ValueError):
            auth_codes._aliyun_sender("a@example.test", "123456", "register")
        with mock.patch("urllib.request.urlopen", lambda u, timeout=None: FakeResp(b'{"Code":"isv.BUSINESS_LIMIT_CONTROL","Message":"limit"}')):
            with self.assertRaises(RuntimeError):
                auth_codes._aliyun_sender("13800138002", "123456", "register")

    def test_api_phone_only_and_hint(self):
        cfg = self.c.get("/api/v1/auth/config").json()
        self.assertTrue(cfg["sms_only"] and cfg["require_verify"])
        self.assertEqual(cfg["sms_sign"], "测试签名")
        self.assertEqual(cfg["code_expires_in"], 300)
        r = self.c.post("/api/v1/auth/codes/send", json={"account": "x@example.test", "purpose": "register"})
        self.assertEqual(r.status_code, 400)
        r = self.c.post("/api/v1/auth/codes/send", json={"account": "13800138003", "purpose": "register"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("138****8003", r.json()["message"])
        self.assertIn("【测试签名】", r.json()["message"])
        self.assertEqual(len(self.calls), 1)
        code = json.loads(self.params(self.calls[0])["TemplateParam"])["code"]
        r = self.c.post("/api/v1/auth/register", json={"username": "13800138003", "password": "test-only-1234",
                                                       "display_name": "测试患者", "role": "patient", "verify_code": code})
        self.assertIn(r.status_code, (200, 201), r.text)
        r = self.c.post("/api/v1/auth/register", json={"username": "y@example.test", "password": "test-only-1234",
                                                       "display_name": "测试患者", "role": "patient", "verify_code": "000000"})
        self.assertEqual(r.status_code, 400)
        self.assertIn("手机号", r.text)


if __name__ == "__main__":
    unittest.main()
