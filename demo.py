"""Create a separate sample database. Refuses to overwrite existing files."""
from pathlib import Path
from datetime import date
import app

if __name__ == "__main__":
    app.DB = Path(__file__).parent / "demo.db"
    if app.DB.exists():
        raise SystemExit("demo.db already exists. Move it before generating a new demo.")
    app.init_db()
    month = date.today().strftime("%Y-%m")
    with app.conn() as c:
        c.executemany("INSERT INTO incomes(month,source,amount) VALUES(?,?,?)",
                      [(month,"Демонстрационная зарплата",65000),(month,"Подработка (пример)",12000)])
        c.executemany("INSERT INTO expenses(month,category,amount,note,purchase_date) VALUES(?,?,?,?,?)",
                      [(month,"Еда + ЖКХ",9200,"Пример расходов",month+"-03"),
                       (month,"Транспорт",1800,"Проезд",month+"-05"),
                       (month,"Обучение",4500,"Учебные материалы",month+"-08"),
                       (month,"Развлечения",1500,"Кино",month+"-10")])
        c.execute("INSERT INTO savings(month,goal,amount) VALUES(?,?,?)",(month,"Резерв",15000))
        c.execute("UPDATE goals SET saved=15000 WHERE name='Резерв'")
        c.execute("INSERT INTO plans(title,period,due_date,status) VALUES(?,?,?,?)",("Подготовить портфолио","Месяц",month+"-25","active"))
        c.execute("INSERT INTO events(event_date,start_time,end_time,title) VALUES(?,?,?,?)",(month+"-18","10:00","11:30","Учебный проект"))
        c.execute("INSERT INTO shopping_list(name,quantity,unit) VALUES(?,?,?)",("Молоко",1,"л"))
        c.execute("INSERT INTO teaching_sessions(session_date,start_time,end_time,child_name,subject,cost) VALUES(?,?,?,?,?,?)",(month+"-10","14:00","15:00","Ученик А","Шахматы",1000))
    print("Created demo.db with fictional data.")
