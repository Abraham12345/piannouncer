#!/usr/bin/env python3
import os
import json
import uuid
import subprocess
import time
from pathlib import Path
from flask import Flask, render_template, request, redirect, url_for, flash, send_from_directory
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from datetime import datetime
import pytz

# Config
# Config (desktop dev version)
BASE_DIR = Path(__file__).parent.resolve()
UPLOAD_DIR = BASE_DIR / "uploads"
SCHEDULE_FILE = BASE_DIR / "schedule.json"
LOCK_FILE = BASE_DIR / "play.lock"

ALLOWED_EXT = {".mp3", ".wav", ".ogg"}

app = Flask(__name__, template_folder=str(BASE_DIR / "templates"))
app.secret_key = "replace-with-a-better-secret"

# Timezone (local system)
LOCAL_TZ = pytz.timezone("Asia/Damascus")  # Change to your local timezone

# Ensure folders/files exist
os.makedirs(UPLOAD_DIR, exist_ok=True)
if not os.path.exists(SCHEDULE_FILE):
    empty_schedule = {d: [] for d in ["monday","tuesday","wednesday","thursday","friday","saturday","sunday"]}
    with open(SCHEDULE_FILE, "w") as f:
        json.dump(empty_schedule, f, indent=2)

def load_schedule():
    with open(SCHEDULE_FILE, "r") as f:
        return json.load(f)

def save_schedule(schedule):
    with open(SCHEDULE_FILE, "w") as f:
        json.dump(schedule, f, indent=2)

def allowed_filename(fname):
    ext = Path(fname).suffix.lower()
    return ext in ALLOWED_EXT

def sanitize_filename(fname):
    name = Path(fname).name.strip().replace(" ", "_")
    safe = "".join(c for c in name if c.isalnum() or c in ("-", "_", "."))
    if Path(safe).suffix == "":
        safe += Path(name).suffix
    return safe

def get_alsa_devices():
    devices = []
    try:
        res = subprocess.run(["aplay", "-L"], capture_output=True, text=True, check=True)
        for line in res.stdout.splitlines():
            line = line.strip()
            if not line:
                continue
            if line.startswith("null"):
                continue
            if line.startswith("default"):
                devices.append("default")
            elif ":" in line:
                devices.append(line)
    except Exception as e:
        print("aplay -L failed:", e)
    # dedup
    out, seen = [], set()
    for d in devices:
        if d not in seen:
            out.append(d); seen.add(d)
    return out

# def play_on_all_devices(path):
    path = str(Path(path).expanduser())
    if not os.path.exists(path):
        print("File not found:", path)
        return

    if os.path.exists(LOCK_FILE):
        print("Playback already running, skipping.")
        return
    with open(LOCK_FILE, "w") as f:
        f.write(str(time.time()))

    try:
        devices = get_alsa_devices()
        if not devices:
            subprocess.Popen(["mpg123", "-q", path])
            print("Playing on default with mpg123:", path)
            return
        for dev in devices:
            try:
                if dev == "default":
                    subprocess.Popen(["mpg123", "-q", path])
                else:
                    subprocess.Popen(["mpg123", "-q", "-a", dev, path])
                print(f"Started mpg123 for {dev} -> {path}")
            except Exception as e:
                print(f"Failed to start player for {dev}: {e}")
    finally:
        time.sleep(2)
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)

def play_on_all_devices(path):
    path = str(Path(path).expanduser())
    if not os.path.exists(path):
        print("File not found:", path)
        return

    # Simplified playback for desktop prototyping
    try:
        subprocess.Popen(["ffplay", "-nodisp", "-autoexit", path])
        print("Playing:", path)
    except Exception as e:
        print("Playback failed:", e)

# === APScheduler ===
scheduler = BackgroundScheduler(timezone=LOCAL_TZ)

def reload_jobs():
    scheduler.remove_all_jobs()
    schedule = load_schedule()
    for day, jobs in schedule.items():
        # Sort jobs by time
        jobs_sorted = sorted(jobs, key=lambda j: j["time"])
        schedule[day] = jobs_sorted
        for job in jobs_sorted:
            t = job["time"]
            file = job["file"]
            job_id = job["id"]
            hour, minute = map(int, t.split(":"))
            scheduler.add_job(
                play_on_all_devices,
                CronTrigger(
                    day_of_week=day[:3],
                    hour=hour,
                    minute=minute,
                    timezone=LOCAL_TZ
                ),
                args=[str(Path(UPLOAD_DIR) / file)],
                id=job_id,
                replace_existing=True
            )
    save_schedule(schedule)
    print("Jobs loaded:", scheduler.get_jobs())

reload_jobs()
scheduler.start()

# === Routes ===
@app.route("/")
def index():
    schedule = load_schedule()
    # Sort each day's jobs for display
    for day in schedule:
        schedule[day] = sorted(schedule[day], key=lambda j: j["time"])
    audio_files = sorted([f for f in os.listdir(UPLOAD_DIR) if allowed_filename(f)])
    days = ["monday","tuesday","wednesday","thursday","friday","saturday","sunday"]
    now = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S")
    return render_template("index.html",
                           schedule=schedule,
                           audio_files=audio_files,
                           days=days,
                           now=now)

@app.route("/upload", methods=["POST"])
def upload():
    if "file" not in request.files:
        flash("No file part", "error")
        return redirect(url_for("index"))
    f = request.files["file"]
    if f.filename == "":
        flash("No selected file", "error")
        return redirect(url_for("index"))
    if not allowed_filename(f.filename):
        flash("Unsupported file type", "error")
        return redirect(url_for("index"))
    safe = sanitize_filename(f.filename)
    dest = Path(UPLOAD_DIR) / safe
    f.save(str(dest))
    flash(f"Uploaded: {safe}", "success")
    return redirect(url_for("index"))

@app.route("/add", methods=["POST"])
def add():
    day = request.form.get("day")
    time_ = request.form.get("time")
    audio_file = request.form.get("audio_file")
    if not (day and time_ and audio_file):
        flash("Missing fields", "error")
        return redirect(url_for("index"))
    schedule = load_schedule()
    job_id = str(uuid.uuid4())
    schedule.setdefault(day, []).append({"id": job_id, "time": time_, "file": audio_file})
    save_schedule(schedule)
    reload_jobs()
    flash("Added schedule", "success")
    return redirect(url_for("index"))

@app.route("/delete/<day>/<job_id>")
def delete(day, job_id):
    schedule = load_schedule()
    schedule[day] = [j for j in schedule.get(day, []) if j.get("id") != job_id]
    save_schedule(schedule)
    reload_jobs()
    flash("Deleted entry", "success")
    return redirect(url_for("index"))

@app.route("/test", methods=["POST"])
def test_audio():
    filename = request.form.get("file")
    path = Path(UPLOAD_DIR) / filename
    if not path.exists():
        flash("File not found: " + filename, "error")
    else:
        play_on_all_devices(str(path))
        flash("Testing: " + filename, "success")
    return redirect(url_for("index"))

@app.route("/uploads/<path:filename>")
def uploaded_file(filename):
    return send_from_directory(UPLOAD_DIR, filename)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5001)
