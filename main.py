import os
import sys
import time
import sqlite3
import platform
import subprocess
import threading
from datetime import datetime
import psutil
import webview

try:
    import win32gui
    import win32process
    import winreg
except ImportError:
    win32gui = None

try:
    import GPUtil
except ImportError:
    GPUtil = None

APP_NAME = "HIMAN-Command-Center"
DATA_DIR = os.path.join(os.path.expanduser("~"), ".himan_command_center")
os.makedirs(DATA_DIR, exist_ok=True)
DB_PATH = os.path.join(DATA_DIR, "himan_workspace.db")


def get_resource_path(relative_path):
    if hasattr(sys, "_MEIPASS"):
        return os.path.join(sys._MEIPASS, relative_path)
    return os.path.join(os.path.abspath("."), relative_path)


def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""CREATE TABLE IF NOT EXISTS app_usage (
        date TEXT,
        app_name TEXT,
        seconds INTEGER,
        PRIMARY KEY (date, app_name)
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS pathway (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        date TEXT,
        timestamp TEXT,
        app_name TEXT,
        window_title TEXT
    )""")
    c.execute("""CREATE TABLE IF NOT EXISTS user_data (
        key TEXT PRIMARY KEY,
        value TEXT
    )""")
    conn.commit()
    conn.close()


class BackgroundTracker:
    def __init__(self):
        self.running = True
        self.last_title = ""
        self.hardware_specs = self.detect_hardware_specs()

    def detect_hardware_specs(self):
        cpu_name = platform.processor() or "Unknown CPU"
        try:
            if os.name == "nt":
                out = subprocess.check_output("wmic cpu get name", shell=True).decode().strip().split("\n")
                if len(out) > 1:
                    cpu_name = out[1].strip()
        except Exception:
            pass

        gpu_name = "Integrated / Standard GPU"
        try:
            if GPUtil:
                gpus = GPUtil.getGPUs()
                if gpus:
                    gpu_name = gpus[0].name
            elif os.name == "nt":
                out = subprocess.check_output("wmic path win32_VideoController get name", shell=True).decode().strip().split("\n")
                names = [line.strip() for line in out[1:] if line.strip()]
                if names:
                    gpu_name = names[-1]
        except Exception:
            pass

        total_ram_gb = round(psutil.virtual_memory().total / (1024 ** 3), 1)
        device_type = "Laptop" if psutil.sensors_battery() is not None else "Desktop PC"
        return {
            "device_type": device_type,
            "hostname": platform.node(),
            "os": f"{platform.system()} {platform.release()}",
            "cpu": cpu_name,
            "gpu": gpu_name,
            "ram_total": f"{total_ram_gb} GB"
        }

    def get_active_window(self):
        if not win32gui:
            return "Workspace", "HIMAN Command Center"
        try:
            hwnd = win32gui.GetForegroundWindow()
            title = win32gui.GetWindowText(hwnd)
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            proc = psutil.Process(pid)
            app_name = proc.name().replace(".exe", "")
            return app_name, title
        except Exception:
            return "System", "Desktop"

    def track_loop(self):
        while self.running:
            today = datetime.now().strftime("%Y-%m-%d")
            now_str = datetime.now().strftime("%I:%M:%S %p")
            app_name, title = self.get_active_window()

            if app_name and app_name != "System":
                conn = sqlite3.connect(DB_PATH)
                c = conn.cursor()
                c.execute("""INSERT INTO app_usage (date, app_name, seconds)
                             VALUES (?, ?, 1)
                             ON CONFLICT(date, app_name)
                             DO UPDATE SET seconds = seconds + 1""", (today, app_name))

                if title and title != self.last_title and len(title.strip()) > 1:
                    self.last_title = title
                    c.execute("INSERT INTO pathway (date, timestamp, app_name, window_title) VALUES (?, ?, ?, ?)",
                              (today, now_str, app_name, title[:120]))
                conn.commit()
                conn.close()

            time.sleep(1)


class Api:
    def __init__(self, tracker):
        self.tracker = tracker
        self.window = None

    def set_window(self, window):
        self.window = window

    def get_live_stats(self):
        cpu_pct = psutil.cpu_percent(interval=None)
        ram = psutil.virtual_memory()
        uptime_sec = int(time.time() - psutil.boot_time())
        hrs, rem = divmod(uptime_sec, 3600)
        mins, secs = divmod(rem, 60)

        drives = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts or part.fstype == "":
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
                drives.append({
                    "mount": part.mountpoint.replace("\\", ""),
                    "total_gb": round(usage.total / (1024 ** 3), 1),
                    "used_gb": round(usage.used / (1024 ** 3), 1),
                    "free_gb": round(usage.free / (1024 ** 3), 1),
                    "percent": usage.percent
                })
            except Exception:
                pass

        gpu_temp = None
        gpu_load = None
        if GPUtil:
            try:
                gpus = GPUtil.getGPUs()
                if gpus:
                    gpu_temp = round(gpus[0].temperature, 1)
                    gpu_load = round(gpus[0].load * 100, 1)
            except Exception:
                pass

        battery_info = None
        bat = psutil.sensors_battery()
        if bat:
            battery_info = {"percent": bat.percent, "plugged": bat.power_plugged}

        procs = []
        for p in psutil.process_iter(["pid", "name", "memory_info"]):
            try:
                mem_mb = round(p.info["memory_info"].rss / (1024 * 1024), 1)
                if mem_mb > 35:
                    procs.append({"pid": p.info["pid"], "name": p.info["name"], "mem_mb": mem_mb})
            except Exception:
                pass
        procs.sort(key=lambda x: x["mem_mb"], reverse=True)

        active_app, active_title = self.tracker.get_active_window()
        chrome_tab = active_title.replace(" - Google Chrome", "") if "Chrome" in active_title else None

        today = datetime.now().strftime("%Y-%m-%d")
        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("SELECT app_name, seconds FROM app_usage WHERE date = ? ORDER BY seconds DESC LIMIT 10", (today,))
        usage_rows = [{"app": r[0], "seconds": r[1]} for r in c.fetchall()]

        c.execute("SELECT timestamp, app_name, window_title FROM pathway WHERE date = ? ORDER BY id DESC LIMIT 25", (today,))
        pathway_rows = [{"time": r[0], "app": r[1], "title": r[2]} for r in c.fetchall()]
        conn.close()

        overheating = (gpu_temp is not None and gpu_temp >= 80) or (cpu_pct >= 95)

        return {
            "specs": self.tracker.hardware_specs,
            "uptime": f"{hrs:02d}h {mins:02d}m {secs:02d}s",
            "cpu_percent": cpu_pct,
            "ram_percent": ram.percent,
            "ram_used": round(ram.used / (1024 ** 3), 1),
            "ram_total": round(ram.total / (1024 ** 3), 1),
            "gpu_temp": gpu_temp,
            "gpu_load": gpu_load,
            "battery": battery_info,
            "overheating": overheating,
            "drives": drives,
            "processes": procs[:15],
            "active_app": active_app,
            "active_title": active_title,
            "chrome_tab": chrome_tab,
            "app_usage": usage_rows,
            "pathway": pathway_rows,
            "startup_enabled": self.check_startup()
        }

    def kill_process(self, pid):
        try:
            psutil.Process(int(pid)).terminate()
            return {"ok": True}
        except Exception as e:
            return {"ok": False, "error": str(e)}

    def clean_temp_files(self):
        temp_dir = os.environ.get("TEMP")
        deleted = 0
        if temp_dir and os.path.exists(temp_dir):
            for item in os.listdir(temp_dir):
                path = os.path.join(temp_dir, item)
                try:
                    if os.path.isfile(path):
                        os.unlink(path)
                        deleted += 1
                except Exception:
                    pass
        return {"deleted": deleted}

    def check_startup(self):
        if os.name != "nt":
            return False
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
            winreg.QueryValueEx(key, APP_NAME)
            winreg.CloseKey(key)
            return True
        except Exception:
            return False

    def toggle_startup(self):
        if os.name != "nt":
            return False
        enabled = self.check_startup()
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
        if enabled:
            winreg.DeleteValue(key, APP_NAME)
            winreg.CloseKey(key)
            return False
        else:
            exe_path = sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__)
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, f'"{exe_path}"')
            winreg.CloseKey(key)
            return True

    def toggle_compact_mode(self, compact):
        if self.window:
            if compact:
                self.window.resize(420, 230)
            else:
                self.window.resize(1240, 780)
        return True


if __name__ == "__main__":
    init_db()
    tracker = BackgroundTracker()
    t = threading.Thread(target=tracker.track_loop, daemon=True)
    t.start()

    api = Api(tracker)
    html_file = get_resource_path(os.path.join("ui", "index.html"))
    if not os.path.exists(html_file):
        html_file = get_resource_path("index.html")
    window = webview.create_window(
        "HIMAN Command Center",
        url=html_file,
        js_api=api,
        width=1240,
        height=780,
        min_size=(380, 210),
        background_color="#0b1120"
    )
    api.set_window(window)
    webview.start()
