import os
import re
import sys
import time
import json
import threading
import subprocess
from collections import deque
from dotenv import load_dotenv
from vmos_client import VMOSCloudAPI
from bot_test import get_all_vmos_devices, get_connected_adb_devices, ACCOUNTS_FILE, DEFAULT_FIRST_NAME, DEFAULT_PASSWORD

load_dotenv()

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BOT_DIR = os.path.dirname(os.path.abspath(__file__))
BOT_SCRIPT = os.path.join(BOT_DIR, "bot_test.py")
ENV_FILE = os.path.join(BOT_DIR, ".env")


class TelegramBotController:
    def __init__(self, token: str, admin_ids: set[int]):
        self.token = token
        self.admin_ids = admin_ids
        self.base_url = f"https://api.telegram.org/bot{token}"
        self.session = __import__("requests").Session()
        self.offset = 0

        self.job_lock = threading.Lock()
        self.proc: subprocess.Popen | None = None
        self.job_chat_id: int | None = None
        self.job_meta: dict = {}
        self.recent_logs: deque[str] = deque(maxlen=25)
        self.user_wizards: dict[int, dict] = {}
        self.dashboard_msg_id: int | None = None
        self.dashboard_last_edit: float = 0.0
        self.dashboard_last_text: str = ""
        self.job_start_ts: float = 0.0
        self.created_accounts: list[str] = []
        self.device_states: dict[str, tuple[int, str]] = {}
        self.last_alert: str = ""
        self.custom_first_name: str = DEFAULT_FIRST_NAME
        self.custom_password: str = DEFAULT_PASSWORD

    def api_call(self, method: str, payload: dict | None = None, files: dict | None = None, timeout: int = 35) -> dict:
        url = f"{self.base_url}/{method}"
        try:
            if files:
                r = self.session.post(url, data=payload or {}, files=files, timeout=timeout)
            else:
                r = self.session.post(url, json=payload or {}, timeout=timeout)
            return r.json()
        except Exception as e:
            print(f"[TG-ERR] {method}: {e}", flush=True)
            return {"ok": False, "error": str(e)}

    def send_msg(self, chat_id: int, text: str, reply_markup: dict | None = None) -> dict:
        payload: dict = {"chat_id": chat_id, "text": text[:4000]}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return self.api_call("sendMessage", payload)

    def edit_msg(self, chat_id: int, message_id: int, text: str, reply_markup: dict | None = None) -> dict:
        payload: dict = {"chat_id": chat_id, "message_id": message_id, "text": text[:4000]}
        if reply_markup:
            payload["reply_markup"] = reply_markup
        return self.api_call("editMessageText", payload)

    @staticmethod
    def make_green_bar(pct: int, width: int = 10) -> str:
        pct = max(0, min(100, pct))
        filled = round((pct / 100.0) * width)
        return ("🟩" * filled) + ("⬜" * (width - filled)) + f" {pct}%"

    def send_doc(self, chat_id: int, file_path: str, caption: str = "") -> dict:
        if not os.path.isfile(file_path):
            return self.send_msg(chat_id, "❌ File tidak ditemukan.")
        with open(file_path, "rb") as f:
            return self.api_call("sendDocument", payload={"chat_id": chat_id, "caption": caption[:1000]}, files={"document": f})

    def answer_cb(self, cb_id: str, text: str = ""):
        self.api_call("answerCallbackQuery", {"callback_query_id": cb_id, "text": text})

    def register_bot_commands(self):
        """Daftarkan perintah ke tombol Menu (titik 3 / garis menu) Telegram via setMyCommands."""
        commands = [
            {"command": "start", "description": "Buka menu & panel kontrol bot"},
            {"command": "farm", "description": "Mulai buat akun (wizard 5 langkah)"},
            {"command": "status", "description": "Cek device VMOS, sisa sewa & status job"},
            {"command": "stop", "description": "Hentikan proses farm yang sedang jalan"},
            {"command": "accounts", "description": "Lihat total & 10 akun terakhir"},
            {"command": "export", "description": "Download file accounts.txt"},
            {"command": "adb", "description": "Cek HP fisik ADB yang terhubung"},
            {"command": "logs", "description": "Lihat 20 baris log terakhir"},
            {"command": "cancel", "description": "Batalkan input wizard"},
        ]
        res = self.api_call("setMyCommands", {"commands": commands})
        if res.get("ok"):
            print("📋 Menu perintah Telegram (/start, /farm, /status, dll.) terdaftar!", flush=True)

    def main_menu_markup(self) -> dict:
        return {
            "inline_keyboard": [
                [
                    {"text": "🚀 Mulai Farm (Wizard)", "callback_data": "cmd_wizard"},
                    {"text": "📊 Status VMOS & Job", "callback_data": "cmd_status"},
                ],
                [
                    {"text": f"⚙️ Nama|Pass ({self.custom_first_name})", "callback_data": "cmd_set_cred"},
                    {"text": "🔑 Setting VMOS Key", "callback_data": "cmd_set_vmos"},
                ],
                [
                    {"text": "📄 Akun Tersimpan", "callback_data": "cmd_accounts"},
                    {"text": "📥 Export accounts.txt", "callback_data": "cmd_export"},
                ],
                [
                    {"text": "📱 Cek ADB HP Asli", "callback_data": "cmd_adb"},
                    {"text": "🛑 Stop Job", "callback_data": "cmd_stop"},
                ],
            ]
        }

    def target_menu_markup(self) -> dict:
        return {
            "inline_keyboard": [
                [
                    {"text": "1", "callback_data": "wiz_target_1"},
                    {"text": "5", "callback_data": "wiz_target_5"},
                    {"text": "10", "callback_data": "wiz_target_10"},
                ],
                [
                    {"text": "25", "callback_data": "wiz_target_25"},
                    {"text": "∞ Tanpa Batas", "callback_data": "wiz_target_0"},
                ],
                [
                    {"text": "✏️ Custom", "callback_data": "wiz_target_custom"},
                    {"text": "❌ Batal", "callback_data": "wiz_cancel"},
                ],
            ]
        }

    def cred_menu_markup(self) -> dict:
        return {
            "inline_keyboard": [
                [
                    {"text": f"✅ Pakai: {self.custom_first_name}|{self.custom_password}", "callback_data": "wiz_cred_default"},
                ],
                [
                    {"text": "✏️ Ubah (nama|pass)", "callback_data": "wiz_cred_custom"},
                    {"text": "❌ Batal", "callback_data": "wiz_cancel"},
                ],
            ]
        }

    def adb_menu_markup(self) -> dict:
        return {
            "inline_keyboard": [
                [
                    {"text": "✅ Ya (y)", "callback_data": "wiz_adb_y"},
                    {"text": "❌ Tidak (n)", "callback_data": "wiz_adb_n"},
                ],
                [
                    {"text": "❌ Batal", "callback_data": "wiz_cancel"},
                ],
            ]
        }

    @staticmethod
    def parse_name_pass(raw: str) -> tuple[bool, str, str, str]:
        if "|" not in raw:
            return False, "", "", "⚠️ Format harus `nama|pass` (contoh: `budi|rahasia123`)."
        nama, pw = [p.strip() for p in raw.split("|", 1)]
        if not nama or not nama.replace(" ", "").isalpha():
            return False, "", "", "⚠️ Nama harus berupa huruf saja (contoh: `budi|rahasia123`)."
        if len(pw) < 8:
            return False, "", "", "⚠️ Password minimal 8 karakter (contoh: `budi|rahasia123`)."
        return True, nama, pw, ""

    @staticmethod
    def parse_vmos_keys(raw: str) -> tuple[bool, str, str, str]:
        if "|" not in raw:
            return False, "", "", "⚠️ Format harus `access_key|secret_key`."
        ak, sk = [p.strip() for p in raw.split("|", 1)]
        if len(ak) < 8 or len(sk) < 8 or " " in ak or " " in sk:
            return False, "", "", "⚠️ Access Key & Secret Key tidak valid (minimal 8 karakter tanpa spasi)."
        return True, ak, sk, ""

    @staticmethod
    def mask_key(val: str) -> str:
        if not val:
            return "(kosong)"
        if len(val) <= 8:
            return "*" * len(val)
        return f"{val[:4]}...{val[-4:]}"

    @staticmethod
    def update_env_vars(updates: dict[str, str]):
        lines: list[str] = []
        if os.path.isfile(ENV_FILE):
            with open(ENV_FILE, "r", encoding="utf-8") as f:
                lines = f.read().splitlines()

        remaining = dict(updates)
        new_lines: list[str] = []
        for line in lines:
            stripped = line.strip()
            if stripped and not stripped.startswith("#") and "=" in stripped:
                k = stripped.split("=", 1)[0].strip()
                if k in remaining:
                    new_lines.append(f"{k}={remaining.pop(k)}")
                    continue
            new_lines.append(line)

        for k, v in remaining.items():
            new_lines.append(f"{k}={v}")

        with open(ENV_FILE, "w", encoding="utf-8") as f:
            f.write("\n".join(new_lines) + "\n")

        for k, v in updates.items():
            os.environ[k] = v

    def is_authorized(self, user_id: int) -> bool:
        if not self.admin_ids:
            return True
        return user_id in self.admin_ids

    def is_running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def build_status_text(self) -> str:
        lines = ["📊 STATUS BOT GMAIL FARM VMOS", ""]
        try:
            api = VMOSCloudAPI()
            ok, devs, err = get_all_vmos_devices(api)
            if ok:
                lines.append(f"✅ API VMOS: Terhubung ({len(devs)} device)")
                for idx, d in enumerate(devs, 1):
                    code = d["padCode"]
                    name = d.get("padName", "VMOS")
                    st = api.get_pad_status(code)
                    st_label = api.PAD_STATUS_LABELS.get(st, f"Status-{st}")
                    rem_m = api.get_remaining_minutes(code)
                    rh, rm = divmod(int(rem_m), 60)
                    icon = "✅" if st == 10 else "⏳"
                    lines.append(f"  {idx}. {icon} {name} ({code})\n      Status: {st_label} | Sewa: {rh}j {rm}m")
            else:
                lines.append(f"❌ API VMOS Error: {err}")
        except Exception as e:
            lines.append(f"❌ API VMOS Error: {e}")

        lines.append("")
        adb_devs = get_connected_adb_devices()
        if adb_devs:
            lines.append(f"📱 ADB HP Fisik: {len(adb_devs)} aktif ({', '.join(adb_devs)})")
        else:
            lines.append("📱 ADB HP Fisik: Tidak ada yang terhubung")

        lines.append("")
        if self.is_running():
            lines.append(
                f"⚙️ Job Berjalan: Target={self.job_meta.get('target', '?')} | "
                f"Phone={self.job_meta.get('phones', '?')} | Nama={self.job_meta.get('first_name', '?')}"
            )
            if self.recent_logs:
                tail = "\n".join(list(self.recent_logs)[-6:])
                lines.append(f"\n📝 Log Terakhir:\n{tail}")
        else:
            lines.append("💤 Job: Standby (tidak ada proses berjalan)")

        return "\n".join(lines)

    def start_farm_job(
        self,
        chat_id: int,
        target: int,
        phones: str,
        first_name: str,
        password: str,
        use_adb: bool,
    ) -> str:
        with self.job_lock:
            if self.is_running():
                return "⚠️ Masih ada proses farm yang berjalan! Gunakan /stop dulu sebelum mulai baru."

            # Siapkan jawaban untuk 5 pertanyaan interaktif bot_test.py + konfirmasi 'y'
            fn_ans = f"y\n{first_name}" if first_name != DEFAULT_FIRST_NAME else "n"
            pw_ans = f"y\n{password}" if password != DEFAULT_PASSWORD else "n"
            adb_ans = "y" if use_adb else "n"

            # Cek jumlah device untuk menyesuaikan apakah pertanyaan 2 muncul
            try:
                api = VMOSCloudAPI()
                _, devs, _ = get_all_vmos_devices(api)
                total_devs = len(devs)
            except Exception:
                total_devs = 1

            if total_devs > 1:
                stdin_payload = f"{target}\n{phones}\n{fn_ans}\n{pw_ans}\n{adb_ans}\ny\n"
            else:
                stdin_payload = f"{target}\n{fn_ans}\n{pw_ans}\n{adb_ans}\ny\n"

            self.recent_logs.clear()
            self.created_accounts.clear()
            self.device_states.clear()
            self.last_alert = ""
            self.job_start_ts = time.time()
            self.dashboard_last_edit = 0.0
            self.dashboard_last_text = ""
            self.job_chat_id = chat_id
            self.job_meta = {
                "target_num": target,
                "target": "Unlimited" if target == 0 else str(target),
                "phones": phones,
                "first_name": first_name,
                "password": password,
                "adb": "YA" if use_adb else "TIDAK",
            }

            init_text = self.render_dashboard(finished=False)
            sent = self.send_msg(
                chat_id,
                init_text,
                reply_markup={"inline_keyboard": [[{"text": "🛑 Stop Job", "callback_data": "cmd_stop"}, {"text": "📊 Status", "callback_data": "cmd_status"}]]},
            )
            self.dashboard_msg_id = (sent.get("result") or {}).get("message_id")
            self.dashboard_last_text = init_text
            self.dashboard_last_edit = time.time()

            env = os.environ.copy()
            env["PYTHONIOENCODING"] = "utf-8"

            self.proc = subprocess.Popen(
                [sys.executable, "-u", BOT_SCRIPT, "--farm"],
                cwd=BOT_DIR,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )

            threading.Thread(
                target=self._stream_job_output,
                args=(self.proc, stdin_payload, chat_id),
                daemon=True,
            ).start()

            return ""

    def render_dashboard(self, finished: bool = False, finish_title: str = "🏁 FARM SELESAI!") -> str:
        target_num = int(self.job_meta.get("target_num", 0))
        done_num = len(self.created_accounts)
        elapsed = int(max(0, time.time() - self.job_start_ts)) if self.job_start_ts else 0
        em, es = divmod(elapsed, 60)
        eh, em = divmod(em, 60)
        dur_str = f"{eh:02d}j {em:02d}m {es:02d}d" if eh > 0 else f"{em:02d}m {es:02d}d"

        if target_num > 0:
            pct_total = min(100, int((done_num / target_num) * 100))
            total_line = f"📊 Total Akun : {done_num} / {target_num} ({pct_total}%)\n{self.make_green_bar(pct_total)}"
        else:
            total_line = f"📊 Total Akun : {done_num} / ∞ (Unlimited)"

        header = finish_title if finished else "🚀 FARM SEDANG BERJALAN"
        lines = [
            header,
            "",
            total_line,
            "",
            "⚙️ Konfigurasi:",
            f"• Phone VMOS : {self.job_meta.get('phones', '?')} | Nama: {self.job_meta.get('first_name', '?')}",
            f"• Password   : {self.job_meta.get('password', '?')} | ADB: {self.job_meta.get('adb', '?')}",
            f"• Durasi     : {dur_str}",
        ]

        if self.device_states:
            lines.append("")
            lines.append("📱 Status Device:")
            for dev_tag, (pct, stage) in list(self.device_states.items()):
                lines.append(f"• [{dev_tag}]\n  {self.make_green_bar(pct)} — {stage}")

        if self.created_accounts:
            lines.append("")
            lines.append("✅ Akun Jadi:")
            for idx, acc in enumerate(self.created_accounts[-5:], max(1, len(self.created_accounts) - 4)):
                lines.append(f"{idx}. {acc}")

        if self.last_alert and not finished:
            lines.append("")
            lines.append(f"⚠️ Info: {self.last_alert}")

        return "\n".join(lines)

    def _parse_and_update_state(self, line: str) -> bool:
        """Parse baris log bot_test.py dan update status device/akun. Return True jika event penting (force edit)."""
        important = False
        m_dev = re.search(r"\[(P\d+\|[^\]]+)\]\s*(.*)", line)
        if m_dev:
            dev_tag = m_dev.group(1).strip()
            msg = m_dev.group(2).strip()
            stage_map = [
                ("[SUKSES #", 100, "Akun jadi ✅"),
                ("[CHANGE CONFIG]", 18, "Change Config (High Machine Android 13)..."),
                ("[CHANGE DEVICE]", 15, "Ganti device..."),
                ("Image Upgrading", 20, "Image Upgrading (code=13)..."),
                ("READY", 10, "Device READY ✅"),
                ("RENEW_REQUIRED", 0, "Berhenti (masa sewa habis)"),
                ("kena Verify Phone", 10, "Verify Phone -> Ganti device..."),
                ("[0]", 5, "Cek kesiapan device..."),
                ("[1]", 10, "Siapkan Play Store..."),
                ("[2-3]", 18, "Buka Play Store & Sign in..."),
                ("[4]", 28, "Layar Google / SKIP..."),
                ("[5]", 38, "Klik Create account..."),
                ("[7]", 48, "Mengisi Nama..."),
                ("[8]", 58, "Mengisi Basic Info..."),
                ("[9]", 68, "Mengisi Alamat Gmail..."),
                ("[10]", 78, "Mengisi Password..."),
                ("[11]", 84, "Review account info..."),
                ("[12]", 92, "Privacy & Terms (I agree)..."),
                ("[13]", 97, "Add a selfie -> Langsung Change device..."),
            ]
            for key, pct, desc in stage_map:
                if key in msg:
                    self.device_states[dev_tag] = (pct, desc)
                    if key in ("[SUKSES #", "[CHANGE DEVICE]", "READY", "RENEW_REQUIRED"):
                        important = True
                    break

        if "[SUKSES #" in line:
            m_acc = re.search(r"Akun jadi:\s*([^\s|]+\|[^\s|]+)", line)
            if m_acc:
                self.created_accounts.append(m_acc.group(1))
            important = True
        elif "kena Verify Phone" in line or "RENEW_REQUIRED" in line or "Sisa waktu sewa device" in line:
            self.last_alert = re.sub(r"^\[[^\]]+\]\s*", "", line)[:120]
            important = True
        elif "[ADB-QUEUE] Hasil login" in line or "kena CAPTCHA" in line:
            self.last_alert = re.sub(r"^\[[^\]]+\]\s*", "", line)[:120]
            important = True

        return important

    def _refresh_dashboard(self, chat_id: int, force: bool = False, finished: bool = False, finish_title: str = "🏁 FARM SELESAI!"):
        if not self.dashboard_msg_id:
            return
        now = time.time()
        if not force and (now - self.dashboard_last_edit) < 2.5:
            return
        text = self.render_dashboard(finished=finished, finish_title=finish_title)
        if text == self.dashboard_last_text and not finished:
            return
        markup = (
            self.main_menu_markup()
            if finished
            else {"inline_keyboard": [[{"text": "🛑 Stop Job", "callback_data": "cmd_stop"}, {"text": "📊 Status", "callback_data": "cmd_status"}]]}
        )
        self.edit_msg(chat_id, self.dashboard_msg_id, text, reply_markup=markup)
        self.dashboard_last_text = text
        self.dashboard_last_edit = now

    def _stream_job_output(self, proc: subprocess.Popen, stdin_payload: str, chat_id: int):
        try:
            if proc.stdin:
                proc.stdin.write(stdin_payload)
                proc.stdin.flush()
                proc.stdin.close()
        except Exception as e:
            self.send_msg(chat_id, f"❌ Gagal mengirim konfigurasi ke bot: {e}")

        finished_sent = False
        if proc.stdout:
            for raw_line in proc.stdout:
                line = raw_line.rstrip("\r\n")
                if not line:
                    continue
                print(f"[FARM] {line}", flush=True)
                self.recent_logs.append(line)

                important = self._parse_and_update_state(line)
                if "🏁 Selesai!" in line:
                    self._refresh_dashboard(chat_id, force=True, finished=True, finish_title="🏁 FARM SELESAI!")
                    finished_sent = True
                else:
                    self._refresh_dashboard(chat_id, force=important, finished=False)

        rc = proc.wait()
        if not finished_sent:
            title = "🏁 FARM SELESAI!" if rc == 0 else f"🛑 FARM DIHENTIKAN (code={rc})"
            self._refresh_dashboard(chat_id, force=True, finished=True, finish_title=title)

    def stop_job(self) -> str:
        with self.job_lock:
            if not self.is_running():
                return "ℹ️ Tidak ada proses farm yang sedang berjalan."
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            return "🛑 Proses farm berhasil dihentikan."

    def get_accounts_summary(self) -> str:
        if not os.path.isfile(ACCOUNTS_FILE):
            return "📄 Belum ada file accounts.txt."
        with open(ACCOUNTS_FILE, "r", encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip()]
        if not lines:
            return "📄 File accounts.txt masih kosong."
        last_10 = "\n".join(lines[-10:])
        return f"📄 Total Akun Tersimpan: {len(lines)}\n\n10 Akun Terakhir:\n{last_10}"

    def handle_wizard_input(self, chat_id: int, text: str):
        wiz = self.user_wizards.get(chat_id)
        if not wiz:
            return False

        step = wiz["step"]
        t = text.strip()
        if t.lower() in ("/cancel", "batal", "cancel"):
            self.user_wizards.pop(chat_id, None)
            self.send_msg(chat_id, "❌ Wizard dibatalkan.", reply_markup=self.main_menu_markup())
            return True

        if step == "set_cred":
            ok, nama, pw, err = self.parse_name_pass(t)
            if not ok:
                self.send_msg(chat_id, err)
                return True
            self.custom_first_name = nama
            self.custom_password = pw
            self.user_wizards.pop(chat_id, None)
            self.send_msg(
                chat_id,
                f"✅ Nama & Password diperbarui!\n• Nama: {nama}\n• Password: {pw}",
                reply_markup=self.main_menu_markup(),
            )
            return True

        if step == "set_vmos":
            ok, ak, sk, err = self.parse_vmos_keys(t)
            if not ok:
                self.send_msg(chat_id, err)
                return True
            self.update_env_vars({"VMOS_ACCESS_KEY": ak, "VMOS_SECRET_KEY": sk})
            self.user_wizards.pop(chat_id, None)
            self.send_msg(
                chat_id,
                f"✅ VMOS Key & Secret Key diperbarui (tersimpan ke .env)!\n"
                f"• Access Key: {self.mask_key(ak)}\n"
                f"• Secret Key: {self.mask_key(sk)}",
                reply_markup=self.main_menu_markup(),
            )
            return True

        if step == "target":
            if not t.isdigit():
                self.send_msg(chat_id, "⚠️ Masukkan angka valid (contoh: 1, 5, 10, atau 0 untuk tanpa batas):")
                return True
            wiz["target"] = int(t)
            wiz["step"] = "phones"
            self.send_msg(chat_id, "2️⃣ Pakai berapa phone VMOS? Ketik `all` atau angka (contoh: `1` atau `2`):")
            return True

        if step == "phones":
            low = t.lower()
            if low not in ("all", "semua") and not (low.isdigit() and int(low) >= 1):
                self.send_msg(chat_id, "⚠️ Ketik `all` atau angka minimal 1:")
                return True
            wiz["phones"] = "all" if low in ("all", "semua") else low
            wiz["step"] = "cred"
            self.send_msg(
                chat_id,
                f"3️⃣ Setting Nama & Password\n• Aktif: {self.custom_first_name}|{self.custom_password}\n\nPilih tombol di bawah atau ketik langsung `nama|pass`:",
                reply_markup=self.cred_menu_markup(),
            )
            return True

        if step == "cred":
            if t == "-":
                wiz["first_name"] = self.custom_first_name
                wiz["password"] = self.custom_password
            else:
                ok, nama, pw, err = self.parse_name_pass(t)
                if not ok:
                    self.send_msg(chat_id, err)
                    return True
                wiz["first_name"] = nama
                wiz["password"] = pw
                self.custom_first_name = nama
                self.custom_password = pw
            wiz["step"] = "adb"
            self.send_msg(chat_id, "4️⃣ Login ke HP asli lewat ADB?", reply_markup=self.adb_menu_markup())
            return True

        if step == "adb":
            low = t.lower()
            if low not in ("y", "n", "ya", "tidak"):
                self.send_msg(chat_id, "⚠️ Ketik `y` atau `n`, atau klik tombol:", reply_markup=self.adb_menu_markup())
                return True
            use_adb = low in ("y", "ya")
            self.user_wizards.pop(chat_id, None)
            msg = self.start_farm_job(
                chat_id=chat_id,
                target=wiz["target"],
                phones=wiz["phones"],
                first_name=wiz["first_name"],
                password=wiz["password"],
                use_adb=use_adb,
            )
            if msg:
                self.send_msg(chat_id, msg)
            return True

        return False

    def handle_command(self, chat_id: int, user_id: int, text: str):
        parts = text.strip().split()
        cmd = parts[0].split("@")[0].lower()

        if cmd in ("/start", "/help", "/menu"):
            welcome = (
                f"🤖 Bot Kontrol Gmail Farm VMOS\n"
                f"🆔 User ID kamu: {user_id}\n\n"
                f"Perintah cepat:\n"
                f"• /status — Cek device VMOS & job aktif\n"
                f"• /farm — Wizard interaktif mulai farm\n"
                f"• /run <jumlah> [all|1|2] — Mulai cepat (contoh: /run 5 all)\n"
                f"• /stop — Hentikan farm yang berjalan\n"
                f"• /accounts — Lihat 10 akun terakhir\n"
                f"• /export — Kirim file accounts.txt\n"
                f"• /adb — Cek HP fisik yang terhubung"
            )
            self.send_msg(chat_id, welcome, reply_markup=self.main_menu_markup())
        elif cmd == "/status":
            self.send_msg(chat_id, self.build_status_text(), reply_markup=self.main_menu_markup())
        elif cmd == "/farm":
            self.user_wizards[chat_id] = {"step": "target"}
            self.send_msg(chat_id, "1️⃣ Mau berapa akun dibuat?", reply_markup=self.target_menu_markup())
        elif cmd == "/run":
            if len(parts) < 2 or not parts[1].isdigit():
                self.send_msg(chat_id, "⚠️ Format: /run <jumlah> [all|1|2] [nama] [password] [y|n]\nContoh: /run 5 all")
                return
            target = int(parts[1])
            phones = parts[2] if len(parts) >= 3 else "all"
            fname = parts[3] if len(parts) >= 4 else self.custom_first_name
            pw = parts[4] if len(parts) >= 5 else self.custom_password
            use_adb = (parts[5].lower() in ("y", "ya", "adb")) if len(parts) >= 6 else False
            res = self.start_farm_job(chat_id, target, phones, fname, pw, use_adb)
            if res:
                self.send_msg(chat_id, res)
        elif cmd == "/stop":
            self.send_msg(chat_id, self.stop_job(), reply_markup=self.main_menu_markup())
        elif cmd == "/accounts":
            self.send_msg(chat_id, self.get_accounts_summary(), reply_markup=self.main_menu_markup())
        elif cmd == "/export":
            self.send_doc(chat_id, ACCOUNTS_FILE, caption="📥 Daftar akun sukses (accounts.txt)")
        elif cmd == "/adb":
            devs = get_connected_adb_devices()
            if devs:
                self.send_msg(chat_id, f"📱 Perangkat ADB aktif ({len(devs)}):\n" + "\n".join(f"• {d}" for d in devs))
            else:
                self.send_msg(chat_id, "📱 Tidak ada perangkat ADB aktif yang terdeteksi.")
        elif cmd == "/logs":
            if self.recent_logs:
                self.send_msg(chat_id, "📝 20 Log Terakhir:\n" + "\n".join(list(self.recent_logs)[-20:]))
            else:
                self.send_msg(chat_id, "📝 Belum ada log proses farm.")
        else:
            self.send_msg(chat_id, "❓ Perintah tidak dikenali. Ketik /help untuk daftar perintah.")

    def handle_callback(self, cb: dict):
        cb_id = cb["id"]
        data = cb.get("data", "")
        msg = cb.get("message") or {}
        chat_id = (msg.get("chat") or {}).get("id")
        user_id = (cb.get("from") or {}).get("id")

        if not chat_id or not self.is_authorized(user_id):
            self.answer_cb(cb_id, "Akses ditolak.")
            return

        self.answer_cb(cb_id)
        if data == "cmd_status":
            self.send_msg(chat_id, self.build_status_text(), reply_markup=self.main_menu_markup())
        elif data == "cmd_wizard":
            self.user_wizards[chat_id] = {"step": "target"}
            self.send_msg(chat_id, "1️⃣ Mau berapa akun dibuat?", reply_markup=self.target_menu_markup())
        elif data == "cmd_set_cred":
            self.user_wizards[chat_id] = {"step": "set_cred"}
            self.send_msg(
                chat_id,
                f"⚙️ Setting Nama & Password\n"
                f"Saat ini: {self.custom_first_name}|{self.custom_password}\n\n"
                f"Kirim dengan format:\n`nama|pass`\n\nContoh: `budi|rahasia123`\n(ketik `/cancel` untuk batal)",
            )
        elif data == "cmd_set_vmos":
            self.user_wizards[chat_id] = {"step": "set_vmos"}
            cur_ak = self.mask_key(os.getenv("VMOS_ACCESS_KEY") or "")
            cur_sk = self.mask_key(os.getenv("VMOS_SECRET_KEY") or "")
            self.send_msg(
                chat_id,
                f"🔑 Setting VMOS Key & Secret Key\n"
                f"• Access Key saat ini: {cur_ak}\n"
                f"• Secret Key saat ini: {cur_sk}\n\n"
                f"Kirim dengan format:\n`access_key|secret_key`\n\n(ketik `/cancel` untuk batal)",
            )
        elif data == "wiz_cancel":
            self.user_wizards.pop(chat_id, None)
            self.send_msg(chat_id, "❌ Wizard dibatalkan.", reply_markup=self.main_menu_markup())
        elif data.startswith("wiz_target_"):
            val = data.replace("wiz_target_", "", 1)
            if val == "custom":
                self.user_wizards[chat_id] = {"step": "target"}
                self.send_msg(chat_id, "✏️ Ketik jumlah akun yang diinginkan (angka, atau `0` untuk tanpa batas):")
            elif val.isdigit():
                target_num = int(val)
                label = "∞ Tanpa Batas" if target_num == 0 else str(target_num)
                self.user_wizards[chat_id] = {"step": "phones", "target": target_num}
                self.send_msg(
                    chat_id,
                    f"✅ Target akun: {label}\n\n2️⃣ Pakai berapa phone VMOS? Ketik `all` atau angka (contoh: `1` atau `2`):",
                )
        elif data == "wiz_cred_default":
            wiz = self.user_wizards.get(chat_id)
            if not wiz:
                self.send_msg(chat_id, "⚠️ Sesi wizard sudah habis. Mulai ulang dari /farm.", reply_markup=self.main_menu_markup())
                return
            wiz["first_name"] = self.custom_first_name
            wiz["password"] = self.custom_password
            wiz["step"] = "adb"
            self.send_msg(
                chat_id,
                f"✅ Menggunakan: {self.custom_first_name}|{self.custom_password}\n\n4️⃣ Login ke HP asli lewat ADB?",
                reply_markup=self.adb_menu_markup(),
            )
        elif data == "wiz_cred_custom":
            wiz = self.user_wizards.get(chat_id)
            if not wiz:
                self.send_msg(chat_id, "⚠️ Sesi wizard sudah habis. Mulai ulang dari /farm.", reply_markup=self.main_menu_markup())
                return
            wiz["step"] = "cred"
            self.send_msg(chat_id, "✏️ Kirim Nama & Password dengan format:\n`nama|pass`\n\nContoh: `budi|rahasia123`")
        elif data in ("wiz_adb_y", "wiz_adb_n"):
            wiz = self.user_wizards.pop(chat_id, None)
            if not wiz:
                self.send_msg(chat_id, "⚠️ Sesi wizard sudah habis. Mulai ulang dari /farm.", reply_markup=self.main_menu_markup())
                return
            use_adb = data == "wiz_adb_y"
            res = self.start_farm_job(
                chat_id=chat_id,
                target=wiz["target"],
                phones=wiz["phones"],
                first_name=wiz["first_name"],
                password=wiz["password"],
                use_adb=use_adb,
            )
            if res:
                self.send_msg(chat_id, res)
        elif data == "cmd_accounts":
            self.send_msg(chat_id, self.get_accounts_summary(), reply_markup=self.main_menu_markup())
        elif data == "cmd_export":
            self.send_doc(chat_id, ACCOUNTS_FILE, caption="📥 Daftar akun sukses (accounts.txt)")
        elif data == "cmd_adb":
            devs = get_connected_adb_devices()
            txt = f"📱 ADB Aktif ({len(devs)}): {', '.join(devs)}" if devs else "📱 Tidak ada perangkat ADB aktif."
            self.send_msg(chat_id, txt)
        elif data == "cmd_stop":
            self.send_msg(chat_id, self.stop_job(), reply_markup=self.main_menu_markup())

    def poll_forever(self):
        me = self.api_call("getMe")
        if not me.get("ok"):
            print(f"❌ Token Telegram tidak valid atau gagal koneksi: {me}", flush=True)
            return
        bot_user = (me.get("result") or {}).get("username", "unknown")
        print(f"✅ Bot Telegram aktif: @{bot_user}", flush=True)
        self.register_bot_commands()
        if self.admin_ids:
            print(f"🔒 Terkunci untuk Admin ID: {sorted(self.admin_ids)}", flush=True)
        else:
            print("🔓 TELEGRAM_ADMIN_ID kosong (terbuka; isi di .env setelah cek /start untuk mengunci akses)", flush=True)

        while True:
            try:
                res = self.api_call(
                    "getUpdates",
                    {"offset": self.offset, "timeout": 25, "allowed_updates": ["message", "callback_query"]},
                    timeout=35,
                )
                if not res.get("ok"):
                    time.sleep(3)
                    continue

                for upd in res.get("result") or []:
                    self.offset = upd["update_id"] + 1
                    if "callback_query" in upd:
                        self.handle_callback(upd["callback_query"])
                        continue

                    msg = upd.get("message") or {}
                    chat_id = (msg.get("chat") or {}).get("id")
                    user_id = (msg.get("from") or {}).get("id")
                    text = (msg.get("text") or "").strip()
                    if not chat_id or not text:
                        continue

                    if not self.is_authorized(user_id):
                        self.send_msg(chat_id, f"⛔ Akses ditolak (ID kamu: {user_id}).")
                        continue

                    if text.startswith("/"):
                        if text.lower().startswith("/cancel") and chat_id in self.user_wizards:
                            self.handle_wizard_input(chat_id, text)
                        else:
                            self.handle_command(chat_id, user_id, text)
                    else:
                        if not self.handle_wizard_input(chat_id, text):
                            self.send_msg(chat_id, "Ketik /menu untuk membuka panel kontrol.", reply_markup=self.main_menu_markup())
            except KeyboardInterrupt:
                print("\n🛑 Bot Telegram dihentikan.", flush=True)
                self.stop_job()
                break
            except Exception as e:
                print(f"[POLL-ERR] {e}", flush=True)
                time.sleep(3)


def main():
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        print("❌ TELEGRAM_BOT_TOKEN belum diisi di file .env!", flush=True)
        print("   Silakan isi TELEGRAM_BOT_TOKEN=<token dari @BotFather> di .env lalu jalankan ulang.", flush=True)
        return

    raw_admins = (os.getenv("TELEGRAM_ADMIN_ID") or "").strip()
    admin_ids: set[int] = set()
    for part in raw_admins.split(","):
        p = part.strip()
        if p.isdigit():
            admin_ids.add(int(p))

    controller = TelegramBotController(token=token, admin_ids=admin_ids)
    controller.poll_forever()


if __name__ == "__main__":
    main()
