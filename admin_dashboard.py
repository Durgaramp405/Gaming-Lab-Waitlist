# admin_dashboard.py
from datetime import datetime
from typing import List, Optional

from fastapi import FastAPI, Depends, HTTPException
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

# Import shared pieces from your main app
from main import (
    get_db,
    refresh_state,
    Device,
    DeviceSession,
    WaitlistEntry,
    User,
)

# ---------------- Pydantic models for admin API ----------------

class AdminDevice(BaseModel):
    id: int
    device_type: str
    status: str


class AdminSession(BaseModel):
    id: int
    device_id: int
    device_type: str
    student_id: str
    name: Optional[str]
    email: Optional[str]
    start_time: datetime
    expiry_time: datetime
    remaining_minutes: int


class AdminWaitlistEntry(BaseModel):
    id: int
    device_type: str
    position: int
    student_id: str
    name: Optional[str]
    email: Optional[str]
    created_at: datetime


class AdminOverview(BaseModel):
    devices: List[AdminDevice]
    sessions: List[AdminSession]
    waitlist: List[AdminWaitlistEntry]


# ---------------- FastAPI app for admin dashboard ----------------

admin_app = FastAPI(title="Gaming Lab Admin Dashboard")


@admin_app.get("/overview", response_model=AdminOverview)
def admin_overview(db: Session = Depends(get_db)):
    """
    Returns the full state for admin:
    - all devices
    - all active sessions
    - current waitlist
    """
    refresh_state(db)
    now = datetime.now()

    devices = db.query(Device).order_by(Device.device_type, Device.id).all()
    sessions = db.query(DeviceSession).filter_by(active=True).order_by(
        DeviceSession.start_time
    ).all()
    waitlist = db.query(WaitlistEntry).filter_by(active=True).order_by(
        WaitlistEntry.device_type, WaitlistEntry.position
    ).all()

    dev_models = [
        AdminDevice(id=d.id, device_type=d.device_type, status=d.status)
        for d in devices
    ]

    sess_models: List[AdminSession] = []
    for s in sessions:
        remaining = max(0, int((s.expiry_time - now).total_seconds() // 60))
        sess_models.append(
            AdminSession(
                id=s.id,
                device_id=s.device_id,
                device_type=s.device_type,
                student_id=s.user.student_id if s.user else "",
                name=s.user.name if s.user else None,
                email=s.user.email if s.user else None,
                start_time=s.start_time,
                expiry_time=s.expiry_time,
                remaining_minutes=remaining,
            )
        )

    wl_models: List[AdminWaitlistEntry] = []
    for w in waitlist:
        wl_models.append(
            AdminWaitlistEntry(
                id=w.id,
                device_type=w.device_type,
                position=w.position,
                student_id=w.user.student_id if w.user else "",
                name=w.user.name if w.user else None,
                email=w.user.email if w.user else None,
                created_at=w.created_at,
            )
        )

    return AdminOverview(
        devices=dev_models,
        sessions=sess_models,
        waitlist=wl_models,
    )


@admin_app.post("/devices/{device_id}/end-session")
def admin_end_session(device_id: int, db: Session = Depends(get_db)):
    """
    Admin action: manually end a session on a given device_id.
    This mirrors the logic in main.py:
      - mark session inactive
      - free the device
      - call refresh_state() so the next person in waitlist (if any) is auto-assigned.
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

    # auto-assign next person in waitlist if any
    refresh_state(db)

    return {"message": "Session ended and device freed", "device_type": device.device_type}


@admin_app.get("/", response_class=HTMLResponse)
def admin_page():
    """
    Admin dashboard UI.
    Calls:
      - GET /overview
      - POST /devices/{device_id}/end-session
    on this same admin_app.
    """
    html = """
    <!DOCTYPE html>
    <html>
    <head>
        <title>Gaming Lab – Admin Dashboard</title>
        <meta charset="UTF-8" />
        <style>
            body { font-family: Arial, sans-serif; margin: 0; padding: 0; background-color: #f5f5f5; }
            .container { max-width: 1100px; margin: 20px auto; background: #ffffff;
                         padding: 20px 25px 30px 25px; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.1); }
            h1 { margin-top: 0; }
            h2 { margin-top: 25px; border-bottom: 1px solid #ddd; padding-bottom: 5px; }
            table { width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 0.9rem; }
            th, td { border: 1px solid #ddd; padding: 6px 8px; text-align: left; }
            th { background-color: #f0f0f0; }
            button { padding: 4px 8px; border: none; border-radius: 4px; cursor: pointer;
                     background-color: #d32f2f; color: white; font-size: 0.85rem; }
            button:hover { background-color: #b71c1c; }
            .refresh-btn { margin-top: 5px; padding: 6px 10px; background-color: #1976d2; }
            .refresh-btn:hover { background-color: #145aa3; }
            .top-links { font-size: 0.85rem; margin-bottom: 10px; }
            .top-links a { color: #1976d2; text-decoration: none; }
            .top-links a:hover { text-decoration: underline; }
            .small { font-size: 0.8rem; color: #666; }
        </style>
    </head>
    <body>
        <div class="container">
            <div class="top-links">
                <span class="small">This is a separate admin app (port may differ from student app).</span>
            </div>
            <h1>Gaming Lab – Admin Dashboard</h1>
            <p class="small">
                View all devices, active sessions, and waitlist. Use "End session" to free a device early.
            </p>

            <h2>Devices</h2>
            <button class="refresh-btn" onclick="loadOverview()">Refresh</button>
            <table id="devicesTable">
                <thead>
                    <tr><th>ID</th><th>Type</th><th>Status</th></tr>
                </thead>
                <tbody></tbody>
            </table>

            <h2>Active Sessions</h2>
            <table id="sessionsTable">
                <thead>
                    <tr>
                        <th>Session ID</th><th>Device ID</th><th>Type</th>
                        <th>Student ID</th><th>Name</th><th>Email</th>
                        <th>Start</th><th>Expiry</th><th>Remaining (min)</th><th>Action</th>
                    </tr>
                </thead>
                <tbody></tbody>
            </table>

            <h2>Waitlist</h2>
            <table id="waitlistTable">
                <thead>
                    <tr>
                        <th>ID</th><th>Type</th><th>Position</th>
                        <th>Student ID</th><th>Name</th><th>Email</th><th>Joined</th>
                    </tr>
                </thead>
                <tbody></tbody>
            </table>
        </div>

        <script>
            const baseUrl = window.location.origin;

            function fmtDateTime(iso) {
                if (!iso) return "";
                const d = new Date(iso);
                return d.toLocaleString();
            }

            async function loadOverview() {
                try {
                    const resp = await fetch(baseUrl + "/overview");
                    if (!resp.ok) {
                        alert("Error " + resp.status + " loading overview");
                        return;
                    }
                    const data = await resp.json();
                    renderDevices(data.devices);
                    renderSessions(data.sessions);
                    renderWaitlist(data.waitlist);
                } catch (err) {
                    alert("Error loading overview: " + err);
                }
            }

            function renderDevices(devices) {
                const tbody = document.querySelector("#devicesTable tbody");
                tbody.innerHTML = "";
                for (const d of devices) {
                    const tr = document.createElement("tr");
                    tr.innerHTML =
                        "<td>" + d.id + "</td>" +
                        "<td>" + d.device_type + "</td>" +
                        "<td>" + d.status + "</td>";
                    tbody.appendChild(tr);
                }
            }

            function renderSessions(sessions) {
                const tbody = document.querySelector("#sessionsTable tbody");
                tbody.innerHTML = "";
                for (const s of sessions) {
                    const tr = document.createElement("tr");
                    tr.innerHTML =
                        "<td>" + s.id + "</td>" +
                        "<td>" + s.device_id + "</td>" +
                        "<td>" + s.device_type + "</td>" +
                        "<td>" + s.student_id + "</td>" +
                        "<td>" + (s.name || "") + "</td>" +
                        "<td>" + (s.email || "") + "</td>" +
                        "<td>" + fmtDateTime(s.start_time) + "</td>" +
                        "<td>" + fmtDateTime(s.expiry_time) + "</td>" +
                        "<td>" + s.remaining_minutes + "</td>" +
                        "<td><button onclick='endSession(" + s.device_id +
                        ")'>End session</button></td>";
                    tbody.appendChild(tr);
                }
            }

            function renderWaitlist(waitlist) {
                const tbody = document.querySelector("#waitlistTable tbody");
                tbody.innerHTML = "";
                for (const w of waitlist) {
                    const tr = document.createElement("tr");
                    tr.innerHTML =
                        "<td>" + w.id + "</td>" +
                        "<td>" + w.device_type + "</td>" +
                        "<td>" + w.position + "</td>" +
                        "<td>" + w.student_id + "</td>" +
                        "<td>" + (w.name || "") + "</td>" +
                        "<td>" + (w.email || "") + "</td>" +
                        "<td>" + fmtDateTime(w.created_at) + "</td>";
                    tbody.appendChild(tr);
                }
            }

            async function endSession(deviceId) {
                if (!confirm("End session on device " + deviceId + "?")) return;
                try {
                    const resp = await fetch(baseUrl + "/devices/" + deviceId + "/end-session", {
                        method: "POST"
                    });
                    if (!resp.ok) {
                        const txt = await resp.text();
                        alert("Error " + resp.status + ": " + txt);
                        return;
                    }
                    await loadOverview();
                } catch (err) {
                    alert("Error ending session: " + err);
                }
            }

            window.onload = loadOverview;
        </script>
    </body>
    </html>
    """
    return HTMLResponse(html)


# ------------ Run this admin app separately ------------
if __name__ == "__main__":
    import uvicorn
    uvicorn.run("admin_dashboard:admin_app", host="127.0.0.1", port=8001, reload=True)
