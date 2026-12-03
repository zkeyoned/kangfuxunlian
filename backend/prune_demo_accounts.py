"""停用旧的额外演示患者账号，不删除任何行。

演示账号只保留张先生（p.zhang）和林康复师（dr.lin）。已有库里如果还留着
p.zhaomin / p.linyuqing / p.zhouqiming / p.wu，用本脚本把对应 users.is_active
设为 0，并把该账号现有令牌的过期时间调到当前时刻（令牌立即失效，但不删行）。

默认 dry run，只打印会改哪些；加 --apply 才真正写库。
用法：
    python3 backend/prune_demo_accounts.py            # 只看会改什么
    python3 backend/prune_demo_accounts.py --apply    # 真正停用
"""
from __future__ import annotations

import sys
from contextlib import closing
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import db  # noqa: E402

DEMO_ACCOUNTS = ("p.zhaomin", "p.linyuqing", "p.zhouqiming", "p.wu")


def prune(con, apply: bool = False) -> list[str]:
    """返回逐账号的处理说明。apply=False 时只查询，不写任何行。"""
    lines: list[str] = []
    now = db.now()
    for username in DEMO_ACCOUNTS:
        row = con.execute("SELECT id, role, is_active FROM users WHERE username=?", (username,)).fetchone()
        if not row:
            lines.append(f"{username}: 不存在，跳过")
            continue
        if row["role"] != "patient":
            lines.append(f"{username}: 不是患者角色，跳过")
            continue
        if not row["is_active"]:
            lines.append(f"{username}: 已停用，跳过")
            continue
        if apply:
            con.execute("UPDATE users SET is_active=0 WHERE id=?", (row["id"],))
            con.execute("UPDATE tokens SET expires_at=? WHERE user_id=?", (now, row["id"]))
            con.execute(
                "INSERT INTO audit_logs(user_id,action,target,detail_json) VALUES(?,?,?,?)",
                (None, "admin.demo.prune", f"user:{row['id']}", '{"is_active": false}'),
            )
            lines.append(f"{username}: 已停用（令牌已失效，未删除任何行）")
        else:
            lines.append(f"{username}: 将停用（dry run，未写库）")
    if apply:
        con.commit()
    return lines


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    apply = "--apply" in args
    db.init_db()
    with closing(db.connect()) as con:
        for line in prune(con, apply=apply):
            print(line)
    if not apply:
        print("这是 dry run；确认无误后加 --apply 才会真正停用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
