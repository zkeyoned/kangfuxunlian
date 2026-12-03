# 2026-12-03 开发者后台与患者主页、演示账号精简

## 背景

康复师端患者行只能跳到训练报告筛选，没有患者个人主页。开发者需要看账号、短信、登录安全和服务状态，但现有 `/api/v1/audit` 只给审计列表。演示库里有多个虚构患者账号，登录页入口过多。

## 决定

1. 新增 `frontend/admin.html` + `frontend/admin.js`，独立于 app.js；后端新增 `backend/admin_console.py`，路由全部挂在 `/api/v1/admin/`，只用 `role=admin` 守卫，其他角色 403。
2. 后台只输出数量与账号元信息。消息只给条数；不返回消息正文、录像、密码哈希、验证码。手机号默认打码，查看全号需单独接口并写 `admin.user.phone_view` 审计。
3. 账号停用不删除任何行：`users.is_active=0`，同时把 `tokens.expires_at` 调到当前时刻使令牌失效。开发者账号不允许停用。后台不提供删除账号和改密码。
4. `verify_codes` 新增 `send_status` 列（只新增列）：发送成功记 `success`，发送器异常记 `failed`。SQLite 不支持 `ADD COLUMN IF NOT EXISTS`，且 backend 迁移每次启动重跑，所以实际补列放在 `db.ensure_columns()`；新库由 007 建表语句带上，008 记录变更。
5. 演示账号只保留张先生（p.zhang）和林康复师（dr.lin）。种子与 `provision_demo_patients.py` 不再创建其他演示患者。`backend/prune_demo_accounts.py` 默认 dry run，加 `--apply` 才把旧演示账号停用，不删除任何行。
6. 患者主页复用现有接口，只给 `GET /patients/{pid}` 追加 `linked_at` 与 `self_selection` 两个只读字段。趋势图用 `GET /patients/{pid}/trend`。

## 影响

- 新接口见 `docs/03-接口契约.md` Q 节。
- 旧演示账号在已有线上库里需要人工跑 `prune_demo_accounts.py --apply`；本次不碰线上库。
- 识别服务健康检查默认读 `127.0.0.1:8803/healthz`，可用 `REHAB_VISION_HEALTH_URL` 覆盖。
