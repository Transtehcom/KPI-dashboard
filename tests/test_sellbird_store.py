"""Private outbox, suppression and idempotent imports using the Sellbird database contract."""
import sqlite3
import unittest
from app import sellbird_workspace_letters as store
from app.sellbird_letters import prepared


def message(email="a@example.test", **changes):
    return prepared([dict(dict(email=email, company="Завод", first="Алексей",
               subject="Тест", body="Текст", document="494",intro="В PDF"),**changes)])[0]


def fixture():
    db=sqlite3.connect(":memory:")
    db.row_factory=sqlite3.Row
    db.executescript("""
      CREATE TABLE companies(id TEXT PRIMARY KEY, name TEXT, industry TEXT);
      CREATE TABLE prospects(id TEXT PRIMARY KEY,company_id TEXT DEFAULT '',email TEXT UNIQUE,
        first_name TEXT,last_name TEXT,title TEXT,industry TEXT,company TEXT,source TEXT,
        status TEXT DEFAULT 'new',email_status TEXT DEFAULT '');
      CREATE TABLE outbox(id TEXT PRIMARY KEY,kind TEXT,campaign_id TEXT,prospect_id TEXT,to_email TEXT,
        subject TEXT,body TEXT,status TEXT,send_at TEXT,approved_by TEXT DEFAULT '',provider TEXT,
        created_at TEXT DEFAULT CURRENT_TIMESTAMP,updated_at TEXT DEFAULT CURRENT_TIMESTAMP);
      CREATE TABLE suppressions(kind TEXT,value TEXT);
    """)
    return db


class DraftStoreTests(unittest.TestCase):
    def setUp(self):
        self.db=fixture()
        self.addCleanup(self.db.close)

    def test_batch_is_pending_review_only_and_repeat_with_same_content_is_safe(self):
        batch=[message(f"client{i}@example.test") for i in range(50)]
        results=store.create(self.db,batch)
        self.assertEqual(len({r['id'] for r in results}),50)
        self.assertEqual({r['state'] for r in results},{"created"})
        self.assertEqual({r['state'] for r in store.create(self.db,batch)},{"duplicate"})
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0],50)
        self.assertEqual([tuple(r) for r in self.db.execute(
             "SELECT DISTINCT status,approved_by,kind FROM outbox")],[("pending_review","","manual")])
        self.assertEqual(store.one(self.db,results[0]['id'])["intro"],"В PDF")
        self.assertEqual(len(store.pending(self.db,0)["items"]),50)
        other=fixture()
        self.addCleanup(other.close)
        self.assertEqual(store.pending(other,0)["items"],[])
        with self.assertRaises(store.Conflict):
            store.one(other,results[0]["id"])

    def test_suppressed_bounced_and_opted_out_are_skipped_not_replaced(self):
        self.db.execute("INSERT INTO suppressions VALUES ('domain','blocked.test')")
        self.db.execute("INSERT INTO suppressions VALUES ('address','no@example.test')")
        for status in ("bounced","opted_out"):
            self.db.execute("INSERT INTO prospects(id,email,status) VALUES(?,?,?)",
                            (status,status+"@example.test",status))
        self.db.commit()
        data=[message(a) for a in ['no@example.test','yes@sub.blocked.test','bounced@example.test',
                                   'opted_out@example.test','stop@skip.test','ok@example.test']]
        result=store.create(self.db,data,exclusions=['skip.test'])
        self.assertEqual([r["state"] for r in result],['blocked']*5+['created'])
        self.assertEqual(self.db.execute("SELECT count(*) FROM outbox").fetchone()[0],1)

    def test_pending_revision_changes_and_never_touches_processed_mail(self):
        first=store.create(self.db,[message()])[0]
        original=store.one(self.db,first["id"])
        with self.db:
            self.db.execute("UPDATE outbox SET body='Изменено в редакторе'")
        with self.assertRaises(store.Conflict):
            store.update(self.db,original["id"],original["revision"],message(body="Старая версия"))
        live=store.one(self.db,first["id"])
        self.assertEqual(live["body"],"Изменено в редакторе")
        synced=store.update(self.db,live["id"],live["revision"],message(body="Из Б24"),"44")
        self.assertEqual((synced["letterId"],synced["body"]),("44","Из Б24"))
        self.assertEqual(store.create(self.db,[message(body="Другое")],letter_id="44")[0]["state"],"linked")
        with self.assertRaises(store.Conflict):
            store.update(self.db,synced["id"],synced["revision"],message(),"45")
        with self.db:
            self.db.execute("UPDATE outbox SET status='sent'")
        self.assertEqual(store.pending(self.db,0)["items"],[])
        with self.assertRaises(store.Conflict):
            store.update(self.db,synced["id"],synced["revision"],message(),"44")

    def test_directory_keeps_companies_separate_with_selected_contacts_and_search(self):
        self.db.execute("INSERT INTO companies VALUES('one','Завод Пермь','Производство')")
        self.db.execute("INSERT INTO companies VALUES('two','Другой','')")
        for n in range(2):
            self.db.execute("INSERT INTO prospects(id,company_id,email,first_name) VALUES(?, 'one',?,'Анна')",
                            (str(n),f"a{n}@example.test"))
        self.db.commit()
        subset=store.directory(self.db,"пЕрМь",0)
        self.assertEqual(len(subset["items"]),1)
        self.assertEqual(len(subset["items"][0]["contacts"]),2)
        self.assertEqual(len(store.directory(self.db,"",0)["items"]),2)
        self.assertEqual(len(store.directory(self.db,"a1@example.test",0)["items"]),1)

    def test_worker_accepts_only_dashboard_draft_actions(self):
        for command in ["approve","dispatch","send","campaign","delete","sql"]:
            with self.assertRaises(store.Conflict):
                store.execute(self.db,{"action":command})
        saved=store.execute(self.db,dict(action="create",rows=[message()]))["rows"][0]
        self.assertEqual(saved["state"],"created")
        reopened=store.execute(self.db,dict(action="one",id=saved["id"]))
        self.assertEqual(reopened["email"],"a@example.test")
        with self.assertRaises(store.Conflict):
            store.execute(self.db,dict(action="create",rows=[dict(message(),status="approved")]))
        with self.assertRaises(store.Conflict):
            store.execute(self.db,dict(action="create",rows=[message(),message(email="b@example.test")],letterId="20"))
