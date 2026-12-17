import tempfile
import unittest
from pathlib import Path
from datetime import date
import app as tracker

class TrackerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_db = tracker.DB
        tracker.DB = Path(self.tmp.name) / "test.db"
        tracker.init_db()
        tracker.app.config["TESTING"] = True
        self.client = tracker.app.test_client()
        self.month = date.today().strftime("%Y-%m")
        self.client.get("/")
        with self.client.session_transaction() as s:
            self.token = s["csrf_token"]

    def tearDown(self):
        tracker.DB = self.original_db
        self.tmp.cleanup()

    def post(self, url, **data):
        return self.client.post(url, data={**data,"csrf_token":self.token})

    def scalar(self, sql, params=()):
        with tracker.conn() as db:
            return db.execute(sql,params).fetchone()[0]

    def test_all_pages(self):
        for path in ("/","/calendar","/plans","/exercise","/food","/analytics","/quick","/templates","/shopping","/teaching","/assistant"):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code,200)

    def test_income_display(self):
        self.assertEqual(self.post("/income",month=self.month,source="Test income",amount="1000").status_code,302)
        self.assertIn(b"Test income",self.client.get("/").data)
        self.assertEqual(self.scalar("SELECT SUM(amount) FROM incomes"),1000)

    def test_expense_edit_delete(self):
        data=dict(month=self.month,category="Clothes",amount="345",purchase_date=self.month+"-01")
        self.assertEqual(self.post("/expense",**data).status_code,302)
        ident=self.scalar("SELECT id FROM expenses")
        data["amount"]="500"
        self.assertEqual(self.post(f"/expense/edit/{ident}",**data).status_code,302)
        self.assertEqual(self.scalar("SELECT SUM(amount) FROM expenses"),500)
        self.assertEqual(self.post(f"/delete/expense/{ident}").status_code,302)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM expenses"),0)

    def test_delete_saving_recalculates(self):
        self.post("/saving",month=self.month,goal="Резерв",amount="500")
        self.assertEqual(self.scalar("SELECT saved FROM goals WHERE name=?",("Резерв",)),500)
        self.post("/delete/saving/"+str(self.scalar("SELECT id FROM savings")))
        self.assertEqual(self.scalar("SELECT saved FROM goals WHERE name=?",("Резерв",)),0)

    def test_bad_amount_and_month(self):
        for amount in ("-10","NaN","inf","oops"):
            self.assertEqual(self.post("/income",month=self.month,source="Test",amount=amount).status_code,400)
        self.assertEqual(self.client.get("/?month=2026-99").status_code,400)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM incomes"),0)

    def test_csrf(self):
        self.assertEqual(self.client.post("/income",data={"month":self.month,"source":"Test","amount":"10"}).status_code,400)

    def test_assistant_expense(self):
        result=self.post("/assistant",message="купила носки за 345 рублей")
        self.assertEqual(result.status_code,200)
        self.assertEqual(self.scalar("SELECT amount FROM expenses"),345)

    def test_xss(self):
        self.post("/income",month=self.month,source="<script>alert(1)</script>",amount="10")
        self.assertNotIn(b"<script>alert(1)</script>",self.client.get("/").data)

    def test_shopping_toggle(self):
        self.assertEqual(self.post("/shopping/add",name="Milk",quantity="1").status_code,302)
        ident=self.scalar("SELECT id FROM shopping_list")
        self.post(f"/shopping/toggle/{ident}")
        self.assertEqual(self.scalar("SELECT checked FROM shopping_list"),1)

    def test_plan_cycle(self):
        self.post("/plan",title="Test plan",period="Месяц")
        ident=self.scalar("SELECT id FROM plans")
        for status in ("active","done","planned"):
            self.assertEqual(self.post(f"/plan/status/{ident}").status_code,302)
            self.assertEqual(self.scalar("SELECT status FROM plans"),status)

    def test_teaching_stats_exclude_moved(self):
        self.post("/teaching",session_date=self.month+"-01",start_time="10:00",end_time="11:00",child_name="Demo",cost="1000")
        with tracker.conn() as db:
            db.execute("UPDATE teaching_sessions SET status='перенесено'")
        response=self.client.get("/teaching?month="+self.month)
        self.assertEqual(response.status_code,200)
        self.assertIn("Занятий</span><strong>0</strong>".encode(),response.data)
        self.assertEqual(self.post("/delete/teaching/"+str(self.scalar("SELECT id FROM teaching_sessions"))).status_code,302)
        self.assertEqual(self.scalar("SELECT COUNT(*) FROM teaching_sessions"),0)

if __name__=="__main__":
    unittest.main()
