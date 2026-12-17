from flask import Flask, render_template, request, redirect, url_for, jsonify
import sqlite3
from pathlib import Path
from datetime import date, datetime
import calendar, json, re, os, math, secrets
from flask import abort, session
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent
DB = Path(os.environ.get("TRACKER_DB", str(BASE / "finance.db")))
app = Flask(__name__)
app.secret_key = os.environ.get("TRACKER_SECRET_KEY") or secrets.token_hex(32)
app.config.update(MAX_CONTENT_LENGTH=64 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax")

FIXED_BUDGET = 15000
VACATION_AMOUNT = 10000
STABLE_INCOMES = []
DEFAULT_GOALS = [("Отпуск",60000),("Резерв",100000),("Обучение",30000)]

@app.context_processor
def csrf_context():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(32)
    return {"csrf_token": session["csrf_token"]}

@app.before_request
def validate_request():
    if request.method == "POST":
        token = request.form.get("csrf_token", "")
        if not session.get("csrf_token") or not secrets.compare_digest(token, session["csrf_token"]):
            abort(400, "Недействительный токен формы. Обновите страницу.")
        for field in ("amount", "fixed_budget", "target", "cost", "quantity", "stock", "value", "portions", "months", "default_duration"):
            raw = request.form.get(field)
            if raw:
                try:
                    value = float(raw)
                    if not math.isfinite(value) or value < 0 or value > 1e9:
                        raise ValueError()
                except ValueError:
                    abort(400, "Некорректное числовое значение.")
        for field in ("title", "source", "name", "child_name", "dish"):
            if field in request.form and not request.form[field].strip():
                abort(400, "Заполните обязательные поля.")
        start, end = request.form.get("start_time"), request.form.get("end_time")
        if start and end and end <= start:
            abort(400, "Время окончания должно быть позже начала.")
        color = request.form.get("color")
        if color and not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            abort(400, "Некорректный цвет.")
    for raw in (request.args.get("month"), request.form.get("month"), request.form.get("start_month")):
        if raw:
            try:
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}", raw):
                    raise ValueError()
                datetime.strptime(raw, "%Y-%m")
            except ValueError:
                abort(400, "Некорректный месяц.")
    for field in ("purchase_date", "event_date", "session_date", "log_date", "batch_date", "due_date"):
        raw = request.form.get(field)
        if raw:
            try:
                date.fromisoformat(raw)
            except ValueError:
                abort(400, "Некорректная дата.")
    if request.form.get("purchase_date") and request.form.get("month") and not request.form["purchase_date"].startswith(request.form["month"] + "-"):
        abort(400, "Дата покупки должна соответствовать выбранному месяцу.")

@app.errorhandler(400)
def bad_request(error):
    return render_template("error.html", message=error.description), 400

@app.after_request
def security_headers(response):
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    return response

def conn():
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c

def init_db():
    c=conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS incomes(id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT, source TEXT, amount REAL, note TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS expenses(id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT, category TEXT, amount REAL, note TEXT DEFAULT '', purchase_date TEXT);
    CREATE TABLE IF NOT EXISTS savings(id INTEGER PRIMARY KEY AUTOINCREMENT, month TEXT, goal TEXT, amount REAL, note TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS goals(name TEXT PRIMARY KEY, target REAL, saved REAL DEFAULT 0, months_total INTEGER DEFAULT 18, start_month TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, color TEXT);
    CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, event_date TEXT, start_time TEXT, end_time TEXT, title TEXT, category_id INTEGER, note TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS plans(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, period TEXT, due_date TEXT, status TEXT DEFAULT 'planned', note TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS exercise_goals(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, target TEXT, unit TEXT, frequency TEXT, color TEXT, active INTEGER DEFAULT 1);
    CREATE TABLE IF NOT EXISTS exercise_log(id INTEGER PRIMARY KEY AUTOINCREMENT, log_date TEXT, goal_id INTEGER, value REAL, note TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY AUTOINCREMENT, purchase_date TEXT, name TEXT, quantity REAL, unit TEXT, cost REAL DEFAULT 0, stock REAL DEFAULT 0, note TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS meal_batches(id INTEGER PRIMARY KEY AUTOINCREMENT, batch_date TEXT, dish TEXT, portions INTEGER, portions_left INTEGER, cooked_at TEXT, notes TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS meal_items(id INTEGER PRIMARY KEY AUTOINCREMENT, batch_id INTEGER, ingredient TEXT, quantity REAL, unit TEXT, used REAL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS event_templates(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, default_title TEXT, default_duration INTEGER DEFAULT 60, category_id INTEGER);
    CREATE TABLE IF NOT EXISTS shopping_list(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, quantity REAL DEFAULT 1, unit TEXT DEFAULT 'шт', checked INTEGER DEFAULT 0, note TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS teaching_sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, session_date TEXT, start_time TEXT, end_time TEXT, child_name TEXT, subject TEXT DEFAULT '', note TEXT DEFAULT '', cost REAL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS chess_children(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE);
    CREATE TABLE IF NOT EXISTS assistant_messages(id INTEGER PRIMARY KEY AUTOINCREMENT, role TEXT, content TEXT, created_at TEXT);
    CREATE TABLE IF NOT EXISTS assistant_pending(id INTEGER PRIMARY KEY AUTOINCREMENT, action_json TEXT, prompt TEXT, created_at TEXT);
    """)
    c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('fixed_budget','15000')")
    # Старые детальные статьи больше не используются: они объединяются в одну категорию.
    c.execute("""UPDATE expenses SET category='Еда + ЖКХ' WHERE category IN ('Еда','ЖКХ','Кошка','Бытовое')""")

    for name,target in DEFAULT_GOALS:
        c.execute("INSERT OR IGNORE INTO goals(name,target,saved,months_total,start_month) VALUES(?,?,?,?,?)",
                  (name,target,0,18,date.today().strftime("%Y-%m")))
    defaults=[
        ("Автошкола","#F59E0B"),("Электроэпиляция","#EC4899"),("Университет","#3B82F6"),
        ("Занятия с детьми","#22C55E"),("Личное","#8B5CF6"),("Другое","#64748B")
    ]
    for n,col in defaults:
        c.execute("INSERT OR IGNORE INTO categories(name,color) VALUES(?,?)",(n,col))
    templates=[
        ("Вождение","Вождение",90,"Автошкола"),
        ("Электроэпиляция","Электроэпиляция",60,"Электроэпиляция"),
        ("Пара","Пара",90,"Университет"),
        ("Занятие с ребёнком","Занятие с ребёнком",60,"Занятия с детьми"),
    ]
    for n,title,dur,cat in templates:
        cid=c.execute("SELECT id FROM categories WHERE name=?",(cat,)).fetchone()
        c.execute("INSERT OR IGNORE INTO event_templates(name,default_title,default_duration,category_id) VALUES(?,?,?,?)",
                  (n,title,dur,cid["id"] if cid else None))
    ex=[
        ("Растяжка","20","минут","3 раза в неделю","#8B5CF6"),
        ("Силовые","30","минут","3 раза в неделю","#EF4444"),
        ("10 000 шагов","10000","шагов","каждый день","#22C55E"),
    ]
    for n,t,u,f,col in ex:
        c.execute("INSERT OR IGNORE INTO exercise_goals(name,target,unit,frequency,color) VALUES(?,?,?,?,?)",(n,t,u,f,col))
    # Expense purchase date migration.
    expense_cols = {r["name"] for r in c.execute("PRAGMA table_info(expenses)").fetchall()}
    if "purchase_date" not in expense_cols:
        c.execute("ALTER TABLE expenses ADD COLUMN purchase_date TEXT")

    # Lightweight migrations for databases created by older versions.
    cols = {r["name"] for r in c.execute("PRAGMA table_info(teaching_sessions)").fetchall()}
    if "cost" not in cols:
        c.execute("ALTER TABLE teaching_sessions ADD COLUMN cost REAL DEFAULT 0")

    event_cols = {r["name"] for r in c.execute("PRAGMA table_info(events)").fetchall()}
    if "status" not in event_cols:
        c.execute("ALTER TABLE events ADD COLUMN status TEXT DEFAULT 'active'")
    teaching_cols = {r["name"] for r in c.execute("PRAGMA table_info(teaching_sessions)").fetchall()}
    if "status" not in teaching_cols:
        c.execute("ALTER TABLE teaching_sessions ADD COLUMN status TEXT DEFAULT 'active'")

    # In older versions the 15 000 ₽ fixed budget was split into
    # "Еда", "ЖКХ", "Кошка" and "Бытовое". The user now wants one
    # undivided category, so merge those historical records without
    # changing their amounts.
    c.execute("""UPDATE expenses SET category='Еда + ЖКХ'
                 WHERE category IN ('Еда','ЖКХ','Кошка','Бытовое')""")
    c.commit(); c.close()

def month_name(m):
    names=["январь","февраль","март","апрель","май","июнь","июль","август","сентябрь","октябрь","ноябрь","декабрь"]
    y,mo=map(int,m.split("-")); return f"{names[mo-1]} {y}"

def ensure_month(m):
    c=conn()
    for s,a in STABLE_INCOMES:
        if not c.execute("SELECT 1 FROM incomes WHERE month=? AND source=?",(m,s)).fetchone():
            c.execute("INSERT INTO incomes(month,source,amount,note) VALUES(?,?,?,?)",(m,s,a,"Автоматический стабильный доход"))
    c.commit(); c.close()

@app.route("/")
def home():
    m=request.args.get("month") or date.today().strftime("%Y-%m")
    ensure_month(m)
    c=conn()
    income=c.execute("SELECT COALESCE(SUM(amount),0) x FROM incomes WHERE month=?",(m,)).fetchone()["x"]
    expense=c.execute("SELECT COALESCE(SUM(amount),0) x FROM expenses WHERE month=?",(m,)).fetchone()["x"]
    saving=c.execute("SELECT COALESCE(SUM(amount),0) x FROM savings WHERE month=?",(m,)).fetchone()["x"]
    fixed=c.execute("""SELECT COALESCE(SUM(amount),0) x FROM expenses WHERE month=? AND category='Еда + ЖКХ'""",(m,)).fetchone()["x"]
    fixed_budget=float(c.execute("SELECT value FROM settings WHERE key='fixed_budget'").fetchone()["value"])
    cats=c.execute("SELECT category,SUM(amount) total FROM expenses WHERE month=? GROUP BY category ORDER BY total DESC",(m,)).fetchall()
    incomes=c.execute("SELECT * FROM incomes WHERE month=? ORDER BY id DESC",(m,)).fetchall()
    expenses=c.execute("SELECT * FROM expenses WHERE month=? ORDER BY id DESC",(m,)).fetchall()
    savings=c.execute("SELECT * FROM savings WHERE month=? ORDER BY id DESC",(m,)).fetchall()
    goals=c.execute("SELECT * FROM goals ORDER BY name").fetchall()
    c.close()
    current_month = date.today().strftime("%Y-%m")
    default_purchase_date = date.today().isoformat() if m == current_month else f"{m}-01"
    last_day = calendar.monthrange(*map(int, m.split("-")))[1]
    month_last_date = f"{m}-{last_day:02d}"
    return render_template("home.html",month=m,month_name=month_name(m),income=income,expense=expense,saving=saving,
        free=income-expense-saving,fixed=fixed,fixed_budget=fixed_budget,fixed_left=fixed_budget-fixed,cats=cats,incomes=incomes,expenses=expenses,savings=savings,goals=goals,
        default_purchase_date=default_purchase_date,month_last_date=month_last_date)

@app.post("/income")
def add_income():
    m=request.form["month"]; c=conn()
    c.execute("INSERT INTO incomes(month,source,amount,note) VALUES(?,?,?,?)",(m,request.form["source"],float(request.form["amount"]),request.form.get("note","")))
    c.commit(); c.close(); return redirect(url_for("home",month=m))

@app.post("/expense")
def add_expense():
    m=request.form["month"]; c=conn()
    purchase_date = request.form.get("purchase_date") or f"{m}-01"
    c.execute("INSERT INTO expenses(month,category,amount,note,purchase_date) VALUES(?,?,?,?,?)",
              (m,request.form["category"],float(request.form["amount"]),request.form.get("note",""),purchase_date))
    c.commit(); c.close(); return redirect(url_for("home",month=m))

@app.post("/expense/edit/<int:item_id>")
def edit_expense(item_id):
    m=request.form["month"]
    c=conn()
    category=request.form["category"]
    # Keep the fixed budget as a single undivided category.
    if category in ("Еда","ЖКХ","Кошка","Бытовое"):
        category="Еда + ЖКХ"
    purchase_date = request.form.get("purchase_date") or f"{m}-01"
    c.execute("""UPDATE expenses SET month=?,category=?,amount=?,note=?,purchase_date=? WHERE id=?""",
              (m,category,float(request.form["amount"]),request.form.get("note",""),purchase_date,item_id))
    c.commit(); c.close()
    return redirect(url_for("home",month=m))

@app.post("/settings/fixed-budget")
def update_fixed_budget():
    amount=float(request.form["fixed_budget"])
    if amount < 0:
        amount = 0
    c=conn()
    c.execute("INSERT INTO settings(key,value) VALUES('fixed_budget',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",(str(amount),))
    c.commit(); c.close()
    return redirect(url_for("home", month=request.form.get("month") or date.today().strftime("%Y-%m")))

@app.post("/saving")
def add_saving():
    m=request.form["month"]; goal=request.form["goal"]; amount=float(request.form["amount"]); c=conn()
    c.execute("INSERT INTO savings(month,goal,amount,note) VALUES(?,?,?,?)",(m,goal,amount,request.form.get("note","")))
    total=c.execute("SELECT COALESCE(SUM(amount),0) x FROM savings WHERE goal=?",(goal,)).fetchone()["x"]
    c.execute("UPDATE goals SET saved=? WHERE name=?",(total,goal)); c.commit(); c.close()
    return redirect(url_for("home",month=m))

@app.post("/vacation")
def vacation():
    m=request.form["month"]; checked=request.form.get("checked")=="1"; c=conn()
    exists=c.execute("SELECT id FROM savings WHERE month=? AND goal='Отпуск' AND note='Автоматическое пополнение'",(m,)).fetchone()
    if checked and not exists:
        c.execute("INSERT INTO savings(month,goal,amount,note) VALUES(?,?,?,?)",(m,"Отпуск",VACATION_AMOUNT,"Автоматическое пополнение"))
    if not checked and exists:
        c.execute("DELETE FROM savings WHERE id=?",(exists["id"],))
    total=c.execute("SELECT COALESCE(SUM(amount),0) x FROM savings WHERE goal='Отпуск'").fetchone()["x"]
    c.execute("UPDATE goals SET saved=? WHERE name='Отпуск'",(total,)); c.commit(); c.close()
    return redirect(url_for("home",month=m))

@app.post("/delete/<table>/<int:item_id>")
def delete_item(table,item_id):
    allowed={"income":"incomes","expense":"expenses","saving":"savings","event":"events","plan":"plans","exercise":"exercise_log","purchase":"purchases","batch":"meal_batches","teaching":"teaching_sessions"}
    t=allowed.get(table)
    if not t: return "bad",400
    c=conn(); c.execute(f"DELETE FROM {t} WHERE id=?",(item_id,))
    if t == "savings":
        c.execute("UPDATE goals SET saved=(SELECT COALESCE(SUM(amount),0) FROM savings WHERE goal=goals.name)")
    c.commit(); c.close()
    ref = urlsplit(request.referrer or "")
    return redirect(ref.path + ("?" + ref.query if ref.query else "") if ref.netloc == request.host and ref.path.startswith("/") and not ref.path.startswith("//") else url_for("home"))

@app.post("/goal")
def save_goal():
    c=conn(); name=request.form["name"]; target=float(request.form["target"]); months=int(request.form["months"])
    start=request.form["start_month"]
    c.execute("UPDATE goals SET target=?,months_total=?,start_month=? WHERE name=?",(target,months,start,name))
    c.commit(); c.close(); return redirect(url_for("home",month=request.form.get("month")))

@app.route("/calendar")
def calendar_page():
    m=request.args.get("month") or date.today().strftime("%Y-%m"); y,mo=map(int,m.split("-"))
    first=datetime(y,mo,1); weeks=calendar.monthcalendar(y,mo)
    c=conn(); events=c.execute("""SELECT events.*,categories.name cat,categories.color FROM events LEFT JOIN categories ON events.category_id=categories.id
                                  WHERE substr(event_date,1,7)=? ORDER BY event_date,start_time""",(m,)).fetchall()
    cats=c.execute("SELECT * FROM categories ORDER BY name").fetchall(); c.close()
    ev={}
    for e in events: ev.setdefault(e["event_date"],[]).append(e)
    return render_template("calendar.html",month=m,month_name=month_name(m),weeks=weeks,y=y,mo=mo,events=ev,cats=cats)

@app.post("/event")
def add_event():
    c=conn(); c.execute("""INSERT INTO events(event_date,start_time,end_time,title,category_id,note) VALUES(?,?,?,?,?,?)""",
        (request.form["event_date"],request.form.get("start_time",""),request.form.get("end_time",""),request.form["title"],
         request.form.get("category_id") or None,request.form.get("note","")))
    c.commit(); c.close(); return redirect(url_for("calendar_page",month=request.form["event_date"][:7]))

@app.post("/category")
def add_category():
    c=conn(); c.execute("INSERT OR IGNORE INTO categories(name,color) VALUES(?,?)",(request.form["name"],request.form["color"])); c.commit(); c.close()
    return redirect(url_for("calendar_page",month=request.form.get("month")))

@app.route("/plans")
def plans():
    c=conn(); rows=c.execute("SELECT * FROM plans ORDER BY CASE status WHEN 'active' THEN 1 WHEN 'planned' THEN 2 ELSE 3 END,due_date").fetchall(); c.close()
    return render_template("plans.html",plans=rows)

@app.post("/plan")
def add_plan():
    c=conn(); c.execute("INSERT INTO plans(title,period,due_date,status,note) VALUES(?,?,?,?,?)",
        (request.form["title"],request.form.get("period","Месяц"),request.form.get("due_date",""),"planned",request.form.get("note",""))); c.commit(); c.close()
    return redirect(url_for("plans"))

@app.post("/plan/status/<int:item_id>")
def plan_status(item_id):
    c=conn(); row=c.execute("SELECT status FROM plans WHERE id=?",(item_id,)).fetchone()
    if not row:
        c.close(); abort(404)
    nxt={"planned":"active","active":"done","done":"planned"}[row["status"]]
    c.execute("UPDATE plans SET status=? WHERE id=?",(nxt,item_id)); c.commit(); c.close(); return redirect(url_for("plans"))

@app.route("/exercise")
def exercise():
    c=conn(); goals=c.execute("SELECT * FROM exercise_goals WHERE active=1 ORDER BY id").fetchall()
    logs=c.execute("""SELECT exercise_log.*,exercise_goals.name,exercise_goals.unit FROM exercise_log JOIN exercise_goals ON exercise_log.goal_id=exercise_goals.id
                      ORDER BY log_date DESC,id DESC LIMIT 50""").fetchall(); c.close()
    return render_template("exercise.html",goals=goals,logs=logs,today=date.today().isoformat())

@app.post("/exercise/goal")
def exercise_goal():
    c=conn(); c.execute("""INSERT OR REPLACE INTO exercise_goals(id,name,target,unit,frequency,color,active)
        VALUES(COALESCE((SELECT id FROM exercise_goals WHERE name=?),NULL),?,?,?,?,?,1)""",
        (request.form["name"],request.form["name"],request.form["target"],request.form["unit"],request.form["frequency"],request.form["color"]))
    c.commit(); c.close(); return redirect(url_for("exercise"))

@app.post("/exercise/log")
def exercise_log():
    c=conn(); c.execute("INSERT INTO exercise_log(log_date,goal_id,value,note) VALUES(?,?,?,?)",
        (request.form["log_date"],int(request.form["goal_id"]),float(request.form["value"]),request.form.get("note",""))); c.commit(); c.close()
    return redirect(url_for("exercise"))

@app.route("/food")
def food():
    c=conn(); purchases=c.execute("SELECT * FROM purchases ORDER BY purchase_date DESC,id DESC").fetchall()
    batches=c.execute("SELECT * FROM meal_batches ORDER BY batch_date DESC,id DESC").fetchall(); c.close()
    return render_template("food.html",purchases=purchases,batches=batches,today=date.today().isoformat())

@app.post("/purchase")
def purchase():
    c=conn(); c.execute("""INSERT INTO purchases(purchase_date,name,quantity,unit,cost,stock,note) VALUES(?,?,?,?,?,?,?)""",
        (request.form["purchase_date"],request.form["name"],float(request.form["quantity"]),request.form["unit"],float(request.form.get("cost") or 0),float(request.form.get("stock") or request.form["quantity"]),request.form.get("note","")))
    c.commit(); c.close(); return redirect(url_for("food"))

@app.post("/batch")
def batch():
    c=conn(); c.execute("""INSERT INTO meal_batches(batch_date,dish,portions,portions_left,cooked_at,notes) VALUES(?,?,?,?,?,?)""",
        (request.form["batch_date"],request.form["dish"],int(request.form["portions"]),int(request.form["portions"]),request.form.get("cooked_at",""),request.form.get("notes","")))
    c.commit(); c.close(); return redirect(url_for("food"))

@app.post("/batch/portion/<int:item_id>")
def portion(item_id):
    c=conn(); c.execute("UPDATE meal_batches SET portions_left=MAX(portions_left-1,0) WHERE id=?",(item_id,)); c.commit(); c.close(); return redirect(url_for("food"))

@app.route("/analytics")
def analytics():
    c=conn()
    months=c.execute("""SELECT month,
        (SELECT COALESCE(SUM(amount),0) FROM incomes i WHERE i.month=x.month) income,
        (SELECT COALESCE(SUM(amount),0) FROM expenses e WHERE e.month=x.month) expense,
        (SELECT COALESCE(SUM(amount),0) FROM savings s WHERE s.month=x.month) saving
        FROM (SELECT DISTINCT month FROM (
            SELECT month FROM incomes UNION SELECT month FROM expenses UNION SELECT month FROM savings
        )) x ORDER BY month DESC LIMIT 12""").fetchall()
    bycat=c.execute("""SELECT category,SUM(amount) total FROM expenses
                       GROUP BY category ORDER BY total DESC""").fetchall()
    c.close()
    return render_template("analytics.html",months=months,bycat=bycat)

@app.route("/quick")
def quick():
    return render_template("quick.html")

@app.route("/templates")
def event_templates():
    c=conn()
    rows=c.execute("""SELECT event_templates.*,categories.name cat,categories.color
                      FROM event_templates LEFT JOIN categories ON event_templates.category_id=categories.id
                      ORDER BY event_templates.name""").fetchall()
    cats=c.execute("SELECT * FROM categories ORDER BY name").fetchall()
    c.close()
    return render_template("templates.html",templates=rows,cats=cats)

@app.post("/template")
def add_template():
    c=conn()
    c.execute("""INSERT OR REPLACE INTO event_templates(name,default_title,default_duration,category_id)
                 VALUES(?,?,?,?)""",(request.form["name"],request.form["default_title"],int(request.form["default_duration"]),
                                      request.form.get("category_id") or None))
    c.commit(); c.close()
    return redirect(url_for("event_templates"))

@app.post("/event/from-template")
def event_from_template():
    c=conn()
    t=c.execute("SELECT * FROM event_templates WHERE id=?",(request.form["template_id"],)).fetchone()
    if not t:
        c.close(); abort(404)
    title=request.form.get("title") or t["default_title"]
    c.execute("""INSERT INTO events(event_date,start_time,end_time,title,category_id,note)
                 VALUES(?,?,?,?,?,?)""",
              (request.form["event_date"],request.form.get("start_time",""),request.form.get("end_time",""),
               title,t["category_id"],request.form.get("note","")))
    c.commit(); c.close()
    return redirect(url_for("calendar_page",month=request.form["event_date"][:7]))

@app.route("/shopping")
def shopping():
    c=conn(); rows=c.execute("SELECT * FROM shopping_list ORDER BY checked,id DESC").fetchall(); c.close()
    return render_template("shopping.html",items=rows)

@app.post("/shopping/add")
def shopping_add():
    c=conn()
    c.execute("INSERT INTO shopping_list(name,quantity,unit,note) VALUES(?,?,?,?)",
              (request.form["name"],float(request.form.get("quantity") or 1),request.form.get("unit","шт"),request.form.get("note","")))
    c.commit(); c.close(); return redirect(url_for("shopping"))

@app.post("/shopping/toggle/<int:item_id>")
def shopping_toggle(item_id):
    c=conn(); c.execute("UPDATE shopping_list SET checked=CASE checked WHEN 0 THEN 1 ELSE 0 END WHERE id=?",(item_id,)); c.commit(); c.close()
    return redirect(url_for("shopping"))


@app.route("/teaching")
def teaching_page():
    c=conn()
    rows=c.execute("""SELECT * FROM teaching_sessions ORDER BY session_date DESC,start_time DESC,id DESC""").fetchall()
    children=c.execute("SELECT * FROM chess_children ORDER BY name").fetchall()
    # Monthly stats by child and overall.
    month=request.args.get("month") or date.today().strftime("%Y-%m")
    stats=c.execute("""SELECT child_name,COUNT(*) sessions,
                       COALESCE(SUM((strftime('%s', '2000-01-01 '||end_time)-strftime('%s', '2000-01-01 '||start_time))/3600.0),0) hours,
                       COALESCE(SUM(cost),0) income
                       FROM teaching_sessions WHERE substr(session_date,1,7)=? AND COALESCE(status,'active')='active'
                       GROUP BY child_name ORDER BY child_name""",(month,)).fetchall()
    total=c.execute("""SELECT COUNT(*) sessions,
                       COALESCE(SUM((strftime('%s','2000-01-01 '||end_time)-strftime('%s','2000-01-01 '||start_time))/3600.0),0) hours,
                       COALESCE(SUM(cost),0) income
                       FROM teaching_sessions WHERE substr(session_date,1,7)=? AND COALESCE(status,'active')='active'""",(month,)).fetchone()
    c.close()
    return render_template("teaching.html",sessions=rows,children=children,stats=stats,total=total,today=date.today().isoformat(),month=month)

@app.post("/teaching")
def teaching():
    c=conn()
    child=request.form["child_name"].strip()
    c.execute("INSERT OR IGNORE INTO chess_children(name) VALUES(?)",(child,))
    c.execute("""INSERT INTO teaching_sessions(session_date,start_time,end_time,child_name,subject,note,cost)
                 VALUES(?,?,?,?,?,?,?)""",
              (request.form["session_date"],request.form["start_time"],request.form["end_time"],
               child,"Шахматы",request.form.get("note",""),float(request.form.get("cost") or 0)))
    c.commit(); c.close()
    return redirect(url_for("teaching_page",month=request.form["session_date"][:7]))

@app.post("/teaching/edit/<int:item_id>")
def teaching_edit(item_id):
    c=conn()
    child=request.form["child_name"].strip()
    c.execute("INSERT OR IGNORE INTO chess_children(name) VALUES(?)",(child,))
    c.execute("""UPDATE teaching_sessions SET session_date=?,start_time=?,end_time=?,child_name=?,subject='Шахматы',note=?,cost=?
                 WHERE id=?""",
              (request.form["session_date"],request.form["start_time"],request.form["end_time"],child,
               request.form.get("note",""),float(request.form.get("cost") or 0),item_id))
    c.commit(); c.close()
    return redirect(url_for("teaching_page",month=request.form["session_date"][:7]))

@app.post("/teaching/child")
def teaching_child():
    c=conn(); c.execute("INSERT OR IGNORE INTO chess_children(name) VALUES(?)",(request.form["name"].strip(),)); c.commit(); c.close()
    return redirect(url_for("teaching_page"))

@app.post("/teaching/child/delete/<int:child_id>")
def teaching_child_delete(child_id):
    c=conn(); child=c.execute("SELECT name FROM chess_children WHERE id=?",(child_id,)).fetchone()
    if child:
        # Keep historical sessions intact; only remove from the selectable child list.
        c.execute("DELETE FROM chess_children WHERE id=?",(child_id,))
    c.commit(); c.close(); return redirect(url_for("teaching_page"))


@app.route("/edit/expense/<int:item_id>", methods=["GET", "POST"])
def edit_expense_legacy(item_id):
    c = conn()
    row = c.execute("SELECT * FROM expenses WHERE id=?", (item_id,)).fetchone()
    if not row:
        c.close()
        return redirect(url_for("home"))
    if request.method == "POST":
        category = request.form.get("category", row["category"])
        if category in ("Еда","ЖКХ","Кошка","Бытовое"):
            category = "Еда + ЖКХ"
        amount = float(request.form.get("amount") or row["amount"])
        note = request.form.get("note", "").strip()
        purchase_date = request.form.get("purchase_date") or row["purchase_date"]
        c.execute("UPDATE expenses SET category=?, amount=?, note=?, purchase_date=? WHERE id=?",
                  (category, amount, note, purchase_date, item_id))
        c.commit()
        month = request.form.get("month") or row["month"]
        c.close()
        return redirect(url_for("home", month=month))
    month = row["month"]
    c.close()
    return redirect(url_for("home", month=month))


# ---------------------- 🤖 Умный помощник ----------------------
#
# Помощник построен как двухступенчатый conversational engine:
# 1) нормализация текста и извлечение сущностей;
# 2) определение намерения + безопасное выполнение действия.
# Это позволяет принимать разные естественные формулировки, а не набор
# жёстко заданных фраз. При неоднозначности помощник задаёт вопрос,
# вместо того чтобы угадывать и портить данные.

from datetime import timedelta

ASSISTANT_GREETING_RE = re.compile(
    r"^\s*(?:(?:привет|здравствуйте|здрасьте|добрый\s+(?:день|вечер|утро)|салют|хай|hello|hi)\s*[,!?.:-]*\s*)+",
    re.I,
)

WEEKDAYS = {
    "понедельник": 0, "понедельникa": 0,
    "вторник": 1, "вторника": 1,
    "среда": 2, "среду": 2, "среде": 2,
    "четверг": 3, "четверга": 3,
    "пятница": 4, "пятницу": 4, "пятнице": 4,
    "суббота": 5, "субботу": 5,
    "воскресенье": 6, "воскресенье": 6,
}

EXPENSE_CATEGORY_RULES = [
    ("Одежда", ["носк", "футбол", "футболк", "брюк", "джинс", "плать", "юбк", "куртк", "пиджак", "обув", "ботин", "кроссов", "бель", "одежд", "шапк", "перчат"]),
    ("Автошкола", ["автошкол", "вожден", "инструктор", "экзамен гаи", "пдд"]),
    ("Электроэпиляция", ["электроэпиляц", "эпиляц"]),
    ("Здоровье", ["аптек", "лекарств", "таблет", "врач", "анализ", "стоматолог", "здоров"]),
    ("Университет", ["университет", "учеб", "учёб", "книг", "учебник", "пара", "экзамен", "зачёт", "зачет"]),
    ("Развлечения", ["кино", "комп", "игр", "концерт", "театр", "развлеч"]),
    ("Техника", ["ноутбук", "телефон", "мыш", "клавиатур", "наушник", "зарядк", "техник", "монитор"]),
    ("Дом", ["бытов", "хими", "посуд", "полотен", "бумаг", "туалет", "уборк"]),
    ("Подарки", ["подарок", "подарк"]),
    ("Путешествия", ["билет", "отел", "гостиниц", "путешеств", "вокзал", "самолёт", "самолет"]),
    ("Подписки", ["подписк", "spotify", "netflix", "ivi", "кинопоиск"]),
    ("Транспорт", ["такси", "метро", "автобус", "троллейбус", "маршрутк", "проезд"]),
    ("Еда + ЖКХ", ["продукт", "молок", "хлеб", "мяс", "куриц", "рис", "сыр", "кофе", "еда", "кафе", "ресторан", "доставк", "жкх", "коммунал", "квартплат", "аренд"]),
    ("Ozon / маркетплейсы", ["ozon", "озон", "wildberries", "вайлдберриз", "маркетплейс"]),
]


def _assistant_normalize(text):
    """Нормализует пробелы/кавычки/дефисы, сохраняя исходный смысл."""
    t = (text or "").strip().replace("ё", "е").replace("Ё", "Е")
    t = t.replace("–", "-").replace("—", "-").replace("−", "-")
    t = re.sub(r"\s+", " ", t)
    return t


def _assistant_without_greeting(text):
    """Убирает только вводные приветствия в начале комментария."""
    t = _assistant_normalize(text)
    t = ASSISTANT_GREETING_RE.sub("", t).strip(" ,.!?:;-\n")
    return t or _assistant_normalize(text)


def _assistant_date(text):
    """Понимает относительные даты, дни недели и явные даты."""
    today = date.today()
    t = _assistant_normalize(text).lower()

    if "послезавтра" in t:
        return (today + timedelta(days=2)).isoformat()
    if "завтра" in t:
        return (today + timedelta(days=1)).isoformat()
    if "сегодня" in t or "сейчас" in t:
        return today.isoformat()

    # "в понедельник", "на пятницу" — ближайший такой день.
    for name, wd in WEEKDAYS.items():
        if re.search(rf"\b(?:в|на|к)\s+{re.escape(name)}\b", t):
            delta = (wd - today.weekday()) % 7
            if delta == 0 and "следующ" in t:
                delta = 7
            return (today + timedelta(days=delta)).isoformat()

    # 30.08.2026 / 2026-08-30 / 30-08-2026
    for pat in [r"\b(20\d{2})[-./](\d{1,2})[-./](\d{1,2})\b",
                r"\b(\d{1,2})[-./](\d{1,2})[-./](20\d{2})\b"]:
        m = re.search(pat, t)
        if m:
            try:
                if len(m.group(1)) == 4:
                    y, mo, d = map(int, m.groups())
                else:
                    d, mo, y = map(int, m.groups())
                return date(y, mo, d).isoformat()
            except ValueError:
                return None

    # "30 августа" / "30 авг". Если год не указан — ближайшая дата.
    months = {
        "январ": 1, "феврал": 2, "март": 3, "апрел": 4, "мая": 5, "май": 5,
        "июн": 6, "июл": 7, "август": 8, "сентябр": 9, "октябр": 10,
        "ноябр": 11, "декабр": 12,
    }
    m = re.search(r"\b(\d{1,2})\s+([а-я]+)(?:\s+(20\d{2}))?\b", t)
    if m:
        d, word, y = int(m.group(1)), m.group(2), m.group(3)
        mo = next((v for k, v in months.items() if word.startswith(k)), None)
        if mo:
            y = int(y) if y else today.year
            try:
                candidate = date(y, mo, d)
                if not m.group(3) and candidate < today:
                    candidate = date(y + 1, mo, d)
                return candidate.isoformat()
            except ValueError:
                return None

    return today.isoformat()


def _assistant_has_explicit_date(text):
    t = _assistant_normalize(text).lower()
    return any(x in t for x in ["сегодня", "завтра", "послезавтра"]) or bool(re.search(r"\b(?:в|на)\s+(?:понедельник|вторник|сред|четверг|пятниц|суббот|воскресен)", t)) or bool(re.search(r"\b\d{1,2}[-./]\d{1,2}(?:[-./]20\d{2})?\b", t))


def _assistant_amount(text):
    t = _assistant_normalize(text).lower()
    patterns = [
        r"(?:за|на|стоимость(?:ю|ю)?|ценой|цена)\s*(\d[\d\s]*(?:[.,]\d+)?)\s*(?:₽|руб(?:лей|ля|ль)?|р\.?)(?:\b|$)",
        r"(\d[\d\s]*(?:[.,]\d+)?)\s*(?:₽|руб(?:лей|ля|ль)?|р\.?)\b",
    ]
    for pat in patterns:
        m = re.search(pat, t)
        if m:
            try:
                return float(m.group(1).replace(" ", "").replace(",", "."))
            except ValueError:
                pass
    return None


def _assistant_category(text):
    t = _assistant_normalize(text).lower()
    # Сначала точные семантические категории. Ozon сам по себе не делает
    # покупку "маркетплейсной": если в тексте есть носки/еда и Ozon,
    # важнее предмет покупки.
    scores = []
    for category, words in EXPENSE_CATEGORY_RULES:
        score = sum(1 for w in words if w in t)
        if score:
            scores.append((score, category))
    if scores:
        scores.sort(reverse=True)
        return scores[0][1]
    return None


def _assistant_time(text):
    t = _assistant_normalize(text).lower()
    if re.search(r"\bполдень\b", t):
        return "12:00"
    if re.search(r"\bполночь\b", t):
        return "00:00"
    patterns = [
        r"\b(?:в|на|к|около|примерно)\s*(\d{1,2})(?:\s*[:.-]\s*(\d{2}))\b",
        r"\b(\d{1,2})\s*[:.-]\s*(\d{2})\b",
        r"\b(?:в|на|к|около|примерно)\s*(\d{1,2})\s*(?:час(?:а|ов)?|ч)\b",
    ]
    for pat in patterns:
        m = re.search(pat, t)
        if m:
            h = int(m.group(1)); minute = int(m.group(2) or 0)
            if 0 <= h <= 23 and 0 <= minute <= 59:
                return f"{h:02d}:{minute:02d}"
    return None


def _assistant_duration(text, default=60):
    t = _assistant_normalize(text).lower()
    m = re.search(r"(?:на|длительностью|длится)\s*(\d{1,3})\s*(?:мин|минут(?:у|ы)?|ч(?:ас|аса|асов)?)", t)
    if m:
        n = int(m.group(1))
        if "ч" in m.group(0) and "мин" not in m.group(0):
            n *= 60
        return max(15, n)
    return default


def _overlap(start1, end1, start2, end2):
    if not start1 or not end1 or not start2 or not end2:
        return False
    return max(start1, start2) < min(end1, end2)


def _add_minutes(hhmm, minutes):
    h, m = map(int, hhmm.split(":"))
    total = h * 60 + m + minutes
    return f"{(total // 60) % 24:02d}:{total % 60:02d}"


def _find_child(c, token):
    """Case-insensitive + tolerant to Russian падежи: Алекс/Алексом."""
    token = _assistant_normalize(token).lower()
    token = re.sub(r"[^a-zа-я0-9-]", "", token)
    candidates = c.execute("SELECT * FROM chess_children ORDER BY name").fetchall()

    def forms(s):
        s = s.lower().replace("ё", "е")
        variants = {s}
        for suf in ("ем", "ом", "ой", "ей", "ью", "ю", "у", "а", "я", "ы", "и", "е"):
            if len(s) > len(suf) + 2 and s.endswith(suf):
                variants.add(s[:-len(suf)])
        return variants

    target_forms = forms(token)
    best = None
    best_score = 0
    for child in candidates:
        name = child["name"].lower().replace("ё", "е")
        child_forms = forms(name)
        score = 0
        if token == name:
            score = 100
        elif target_forms & child_forms:
            score = 90
        elif any(a.startswith(b) or b.startswith(a) for a in target_forms for b in child_forms if len(a) >= 3 and len(b) >= 3):
            score = 70
        if score > best_score:
            best_score, best = score, child
    return best


def _assistant_extract_person(text):
    # После "с" или "у" берём имя до следующего служебного слова.
    t = _assistant_normalize(text)
    m = re.search(r"\b(?:с|у)\s+([А-ЯЁа-яёA-Za-z-]+)", t)
    return m.group(1) if m else None


def _assistant_event_title(text, child=None):
    t = _assistant_without_greeting(text)
    if child:
        return f"Занятие с {child}"
    if re.search(r"\bзанят", t.lower()):
        return "Занятие"
    if re.search(r"\bвстреч", t.lower()):
        return "Встреча"
    if re.search(r"\bврач|доктор", t.lower()):
        return "Врач"
    if re.search(r"\bпокуп|купить|магазин", t.lower()):
        return "Покупка"
    return "Задача"


def _assistant_event_intent(text):
    t = _assistant_normalize(text).lower()
    words = ["занятие", "встреча", "встречусь", "созвон", "звонок", "прием", "приём", "врач", "урок", "пара"]
    has_event_word = any(w in t for w in words)
    has_date = _assistant_has_explicit_date(t)
    has_time = _assistant_time(t) is not None
    return has_event_word and (has_date or has_time)


def _assistant_move_intent(text):
    t = _assistant_normalize(text).lower()
    return any(w in t for w in ["перенес", "перенести", "переношу", "сдвин", "передвин", "перестав"])


def _assistant_expense_intent(text):
    t = _assistant_normalize(text).lower()
    amount = _assistant_amount(t)
    if amount is None:
        return False
    return any(w in t for w in ["купил", "купила", "купили", "потрат", "покуп", "оплат", "заплат", "за "])


def _assistant_conflicts(c, event_date, start_time, end_time, exclude_event_id=None, exclude_teaching_id=None):
    conflicts = []
    events = c.execute("""SELECT * FROM events
                          WHERE event_date=? AND COALESCE(status,'active')='active'""", (event_date,)).fetchall()
    for e in events:
        if exclude_event_id and e["id"] == exclude_event_id:
            continue
        if _overlap(start_time, end_time, e["start_time"], e["end_time"]):
            conflicts.append({"type":"event", "id":e["id"], "title":e["title"], "start":e["start_time"], "end":e["end_time"]})

    sessions = c.execute("""SELECT * FROM teaching_sessions
                            WHERE session_date=? AND status='active'""", (event_date,)).fetchall()
    for s in sessions:
        if exclude_teaching_id and s["id"] == exclude_teaching_id:
            continue
        if _overlap(start_time, end_time, s["start_time"], s["end_time"]):
            conflicts.append({"type":"teaching", "id":s["id"], "title":f"Занятие с {s['child_name']}", "start":s["start_time"], "end":s["end_time"]})
    return conflicts


def _assistant_format_conflicts(conflicts):
    return "; ".join(f"«{x['title']}» {x['start']}–{x['end']}" for x in conflicts)


def _assistant_find_teaching(c, child_token, source_date=None):
    child = _find_child(c, child_token) if child_token else None
    if not child:
        return None, None
    name = child["name"]
    if source_date:
        row = c.execute("""SELECT * FROM teaching_sessions
                           WHERE child_name=? AND session_date=? AND status='active'
                           ORDER BY start_time LIMIT 1""", (name, source_date)).fetchone()
        if row:
            return child, row
    row = c.execute("""SELECT * FROM teaching_sessions
                      WHERE child_name=? AND status='active'
                      ORDER BY session_date,start_time LIMIT 1""", (name,)).fetchone()
    return child, row


def _assistant_move_teaching(text):
    if not _assistant_move_intent(text):
        return None
    child_token = _assistant_extract_person(text)
    new_time = _assistant_time(text)
    if not child_token or not new_time:
        return "Чтобы перенести занятие, мне нужны имя и новое время. Например: «перенеси занятие с Алексом на завтра на 13:00»."

    new_date = _assistant_date(text)
    c = conn()
    child, row = _assistant_find_teaching(c, child_token, date.today().isoformat())
    if not child:
        c.close()
        return f"Я не нашла ребёнка «{child_token}» в журнале занятий. Если добавишь его в журнал, я смогу работать с ним дальше."
    if not row:
        c.close()
        return f"Я не нашла активное занятие с {child['name']}. Если ты хочешь создать новое, напиши: «занятие с {child['name']} {new_date} в {new_time}»."

    duration = 60
    try:
        sh, sm = map(int, row["start_time"].split(":")); eh, em = map(int, row["end_time"].split(":"))
        duration = max((eh * 60 + em) - (sh * 60 + sm), 30)
    except Exception:
        pass
    new_end = _add_minutes(new_time, duration)
    conflicts = _assistant_conflicts(c, new_date, new_time, new_end, exclude_teaching_id=row["id"])
    if conflicts:
        action = {"type":"move_teaching", "session_id":row["id"], "child":child["name"], "new_date":new_date, "new_time":new_time, "new_end":new_end}
        cur = c.execute("INSERT INTO assistant_pending(action_json,prompt,created_at) VALUES(?,?,?)",
                        (json.dumps(action, ensure_ascii=False), f"Перенести занятие с {child['name']} на {new_date} {new_time}", datetime.now().isoformat()))
        pid = cur.lastrowid
        msg = f"На {new_date} в {new_time} уже занято: {_assistant_format_conflicts(conflicts)}. Что будем сдвигать?"
        c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant", msg, datetime.now().isoformat()))
        c.commit(); c.close()
        return {"text":msg, "pending_id":pid}

    c.execute("UPDATE teaching_sessions SET status='перенесено',note=TRIM(COALESCE(note,'')||' Перенесено помощником.') WHERE id=?", (row["id"],))
    c.execute("""INSERT INTO teaching_sessions(session_date,start_time,end_time,child_name,subject,note,cost,status)
                 VALUES(?,?,?,?,?,?,?,?)""",
              (new_date,new_time,new_end,row["child_name"],row["subject"] or "Шахматы",
               f"Перенесено с {row['session_date']} {row['start_time']}",row["cost"],"active"))
    # Если существует соответствующее событие календаря — переносим и его.
    ev = c.execute("""SELECT * FROM events WHERE event_date=? AND lower(title) LIKE ?
                     AND COALESCE(status,'active')='active' ORDER BY start_time LIMIT 1""",
                   (row["session_date"], f"%{row['child_name'].lower()}%")).fetchone()
    if ev:
        c.execute("UPDATE events SET status='перенесено',note=TRIM(COALESCE(note,'')||' Перенесено помощником.') WHERE id=?", (ev["id"],))
        c.execute("""INSERT INTO events(event_date,start_time,end_time,title,category_id,note,status)
                     VALUES(?,?,?,?,?,?,?)""",
                  (new_date,new_time,new_end,ev["title"],ev["category_id"],
                   f"Перенесено с {row['session_date']} {row['start_time']}","active"))
    msg = f"Готово. Занятие с {child['name']} перенесено на {new_date} в {new_time}. Старую запись оставила в истории как перенесённую."
    c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",msg,datetime.now().isoformat()))
    c.commit(); c.close()
    return msg


def _assistant_add_event(text):
    if not _assistant_event_intent(text) or _assistant_move_intent(text):
        return None
    event_date = _assistant_date(text)
    start = _assistant_time(text)
    if not start:
        return "На какую дату и время поставить занятие? Например: «занятие с Алексом завтра в 15:00»."
    duration = _assistant_duration(text, 60)
    end = _add_minutes(start, duration)
    child_token = _assistant_extract_person(text)
    c = conn()
    child = _find_child(c, child_token) if child_token else None
    child_name = child["name"] if child else child_token
    title = _assistant_event_title(text, child_name)
    conflicts = _assistant_conflicts(c, event_date, start, end)
    if conflicts:
        msg = f"На {event_date} в {start}–{end} уже занято: {_assistant_format_conflicts(conflicts)}. Что будем сдвигать?"
        # Сохраняем ожидаемое действие, чтобы следующий ответ мог его продолжить.
        action = {"type":"create_event", "event_date":event_date, "start_time":start, "end_time":end,
                  "title":title, "child_name":child_name}
        cur = c.execute("INSERT INTO assistant_pending(action_json,prompt,created_at) VALUES(?,?,?)",
                        (json.dumps(action,ensure_ascii=False), f"Создать «{title}» {event_date} {start}", datetime.now().isoformat()))
        pid=cur.lastrowid
        c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",msg,datetime.now().isoformat()))
        c.commit(); c.close()
        return {"text":msg,"pending_id":pid}

    c.execute("""INSERT INTO events(event_date,start_time,end_time,title,note,status)
                 VALUES(?,?,?,?,?,?)""", (event_date,start,end,title,_assistant_without_greeting(text),"active"))
    # Если это занятие с ребёнком — синхронизируем с журналом занятий.
    if child_name and re.search(r"\bзанят(?:ие|ия|ием|ию)\b", _assistant_normalize(text).lower()):
        c.execute("INSERT OR IGNORE INTO chess_children(name) VALUES(?)", (child_name,))
        c.execute("""INSERT INTO teaching_sessions(session_date,start_time,end_time,child_name,subject,note,cost,status)
                     VALUES(?,?,?,?,?,?,?,?)""", (event_date,start,end,child_name,"Шахматы",_assistant_without_greeting(text),0,"active"))
    msg = f"Записала: {title} — {event_date} в {start}."
    c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",msg,datetime.now().isoformat()))
    c.commit(); c.close()
    return msg


def _assistant_add_expense(text):
    if not _assistant_expense_intent(text):
        return None
    amount = _assistant_amount(text)
    if amount is None or not math.isfinite(amount) or amount <= 0 or amount > 1e9:
        return None
    category = _assistant_category(text)
    # Если предмет не распознан, не придумываем категорию: просим уточнить.
    if not category:
        return "Я поняла сумму, но не смогла уверенно определить категорию. Это еда + ЖКХ, одежда, дом, транспорт или что-то другое?"
    purchase_date = _assistant_date(text)
    month = purchase_date[:7]
    note = _assistant_without_greeting(text)
    c = conn()
    c.execute("INSERT INTO expenses(month,category,amount,note,purchase_date) VALUES(?,?,?,?,?)",
              (month,category,amount,note,purchase_date))
    msg = f"Записала расход {amount:g} ₽ → {category}. Дата покупки: {purchase_date}."
    c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",msg,datetime.now().isoformat()))
    c.commit(); c.close()
    return msg


def _assistant_confirm_pending(c, pending_id):
    p = c.execute("SELECT * FROM assistant_pending WHERE id=?", (pending_id,)).fetchone()
    if not p:
        return "У меня нет ожидающего действия."
    action = json.loads(p["action_json"])
    if action.get("type") == "move_teaching":
        row = c.execute("SELECT * FROM teaching_sessions WHERE id=?", (action["session_id"],)).fetchone()
        if not row:
            c.execute("DELETE FROM assistant_pending WHERE id=?", (pending_id,))
            return "Исходное занятие уже не найдено, поэтому я ничего не меняла."
        conflicts = _assistant_conflicts(c, action["new_date"], action["new_time"], action["new_end"], exclude_teaching_id=row["id"])
        if conflicts:
            return f"Время всё ещё занято: {_assistant_format_conflicts(conflicts)}. Я не стала перезаписывать чужую запись."
        c.execute("UPDATE teaching_sessions SET status='перенесено',note=TRIM(COALESCE(note,'')||' Перенесено помощником.') WHERE id=?", (row["id"],))
        c.execute("""INSERT INTO teaching_sessions(session_date,start_time,end_time,child_name,subject,note,cost,status)
                     VALUES(?,?,?,?,?,?,?,?)""", (action["new_date"],action["new_time"],action["new_end"],row["child_name"],row["subject"] or "Шахматы",
                                                   f"Перенесено с {row['session_date']} {row['start_time']}",row["cost"],"active"))
        ev = c.execute("""SELECT * FROM events WHERE event_date=? AND lower(title) LIKE ? AND COALESCE(status,'active')='active'
                         ORDER BY start_time LIMIT 1""", (row["session_date"], f"%{row['child_name'].lower()}%")).fetchone()
        if ev:
            c.execute("UPDATE events SET status='перенесено',note=TRIM(COALESCE(note,'')||' Перенесено помощником.') WHERE id=?", (ev["id"],))
            c.execute("""INSERT INTO events(event_date,start_time,end_time,title,category_id,note,status)
                         VALUES(?,?,?,?,?,?,?)""", (action["new_date"],action["new_time"],action["new_end"],ev["title"],ev["category_id"],
                                                      f"Перенесено с {row['session_date']} {row['start_time']}","active"))
        c.execute("DELETE FROM assistant_pending WHERE id=?", (pending_id,))
        return f"Готово. Занятие с {row['child_name']} перенесено на {action['new_date']} в {action['new_time']}."

    if action.get("type") == "create_event":
        conflicts = _assistant_conflicts(c, action["event_date"], action["start_time"], action["end_time"])
        if conflicts:
            return f"Время всё ещё занято: {_assistant_format_conflicts(conflicts)}. Я ничего не перезаписывала."
        c.execute("""INSERT INTO events(event_date,start_time,end_time,title,note,status)
                     VALUES(?,?,?,?,?,?)""", (action["event_date"],action["start_time"],action["end_time"],action["title"],"Добавлено помощником","active"))
        c.execute("DELETE FROM assistant_pending WHERE id=?", (pending_id,))
        return f"Готово. Создала «{action['title']}» на {action['new_date'] if 'new_date' in action else action['event_date']} в {action['start_time']}."
    return "Я не знаю, как безопасно завершить это действие."


@app.route("/assistant", methods=["GET", "POST"])
def assistant_page():
    result = None
    if request.method == "POST":
        text = request.form.get("message", "").strip()
        if text:
            c = conn()
            c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)",
                      ("user", text, datetime.now().isoformat()))
            c.commit(); c.close()

            # Контекст подтверждения: "да", "нет", "сдвигай".
            c = conn()
            pending = c.execute("SELECT * FROM assistant_pending ORDER BY id DESC LIMIT 1").fetchone()
            low = _assistant_normalize(text).lower()
            if pending and low in {"да", "давай", "сдвигай", "переноси", "ок", "хорошо", "конечно"}:
                result = _assistant_confirm_pending(c, pending["id"])
                c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",result,datetime.now().isoformat()))
                c.commit(); c.close()
            elif pending and low in {"нет", "не надо", "отмена", "отмени", "не хочу"}:
                c.execute("DELETE FROM assistant_pending WHERE id=?", (pending["id"],))
                result = "Хорошо, ничего не меняю."
                c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",result,datetime.now().isoformat()))
                c.commit(); c.close()
            else:
                c.close()
                # Порядок важен: перенос → новое событие → расход.
                result = _assistant_move_teaching(text)
                if result is None:
                    result = _assistant_add_event(text)
                if result is None:
                    result = _assistant_add_expense(text)
                if result is None:
                    result = ("Я не хочу угадывать и записывать не то. Скажи действие своими словами — например: "
                              "«завтра занятие с Алексом в 15:00», «купила носки за 345 рублей» "
                              "или «перенеси занятие с Алексом на завтра в 13:00».")
                    c = conn()
                    c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",result,datetime.now().isoformat()))
                    c.commit(); c.close()

    c = conn()
    messages = c.execute("SELECT * FROM assistant_messages ORDER BY id DESC LIMIT 40").fetchall()
    pending = c.execute("SELECT * FROM assistant_pending ORDER BY id DESC LIMIT 1").fetchone()
    c.close()
    return render_template("assistant.html", messages=list(reversed(messages)), result=result, pending=pending)


@app.post("/assistant/confirm/<int:pending_id>")
def assistant_confirm(pending_id):
    c = conn()
    result = _assistant_confirm_pending(c, pending_id)
    c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",result,datetime.now().isoformat()))
    c.commit(); c.close()
    return redirect(url_for("assistant_page"))


@app.post("/assistant/cancel/<int:pending_id>")
def assistant_cancel(pending_id):
    c = conn()
    c.execute("DELETE FROM assistant_pending WHERE id=?", (pending_id,))
    msg = "Хорошо, ничего не меняю."
    c.execute("INSERT INTO assistant_messages(role,content,created_at) VALUES(?,?,?)", ("assistant",msg,datetime.now().isoformat()))
    c.commit(); c.close()
    return redirect(url_for("assistant_page"))


if __name__=="__main__":
    init_db()
    app.run(host="127.0.0.1", debug=False)
