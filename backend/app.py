"""Dwellora backend: modular-monolith FastAPI app (single file for the first release).
Run: JWT_SECRET=... DATABASE_URL=... uvicorn app:app --reload
"""
import io, json, os, sys, hashlib, hmac, secrets, datetime as dt
from contextlib import asynccontextmanager
from typing import Literal, Optional
import jwt
from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse, Response
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import create_engine, String, Integer, ForeignKey, Date, DateTime, Text, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker, Session

DB_URL = os.getenv("DATABASE_URL", "postgresql+psycopg://postgres:postgres@localhost/dwellora")
SECRET = os.environ.get("JWT_SECRET") or sys.exit("Set the JWT_SECRET environment variable first.")
engine = create_engine(DB_URL, pool_pre_ping=True, pool_recycle=300)
SessionLocal = sessionmaker(engine, expire_on_commit=False)

# ---------- pricing (server is the source of truth; mirrors the website planner) ----------
RATES = {"garden": 120, "watch": 180, "guard": 1100, "personal": 2200}   # INR per day, placeholders
BUNDLE_DISCOUNT, GST = 0.05, 0.18                       # assumptions, confirm with finance
rnd = lambda x: int(x + 0.5)

def quote(services, start, end, check_dates=True):
    days = (end - start).days
    if check_dates and start < dt.date.today():
        raise HTTPException(422, "The start date can't be in the past.")
    if days > 90:
        raise HTTPException(422, "Stays over 90 days need a custom quote. Please contact us.")
    if days < 1:
        raise HTTPException(422, "End date must be after the start date.")
    lines = {s: RATES[s] * days for s in services}
    base = sum(lines.values())
    disc = rnd(base * BUNDLE_DISCOUNT) if len(services) > 1 else 0
    gst = rnd((base - disc) * GST)
    return {"days": days, "lines": lines, "discount": disc, "gst": gst, "total": base - disc + gst}

PLAN_NAMES = {"garden": "Green Care", "watch": "Home Watch", "guard": "Residential Security", "personal": "Personal Security"}
def plan_name(services):
    return PLAN_NAMES[services[0]] if len(services) == 1 else "Complete Care"

# ---------- models ----------
class Base(DeclarativeBase): pass
now = lambda: dt.datetime.now(dt.timezone.utc)

class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(200), unique=True)
    pw: Mapped[str] = mapped_column(String(200))
    name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(20))
    role: Mapped[str] = mapped_column(String(10))  # customer | worker | admin
    city: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)   # workers only
    skill: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # workers only

class Review(Base):
    __tablename__ = "reviews"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    rating: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(Text)
    created: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)

class Booking(Base):
    __tablename__ = "bookings"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    worker_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True)
    city: Mapped[str] = mapped_column(String(20)); plan: Mapped[str] = mapped_column(String(20))
    services: Mapped[str] = mapped_column(String(80))  # comma separated
    start: Mapped[dt.date] = mapped_column(Date); end: Mapped[dt.date] = mapped_column(Date)
    address_line: Mapped[str] = mapped_column(Text)            # house/flat, street, area
    landmark: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    pincode: Mapped[str] = mapped_column(String(6))
    total: Mapped[int] = mapped_column(Integer)
    breakdown: Mapped[str] = mapped_column(Text, default="{}")  # JSON of the quote at booking time, used for the invoice
    status: Mapped[str] = mapped_column(String(12), default="requested")
    payment: Mapped[str] = mapped_column(String(10), default="unpaid")  # set by Razorpay webhook
    created: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)

class VisitReport(Base):
    __tablename__ = "visit_reports"
    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id"))
    note: Mapped[str] = mapped_column(Text)
    created: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)

class Ticket(Base):
    __tablename__ = "tickets"
    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    topic: Mapped[str] = mapped_column(String(40)); booking_ref: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="open")  # open | resolved
    created: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)

class TicketReply(Base):
    __tablename__ = "ticket_replies"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"))
    by: Mapped[str] = mapped_column(String(10))  # customer | admin
    text: Mapped[str] = mapped_column(Text)
    created: Mapped[dt.datetime] = mapped_column(DateTime(timezone=True), default=now)

# ---------- auth ----------
def hash_pw(p, salt=None):
    salt = salt or secrets.token_hex(8)
    return salt + "$" + hashlib.scrypt(p.encode(), salt=salt.encode(), n=2**14, r=8, p=1).hex()
def check_pw(p, stored):
    salt, _ = stored.split("$")
    return hmac.compare_digest(hash_pw(p, salt), stored)

bearer = HTTPBearer()
def db():
    with SessionLocal() as s: yield s
def user_for(*roles):
    def dep(c: HTTPAuthorizationCredentials = Depends(bearer), s: Session = Depends(db)):
        try: uid = jwt.decode(c.credentials, SECRET, algorithms=["HS256"])["sub"]
        except jwt.PyJWTError: raise HTTPException(401, "Sign in again.")
        u = s.get(User, int(uid))
        if not u or u.role not in roles: raise HTTPException(403, "Not allowed.")
        return u
    return dep
token = lambda u: jwt.encode({"sub": str(u.id), "exp": now() + dt.timedelta(hours=12)}, SECRET, "HS256")

# ---------- schemas ----------
Svc = Literal["garden", "watch", "guard", "personal"]; City = Literal["Bhopal", "Indore"]
class QuoteIn(BaseModel):
    services: list[Svc] = Field(min_length=1); start_date: dt.date; end_date: dt.date; city: City
    @field_validator("services")
    @classmethod
    def unique(cls, v): return list(dict.fromkeys(v))
class BookingIn(QuoteIn):
    address_line: str = Field(min_length=10); landmark: Optional[str] = Field(default=None, max_length=120)
    pincode: str = Field(pattern=r"^\d{6}$")
class RegisterIn(BaseModel):
    email: str = Field(pattern=r"^\S+@\S+\.\S+$"); password: str = Field(min_length=8); name: str; phone: str = Field(pattern=r"^\d{10}$")
class LoginIn(BaseModel): email: str; password: str
class WorkerIn(BaseModel):
    name: str; email: str = Field(pattern=r"^\S+@\S+\.\S+$"); phone: str = Field(pattern=r"^\d{10}$"); city: City
    skill: Literal["garden", "watch", "guard", "personal"]
class ReviewIn(BaseModel):
    rating: int = Field(ge=1, le=5); text: str = Field(min_length=10)
class TicketIn(BaseModel):
    topic: str = Field(max_length=40); booking_ref: Optional[str] = Field(default=None, max_length=20); message: str = Field(min_length=5)
class ReplyIn(BaseModel): text: str = Field(min_length=2, max_length=2000)
class StatusIn(BaseModel): status: Literal["in_progress", "completed"]; note: Optional[str] = None
class AssignIn(BaseModel): worker_id: int

# ---------- app ----------
@asynccontextmanager
async def lifespan(_):
    init_db()
    yield

app = FastAPI(title="Dwellora API", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:3000").split(","),
                   allow_methods=["*"], allow_headers=["*"])

def init_db():
    Base.metadata.create_all(engine)  # use Alembic migrations once the schema settles
    em, pw = (os.getenv("ADMIN_EMAIL") or "").strip().lower(), os.getenv("ADMIN_PASSWORD")
    with SessionLocal() as s:
        if em and pw and not s.scalar(select(User).where(User.email == em)):
            s.add(User(email=em, pw=hash_pw(pw), name="Admin", phone="0000000000", role="admin")); s.commit()

def row(o): return {c.name: getattr(o, c.name) for c in o.__table__.columns}

def booking_out(b, viewer):
    d = {c.name: getattr(b, c.name) for c in b.__table__.columns}
    # controlled address access: workers see it only once assigned and confirmed
    if viewer.role == "worker" and not (b.worker_id == viewer.id and b.status != "requested"):
        for k in ("address_line", "landmark", "pincode"): d.pop(k)
    return d

@app.get("/", include_in_schema=False)
def root_redirect():
    return RedirectResponse(url="/docs")

@app.get("/api/health")
def health_check():
    return {"status": "ok"}

@app.post("/api/quote")
def get_quote(q: QuoteIn): return quote(q.services, q.start_date, q.end_date) | {"plan": plan_name(q.services)}

@app.post("/api/auth/register")
def register(r: RegisterIn, s: Session = Depends(db)):
    if s.scalar(select(User).where(User.email == r.email.lower())): raise HTTPException(409, "Email already registered.")
    u = User(email=r.email.lower(), pw=hash_pw(r.password), name=r.name, phone=r.phone, role="customer")
    s.add(u); s.commit(); return {"token": token(u), "role": u.role}

@app.post("/api/auth/login")
def login(r: LoginIn, s: Session = Depends(db)):
    u = s.scalar(select(User).where(User.email == r.email.lower()))
    if not u or not check_pw(r.password, u.pw): raise HTTPException(401, "Wrong email or password.")
    return {"token": token(u), "role": u.role}

@app.post("/api/bookings", status_code=201)
def create_booking(b: BookingIn, u: User = Depends(user_for("customer")), s: Session = Depends(db)):
    qt = quote(b.services, b.start_date, b.end_date)
    row = Booking(customer_id=u.id, city=b.city, plan=plan_name(b.services), services=",".join(b.services),
                  start=b.start_date, end=b.end_date, address_line=b.address_line, landmark=b.landmark, pincode=b.pincode, total=qt["total"], breakdown=json.dumps(qt))
    s.add(row); s.commit(); return booking_out(row, u) | {"quote": qt}

@app.get("/api/bookings")
def my_bookings(u: User = Depends(user_for("customer", "worker")), s: Session = Depends(db)):
    col = Booking.customer_id if u.role == "customer" else Booking.worker_id
    return [booking_out(b, u) for b in s.scalars(select(Booking).where(col == u.id).order_by(Booking.id.desc()))]

@app.post("/api/bookings/{bid}/status")
def worker_status(bid: int, st: StatusIn, u: User = Depends(user_for("worker")), s: Session = Depends(db)):
    b = s.get(Booking, bid)
    ok = {"in_progress": "confirmed", "completed": "in_progress"}[st.status]
    if not b or b.worker_id != u.id or b.status != ok: raise HTTPException(409, "That change isn't allowed right now.")
    b.status = st.status
    if st.note: s.add(VisitReport(booking_id=b.id, note=st.note))
    s.commit(); return booking_out(b, u)

@app.get("/api/bookings/{bid}/reports")
def reports(bid: int, u: User = Depends(user_for("customer")), s: Session = Depends(db)):
    b = s.get(Booking, bid)
    if not b or b.customer_id != u.id: raise HTTPException(404, "Booking not found.")
    return [{"note": r.note, "created": r.created} for r in s.scalars(select(VisitReport).where(VisitReport.booking_id == bid))]

SERVICE_NAMES = {"garden": "Plant and garden care", "watch": "Home monitoring", "guard": "Residential security", "personal": "Personal security"}

@app.get("/api/bookings/{bid}/invoice.pdf")
def invoice(bid: int, u: User = Depends(user_for("customer")), s: Session = Depends(db)):
    b = s.get(Booking, bid)
    if not b or b.customer_id != u.id: raise HTTPException(404, "Booking not found.")
    if b.payment != "paid": raise HTTPException(409, "The invoice is available once the booking is paid.")
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas
    qt = json.loads(b.breakdown or "{}")
    buf = io.BytesIO(); c = canvas.Canvas(buf, pagesize=A4); W, H = A4; y = H - 60
    def line(txt, bold=False, size=10, dy=16):
        nonlocal y
        c.setFont("Helvetica-Bold" if bold else "Helvetica", size); c.drawString(50, y, txt); y -= dy
    def amount(txt):
        c.setFont("Helvetica", 10); c.drawRightString(W - 50, y, txt)
    c.setFont("Helvetica-Bold", 22); c.drawString(50, y, "Dwellora"); c.setFont("Helvetica-Bold", 16); c.drawRightString(W - 50, y, "INVOICE"); y -= 20
    c.setFont("Helvetica", 10); c.drawRightString(W - 50, y, f"No. DW-INV-{b.id:06d}"); line("Your home. Always cared for.")
    c.drawRightString(W - 50, y, f"Date: {dt.date.today():%d %b %Y}"); line("Bhopal and Indore, Madhya Pradesh", dy=36)
    line("Billed to", bold=True); line(u.name, size=11)
    for part in (b.address_line, b.landmark and f"Near {b.landmark}", f"{b.city} {b.pincode}"):
        if part: line(part)
    y -= 12
    line(f"Booking {b.id}: {b.plan}", bold=True, size=11)
    line(f"{b.start:%d %b %Y} to {b.end:%d %b %Y} ({qt.get('days', '')} days)", dy=30)
    line("Service", bold=True, dy=0); c.setFont("Helvetica-Bold", 10); c.drawRightString(W - 50, y, "Amount"); y -= 16
    for k, amt in qt.get("lines", {}).items():
        line(SERVICE_NAMES.get(k, k), dy=0); amount(f"Rs. {amt:,}"); y -= 16
    if qt.get("discount"): line("Bundle discount", dy=0); amount(f"- Rs. {qt['discount']:,}"); y -= 16
    line("GST", dy=0); amount(f"Rs. {qt.get('gst', 0):,}"); y -= 24
    c.setFont("Helvetica-Bold", 12); c.drawString(50, y, "Total paid"); c.drawRightString(W - 50, y, f"Rs. {b.total:,}"); y -= 30
    line("Rates and tax shown are placeholders until final pricing is confirmed.", size=9)
    c.showPage(); c.save()
    return Response(buf.getvalue(), media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="dwellora-invoice-{b.id}.pdf"'})

@app.get("/api/reviews")
def list_reviews(s: Session = Depends(db)):
    rows = s.execute(select(Review, User.name).join(User, User.id == Review.customer_id).order_by(Review.id.desc())).all()
    items = [{"name": n, "rating": r.rating, "text": r.text, "created": r.created} for r, n in rows]
    avg = round(sum(i["rating"] for i in items) / len(items), 1) if items else None
    return {"average": avg, "count": len(items), "items": items}

@app.post("/api/reviews", status_code=201)
def add_review(r: ReviewIn, u: User = Depends(user_for("customer")), s: Session = Depends(db)):
    # only customers with a completed visit can review
    if not s.scalar(select(Booking.id).where(Booking.customer_id == u.id, Booking.status == "completed")):
        raise HTTPException(409, "You can write a review after a completed visit.")
    s.add(Review(customer_id=u.id, rating=r.rating, text=r.text)); s.commit(); return {"ok": True}

def thread(s, t):
    rs = s.scalars(select(TicketReply).where(TicketReply.ticket_id == t.id).order_by(TicketReply.id))
    return row(t) | {"replies": [{"by": r.by, "text": r.text, "created": r.created} for r in rs]}

@app.post("/api/support", status_code=201)
def support(t: TicketIn, u: User = Depends(user_for("customer")), s: Session = Depends(db)):
    x = Ticket(customer_id=u.id, **t.model_dump()); s.add(x); s.commit(); return {"ref": f"SP-{x.id:06d}"}

@app.get("/api/support")
def my_tickets(u: User = Depends(user_for("customer")), s: Session = Depends(db)):
    return [thread(s, t) for t in s.scalars(select(Ticket).where(Ticket.customer_id == u.id).order_by(Ticket.id.desc()))]

@app.post("/api/support/{tid}/reply")
def customer_reply(tid: int, r: ReplyIn, u: User = Depends(user_for("customer")), s: Session = Depends(db)):
    t = s.get(Ticket, tid)
    if not t or t.customer_id != u.id: raise HTTPException(404, "Ticket not found.")
    s.add(TicketReply(ticket_id=t.id, by="customer", text=r.text)); t.status = "open"; s.commit(); return {"ok": True}

# ---------- admin ----------
admin = user_for("admin")
@app.post("/api/admin/workers", status_code=201)
def add_worker(w: WorkerIn, _: User = Depends(admin), s: Session = Depends(db)):
    # Dwellora vets and hires workers offline (ID check, background check, PSARA licence for guards) before adding them here.
    if s.scalar(select(User).where(User.email == w.email.lower())): raise HTTPException(409, "Email already in use.")
    temp = secrets.token_urlsafe(9)
    u = User(email=w.email.lower(), pw=hash_pw(temp), name=w.name, phone=w.phone, role="worker", city=w.city, skill=w.skill)
    s.add(u); s.commit()
    return {"worker_id": u.id, "temporary_password": temp}  # replace with an emailed invite link

@app.get("/api/admin/workers")
def list_workers(_: User = Depends(admin), s: Session = Depends(db)):
    return [{"id": u.id, "name": u.name, "city": u.city, "skill": u.skill} for u in s.scalars(select(User).where(User.role == "worker"))]

@app.get("/api/admin/bookings")
def all_bookings(_: User = Depends(admin), s: Session = Depends(db)):
    return [row(b) for b in s.scalars(select(Booking).order_by(Booking.id.desc()))]

@app.post("/api/admin/bookings/{bid}/assign")
def assign(bid: int, a: AssignIn, _: User = Depends(admin), s: Session = Depends(db)):
    b, p = s.get(Booking, bid), s.get(User, a.worker_id)
    if not b or b.status != "requested" or not p or p.role != "worker" or p.city != b.city: raise HTTPException(409, "Pick a worker based in the booking's city.")
    b.worker_id, b.status = p.id, "confirmed"; s.commit(); return {"ok": True}

@app.get("/api/admin/tickets")
def tickets(_: User = Depends(admin), s: Session = Depends(db)):
    q = select(Ticket).where(Ticket.status == "open").order_by(Ticket.id)
    return [thread(s, t) | {"customer": s.get(User, t.customer_id).name} for t in s.scalars(q)]

@app.post("/api/admin/tickets/{tid}/reply")
def admin_reply(tid: int, r: ReplyIn, _: User = Depends(admin), s: Session = Depends(db)):
    t = s.get(Ticket, tid)
    if not t: raise HTTPException(404, "Ticket not found.")
    s.add(TicketReply(ticket_id=t.id, by="admin", text=r.text)); s.commit(); return {"ok": True}

@app.post("/api/admin/tickets/{tid}/resolve")
def resolve_ticket(tid: int, _: User = Depends(admin), s: Session = Depends(db)):
    t = s.get(Ticket, tid)
    if not t: raise HTTPException(404, "Ticket not found.")
    t.status = "resolved"; s.commit(); return {"ok": True}

# Payments (Razorpay): create an order for booking.total on confirmation, then verify the webhook
# signature server-side and set booking.payment = "paid". Never trust the client for payment status.
