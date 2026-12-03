"""在临时库验证站内消息：关联后可互发互读，未关联或已解除一律 403。"""
import os
import tempfile
import unittest
import logging
from contextlib import closing

_temp=tempfile.TemporaryDirectory()
os.environ['REHAB_DATA_DIR']=_temp.name
import db
from main import app
from fastapi.testclient import TestClient


class CareMessageTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        db.init_db()
        cls.c=TestClient(app)
        cls.th=cls.login('dr.lin','lin123')
        cls.p=cls.login('p.zhang','zhang123')
        me=cls.c.get('/api/v1/auth/me',headers=cls.p).json()
        cls.pid=me['patient_id']
        cls.th_uid=cls.c.get('/api/v1/auth/me',headers=cls.th).json()['id']

    @classmethod
    def login(cls,name,password):
        r=cls.c.post('/api/v1/auth/login',json={'username':name,'password':password})
        if r.status_code==403 and r.json().get('code')=='PASSWORD_RESET_REQUIRED':
            cls.c.post('/api/v1/auth/change-password',json={'username':name,'old_password':password,'new_password':password+'2026'})
            r=cls.c.post('/api/v1/auth/login',json={'username':name,'password':password+'2026'})
        assert r.status_code==200,r.text
        return {'Authorization':'Bearer '+r.json()['token']}

    @classmethod
    def tearDownClass(cls):
        cls.c.close()
        logging.shutdown()

    def register(self,name):
        r=self.c.post('/api/v1/auth/register',json={'username':name+'@example.test','password':'test-only-123','display_name':'测试患者'})
        self.assertEqual(r.status_code,201,r.text)
        h=self.login(name+'@example.test','test-only-123')
        return h,self.c.get('/api/v1/auth/me',headers=h).json()

    def link(self,patient_headers,patient_user_id):
        r=self.c.post('/api/v1/care/requests',headers=self.th,json={'user_id':patient_user_id})
        self.assertEqual(r.status_code,201,r.text)
        rid=r.json()['id']
        self.assertEqual(self.c.post(f'/api/v1/care/requests/{rid}/respond',headers=patient_headers,json={'action':'accept'}).status_code,200)

    def test_linked_pair_exchange_and_unread(self):
        h,me=self.register('msglinked')
        self.link(h,me['id'])
        pid=me['patient_id']
        r=self.c.post(f'/api/v1/care/messages/{pid}',headers=h,json={'body':'今天训练后有点疼'})
        self.assertEqual(r.status_code,201,r.text)
        self.assertEqual(r.json()['sender_role'],'patient')

        conv=self.c.get('/api/v1/care/messages/conversations',headers=self.th).json()
        zhang=next(x for x in conv['conversations'] if x['patient_id']==pid)
        self.assertEqual(zhang['unread'],1)
        self.assertGreaterEqual(conv['unread_total'],1)
        self.assertEqual(zhang['last_message'],'今天训练后有点疼')

        thread=self.c.get(f'/api/v1/care/messages/{pid}',headers=self.th).json()
        self.assertEqual([m['body'] for m in thread['messages']],['今天训练后有点疼'])

        self.assertEqual(self.c.post(f'/api/v1/care/messages/{pid}/read',headers=self.th).json()['read'],1)
        conv=self.c.get('/api/v1/care/messages/conversations',headers=self.th).json()
        self.assertEqual(next(x for x in conv['conversations'] if x['patient_id']==pid)['unread'],0)

        r=self.c.post(f'/api/v1/care/messages/{pid}',headers=self.th,json={'body':'疼超过 5 分先减一组'})
        self.assertEqual(r.status_code,201,r.text)
        self.assertEqual(r.json()['sender_role'],'therapist')
        conv=self.c.get('/api/v1/care/messages/conversations',headers=h).json()
        self.assertEqual(conv['conversations'][0]['unread'],1)
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{pid}/read',headers=h).json()['read'],1)
        self.assertEqual(self.c.get('/api/v1/care/messages/conversations',headers=h).json()['unread_total'],0)

        with closing(db.connect()) as con:
            n=con.execute("SELECT COUNT(*) FROM audit_logs WHERE action='care.message'").fetchone()[0]
            self.assertGreaterEqual(n,2)

    def test_unlinked_rejected(self):
        h,me=self.register('msgstranger')
        pid=me['patient_id']
        self.assertEqual(self.c.get('/api/v1/care/messages/conversations',headers=h).json()['conversations'],[])
        self.assertEqual(self.c.get(f'/api/v1/care/messages/{pid}',headers=h).status_code,403)
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{pid}',headers=h,json={'body':'你好'}).status_code,403)
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{pid}',headers=self.th,json={'body':'你好'}).status_code,403)
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{pid}/read',headers=h).status_code,403)
        # 不能借别人的会话 id 发消息
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{self.pid}',headers=h,json={'body':'越权'}).status_code,403)

    def test_unlink_revokes_messages(self):
        h,me=self.register('msgunlink')
        pid=me['patient_id']
        self.link(h,me['id'])
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{pid}',headers=h,json={'body':'解除前'}).status_code,201)
        self.assertEqual(self.c.delete(f'/api/v1/care/connections/{pid}',headers=self.th).status_code,200)
        self.assertEqual(self.c.get(f'/api/v1/care/messages/{pid}',headers=h).status_code,403)
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{pid}',headers=h,json={'body':'解除后'}).status_code,403)
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{pid}',headers=self.th,json={'body':'解除后'}).status_code,403)

    def test_body_validation(self):
        for body in ('','   ','a'*1001):
            self.assertEqual(self.c.post(f'/api/v1/care/messages/{self.pid}',headers=self.p,json={'body':body}).status_code,422,body[:20])
        self.assertEqual(self.c.post(f'/api/v1/care/messages/{self.pid}',headers=self.p,json={'body':'a'*1000}).status_code,201)

    def test_auth_required(self):
        self.assertEqual(self.c.get('/api/v1/care/messages/conversations').status_code,401)


if __name__=='__main__':unittest.main()
