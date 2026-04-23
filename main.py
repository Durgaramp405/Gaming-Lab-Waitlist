# main.py
from datetime import datetime, timedelta
from typing import Optional

import smtplib
from email.mime.text import MIMEText

from fastapi import FastAPI, HTTPException, Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel

from sqlalchemy import (
    create_engine, Column, Integer, String, Boolean,
    DateTime, ForeignKey
)
from sqlalchemy.orm import declarative_base, sessionmaker, Session, relationship

# ===================== EMAIL CONFIG =====================

# Set these to your real email settings.
EMAIL_ENABLED = False  # set to True after configuring credentials
EMAIL_HOST = "smtp.gmail.com"
EMAIL_PORT = 587
EMAIL_USERNAME = "your_email@gmail.com"
EMAIL_PASSWORD = "your_app_password"  # e.g., Gmail App Password
EMAIL_FROM = EMAIL_USERNAME


def send_email(to_email: Optional[str], subject: str, body: str):
    """Send a simple text email if email is enabled and address is provided."""
    if not EMAIL_ENABLED or not to_email:
        return
    try:
        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["From"] = EMAIL_FROM
        msg["To"] = to_email

        with smtplib.SMTP(EMAIL_HOST, EMAIL_PORT) as server:
            server.starttls()
            server.login(EMAIL_USERNAME, EMAIL_PASSWORD)
            server.send_message(msg)
    except Exception as e:
        # Don't crash the app if email fails; just log to console.
        print(f"[EMAIL ERROR] Could not send email to {to_email}: {e}")


# ===================== DATABASE SETUP =====================

DATABASE_URL = "sqlite:///./gaming_lab.db"  # SQLite file in current folder

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False}  # needed for SQLite + FastAPI
)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


# ===================== MODELS =====================

class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    student_id = Column(String, unique=True, index=True, nullable=False)
    name = Column(String, nullable=True)
    email = Column(String, nullable=True)  # <-- new field


class Device(Base):
    __tablename__ = "devices"

    id = Column(Integer, primary_key=True, index=True)
    device_type = Column(String, nullable=False)  # 'PC' or 'PS5'
    status = Column(String, nullable=False)       # 'AVAILABLE' or 'IN_USE'


class WaitlistEntry(Base):
    __tablename__ = "waitlist_entries"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    device_type = Column(String, nullable=False)  # 'PC' or 'PS5'
    position = Column(Integer, nullable=False)
    active = Column(Boolean, default=True)
    created_at = Column(DateTime, default=datetime.now)  # local time

    user = relationship("User")


class DeviceSession(Base):
    __tablename__ = "device_sessions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    device_id = Column(Integer, ForeignKey("devices.id"), nullable=False)
    device_type = Column(String, nullable=False)  # 'PC' or 'PS5'
    start_time = Column(DateTime, default=datetime.now)  # local time
    expiry_time = Column(DateTime, nullable=False)       # start_time + 2h
    end_time = Column(DateTime, nullable=True)
    active = Column(Boolean, default=True)

    user = relationship("User")
    device = relationship("Device")


# create all tables (adds new ones if not present)
Base.metadata.create_all(bind=engine)


# ===================== DB HELPERS =====================

def get_db():
    """Dependency that provides a SQLAlchemy session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def seed_devices(db: Session):
    """Create 8 PCs + 7 PS5s on first run."""
    if db.query(Device).count() == 0:
        # 8 PCs
        for _ in range(8):
            db.add(Device(device_type="PC", status="AVAILABLE"))
        # 7 PS5s
        for _ in range(7):
            db.add(Device(device_type="PS5", status="AVAILABLE"))
        db.commit()


def get_or_create_user(db: Session, student_id: str, name: Optional[str], email: Optional[str]):
    """Create user if not exists, otherwise return existing (and update name/email if missing)."""
    user = db.query(User).filter_by(student_id=student_id).first()
    if user:
        # Update missing info if provided
        updated = False
        if name and not user.name:
            user.name = name
            updated = True
        if email and not user.email:
            user.email = email
            updated = True
        if updated:
            db.commit()
        return user
    user = User(student_id=student_id, name=name, email=email)
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def refresh_state(db: Session):
    """
    Housekeeping:
    1) Expire sessions whose 2h limit is over.
    2) Auto-assign any free devices to people in waitlist (FIFO).
       This is called at the start of main endpoints.
    """
    now = datetime.now()  # local time

    # 1) Expire sessions past their expiry_time
    expired_sessions = db.query(DeviceSession).filter(
        DeviceSession.active == True,
        DeviceSession.expiry_time <= now
    ).all()

    for sess in expired_sessions:
        sess.active = False
        sess.end_time = now
        dev = db.query(Device).get(sess.device_id)
        if dev:
            dev.status = "AVAILABLE"

    db.commit()

    # 2) Auto-assign from waitlists while devices are free
    for dtype in ("PC", "PS5"):
        while True:
            free_device = db.query(Device).filter_by(
                device_type=dtype, status="AVAILABLE"
            ).first()
            if not free_device:
                break

            next_wait = db.query(WaitlistEntry).filter_by(
                device_type=dtype, active=True
            ).order_by(WaitlistEntry.position.asc(),
                      WaitlistEntry.created_at.asc()).first()

            if not next_wait:
                break

            # mark waitlist entry done
            next_wait.active = False
            free_device.status = "IN_USE"

            # create session
            session = DeviceSession(
                user_id=next_wait.user_id,
                device_id=free_device.id,
                device_type=dtype,
                start_time=now,
                expiry_time=now + timedelta(hours=2),
                active=True
            )
            db.add(session)
            db.commit()
            db.refresh(session)

            # send "device available" email
            user = db.query(User).get(next_wait.user_id)
            if user:
                subject = f"{dtype} available in Gaming Lab"
                body = (
                    f"Hi {user.name or user.student_id},\n\n"
                    f"A {dtype} is now available for you in the Gaming Lab.\n"
                    f"Device ID: {free_device.id}\n"
                    f"Your 2-hour session has started at {session.start_time}.\n\n"
                    "Enjoy your session!"
                )
                send_email(user.email, subject, body)


# ===================== Pydantic SCHEMAS =====================

class AvailabilityResponse(BaseModel):
    free_pcs: int
    free_ps5s: int
    pc_waitlist: int
    ps5_waitlist: int
    next_pc_available_at: Optional[datetime] = None
    next_ps5_available_at: Optional[datetime] = None


class JoinWaitlistRequest(BaseModel):
    student_id: str
    name: Optional[str] = None
    email: Optional[str] = None
    device_type: str  # 'PC' or 'PS5'


class JoinWaitlistResponse(BaseModel):
    assigned: bool                    # True if device given immediately
    device_id: Optional[int] = None   # which device they got
    position: Optional[int] = None    # waitlist position if not assigned
    device_type: str


class PositionQueryResponse(BaseModel):
    in_waitlist: bool
    position: Optional[int] = None


class StartSessionRequest(BaseModel):
    student_id: str


# ===================== FASTAPI APP =====================

app = FastAPI(title="Gaming Lab Waitlist API")


@app.on_event("startup")
def on_startup():
    # Seed devices on application startup
    db = SessionLocal()
    try:
        seed_devices(db)
    finally:
        db.close()


# ----------- Helpers for availability -----------

def get_next_available_time(db: Session, device_type: str, free_count: int):
    """Return earliest expiry_time for that device type if no device is free."""
    if free_count > 0:
        return None
    sess = db.query(DeviceSession).filter_by(
        device_type=device_type, active=True
    ).order_by(DeviceSession.expiry_time.asc()).first()
    if not sess:
        return None
    return sess.expiry_time


# ----------- API Endpoints -----------

@app.get("/availability", response_model=AvailabilityResponse)
def get_availability(db: Session = Depends(get_db)):
    """Return current free devices, waitlist lengths, and next available times."""
    refresh_state(db)

    free_pcs = db.query(Device).filter_by(device_type="PC", status="AVAILABLE").count()
    free_ps5s = db.query(Device).filter_by(device_type="PS5", status="AVAILABLE").count()

    pc_wait = db.query(WaitlistEntry).filter_by(device_type="PC", active=True).count()
    ps5_wait = db.query(WaitlistEntry).filter_by(device_type="PS5", active=True).count()

    next_pc_time = get_next_available_time(db, "PC", free_pcs)
    next_ps5_time = get_next_available_time(db, "PS5", free_ps5s)

    return AvailabilityResponse(
        free_pcs=free_pcs,
        free_ps5s=free_ps5s,
        pc_waitlist=pc_wait,
        ps5_waitlist=ps5_wait,
        next_pc_available_at=next_pc_time,
        next_ps5_available_at=next_ps5_time,
    )


@app.post("/waitlist/join", response_model=JoinWaitlistResponse)
def join_waitlist(payload: JoinWaitlistRequest, db: Session = Depends(get_db)):
    """
    Join waitlist for PC/PS5.
    If a free device of that type exists, assign immediately instead of waitlisting.
    Also enforces 2h sessions via refresh_state.
    """
    refresh_state(db)

    device_type = payload.device_type.upper()
    if device_type not in ("PC", "PS5"):
        raise HTTPException(status_code=400, detail="device_type must be 'PC' or 'PS5'")

    user = get_or_create_user(db, payload.student_id, payload.name, payload.email)

    # If user already has an active session for this type, return that
    existing_session = db.query(DeviceSession).filter_by(
        user_id=user.id, device_type=device_type, active=True
    ).first()
    if existing_session:
        return JoinWaitlistResponse(
            assigned=True,
            device_id=existing_session.device_id,
            position=None,
            device_type=device_type,
        )

    # 1) If a device is free, assign it immediately
    available_device = (
        db.query(Device)
        .filter_by(device_type=device_type, status="AVAILABLE")
        .first()
    )
    if available_device:
        available_device.status = "IN_USE"
        now = datetime.now()
        session = DeviceSession(
            user_id=user.id,
            device_id=available_device.id,
            device_type=device_type,
            start_time=now,
            expiry_time=now + timedelta(hours=2),
            active=True,
        )
        db.add(session)
        db.commit()
        db.refresh(session)

        # Optional: you could also email here saying "session started"
        subject = f"{device_type} assigned in Gaming Lab"
        body = (
            f"Hi {user.name or user.student_id},\n\n"
            f"You have been assigned a {device_type} in the Gaming Lab.\n"
            f"Device ID: {available_device.id}\n"
            f"Your 2-hour session started at {session.start_time}.\n\n"
            "Enjoy your session!"
        )
        send_email(user.email, subject, body)

        return JoinWaitlistResponse(
            assigned=True,
            device_id=available_device.id,
            position=None,
            device_type=device_type,
        )

    # 2) Otherwise, add to waitlist (or return existing position)
    existing = (
        db.query(WaitlistEntry)
        .filter_by(user_id=user.id, device_type=device_type, active=True)
        .first()
    )
    if existing:
        return JoinWaitlistResponse(
            assigned=False,
            device_id=None,
            position=existing.position,
            device_type=device_type,
        )

    current_max = (
        db.query(WaitlistEntry)
        .filter_by(device_type=device_type, active=True)
        .order_by(WaitlistEntry.position.desc())
        .first()
    )
    next_pos = current_max.position + 1 if current_max else 1

    entry = WaitlistEntry(
        user_id=user.id,
        device_type=device_type,
        position=next_pos,
        active=True,
    )
    db.add(entry)
    db.commit()
    db.refresh(entry)

    # send "you are in waitlist" email
    subject = f"You are in the {device_type} waitlist"
    body = (
        f"Hi {user.name or user.student_id},\n\n"
        f"All {device_type}s are currently in use. "
        f"You have been added to the {device_type} waitlist in the Gaming Lab.\n"
        f"Your current position: {entry.position}.\n\n"
        "You will receive another email when a device becomes available for you.\n"
    )
    send_email(user.email, subject, body)

    return JoinWaitlistResponse(
        assigned=False,
        device_id=None,
        position=entry.position,
        device_type=device_type,
    )


@app.get("/waitlist/my-position", response_model=PositionQueryResponse)
def my_position(student_id: str, device_type: str, db: Session = Depends(get_db)):
    """Check a student's position in the waitlist for a device type."""
    refresh_state(db)

    device_type = device_type.upper()
    if device_type not in ("PC", "PS5"):
        raise HTTPException(status_code=400, detail="device_type must be 'PC' or 'PS5'")

    user = db.query(User).filter_by(student_id=student_id).first()
    if not user:
        return PositionQueryResponse(in_waitlist=False)

    entry = (
        db.query(WaitlistEntry)
        .filter_by(user_id=user.id, device_type=device_type, active=True)
        .first()
    )
    if not entry:
        return PositionQueryResponse(in_waitlist=False)

    ahead = (
        db.query(WaitlistEntry)
        .filter(
            WaitlistEntry.device_type == device_type,
            WaitlistEntry.active == True,
            WaitlistEntry.position <= entry.position,
        )
        .count()
    )
    return PositionQueryResponse(in_waitlist=True, position=ahead)


@app.post("/devices/{device_id}/start-session")
def start_session(
    device_id: int,
    payload: StartSessionRequest,
    db: Session = Depends(get_db),
):
    """
    Manual start of a session for a device.
    Normally not needed if you use auto-assign, but kept for completeness.
    """
    refresh_state(db)

    device = db.query(Device).get(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")
    if device.status != "AVAILABLE":
        raise HTTPException(status_code=400, detail="Device not available")

    user = db.query(User).filter_by(student_id=payload.student_id).first()
    if not user:
        user = get_or_create_user(db, payload.student_id, None, None)

    device.status = "IN_USE"
    now = datetime.now()
    session = DeviceSession(
        user_id=user.id,
        device_id=device.id,
        device_type=device.device_type,
        start_time=now,
        expiry_time=now + timedelta(hours=2),
        active=True,
    )
    db.add(session)
    db.commit()
    return {"message": "Session started", "device_id": device_id, "student_id": user.student_id}


@app.post("/devices/{device_id}/end-session")
def end_session(device_id: int, db: Session = Depends(get_db)):
    """
    Manually end a session for a device (e.g., staff action).
    Afterwards, auto-assign next user from waitlist if present.
    """
    refresh_state(db)

    device = db.query(Device).get(device_id)
    if not device:
        raise HTTPException(status_code=404, detail="Device not found")

    session = db.query(DeviceSession).filter_by(
        device_id=device_id, active=True
    ).first()

    now = datetime.now()
    if session:
        session.active = False
        session.end_time = now

    device.status = "AVAILABLE"
    db.commit()

    # After freeing this device, run state refresh to assign next in waitlist
    refresh_state(db)

    return {"message": "Session ended and device freed", "device_type": device.device_type}


# ----------- USER-FRIENDLY HOME PAGE -----------

@app.get("/", response_class=HTMLResponse)
def home_page():
    html_content = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Gaming Lab – Device Availability</title>
        <meta charset="UTF-8" />
        <style>
            body {
                font-family: Arial, sans-serif;
                margin: 0;
                padding: 0;
                background-color: #f5f5f5;
            }
            .container {
                max-width: 900px;
                margin: 30px auto;
                background: #ffffff;
                padding: 20px 30px 30px 30px;
                border-radius: 8px;
                box-shadow: 0 2px 8px rgba(0,0,0,0.1);
            }
            h1 {
                text-align: center;
                margin-bottom: 10px;
            }
            h2 {
                margin-top: 25px;
                border-bottom: 1px solid #ddd;
                padding-bottom: 5px;
            }
            .section {
                margin-top: 10px;
            }
            label {
                display: block;
                margin-top: 8px;
                font-weight: bold;
            }
            input, select {
                width: 100%;
                padding: 6px 8px;
                margin-top: 4px;
                border-radius: 4px;
                border: 1px solid #ccc;
                box-sizing: border-box;
            }
            button {
                margin-top: 10px;
                padding: 8px 14px;
                border: none;
                border-radius: 4px;
                cursor: pointer;
                background-color: #1976d2;
                color: white;
                font-weight: bold;
            }
            button:hover {
                background-color: #145aa3;
            }
            .card {
                background: #fafafa;
                border-radius: 6px;
                padding: 10px 12px;
                margin-top: 8px;
                border: 1px solid #e0e0e0;
            }
            .result {
                margin-top: 8px;
                font-size: 0.95rem;
                color: #333;
                white-space: pre-wrap;
            }
            .small {
                font-size: 0.85rem;
                color: #666;
                margin-top: 4px;
            }
        </style>
    </head>
    <body>
        <div class="container">
            <h1>Gaming Lab – PCs & PS5 Waitlist</h1>
            <p class="small">
                Check live availability, join the waitlist, and see your position.
                Each session is limited to 2 hours.
            </p>

            <!-- Availability -->
            <h2>1. Current Availability</h2>
            <div class="section card">
                <button onclick="checkAvailability()">Refresh Availability</button>
                <div id="availabilityResult" class="result"></div>
            </div>

            <!-- Join waitlist -->
            <h2>2. Join Waitlist / Get a Device</h2>
            <div class="section card">
                <label for="joinStudentId">Student ID</label>
                <input id="joinStudentId" placeholder="e.g. UTA1001" />

                <label for="joinName">Name (optional)</label>
                <input id="joinName" placeholder="e.g. Ram" />

                <label for="joinEmail">Email (optional but needed for notifications)</label>
                <input id="joinEmail" placeholder="e.g. you@example.com" />

                <label for="joinDeviceType">Device Type</label>
                <select id="joinDeviceType">
                    <option value="PC">PC</option>
                    <option value="PS5">PS5</option>
                </select>

                <button onclick="joinWaitlist()">Join / Request Device</button>
                <div id="joinResult" class="result"></div>
            </div>

            <!-- Check position -->
            <h2>3. Check My Waitlist Position</h2>
            <div class="section card">
                <label for="posStudentId">Student ID</label>
                <input id="posStudentId" placeholder="e.g. UTA1001" />

                <label for="posDeviceType">Device Type</label>
                <select id="posDeviceType">
                    <option value="PC">PC</option>
                    <option value="PS5">PS5</option>
                </select>

                <button onclick="checkPosition()">Check Position</button>
                <div id="posResult" class="result"></div>
            </div>
        </div>

        <script>
            const baseUrl = window.location.origin;

            function formatNextAvailable(freeCount, nextTimeIso) {
                if (freeCount > 0) {
                    return "Available now";
                }
                if (!nextTimeIso) {
                    return "No active sessions";
                }
                const d = new Date(nextTimeIso);
                return d.toLocaleString();
            }

            async function checkAvailability() {
                const resElem = document.getElementById("availabilityResult");
                resElem.textContent = "Loading...";
                try {
                    const resp = await fetch(baseUrl + "/availability");
                    if (!resp.ok) {
                        const text = await resp.text();
                        resElem.textContent = "Error " + resp.status + ": " + text;
                        return;
                    }
                    const data = await resp.json();

                    let text =
                        "Free PCs: " + data.free_pcs +
                        "\\nFree PS5s: " + data.free_ps5s +
                        "\\nPC waitlist: " + data.pc_waitlist +
                        "\\nPS5 waitlist: " + data.ps5_waitlist +
                        "\\n\\nNext PC available: " +
                        formatNextAvailable(data.free_pcs, data.next_pc_available_at) +
                        "\\nNext PS5 available: " +
                        formatNextAvailable(data.free_ps5s, data.next_ps5_available_at);

                    resElem.textContent = text;
                } catch (err) {
                    resElem.textContent = "Error fetching availability: " + err;
                }
            }

            async function joinWaitlist() {
                const studentId = document.getElementById("joinStudentId").value.trim();
                const name = document.getElementById("joinName").value.trim();
                const email = document.getElementById("joinEmail").value.trim();
                const deviceType = document.getElementById("joinDeviceType").value;
                const resElem = document.getElementById("joinResult");

                if (!studentId) {
                    resElem.textContent = "Please enter a Student ID.";
                    return;
                }

                resElem.textContent = "Submitting...";
                try {
                    const resp = await fetch(baseUrl + "/waitlist/join", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            student_id: studentId,
                            name: name || null,
                            email: email || null,
                            device_type: deviceType
                        })
                    });
                    if (!resp.ok) {
                        const text = await resp.text();
                        resElem.textContent = "Error " + resp.status + ": " + text;
                        return;
                    }
                    const data = await resp.json();

                    if (data.assigned) {
                        resElem.textContent =
                            "A " + data.device_type +
                            " has been assigned to you (Device ID: " + data.device_id +
                            "). Session time: 2 hours.";
                    } else {
                        resElem.textContent =
                            "All " + data.device_type +
                            "s are in use. You are in the waitlist at position: " +
                            data.position + ".";
                    }

                    // Refresh availability after change
                    checkAvailability();
                } catch (err) {
                    resElem.textContent = "Error joining waitlist: " + err;
                }
            }

            async function checkPosition() {
                const studentId = document.getElementById("posStudentId").value.trim();
                const deviceType = document.getElementById("posDeviceType").value;
                const resElem = document.getElementById("posResult");

                if (!studentId) {
                    resElem.textContent = "Please enter a Student ID.";
                    return;
                }

                resElem.textContent = "Checking...";
                try {
                    const params = new URLSearchParams({
                        student_id: studentId,
                        device_type: deviceType
                    });
                    const resp = await fetch(baseUrl + "/waitlist/my-position?" + params.toString());
                    if (!resp.ok) {
                        const text = await resp.text();
                        resElem.textContent = "Error " + resp.status + ": " + text;
                        return;
                    }
                    const data = await resp.json();
                    if (!data.in_waitlist) {
                        resElem.textContent = "You are not currently in the " + deviceType + " waitlist.";
                    } else {
                        resElem.textContent = "Your position in the " + deviceType +
                            " waitlist is: " + data.position;
                    }
                } catch (err) {
                    resElem.textContent = "Error checking position: " + err;
                }
            }

            // Auto-load availability when page opens
            window.onload = checkAvailability;
        </script>
    </body>
    </html>
    """
    return HTMLResponse(content=html_content)


# Entry point if you want to run with: python main.py
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="127.0.0.1", port=8000, reload=True)
