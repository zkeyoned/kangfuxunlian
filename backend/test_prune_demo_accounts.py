"""prune_demo_accounts：默认 dry run，--apply 才停用，且不删除任何行。"""
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

_temp = tempfile.TemporaryDirectory()
os.environ["REHAB_DATA_DIR"] = _temp.name

import db  # noqa: E402
import prune_demo_accounts  # noqa: E402


class PruneDemoAccountsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        with closing(db.connect()) as con, con:
            institution = con.execute("SELECT id FROM institutions ORDER BY id LIMIT 1").fetchone()["id"]
            for username, name in (("p.zhaomin", "赵敏"), ("p.linyuqing", "林雨晴"),
                                   ("p.zhouqiming", "周启明"), ("p.wu", "吴女士")):
                old = con.execute("SELECT id FROM users WHERE username=?", (username,)).fetchone()
                if old:
                    continue
                uid = con.execute(
                    "INSERT INTO users(institution_id,role,username,password_hash,display_name) VALUES(?,?,?,?,?)",
                    (institution, "patient", username, db.hash_password("demo-only-123"), name)).lastrowid
                con.execute("INSERT INTO patients(user_id,institution_id) VALUES(?,?)", (uid, institution))
                con.execute("INSERT INTO tokens(token,user_id,expires_at) VALUES(?,?,?)",
                            ("legacy-" + username, uid, "2099-01-01 00:00:00"))

    def setUp(self):
        with closing(db.connect()) as con, con:
            for username in prune_demo_accounts.DEMO_ACCOUNTS:
                con.execute("UPDATE users SET is_active=1 WHERE username=?", (username,))
            con.execute("UPDATE tokens SET expires_at='2099-01-01 00:00:00' WHERE token LIKE 'legacy-%'")

    def counts(self):
        with closing(db.connect()) as con:
            return tuple(con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                         for table in ("users", "patients", "tokens"))

    def active(self, username):
        with closing(db.connect()) as con:
            return con.execute("SELECT is_active FROM users WHERE username=?", (username,)).fetchone()["is_active"]

    def test_seed_keeps_one_patient_and_one_therapist(self):
        seed = json.loads((Path(db.ROOT) / "database" / "seed" / "seed.json").read_text(encoding="utf-8"))
        usernames = {user["username"] for user in seed["users"]}
        self.assertEqual(usernames, {"admin", "dr.lin", "p.zhang"})
        self.assertEqual({patient["username"] for patient in seed["patients"]}, {"p.zhang"})

    def test_dry_run_changes_nothing(self):
        before = self.counts()
        with closing(db.connect()) as con:
            lines = prune_demo_accounts.prune(con, apply=False)
        self.assertTrue(any("将停用" in line for line in lines))
        self.assertEqual(self.counts(), before)
        for username in prune_demo_accounts.DEMO_ACCOUNTS:
            self.assertEqual(self.active(username), 1)

    def test_apply_disables_without_deleting_rows(self):
        before = self.counts()
        with closing(db.connect()) as con:
            prune_demo_accounts.prune(con, apply=True)
        self.assertEqual(self.counts(), before)
        for username in prune_demo_accounts.DEMO_ACCOUNTS:
            self.assertEqual(self.active(username), 0)
        with closing(db.connect()) as con:
            remaining = con.execute(
                "SELECT COUNT(*) FROM tokens WHERE token LIKE 'legacy-%' AND expires_at>datetime('now','localtime')"
            ).fetchone()[0]
        self.assertEqual(remaining, 0, "停用后旧令牌应已过期，但令牌行不能被删除")
        with closing(db.connect()) as con:
            lines = prune_demo_accounts.prune(con, apply=True)
        self.assertTrue(any("已停用" in line for line in lines))


if __name__ == "__main__":
    unittest.main()
