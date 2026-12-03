"""患者与康复师的站内消息。只在 care_links 的有效关联内可读可写。"""
from fastapi import Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
import db


class MessageIn(BaseModel):
    body: str = Field(min_length=1, max_length=1000)

    @field_validator('body')
    @classmethod
    def not_blank(cls, value):
        text = value.strip()
        if not text:
            raise ValueError('消息不能为空')
        return text


def install_routes(app, get_con, current_user):
    def member(user=Depends(current_user)):
        if user['role'] not in ('patient', 'therapist'):
            raise HTTPException(403, '仅患者和康复师可使用消息功能')
        return user

    def thread(con, user, patient_id):
        """校验有效关联，返回患者档案与康复师账号。未关联或已解除一律 403。"""
        p = db.one(con.execute(
            'SELECT p.*, u.display_name AS patient_name FROM patients p '
            'JOIN users u ON u.id=p.user_id WHERE p.id=?', (patient_id,)))
        if not p or not p['therapist_id']:
            raise HTTPException(403, '没有有效的关联关系')
        if user['role'] == 'patient':
            if p['user_id'] != user['id']:
                raise HTTPException(403, '没有有效的关联关系')
        elif p['therapist_id'] != user['id']:
            raise HTTPException(403, '没有有效的关联关系')
        t = db.one(con.execute(
            'SELECT id, display_name FROM users WHERE id=? AND is_active=1', (p['therapist_id'],)))
        if not t:
            raise HTTPException(403, '没有有效的关联关系')
        return p, t

    def conversation_row(con, patient_id, therapist_id, viewer_role):
        """补上未读数和最后一条消息，前端一次拿全。"""
        row = db.one(con.execute(
            'SELECT p.id AS patient_id, u.display_name AS patient_name, '
            't.id AS therapist_id, t.display_name AS therapist_name '
            'FROM patients p JOIN users u ON u.id=p.user_id JOIN users t ON t.id=p.therapist_id '
            'WHERE p.id=? AND p.therapist_id=?', (patient_id, therapist_id)))
        if not row:
            return None
        row['unread'] = db.one(con.execute(
            'SELECT COUNT(*) AS n FROM care_messages WHERE patient_id=? AND therapist_id=? '
            'AND sender_role<>? AND read_at IS NULL', (patient_id, therapist_id, viewer_role)))['n']
        last = db.one(con.execute(
            'SELECT body, created_at FROM care_messages WHERE patient_id=? AND therapist_id=? '
            'ORDER BY id DESC LIMIT 1', (patient_id, therapist_id)))
        row['last_message'] = last['body'] if last else None
        row['last_at'] = last['created_at'] if last else None
        return row

    @app.get('/api/v1/care/messages/conversations')
    def conversations(user=Depends(member), con=Depends(get_con)):
        if user['role'] == 'patient':
            rows = db.rows(con.execute(
                'SELECT p.id AS patient_id, p.therapist_id FROM patients p '
                'WHERE p.user_id=? AND p.therapist_id IS NOT NULL', (user['id'],)))
        else:
            rows = db.rows(con.execute(
                'SELECT id AS patient_id, therapist_id FROM patients WHERE therapist_id=?', (user['id'],)))
        out = []
        for r in rows:
            row = conversation_row(con, r['patient_id'], r['therapist_id'], user['role'])
            if row:
                out.append(row)
        out.sort(key=lambda x: (x['last_at'] or '', x['patient_id']), reverse=True)
        return {'conversations': out, 'unread_total': sum(x['unread'] for x in out)}

    @app.get('/api/v1/care/messages/{patient_id}')
    def messages(patient_id: int, user=Depends(member), con=Depends(get_con)):
        p, t = thread(con, user, patient_id)
        rows = db.rows(con.execute(
            'SELECT id, sender_id, sender_role, body, created_at, read_at '
            'FROM care_messages WHERE patient_id=? AND therapist_id=? ORDER BY id',
            (p['id'], t['id'])))
        return {'messages': rows, 'patient': {'id': p['id'], 'name': p['patient_name']},
                'therapist': {'id': t['id'], 'name': t['display_name']}}

    @app.post('/api/v1/care/messages/{patient_id}', status_code=201)
    def send(patient_id: int, body: MessageIn, user=Depends(member), con=Depends(get_con)):
        p, t = thread(con, user, patient_id)
        with con:
            con.execute('BEGIN IMMEDIATE')
            mid = con.execute(
                'INSERT INTO care_messages(patient_id,therapist_id,sender_id,sender_role,body,created_at) '
                'VALUES(?,?,?,?,?,?)',
                (p['id'], t['id'], user['id'], user['role'], body.body, db.now())).lastrowid
            con.execute('INSERT INTO audit_logs(user_id,action,target) VALUES(?,?,?)',
                        (user['id'], 'care.message', f'care_message:{mid}'))
        return db.one(con.execute(
            'SELECT id, sender_id, sender_role, body, created_at, read_at FROM care_messages WHERE id=?', (mid,)))

    @app.post('/api/v1/care/messages/{patient_id}/read')
    def read(patient_id: int, user=Depends(member), con=Depends(get_con)):
        p, t = thread(con, user, patient_id)
        with con:
            n = con.execute(
                'UPDATE care_messages SET read_at=? WHERE patient_id=? AND therapist_id=? '
                'AND sender_role<>? AND read_at IS NULL',
                (db.now(), p['id'], t['id'], user['role'])).rowcount
        return {'ok': True, 'read': n}
