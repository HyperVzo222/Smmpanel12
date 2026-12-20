import os, sqlite3, logging, secrets
from datetime import datetime, timezone
from functools import wraps
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv
from flask import Flask, render_template, request, redirect, url_for, flash, session, g
from flask_wtf import CSRFProtect
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from werkzeug.security import generate_password_hash, check_password_hash

load_dotenv()
app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE","0") == "1",
    MAX_CONTENT_LENGTH=1_000_000,
)
CSRFProtect(app)
limiter = Limiter(get_remote_address, app=app, default_limits=["300 per hour"])
DB_PATH = os.getenv("DATABASE_PATH", "instance/smm_panel.sqlite")
os.makedirs(os.path.dirname(DB_PATH) or ".", exist_ok=True)
logging.basicConfig(filename="smm_panel.log", level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(message)s")
log=logging.getLogger("smm")

def db():
    if "db" not in g:
        g.db=sqlite3.connect(DB_PATH)
        g.db.row_factory=sqlite3.Row
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db

@app.teardown_appcontext
def close_db(exc):
    con=g.pop("db",None)
    if con: con.close()

def init_db():
    con=sqlite3.connect(DB_PATH)
    con.execute("PRAGMA foreign_keys=ON")
    con.executescript("""
    CREATE TABLE IF NOT EXISTS users(
      id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
      password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user',
      balance_cents INTEGER NOT NULL DEFAULT 0 CHECK(balance_cents>=0),
      created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS services(
      id INTEGER PRIMARY KEY, name TEXT NOT NULL, category TEXT NOT NULL,
      description TEXT NOT NULL DEFAULT '', price_per_1000_cents INTEGER NOT NULL CHECK(price_per_1000_cents>=0),
      min_qty INTEGER NOT NULL DEFAULT 10, max_qty INTEGER NOT NULL DEFAULT 100000,
      provider_service_id TEXT, active INTEGER NOT NULL DEFAULT 1);
    CREATE TABLE IF NOT EXISTS orders(
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
      service_id INTEGER NOT NULL REFERENCES services(id), link TEXT NOT NULL,
      quantity INTEGER NOT NULL, charge_cents INTEGER NOT NULL,
      provider_order_id TEXT, status TEXT NOT NULL DEFAULT 'Pending',
      created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS deposits(
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
      amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
      note TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'Pending',
      created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS ledger(
      id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
      amount_cents INTEGER NOT NULL, kind TEXT NOT NULL, reference TEXT NOT NULL,
      created_at TEXT NOT NULL);
    """)
    admin=os.getenv("ADMIN_USERNAME","admin")
    pw=os.getenv("ADMIN_PASSWORD","")
    if pw and not con.execute("SELECT id FROM users WHERE username=?",(admin,)).fetchone():
        con.execute("INSERT INTO users(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                    (admin,generate_password_hash(pw), "admin", now()))
    if not con.execute("SELECT id FROM services LIMIT 1").fetchone():
        con.executemany("""INSERT INTO services(name,category,description,price_per_1000_cents,min_qty,max_qty,provider_service_id)
          VALUES(?,?,?,?,?,?,?)""",[
          ("Instagram takipçi (demo)","Instagram","Demo servis; gerçek sağlayıcı bağlı değil.",150,10,10000,""),
          ("YouTube görüntülenme (demo)","YouTube","Demo servis; gerçek sağlayıcı bağlı değil.",250,100,50000,""),
          ("TikTok beğeni (demo)","TikTok","Demo servis; gerçek sağlayıcı bağlı değil.",120,10,20000,"")])
    con.commit(); con.close()

def now(): return datetime.now(timezone.utc).isoformat(timespec="seconds")
def money(cents): return f"₺{cents/100:.2f}"
app.jinja_env.globals["money"]=money

def current_user():
    uid=session.get("uid")
    return db().execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone() if uid else None
@app.context_processor
def inject_user(): return {"me":current_user()}

def login_required(fn):
    @wraps(fn)
    def wrapper(*a,**kw):
        if not current_user():
            flash("Devam etmek için giriş yapmalısın.","warning"); return redirect(url_for("login"))
        return fn(*a,**kw)
    return wrapper
def admin_required(fn):
    @wraps(fn)
    def wrapper(*a,**kw):
        u=current_user()
        if not u or u["role"]!="admin": return ("Yetkisiz erişim",403)
        return fn(*a,**kw)
    return wrapper

class Provider:
    """Generic SMM panel API adapter. Standard actions: services, add, status."""
    def __init__(self):
        self.base=os.getenv("PROVIDER_API_URL","").strip()
        self.key=os.getenv("PROVIDER_API_KEY","").strip()
    @property
    def demo(self): return not (self.base and self.key)
    def call(self, data):
        if self.demo: return {"demo":True}
        parsed=urlparse(self.base)
        if parsed.scheme!="https" or not parsed.netloc:
            raise ValueError("Sağlayıcı API adresi HTTPS olmalı.")
        payload={"key":self.key,**data}
        r=requests.post(self.base,data=payload,timeout=20)
        r.raise_for_status()
        result=r.json()
        if isinstance(result,dict) and result.get("error"): raise ValueError(str(result["error"]))
        return result
    def services(self): return self.call({"action":"services"})
    def add(self, service_id, link, quantity):
        return self.call({"action":"add","service":service_id,"link":link,"quantity":quantity})
    def status(self, order_id): return self.call({"action":"status","order":order_id})
provider=Provider()

@app.route("/")
def index():
    services=db().execute("SELECT * FROM services WHERE active=1 ORDER BY category,name").fetchall()
    return render_template("index.html",services=services,demo=provider.demo)

@app.route("/register",methods=["GET","POST"])
@limiter.limit("5 per minute", methods=["POST"])
def register():
    if request.method=="POST":
        username=request.form.get("username","").strip()
        password=request.form.get("password","")
        if len(username)<3 or len(username)>32 or not username.replace("_","").isalnum():
            flash("Kullanıcı adı 3-32 karakter olmalı; harf, rakam ve _ kullan.","danger")
        elif len(password)<10:
            flash("Şifre en az 10 karakter olmalı.","danger")
        else:
            try:
                cur=db().execute("INSERT INTO users(username,password_hash,created_at) VALUES(?,?,?)",
                    (username,generate_password_hash(password),now()))
                db().commit(); session.clear(); session["uid"]=cur.lastrowid
                flash("Hesabın oluşturuldu.","success"); return redirect(url_for("dashboard"))
            except sqlite3.IntegrityError: flash("Bu kullanıcı adı kullanımda.","danger")
    return render_template("auth.html",mode="register")

@app.route("/login",methods=["GET","POST"])
@limiter.limit("8 per minute",methods=["POST"])
def login():
    if request.method=="POST":
        u=db().execute("SELECT * FROM users WHERE username=?",(request.form.get("username","").strip(),)).fetchone()
        if u and check_password_hash(u["password_hash"],request.form.get("password","")):
            session.clear(); session["uid"]=u["id"]
            return redirect(url_for("admin") if u["role"]=="admin" else url_for("dashboard"))
        flash("Kullanıcı adı veya şifre hatalı.","danger")
    return render_template("auth.html",mode="login")

@app.post("/logout")
@login_required
def logout():
    session.clear(); flash("Oturum kapatıldı.","success"); return redirect(url_for("index"))

@app.route("/dashboard")
@login_required
def dashboard():
    u=current_user()
    orders=db().execute("""SELECT o.*,s.name service_name FROM orders o JOIN services s ON s.id=o.service_id
      WHERE o.user_id=? ORDER BY o.id DESC LIMIT 10""",(u["id"],)).fetchall()
    deposits=db().execute("SELECT * FROM deposits WHERE user_id=? ORDER BY id DESC LIMIT 5",(u["id"],)).fetchall()
    return render_template("dashboard.html",orders=orders,deposits=deposits)

@app.route("/order",methods=["GET","POST"])
@login_required
def order():
    services=db().execute("SELECT * FROM services WHERE active=1 ORDER BY category,name").fetchall()
    if request.method=="POST":
        try:
            sid=int(request.form.get("service_id","0")); qty=int(request.form.get("quantity","0"))
            link=request.form.get("link","").strip()
            s=db().execute("SELECT * FROM services WHERE id=? AND active=1",(sid,)).fetchone()
            if not s: raise ValueError("Servis bulunamadı.")
            if not (s["min_qty"]<=qty<=s["max_qty"]): raise ValueError("Adet servis limitleri dışında.")
            p=urlparse(link)
            if p.scheme not in ("https","http") or not p.netloc: raise ValueError("Geçerli bir bağlantı gir.")
            charge=(s["price_per_1000_cents"]*qty+999)//1000
            con=db(); con.execute("BEGIN IMMEDIATE")
            u=con.execute("SELECT * FROM users WHERE id=?",(session["uid"],)).fetchone()
            if u["balance_cents"]<charge: raise ValueError("Yetersiz bakiye. Önce bakiye talebi oluştur.")
            # Provider is called before committing the debit; external provider failures don't charge user.
            result={"demo":True}
            if not provider.demo:
                if not s["provider_service_id"]: raise ValueError("Bu servis için sağlayıcı servis ID'si tanımlanmamış.")
                result=provider.add(s["provider_service_id"],link,qty)
            poid=str(result.get("order","")) if isinstance(result,dict) else ""
            status="Demo / sağlayıcı bekleniyor" if provider.demo else "Pending"
            con.execute("UPDATE users SET balance_cents=balance_cents-? WHERE id=?",(charge,u["id"]))
            cur=con.execute("""INSERT INTO orders(user_id,service_id,link,quantity,charge_cents,provider_order_id,status,created_at,updated_at)
              VALUES(?,?,?,?,?,?,?,?,?)""",(u["id"],sid,link,qty,charge,poid,status,now(),now()))
            con.execute("INSERT INTO ledger(user_id,amount_cents,kind,reference,created_at) VALUES(?,?,?,?,?)",
                        (u["id"],-charge,"order",str(cur.lastrowid),now()))
            con.commit()
            flash(f"Sipariş #{cur.lastrowid} oluşturuldu. Ücret: {money(charge)}","success")
            return redirect(url_for("dashboard"))
        except (ValueError,TypeError,sqlite3.Error,requests.RequestException) as e:
            db().rollback(); log.exception("order_create_failed"); flash(str(e)[:200],"danger")
    return render_template("order.html",services=services)

@app.route("/deposit",methods=["GET","POST"])
@login_required
def deposit():
    if request.method=="POST":
        try:
            amount=Decimal(request.form.get("amount","0").replace(",","."))
            cents=int(amount*100)
            if amount!=amount.quantize(Decimal("0.01")) or cents<100 or cents>10000000: raise ValueError()
            cur=db().execute("INSERT INTO deposits(user_id,amount_cents,note,created_at) VALUES(?,?,?,?)",
                (session["uid"],cents,request.form.get("note","")[:250],now()))
            db().commit(); flash("Bakiye talebin yönetici onayına gönderildi.","success"); return redirect(url_for("dashboard"))
        except (InvalidOperation,ValueError): flash("Tutar ₺1 ile ₺100.000 arasında olmalı.","danger")
    return render_template("deposit.html")

@app.route("/admin")
@login_required
@admin_required
def admin():
    con=db()
    users=con.execute("SELECT id,username,role,balance_cents,created_at FROM users ORDER BY id DESC LIMIT 100").fetchall()
    deposits=con.execute("SELECT d.*,u.username FROM deposits d JOIN users u ON u.id=d.user_id ORDER BY d.id DESC LIMIT 100").fetchall()
    orders=con.execute("SELECT o.*,u.username,s.name service_name FROM orders o JOIN users u ON u.id=o.user_id JOIN services s ON s.id=o.service_id ORDER BY o.id DESC LIMIT 100").fetchall()
    services=con.execute("SELECT * FROM services ORDER BY id").fetchall()
    return render_template("admin.html",users=users,deposits=deposits,orders=orders,services=services,demo=provider.demo)

@app.post("/admin/deposit/<int:did>/approve")
@login_required
@admin_required
def approve_deposit(did):
    con=db(); con.execute("BEGIN IMMEDIATE")
    d=con.execute("SELECT * FROM deposits WHERE id=?",(did,)).fetchone()
    if d and d["status"]=="Pending":
        con.execute("UPDATE deposits SET status='Approved' WHERE id=?",(did,))
        con.execute("UPDATE users SET balance_cents=balance_cents+? WHERE id=?",(d["amount_cents"],d["user_id"]))
        con.execute("INSERT INTO ledger(user_id,amount_cents,kind,reference,created_at) VALUES(?,?,?,?,?)",
                    (d["user_id"],d["amount_cents"],"deposit",str(did),now()))
        con.commit(); flash("Bakiye talebi onaylandı.","success")
    else: con.rollback(); flash("Talep bulunamadı veya daha önce işlenmiş.","warning")
    return redirect(url_for("admin"))

@app.post("/admin/deposit/<int:did>/reject")
@login_required
@admin_required
def reject_deposit(did):
    con=db(); con.execute("UPDATE deposits SET status='Rejected' WHERE id=? AND status='Pending'",(did,)); con.commit()
    flash("Talep reddedildi.","info"); return redirect(url_for("admin"))

@app.post("/admin/service")
@login_required
@admin_required
def add_service():
    try:
        name=request.form["name"].strip()[:100]; category=request.form["category"].strip()[:60]
        price=int(Decimal(request.form["price"].replace(",","."))*100)
        mn=int(request.form.get("min_qty","10")); mx=int(request.form.get("max_qty","100000"))
        if not name or not category or price<0 or mn<1 or mx<mn: raise ValueError()
        db().execute("""INSERT INTO services(name,category,description,price_per_1000_cents,min_qty,max_qty,provider_service_id)
          VALUES(?,?,?,?,?,?,?)""",(name,category,request.form.get("description","")[:500],price,mn,mx,request.form.get("provider_service_id","")[:80]))
        db().commit(); flash("Servis eklendi.","success")
    except Exception: db().rollback(); flash("Servis bilgilerini kontrol et.","danger")
    return redirect(url_for("admin"))

@app.post("/admin/service/<int:sid>/toggle")
@login_required
@admin_required
def toggle_service(sid):
    db().execute("UPDATE services SET active=1-active WHERE id=?",(sid,)); db().commit()
    return redirect(url_for("admin"))

@app.post("/admin/sync-services")
@login_required
@admin_required
def sync_services():
    if provider.demo:
        flash("Demo modundasın. API bilgileri eklenince servis senkronizasyonu açılır.","warning")
    else:
        try:
            result=provider.services()
            if not isinstance(result,list): raise ValueError("Sağlayıcı servis listesi beklenen formatta değil.")
            added=0
            for x in result:
                db().execute("""INSERT INTO services(name,category,description,price_per_1000_cents,min_qty,max_qty,provider_service_id)
                  VALUES(?,?,?,?,?,?,?)""",(str(x.get("name","Servis"))[:100],str(x.get("category","Diğer"))[:60],
                  "Harici sağlayıcı servisi",max(0,int(float(x.get("rate",0))*100)),max(1,int(x.get("min",1))),
                  max(1,int(x.get("max",100000))),str(x.get("service",""))[:80])); added+=1
            db().commit(); flash(f"{added} servis içe aktarıldı.","success")
        except Exception as e: db().rollback(); log.exception("service_sync_failed"); flash("Senkronizasyon başarısız: "+str(e)[:150],"danger")
    return redirect(url_for("admin"))

@app.post("/admin/sync-orders")
@login_required
@admin_required
def sync_orders():
    if provider.demo: flash("Demo modunda sağlayıcı sipariş durumu sorgulanamaz.","warning")
    else:
        rows=db().execute("SELECT id,provider_order_id FROM orders WHERE provider_order_id IS NOT NULL AND provider_order_id!='' AND status NOT IN ('Completed','Canceled','Partial') LIMIT 100").fetchall()
        updated=0
        for o in rows:
            try:
                result=provider.status(o["provider_order_id"])
                status=str(result.get("status","Pending"))[:40]
                db().execute("UPDATE orders SET status=?,updated_at=? WHERE id=?",(status,now(),o["id"])); updated+=1
            except Exception: log.exception("order_status_sync_failed id=%s",o["id"])
        db().commit(); flash(f"{updated} sipariş durumu güncellendi.","success")
    return redirect(url_for("admin"))

@app.errorhandler(429)
def ratelimit(e): return render_template("error.html",message="Çok fazla deneme. Biraz sonra tekrar dene."),429
@app.errorhandler(500)
def server_error(e):
    log.exception("server_error"); return render_template("error.html",message="Beklenmeyen bir hata oluştu."),500

if __name__=="__main__":
    init_db()
    app.run(host="127.0.0.1",port=5000,debug=False)
