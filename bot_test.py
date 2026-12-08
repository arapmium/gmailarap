import os
import sys
import time
import queue
import random
import threading
import subprocess
from datetime import datetime
from dotenv import load_dotenv
from vmos_client import VMOSCloudAPI, load_ui_config
from adb_device import ADBDevice, get_adb_path

load_dotenv()

UI_CFG = load_ui_config()
PLAY_STORE_PKG = (UI_CFG.get("app") or {}).get("play_store_pkg", "com.android.vending")
DEFAULT_FIRST_NAME = os.getenv("DEFAULT_FIRST_NAME", "riyandi")
DEFAULT_PASSWORD = os.getenv("DEFAULT_PASSWORD", "Kalau.2156")
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ACCOUNTS_FILE = os.path.join(BASE_DIR, "accounts.txt")
LOGIN_FILE = os.path.join(BASE_DIR, "login.txt")

MONTHS = [
    ("January", ["January", "Januari"]),
    ("February", ["February", "Februari"]),
    ("March", ["March", "Maret"]),
    ("April", ["April"]),
    ("May", ["May", "Mei"]),
    ("June", ["June", "Juni"]),
]

CONSONANTS = "bcdfghjklmnprstvwxyz"
VOWELS = "aiueo"

PRINT_LOCK = threading.Lock()
FILE_LOCK = threading.Lock()


class TimestampedStdout:
    """Thread-safe stdout wrapper: setiap baris log otomatis bertanggal & jam sampai detik."""

    def __init__(self, stream):
        self._stream = stream
        self._at_line_start = True

    def write(self, data: str):
        if not data:
            return 0
        with PRINT_LOCK:
            out = []
            for ch in data:
                if self._at_line_start and ch not in ("\n", "\r"):
                    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                    out.append(f"[{ts}] ")
                    self._at_line_start = False
                out.append(ch)
                if ch == "\n":
                    self._at_line_start = True
            return self._stream.write("".join(out))

    def flush(self):
        with PRINT_LOCK:
            self._stream.flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


def format_duration(seconds: float) -> str:
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}j {m:02d}m {s:02d}d"
    return f"{m:02d}m {s:02d}d"


def random_absurd_word(syllables: int = 2) -> str:
    """Bangun kata absurd bersuku-kata konsonan-vokal alami (misal: jaka, hasa, lakas, daran)."""
    word = []
    for _ in range(syllables):
        word.append(random.choice(CONSONANTS))
        word.append(random.choice(VOWELS))
    if random.random() < 0.5:
        word.append(random.choice("jklmnprs"))
    return "".join(word)


def human_pause(min_s: float = 0.4, max_s: float = 0.9):
    time.sleep(random.uniform(min_s, max_s))


def save_account(email: str, password: str, tag: str = ""):
    if not email:
        return
    line = f"{email}|{password}\n"
    with FILE_LOCK:
        with open(ACCOUNTS_FILE, "a", encoding="utf-8") as f:
            f.write(line)
        with open(LOGIN_FILE, "a", encoding="utf-8") as f:
            f.write(line)
    prefix = f"[{tag}] " if tag else ""
    print(f"{prefix}[SAVED] {email}|{password} -> accounts.txt & login.txt", flush=True)


def remove_account_from_login_file(email: str, file_path: str = LOGIN_FILE) -> bool:
    """Hapus baris akun yang sudah sukses login ke HP ADB dari login.txt (accounts.txt tetap utuh)."""
    if not email or not os.path.isfile(file_path):
        return False
    target_email = email.strip().lower()
    removed = False
    with FILE_LOCK:
        with open(file_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        kept = []
        for raw in lines:
            s = raw.strip()
            if not s:
                continue
            acc_email = s.split("|", 1)[0].split(":", 1)[0].strip().lower()
            if acc_email == target_email:
                removed = True
                continue
            kept.append(raw if raw.endswith("\n") else raw + "\n")
        if removed:
            with open(file_path, "w", encoding="utf-8") as f:
                f.writelines(kept)
    return removed


def open_playstore_and_tap_signin(api: VMOSCloudAPI, pad_code: str, tag: str) -> bool:
    """Buka Play Store dan klik tombol 'Sign in' berbasis XML.
    Jika Play Store tertutup/belum tampil setelah Change device, otomatis buka ulang tanpa gagal cycle."""
    print(f"[{tag}] [2-3] Membuka Play Store & mencari tombol XML 'Sign in'...", flush=True)
    for launch_try in range(1, 4):
        api.start_app(pad_code, PLAY_STORE_PKG)
        human_pause(1.8, 2.4)

        for poll in range(1, 6):
            ok, info = api.tap_selector(pad_code, "play_store_signin", retries=1, delay=0.3)
            if ok:
                print(f"[{tag}]     -> Sign in (XML): True | {info}", flush=True)
                return True

            # Cek apakah sudah terlanjur masuk layar Google GMS (Checking info / SKIP / Sign in)
            fg = api.get_foreground_app(pad_code)
            if "com.google.android.gms" in fg:
                print(f"[{tag}]     -> Layar Google GMS sudah aktif ({fg})!", flush=True)
                return True

            # Jika masih di Launcher (Play Store belum kebuka), paksa launch via monkey
            if PLAY_STORE_PKG not in fg and poll >= 2:
                api.run_cmd(
                    pad_code,
                    f"monkey -p {PLAY_STORE_PKG} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1",
                    timeout=10,
                )
            time.sleep(0.9)

        print(f"[{tag}]     [!] Play Store belum menampilkan Sign in (percobaan {launch_try}/3), buka ulang...", flush=True)
        api.run_cmd(pad_code, "input keyevent 3", timeout=8)
        time.sleep(1.0)

    return False


def fill_name_step(api: VMOSCloudAPI, pad_code: str, tag: str, first_name: str, last_name: str = None):
    fname = first_name or DEFAULT_FIRST_NAME
    lname = last_name or random_absurd_word(2)
    print(f"[{tag}] [7] Mengisi Nama (XML Batch) -> First: '{fname}' | Last: '{lname}'", flush=True)

    fn_node = ln_node = next_node = None
    for _ in range(4):
        nodes = api.get_xml_dom_nodes(pad_code, hide_kb_first=True, filter_grep="EditText|NEXT|Berikutnya")
        fn_node = api.find_edit_node(nodes, resource_id="firstName", fallback_index=0)
        ln_node = api.find_edit_node(nodes, resource_id="lastName", fallback_index=1)
        next_node = api.find_text_node(nodes, ["NEXT", "Berikutnya"], exact=True)
        if fn_node and ln_node:
            break
        time.sleep(0.6)

    if not fn_node or not ln_node:
        print(f"[{tag}]     [-] Field First/Last name tidak ditemukan di XML.", flush=True)
        return False, fname, lname

    fx, fy = fn_node["center"]
    lx, ly = ln_node["center"]
    cmds = []
    cmds.extend(api._build_natural_strokes(fx, fy, fname))
    cmds.append(f"sleep {random.uniform(0.55, 0.95):.2f}")
    cmds.extend(api._build_natural_strokes(lx, ly, lname))
    cmds.append(f"sleep {random.uniform(0.45, 0.75):.2f}")
    cmds.append("if dumpsys input_method | grep -qE 'mInputShown=true|mImeWindowVis=[1-9]'; then input keyevent 4; sleep 0.45; fi")
    if next_node:
        nx, ny = next_node["center"]
        cmds.append(f"sleep {random.uniform(0.45, 0.80):.2f}")
        cmds.append(api.build_tap_cmd(nx, ny))
    api.run_cmd(pad_code, "; ".join(cmds), timeout=35)
    print(f"[{tag}]     -> Batch Name ({fx},{fy}) & ({lx},{ly}) + NEXT={bool(next_node)} selesai", flush=True)

    if not next_node:
        ok_next, info_next = api.tap_selector(pad_code, "next_button", retries=4, delay=0.45, hide_kb_first=True)
        print(f"[{tag}]     -> NEXT (XML): {ok_next} | {info_next}", flush=True)
        if not ok_next:
            return False, fname, lname
    human_pause(1.5, 2.3)

    # Pastikan benar-benar sudah meninggalkan halaman Name (cek keberadaan Spinner Basic Info)
    chk_nodes = api.get_xml_dom_nodes(pad_code, filter_grep="firstName|Enter your name|Spinner|Basic information")
    if not api.find_spinner_nodes(chk_nodes):
        ok_re, info_re = api.tap_selector(pad_code, "next_button", retries=3, delay=0.45, hide_kb_first=True)
        print(f"[{tag}]     -> Re-tap NEXT Name (XML): {ok_re} | {info_re}", flush=True)
        human_pause(1.5, 2.1)
    return True, fname, lname


def fill_basic_info_step(api: VMOSCloudAPI, pad_code: str, tag: str):
    month, month_pats = random.choice(MONTHS)
    day = str(random.randint(20, 25))
    year = str(random.randint(1992, 2000))
    print(f"[{tag}] [8] Mengisi Basic Info (XML Batch) -> {month} {day}, {year} | Gender: Male", flush=True)

    spinners = []
    day_node = year_node = next_node = None
    for _ in range(5):
        nodes = api.get_xml_dom_nodes(pad_code, hide_kb_first=True, filter_grep="Spinner|EditText|NEXT|Berikutnya")
        spinners = api.find_spinner_nodes(nodes)
        day_node = api.find_edit_node(nodes, resource_id="day", fallback_index=0)
        year_node = api.find_edit_node(nodes, resource_id="year", fallback_index=1)
        next_node = api.find_text_node(nodes, ["NEXT", "Berikutnya"], exact=True)
        if len(spinners) >= 2 and day_node and year_node:
            break
        time.sleep(0.6)

    if len(spinners) < 2 or not day_node or not year_node:
        print(f"[{tag}]     [-] Elemen Basic Info tidak lengkap di XML (spinners={len(spinners)}).", flush=True)
        return False

    msx, msy = spinners[0]["center"]
    gsx, gsy = spinners[1]["center"]
    dx, dy = day_node["center"]
    yx, yy = year_node["center"]

    # Batch 1: Ketik Day + Year -> tutup keyboard -> jeda stabil -> tap Month Spinner dalam 1x asyncCmd
    cmds1 = []
    cmds1.extend(api._build_natural_strokes(dx, dy, day))
    cmds1.append(f"sleep {random.uniform(0.45, 0.80):.2f}")
    cmds1.extend(api._build_natural_strokes(yx, yy, year))
    cmds1.append(f"sleep {random.uniform(0.45, 0.75):.2f}")
    cmds1.append("if dumpsys input_method | grep -qE 'mInputShown=true|mImeWindowVis=[1-9]'; then input keyevent 4; sleep 0.55; fi")
    cmds1.append(api.build_tap_cmd(msx, msy))
    api.run_cmd(pad_code, "; ".join(cmds1), timeout=30)
    print(f"[{tag}]     -> Batch Day '{day}' + Year '{year}' + Month Spinner ({msx},{msy}) OK", flush=True)
    human_pause(0.65, 1.05)

    # Pilih Month (XML, dukung Inggris & Indonesia) — jika dropdown belum kebuka, tap ulang Month Spinner otomatis!
    ok_m, info_m = api.find_and_tap(pad_code, month_pats, retries=2, delay=0.40, exact=True)
    if not ok_m:
        api.tap(pad_code, msx, msy)
        human_pause(0.65, 1.05)
        ok_m, info_m = api.find_and_tap(pad_code, month_pats, retries=3, delay=0.40, exact=True)
    print(f"[{tag}]     -> Month '{month}' (XML): {ok_m} | {info_m}", flush=True)
    if not ok_m:
        return False
    human_pause(0.55, 0.90)

    # Buka Gender Spinner & pilih Male — auto re-tap spinner jika dropdown belum terbuka
    api.tap(pad_code, gsx, gsy)
    human_pause(0.65, 1.05)
    ok_g, info_g = api.tap_selector(pad_code, "gender_male", retries=2, delay=0.40)
    if not ok_g:
        api.tap(pad_code, gsx, gsy)
        human_pause(0.65, 1.05)
        ok_g, info_g = api.tap_selector(pad_code, "gender_male", retries=3, delay=0.40)
    print(f"[{tag}]     -> Gender 'Male' (XML): {ok_g} | {info_g}", flush=True)
    if not ok_g:
        return False
    human_pause(0.55, 0.95)

    if next_node:
        nx, ny = next_node["center"]
        api.tap(pad_code, nx, ny)
        print(f"[{tag}]     -> NEXT (XML-cached): TAPPED ({nx},{ny})", flush=True)
        human_pause(1.4, 2.2)
        return True

    ok_next, info_next = api.tap_selector(pad_code, "next_button", retries=4, delay=0.40, hide_kb_first=True)
    print(f"[{tag}]     -> NEXT (XML): {ok_next} | {info_next}", flush=True)
    human_pause(1.4, 2.2)
    return ok_next


def fill_email_step(api: VMOSCloudAPI, pad_code: str, tag: str, first_name: str):
    print(f"[{tag}] [9] Mengisi Alamat Gmail (XML Batch)...", flush=True)

    edit_node = next_node = None
    for _ in range(6):
        # Wajib hide_kb_first=True agar koordinat tombol NEXT yang disimpan adalah posisi saat keyboard TERTUTUP!
        nodes = api.get_xml_dom_nodes(
            pad_code,
            hide_kb_first=True,
            filter_grep="EditText|Create your own|Buat alamat|NEXT|Berikutnya",
        )
        edit_node = api.find_edit_node(nodes, fallback_index=0)
        next_node = api.find_text_node(nodes, ["NEXT", "Berikutnya"], exact=True)
        if edit_node:
            break
        own_node = api.find_text_node(nodes, ["Create your own Gmail address", "Buat alamat Gmail Anda sendiri"], exact=False)
        if own_node:
            ox, oy = own_node["center"]
            api.tap(pad_code, ox, oy)
            print(f"[{tag}]     -> Create your own (XML): True | TAPPED ({ox},{oy})", flush=True)
            human_pause(1.0, 1.4)
            continue
        time.sleep(0.55)

    if not edit_node:
        print(f"[{tag}]     [-] EditText Gmail tidak ditemukan di XML.", flush=True)
        return False, ""

    base = first_name.lower().replace(" ", "")
    for attempt in range(1, 4):
        absurd = random_absurd_word(3)
        digits = str(random.randint(100, 999))
        username = f"{base}{absurd}{digits}"
        print(f"[{tag}]     -> [Try {attempt}] Ketik username (XML): {username}@gmail.com", flush=True)

        if attempt > 1:
            nodes = api.get_xml_dom_nodes(pad_code, hide_kb_first=True, filter_grep="EditText|NEXT|Berikutnya")
            edit_node = api.find_edit_node(nodes, fallback_index=0) or edit_node
            next_node = api.find_text_node(nodes, ["NEXT", "Berikutnya"], exact=True) or next_node

        ex, ey = edit_node["center"]
        cmds = []
        if attempt > 1:
            cmds.append(f"input tap {ex} {ey}; input keyevent 123; for i in $(seq 1 30); do input keyevent 67; done; sleep 0.25")
        cmds.extend(api._build_natural_strokes(ex, ey, username))
        cmds.append(f"sleep {random.uniform(0.45, 0.80):.2f}")
        cmds.append("if dumpsys input_method | grep -qE 'mInputShown=true|mImeWindowVis=[1-9]'; then input keyevent 4; sleep 0.45; fi")
        if next_node:
            nx, ny = next_node["center"]
            cmds.append(f"sleep {random.uniform(0.50, 0.90):.2f}")
            cmds.append(api.build_tap_cmd(nx, ny))
        api.run_cmd(pad_code, "; ".join(cmds), timeout=35)

        if not next_node:
            ok_next, info_next = api.tap_selector(pad_code, "next_button", retries=4, delay=0.45, hide_kb_first=True)
            print(f"[{tag}]     -> NEXT (XML): {ok_next} | {info_next}", flush=True)
            if not ok_next:
                return False, ""
        else:
            print(f"[{tag}]     -> Batch Username + NEXT ({next_node['center'][0]},{next_node['center'][1]}) OK", flush=True)
        human_pause(1.5, 2.3)

        # Pastikan benar-benar sudah pindah ke halaman Password (bukan tertahan di Email / taken)
        for _chk in range(3):
            texts = " | ".join(api.visible_texts(pad_code)).lower()
            if "password" in texts or "sandi" in texts:
                return True, f"{username}@gmail.com"
            if "taken" in texts or "digunakan" in texts or "try another" in texts:
                print(f"[{tag}]     [!] Username '{username}' sudah dipakai, coba lagi...", flush=True)
                break
            if "create your own" in texts or "create a gmail" in texts or "buat alamat" in texts:
                ok_re, info_re = api.tap_selector(pad_code, "next_button", retries=2, delay=0.3, hide_kb_first=True)
                print(f"[{tag}]     -> Re-tap NEXT Email (XML): {ok_re} | {info_re}", flush=True)
                time.sleep(1.2)
                continue
            return True, f"{username}@gmail.com"

    return False, ""


def fill_password_step(api: VMOSCloudAPI, pad_code: str, tag: str, password: str):
    print(f"[{tag}] [10] Mengisi Password (XML Batch)...", flush=True)

    for pw_try in range(1, 3):
        pw_node = next_node = None
        for _ in range(8):
            nodes = api.get_xml_dom_nodes(
                pad_code,
                hide_kb_first=True,
                filter_grep="EditText|NEXT|Berikutnya|strong password|Show password|password|sandi",
            )
            joined = " | ".join((n["text"] or n["desc"]) for n in nodes).lower()
            # Wajib pastikan sudah benar-benar di halaman 'Create a strong password' (bukan sisa halaman Email!)
            if "strong password" not in joined and "show password" not in joined and "buat sandi" not in joined and "tampilkan sandi" not in joined:
                time.sleep(0.7)
                continue
            pw_node = api.find_edit_node(nodes, fallback_index=0)
            next_node = api.find_text_node(nodes, ["NEXT", "Berikutnya"], exact=True)
            if pw_node:
                break
            time.sleep(0.55)

        if not pw_node:
            print(f"[{tag}]     [-] Halaman 'Create a strong password' tidak muncul di XML.", flush=True)
            return False

        px, py = pw_node["center"]
        cmds = []
        cmds.extend(api._build_natural_strokes(px, py, password))
        cmds.append(f"sleep {random.uniform(0.50, 0.85):.2f}")
        cmds.append("if dumpsys input_method | grep -qE 'mInputShown=true|mImeWindowVis=[1-9]'; then input keyevent 4; sleep 0.45; fi")
        if next_node:
            nx, ny = next_node["center"]
            cmds.append(f"sleep {random.uniform(0.50, 0.90):.2f}")
            cmds.append(api.build_tap_cmd(nx, ny))
        api.run_cmd(pad_code, "; ".join(cmds), timeout=35)
        print(f"[{tag}]     -> [Try {pw_try}] Batch Password ({px},{py}) + NEXT={bool(next_node)} OK", flush=True)

        if not next_node:
            ok_next, info_next = api.tap_selector(pad_code, "next_button", retries=4, delay=0.45, hide_kb_first=True)
            print(f"[{tag}]     -> NEXT (XML): {ok_next} | {info_next}", flush=True)
            if not ok_next:
                return False
        human_pause(1.7, 2.6)

        # Cek apakah masih ada error "Enter a password" / kotak masih kosong -> ulangi sekali jika perlu
        chk = " | ".join(api.visible_texts(pad_code)).lower()
        if "enter a password" in chk or "masukkan sandi" in chk or "use 8 characters" in chk:
            print(f"[{tag}]     [!] Kotak password belum terisi ('Enter a password'), ulangi input...", flush=True)
            continue
        return True

    return False


def wait_after_password(api: VMOSCloudAPI, pad_code: str, timeout: int = 25) -> list:
    deadline = time.time() + timeout
    texts = []
    while time.time() < deadline:
        texts = api.visible_texts(pad_code)
        joined = " | ".join(texts).lower()
        if (
            texts
            and "few moments" not in joined
            and "loading" not in joined
            and "memuat" not in joined
            and "create a strong password" not in joined
        ):
            return texts
        time.sleep(1.4)
    return texts


def is_phone_verify_blocked(texts: list) -> bool:
    joined = " | ".join(texts).lower()
    has_verify = any(k in joined for k in [
        "verify your phone",
        "verifikasi nomor",
        "confirm you’re not a robot",
        "confirm you're not a robot",
        "use another device",
        "get a verification code",
    ])
    has_skip = any(t.strip().lower() in ("skip", "lewati") for t in texts)
    return has_verify and not has_skip


def is_create_account_error(texts: list) -> bool:
    """Deteksi layar Error Google ('Sorry, we could not create your Google Account.' / 'Something went wrong')."""
    joined = " | ".join(texts).lower()
    return any(k in joined for k in [
        "could not create your google account",
        "sorry, we could not create",
        "couldn't create your google account",
        "tidak dapat membuat akun google",
        "something went wrong",
        "terjadi kesalahan",
    ])


def handle_change_device(
    api: VMOSCloudAPI,
    pad_code: str,
    tag: str,
    equipment_id: int = 0,
    reason: str = "Next run",
    wait_ready: bool = True,
) -> str:
    # Pastikan pad_code yang mau diganti benar-benar milik equipment_id slot ini
    if equipment_id:
        pad_code = api.resolve_pad_by_equipment_id(equipment_id, fallback_pad=pad_code)

    rem_min = api.get_remaining_minutes(pad_code)
    if rem_min <= 1.0:
        print(
            f"[{tag}] [!] Masa sewa device {pad_code} sudah habis ({rem_min:.1f} menit) -> hentikan slot ini.",
            flush=True,
        )
        return "RENEW_REQUIRED"

    if rem_min < 600.0:
        print(
            f"[{tag}] [CHANGE CONFIG] ({reason}) Sisa sewa {rem_min/60:.1f} jam (< 10 jam) -> "
            f"Langsung mode Change Configuration High Machine (Phone Android 13) untuk {pad_code}...",
            flush=True,
        )
        ok = False
        new_pad = pad_code
        body = {"code": "UNDER_10H_SKIP_REPLACE"}
    else:
        print(
            f"[{tag}] [CHANGE DEVICE] ({reason}) -> Mengganti {pad_code} (eqId={equipment_id} | sisa sewa={rem_min/60:.1f} jam)...",
            flush=True,
        )

    st = api.get_pad_status(pad_code)
    if st != 10:
        if wait_ready:
            print(f"[{tag}]     [INFO] Device sedang proses (status={st}), tunggu selesai dulu...", flush=True)
            _, pad_code = api.wait_device_ready(
                pad_code, timeout=300, initial_wait=0, tag=tag, require_stable=True, equipment_id=equipment_id
            )
        return pad_code

    if rem_min >= 600.0:
        ok, new_pad, body = api.replace_device(pad_code, equipment_id=equipment_id)
        print(f"[{tag}]     -> Response Change device: ok={ok} | new_pad={new_pad}", flush=True)

    if not ok:
        # Jika sisa sewa < 10 jam (langsung mode Change Config) atau Change device ditolak server,
        # jalankan Change Configuration -> High Machine -> Phone Android 13!
        err_code = body.get("code") if isinstance(body, dict) else "?"
        if rem_min >= 600.0:
            print(
                f"[{tag}]     [CHANGE CONFIG] Change device ditolak (code={err_code}, sisa sewa={rem_min/60:.1f} jam) -> "
                f"Otomatis Change Configuration ke High Machine (Phone Android 13)...",
                flush=True,
            )
        ok_cfg, tpl_desc, body_cfg = api.change_config_high_machine_android13(pad_code)
        print(f"[{tag}]     -> Change Config High Machine: ok={ok_cfg} | Phone: {tpl_desc}", flush=True)
        if not ok_cfg:
            print(f"[{tag}]     [!] Detail gagal Change Config: {body_cfg}", flush=True)
            if wait_ready and isinstance(body, dict) and body.get("code") == 1028:
                _, pad_code = api.wait_device_ready(
                    pad_code, timeout=300, initial_wait=15, tag=tag, require_stable=True, equipment_id=equipment_id
                )
            return pad_code

        if not wait_ready:
            print(f"[{tag}]     -> Target akun tercapai, Change Config ({tpl_desc}) jalan di background!", flush=True)
            return pad_code

        print(f"[{tag}]     -> Menunggu {pad_code} ({tpl_desc}) selesai Image Upgrading & booting...", flush=True)
        ready, synced_pad = api.wait_device_ready(
            pad_code, timeout=300, initial_wait=25, tag=tag, require_stable=True, equipment_id=equipment_id
        )
        if ready:
            iso_now = api.run_cmd(synced_pad, "getprop gsm.sim.operator.iso-country", timeout=8).strip().lower()
            if not iso_now.startswith("id"):
                print(f"[{tag}]     -> SIM masih '{iso_now or 'HK'}', sinkronisasi SIM ke Indonesia (updateSIM ID)...", flush=True)
                if api.sync_sim_indonesia(synced_pad):
                    ready, synced_pad = api.wait_device_ready(
                        synced_pad, timeout=120, initial_wait=12, tag=tag, require_stable=True, equipment_id=equipment_id
                    )
        print(f"[{tag}]     -> Device {synced_pad} ready: {ready}", flush=True)
        return synced_pad

    if not wait_ready:
        print(f"[{tag}]     -> Target akun sudah tercapai, Change device ({new_pad}) jalan di background VMOS!", flush=True)
        return new_pad

    print(f"[{tag}]     -> Menunggu device baru ({new_pad}) selesai Image Upgrading & booting...", flush=True)
    ready, synced_pad = api.wait_device_ready(
        new_pad, timeout=300, initial_wait=30, tag=tag, require_stable=True, equipment_id=equipment_id
    )
    print(f"[{tag}]     -> Device {synced_pad} ready: {ready}", flush=True)
    return synced_pad


def review_account_step(api: VMOSCloudAPI, pad_code: str, tag: str) -> bool:
    """Lewati semua halaman opsional setelah password (Add recovery contact / Add recovery email / Add phone number)
    dengan klik 'Skip'/'Lewati', lalu validasi halaman 'Review your account info' sebelum klik 'NEXT'."""
    on_review = False
    for sk_round in range(1, 5):
        texts = api.visible_texts(pad_code)
        joined = " | ".join(texts).lower()

        if is_create_account_error(texts) or is_phone_verify_blocked(texts):
            print(f"[{tag}] [11] [!] Terdeteksi Error / Verify Phone di layar pasca-password: {texts[:6]}", flush=True)
            return False

        if "sign in with ease" in joined or ("sign in" in joined and "create account" in joined):
            print(f"[{tag}] [11] [!] Layar terlempar kembali ke Sign in: {texts[:6]}", flush=True)
            return False

        # Jika sudah di halaman Review your account info, langsung keluar dari loop Skip
        if "review your account" in joined or "tinjau info akun" in joined or "use this email address to sign in later" in joined:
            on_review = True
            break

        has_skip_btn = any(t.strip().lower() in ("skip", "lewati") for t in texts)
        is_optional_page = any(
            k in joined
            for k in ("recovery", "pemulihan", "add phone", "tambahkan nomor", "add a recovery")
        )
        if has_skip_btn or is_optional_page:
            ok_sk, info_sk = api.tap_selector(pad_code, "skip_phone_button", retries=3, delay=0.4, hide_kb_first=True)
            print(f"[{tag}] [11a] Skip halaman opsional ({sk_round}) (XML): {ok_sk} | {info_sk}", flush=True)
            if ok_sk:
                human_pause(1.4, 2.2)
                continue
        break

    if not on_review:
        texts_chk = api.visible_texts(pad_code)
        joined_chk = " | ".join(texts_chk).lower()
        if "privacy and terms" in joined_chk or "privasi dan persyaratan" in joined_chk:
            print(f"[{tag}] [11] Sudah langsung berada di layar Privacy and Terms!", flush=True)
            return True
        if is_create_account_error(texts_chk) or is_phone_verify_blocked(texts_chk):
            print(f"[{tag}] [11] [!] Terdeteksi Error / Verify Phone: {texts_chk[:6]}", flush=True)
            return False

    print(f"[{tag}] [11] Halaman 'Review your account info' -> Klik NEXT (XML)...", flush=True)
    ok_next, info_next = api.tap_selector(pad_code, "next_button", retries=5, delay=0.45, hide_kb_first=True)
    print(f"[{tag}]     -> NEXT (XML): {ok_next} | {info_next}", flush=True)
    human_pause(1.3, 2.0)
    return ok_next


def agree_terms_step(api: VMOSCloudAPI, pad_code: str, tag: str) -> bool:
    print(f"[{tag}] [12] Scroll 'Privacy and Terms' & klik 'I agree' (XML)...", flush=True)
    w, h = api.get_screen_size(pad_code)
    for s in range(1, 6):
        x1 = random.randint(int(w * 0.44), int(w * 0.56))
        x2 = random.randint(int(w * 0.44), int(w * 0.56))
        y1 = random.randint(int(h * 0.78), int(h * 0.85))
        y2 = random.randint(int(h * 0.16), int(h * 0.24))
        dur = random.randint(260, 360)
        api.run_cmd(
            pad_code,
            f"input swipe {x1} {y1} {x2} {y2} {dur}; sleep {random.uniform(0.45, 0.75):.2f}; input swipe {x1} {y1} {x2} {y2} {dur}",
            timeout=14,
        )
        human_pause(0.55, 0.85)
        ok_ag, info_ag = api.tap_selector(pad_code, "agree_button", retries=2, delay=0.40)
        if ok_ag:
            print(f"[{tag}]     -> [Scroll {s}] I agree (XML): True | {info_ag}", flush=True)
            human_pause(1.3, 2.0)
            return True
    print(f"[{tag}]     [-] Tombol 'I agree' tidak ditemukan setelah scroll.", flush=True)
    return False


def finish_post_agree_steps(api: VMOSCloudAPI, pad_code: str, tag: str, email: str = "", timeout: int = 45) -> bool:
    """Setelah klik 'I agree', verifikasi layar benar-benar sudah meninggalkan 'Privacy and Terms' dan masuk ke
    'Add a selfie for sign-in' / Google Services / Play Store Terms / dumpsys account sebelum menandai akun SUKSES.
    Jika masih nyangkut di 'Privacy and Terms', scroll & klik ulang 'I agree' dan perpanjang deadline."""
    print(f"[{tag}] [13] Menunggu konfirmasi akun jadi setelah 'I agree' (Add a selfie / Post-agree)...", flush=True)
    clean_email = (email or "").strip().lower()
    w, h = api.get_screen_size(pad_code)
    deadline = time.time() + timeout
    while time.time() < deadline:
        # Cek cepat dumpsys account: begitu akun resmi tercatat di Android AccountManager -> 100% SUDAH JADI!
        if clean_email:
            acc_out = api.run_cmd(pad_code, f"dumpsys account | grep -iF '{clean_email}'", timeout=8)
            if clean_email in acc_out.lower():
                print(f"[{tag}]     -> Akun {clean_email} terverifikasi aktif di sistem Android (dumpsys account) -> SUDAH JADI, langsung ganti device!", flush=True)
                return True

        texts = api.visible_texts(pad_code)
        joined = " | ".join(texts).lower()

        if is_create_account_error(texts) or is_phone_verify_blocked(texts):
            print(f"[{tag}]     [!] Gagal setelah I agree (Error/Verify): {texts[:6]}", flush=True)
            return False

        # Begitu muncul "Add a selfie for sign-in" / popup "Terms of Service" Play Store / "Not now" / "Google Services" / "@gmail.com", akun sudah jadi!
        if any(
            k in joined
            for k in (
                "add a selfie",
                "selfie",
                "not now",
                "lain kali",
                "take a short video",
                "google services",
                "layanan google",
                "keep 5 gb",
                "google play terms of service",
                "accept",
                "@gmail.com",
            )
        ):
            print(f"[{tag}]     -> Layar pasca-agree ('Add a selfie' / akun aktif) terdeteksi -> Akun SUDAH JADI, langsung ganti device!", flush=True)
            return True

        fg = api.get_foreground_app(pad_code)
        if PLAY_STORE_PKG in fg:
            print(f"[{tag}]     -> Sudah kembali ke Play Store -> Akun SUDAH JADI, langsung ganti device!", flush=True)
            return True

        # Jika masih nyangkut di halaman Privacy and Terms, scroll ke bawah & tap ulang I agree (serta perpanjang deadline!)
        if any(k in joined for k in ("privacy and terms", "privasi dan persyaratan", "data we process", "you're in control", "i agree", "saya setuju")):
            ok_ag, info_ag = api.tap_selector(pad_code, "agree_button", retries=1, delay=0.25)
            if ok_ag and "Failure calling service input" not in info_ag:
                print(f"[{tag}]     -> Re-tap I agree (XML): {info_ag}", flush=True)
                deadline = max(deadline, time.time() + 30)
                human_pause(1.5, 2.0)
                continue
            x1 = random.randint(int(w * 0.44), int(w * 0.56))
            y1 = random.randint(int(h * 0.78), int(h * 0.85))
            y2 = random.randint(int(h * 0.15), int(h * 0.22))
            api.run_cmd(pad_code, f"input swipe {x1} {y1} {x1} {y2} 280; sleep 0.25; input swipe {x1} {y1} {x1} {y2} 280", timeout=12)
            time.sleep(0.5)
            continue

        time.sleep(0.9)

    # Pengecekan terakhir dumpsys account sebelum menyatakan timeout
    if clean_email:
        acc_out = api.run_cmd(pad_code, f"dumpsys account | grep -iF '{clean_email}'", timeout=8)
        if clean_email in acc_out.lower():
            print(f"[{tag}]     -> Akun {clean_email} terverifikasi aktif di sistem Android -> SUDAH JADI, langsung ganti device!", flush=True)
            return True

    print(f"[{tag}]     [-] Timeout menunggu konfirmasi pasca 'I agree' -> akun TIDAK disimpan agar tidak false-positive!", flush=True)
    return False


def get_all_vmos_devices(api: VMOSCloudAPI) -> tuple[bool, list, str]:
    """Ambil semua perangkat VMOS Cloud dan urutkan secara konsisten berdasarkan equipmentId agar urutan slot tetap."""
    try:
        resp = api.get_group_devices()
        body = resp.json() if resp.status_code == 200 else {}
        if resp.status_code != 200 or body.get("code") != 200:
            return False, [], f"HTTP {resp.status_code}: {resp.text}"
        all_devs = []
        for grp in body.get("data") or []:
            for d in grp.get("devices") or []:
                all_devs.append(d)
        # Urutkan berdasarkan equipmentId agar Slot #1 dan Slot #2 selalu konsisten & tidak pernah bertukar urutan
        all_devs.sort(key=lambda x: int(x.get("equipmentId", 0)))
        return True, all_devs, ""
    except Exception as e:
        return False, [], str(e)


def get_connected_adb_devices() -> list:
    """Ambil daftar ADB device aktif & deduplikasi berdasarkan ro.serialno
    agar 1 HP fisik yang tersambung USB + Wi-Fi (ip:5555) tidak terbaca ganda."""
    adb_bin = get_adb_path()
    try:
        proc = subprocess.run([adb_bin, "devices"], capture_output=True, text=True, timeout=10)
        if proc.returncode != 0:
            print(f"    [!] adb error: {proc.stderr.strip()}", flush=True)
            return []
        raw_devices = []
        for line in proc.stdout.splitlines()[1:]:
            parts = line.strip().split()
            if len(parts) >= 2 and parts[1] == "device":
                raw_devices.append(parts[0])
        if len(raw_devices) <= 1:
            return raw_devices

        # Prioritaskan koneksi USB (tidak mengandung ':') lebih dulu daripada Wi-Fi TCP (ip:port)
        raw_devices.sort(key=lambda s: (1 if ":" in s else 0, s))
        seen_hw = set()
        unique_devices = []
        for target in raw_devices:
            hw_serial = target
            try:
                p_hw = subprocess.run(
                    [adb_bin, "-s", target, "shell", "getprop ro.serialno"],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                val = (p_hw.stdout or "").strip()
                if val:
                    hw_serial = val
            except Exception:
                pass
            if hw_serial not in seen_hw:
                seen_hw.add(hw_serial)
                unique_devices.append(target)
        return unique_devices
    except FileNotFoundError:
        print("    [!] Perintah 'adb' tidak ditemukan.", flush=True)
        return []
    except Exception as e:
        print(f"    [!] Gagal cek adb devices: {e}", flush=True)
        return []


def prompt_interactive_config(vmos_devices: list) -> dict:
    total_phones = len(vmos_devices)
    while True:
        print("\n============================================================")
        print("              KONFIGURASI BOT GMAIL FARM VMOS               ")
        print("============================================================")

        while True:
            raw_target = input("1. Mau berapa akun dibuat? (0 = unlimited) [1]: ").strip()
            if raw_target == "":
                target_success = 1
                break
            if raw_target.isdigit():
                target_success = int(raw_target)
                break
            print("   [!] Masukkan angka yang valid (contoh: 1, 5, 10, atau 0).")

        if total_phones == 1:
            phone_count = 1
            print("2. Jumlah phone VMOS yang dipakai: 1 (tersedia 1 phone)")
        else:
            default_use = "all" if (target_success == 0 or target_success >= total_phones) else str(target_success)
            while True:
                raw_ph = input(
                    f"2. Tersedia {total_phones} phone VMOS. Pakai semua atau berapa? (all / 1-{total_phones}) [{default_use}]: "
                ).strip().lower()
                if raw_ph == "":
                    raw_ph = default_use
                if raw_ph in ("all", "semua", "y"):
                    phone_count = total_phones
                    break
                if raw_ph.isdigit() and 1 <= int(raw_ph) <= total_phones:
                    phone_count = int(raw_ph)
                    break
                print(f"   [!] Ketik 'all' atau angka antara 1 sampai {total_phones}.")

            if target_success > 0 and phone_count > target_success:
                phone_count = target_success
                print(f"   [INFO] Karena target hanya {target_success} akun, otomatis pakai {phone_count} phone saja.")

        selected_phones = vmos_devices[:phone_count]

        change_fn = input(f"3. Apakah mau diganti nama depannya? (default: {DEFAULT_FIRST_NAME}) (y/n) [n]: ").strip().lower()
        if change_fn == "y":
            while True:
                custom_fn = input("   -> Masukkan nama depan baru: ").strip()
                if custom_fn and custom_fn.replace(" ", "").isalpha():
                    first_name = custom_fn
                    break
                print("   [!] Masukkan nama depan huruf saja (contoh: riyandi, budi, yanto).")
        else:
            first_name = DEFAULT_FIRST_NAME

        change_pw = input(f"4. Apakah mau diganti passwordnya? (default: {DEFAULT_PASSWORD}) (y/n) [n]: ").strip().lower()
        if change_pw == "y":
            while True:
                custom_pw = input("   -> Masukkan password baru: ").strip()
                if len(custom_pw) >= 8:
                    password = custom_pw
                    break
                print("   [!] Password minimal 8 karakter (huruf, angka, simbol).")
        else:
            password = DEFAULT_PASSWORD

        use_adb = input("5. Apakah mau di loginkan di HP asli lewat adb devices? (y/n) [n]: ").strip().lower()
        adb_enabled = False
        adb_devices = []
        if use_adb == "y":
            print("   -> Mengecek perangkat ADB yang aktif...")
            adb_devices = get_connected_adb_devices()
            if adb_devices:
                adb_enabled = True
                print(f"   [+] Ditemukan {len(adb_devices)} perangkat ADB aktif:")
                for idx, serial in enumerate(adb_devices, 1):
                    print(f"       {idx}. {serial}")
            else:
                print("   [!] Tidak ada perangkat ADB aktif yang terdeteksi (pastikan USB Debugging aktif).")
                retry_adb = input("   -> Lanjut tanpa login HP asli? (y/n) [y]: ").strip().lower()
                if retry_adb == "n":
                    continue
                adb_enabled = False

        print("\n------------------------------------------------------------")
        print("                    RINGKASAN KONFIGURASI                   ")
        print("------------------------------------------------------------")
        print(f"  Target Akun  : {'Unlimited (0)' if target_success == 0 else target_success}")
        slot_desc = ", ".join(f"Slot#{i}:{d.get('padName')}({d['padCode']})" for i, d in enumerate(selected_phones, 1))
        print(f"  Phone VMOS   : {phone_count}/{total_phones} [{slot_desc}]")
        print(f"  Nama Depan   : {first_name}")
        print(f"  Password     : {password}")
        if adb_enabled:
            print(f"  Login HP ADB : YA (antrean 1-per-1 -> {', '.join(adb_devices)})")
        else:
            print("  Login HP ADB : TIDAK")
        print("------------------------------------------------------------")

        confirm = input("Apakah konfigurasi sudah sesuai? (y/n): ").strip().lower()
        if confirm == "y":
            return {
                "target_success": target_success,
                "selected_phones": selected_phones,
                "first_name": first_name,
                "password": password,
                "adb_enabled": adb_enabled,
                "adb_devices": adb_devices,
            }
        print("\n[*] Mengulang konfigurasi...\n")


def run_single_cycle(
    api: VMOSCloudAPI,
    pad_code: str,
    tag: str,
    equipment_id: int = 0,
    first_name: str = DEFAULT_FIRST_NAME,
    password: str = DEFAULT_PASSWORD,
) -> tuple:
    print(f"[{tag}] [0] Mengecek kesiapan & sinkronisasi slot device (eqId={equipment_id}, pad={pad_code})...", flush=True)
    ready, pad_code = api.wait_device_ready(
        pad_code, timeout=300, initial_wait=0, tag=tag, require_stable=False, equipment_id=equipment_id
    )
    if not ready:
        print(f"[{tag}]     [-] Device {pad_code} tidak kunjung siap (timeout).", flush=True)
        return False, "NOT_READY", pad_code

    # Pengaman: jika device masih punya akun Google lama di sistem (belum bersih/ter-reset), langsung ganti/reset dulu!
    existing_acc = api.run_cmd(pad_code, "dumpsys account | grep -iE 'Account \\{name=[^,]+, type=com\\.google\\}' | head -n 1", timeout=8)
    if "account {name=" in existing_acc.lower():
        print(f"[{tag}]     [!] Device {pad_code} masih berisi akun Google lama ({existing_acc.strip()[:70]}) -> wajib reset/ganti device dulu!", flush=True)
        return False, "DEVICE_DIRTY", pad_code

    # Pastikan operator SIM selaras dengan IP Indonesia (anti mismatch SingTel/HK vs IP ID-Jakarta)
    sim_iso = api.run_cmd(pad_code, "getprop gsm.sim.operator.iso-country", timeout=8).strip().lower()
    if sim_iso and not sim_iso.startswith("id"):
        print(f"[{tag}]     [INFO] SIM terdeteksi '{sim_iso}' (bukan 'id') -> sinkronkan ke SIM Indonesia (updateSIM)...", flush=True)
        if api.sync_sim_indonesia(pad_code):
            ready, pad_code = api.wait_device_ready(
                pad_code, timeout=120, initial_wait=12, tag=tag, require_stable=True, equipment_id=equipment_id
            )
            if not ready:
                return False, "NOT_READY", pad_code

    print(f"[{tag}] [1] Kembali ke Home & siapkan Play Store...", flush=True)
    api.run_cmd(pad_code, "input keyevent 3")
    human_pause(0.6, 1.0)

    if not open_playstore_and_tap_signin(api, pad_code, tag):
        return False, "", pad_code

    print(f"[{tag}] [4] Menunggu layar Google (cek popup SKIP / Sign in via XML)...", flush=True)
    human_pause(1.3, 1.8)
    home_recoveries = 0
    cached_ca_node = None
    for attempt in range(1, 15):
        nodes = api.get_xml_dom_nodes(
            pad_code,
            filter_grep="SKIP|Lewati|Sign in with ease|Login dengan mudah|Create account|Buat akun|Email or phone|Email atau ponsel|Apps list|System Tools",
        )
        texts = [n["text"] or n["desc"] for n in nodes if n["text"] or n["desc"]]
        joined = " | ".join(texts).lower()

        skip_node = api.find_text_node(nodes, ["SKIP", "Lewati"], exact=True)
        if skip_node or "sign in with ease" in joined or "login dengan mudah" in joined:
            if skip_node:
                sx, sy = skip_node["center"]
                api.tap(pad_code, sx, sy)
                print(f"[{tag}]     -> SKIP (XML): True | TAPPED ({sx},{sy})", flush=True)
            else:
                ok_s, info_s = api.tap_selector(pad_code, "skip_ease", retries=2, delay=0.35)
                print(f"[{tag}]     -> SKIP (XML): {ok_s} | {info_s}", flush=True)
            human_pause(1.2, 1.7)
            break

        ca_hit = api.find_text_node(nodes, ["Create account", "Buat akun"], exact=False)
        if ca_hit or "email or phone" in joined or "email atau ponsel" in joined:
            cached_ca_node = ca_hit
            break

        if ("apps list" in joined or "system tools" in joined) and home_recoveries < 3:
            home_recoveries += 1
            print(f"[{tag}]     [!] Terlempar ke Home, buka ulang Play Store ({home_recoveries}/3)...", flush=True)
            open_playstore_and_tap_signin(api, pad_code, tag)
            human_pause(1.2, 1.6)
            continue
        time.sleep(0.8)

    print(f"[{tag}] [5] Klik 'Create account' -> 'For my personal use' (XML)...", flush=True)
    entered_name_page = False
    for ca_attempt in range(1, 4):
        ca = cached_ca_node if (ca_attempt == 1 and cached_ca_node) else None
        if ca is None:
            nodes = api.get_xml_dom_nodes(
                pad_code,
                hide_kb_first=True,
                filter_grep="Create account|Buat akun|EditText",
            )
            ca = api.find_text_node(nodes, ["Create account", "Buat akun"], exact=False)
            if ca is None:
                if len([n for n in nodes if "EditText" in n["cls"]]) >= 2:
                    entered_name_page = True
                    break
                time.sleep(0.8)
                continue

        cx, cy = ca["center"]
        x1, y1, x2, y2 = ca["bounds"]
        api.tap(pad_code, cx, cy)
        print(f"[{tag}]     -> [Try {ca_attempt}] Create account (XML): TAPPED ({cx},{cy})", flush=True)
        time.sleep(0.95)

        ok_pu, info_pu = api.tap_selector(pad_code, "personal_use", retries=1, delay=0.3)
        if ok_pu:
            print(f"[{tag}]     -> Personal use (XML): {info_pu}", flush=True)
        else:
            pu_x, pu_y = cx, y2 + int((y2 - y1) * 1.1)
            api.tap(pad_code, pu_x, pu_y)
            print(f"[{tag}]     -> Personal use (XML-bounds offset): TAPPED ({pu_x},{pu_y})", flush=True)
        human_pause(1.2, 1.6)

        if len(api.get_edit_texts(pad_code, hide_kb_first=True)) >= 2:
            entered_name_page = True
            break
        print(f"[{tag}]     [!] Belum masuk halaman Nama, coba ulang Create account...", flush=True)

    if not entered_name_page:
        print(f"[{tag}]     [-] Gagal masuk halaman Nama setelah 3x percobaan.", flush=True)
        return False, "", pad_code

    ok_n, first_name, _ = fill_name_step(api, pad_code, tag, first_name=first_name)
    if not ok_n:
        return False, "", pad_code

    if not fill_basic_info_step(api, pad_code, tag):
        return False, "", pad_code

    ok_e, email = fill_email_step(api, pad_code, tag, first_name)
    print(f"[{tag}]     -> Email: {ok_e} | {email}", flush=True)
    if not ok_e:
        return False, "", pad_code

    if not fill_password_step(api, pad_code, tag, password):
        return False, "", pad_code

    after_pw = wait_after_password(api, pad_code)
    if is_phone_verify_blocked(after_pw):
        return False, "PHONE_VERIFY", pad_code
    if is_create_account_error(after_pw):
        print(f"[{tag}]     [!] Google Error pasca-password: {after_pw[:6]}", flush=True)
        return False, "CREATE_ERROR", pad_code

    if not review_account_step(api, pad_code, tag):
        return False, "CREATE_ERROR", pad_code
    if not agree_terms_step(api, pad_code, tag):
        return False, "", pad_code
    if not finish_post_agree_steps(api, pad_code, tag, email=email):
        return False, "", pad_code

    return True, email, pad_code


def adb_login_worker(adb_q: queue.Queue, adb_serials: list):
    active_serials = list(adb_serials)
    while True:
        item = adb_q.get()
        if item is None:
            adb_q.task_done()
            break
        email, password = item
        if not active_serials:
            adb_q.task_done()
            continue

        logged_in_ok = False
        for serial in active_serials:
            print(f"[ADB-QUEUE] Login {email} ke HP asli ({serial})...", flush=True)
            try:
                adb_dev = ADBDevice(serial)
                ok_adb, adb_info = adb_dev.login_google_account(email, password, open_from_gmail=False)
                if adb_info == "CAPTCHA":
                    print(f"[ADB-QUEUE] Akun {email} di {serial} kena CAPTCHA -> dilewati (tetap ada di login.txt), lanjut akun berikutnya!", flush=True)
                    continue
                if ok_adb:
                    logged_in_ok = True
                print(f"[ADB-QUEUE] Hasil login {email} di {serial}: ok={ok_adb} ({adb_info})", flush=True)
            except Exception as e:
                print(f"[ADB-QUEUE] Error login {serial}: {e}", flush=True)

        if logged_in_ok and remove_account_from_login_file(email, LOGIN_FILE):
            print(f"[ADB-QUEUE] Akun {email} dihapus dari login.txt (arsip accounts.txt tetap tersimpan).", flush=True)

        adb_q.task_done()


def load_accounts_from_txt(file_path: str) -> list[tuple[str, str]]:
    """Baca daftar akun format email|password dari file .txt."""
    accounts = []
    if not os.path.isfile(file_path):
        return accounts
    with open(file_path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "|" in line:
                email, pw = line.split("|", 1)
            elif ":" in line:
                email, pw = line.split(":", 1)
            else:
                continue
            email, pw = email.strip(), pw.strip()
            if email and pw:
                accounts.append((email, pw))
    return accounts


def run_adb_login_from_txt_mode():
    """Mode 2: Login akun dari login.txt ke HP asli via ADB, lalu otomatis hapus akun yang sudah sukses login."""
    print("\n============================================================")
    print("          MODE 2: LOGIN AKUN DARI FILE TXT (ADB)            ")
    print("============================================================")

    adb_devices = get_connected_adb_devices()
    if not adb_devices:
        print("❌ Tidak ada perangkat ADB aktif yang terdeteksi (pastikan kabel terhubung & USB Debugging aktif).", flush=True)
        return

    print(f"📱 Ditemukan {len(adb_devices)} HP fisik ADB aktif:")
    for idx, serial in enumerate(adb_devices, 1):
        print(f"   {idx}. {serial}")

    while True:
        raw_file = input(f"\n1. File antrean login .txt [{LOGIN_FILE}]: ").strip()
        txt_path = raw_file if raw_file else LOGIN_FILE
        accounts = load_accounts_from_txt(txt_path)
        if accounts:
            break
        print(f"   [!] File '{os.path.basename(txt_path)}' kosong atau tidak ada akun antrean.")
        if os.path.abspath(txt_path) == os.path.abspath(LOGIN_FILE):
            print("       Jalankan Mode 1 dulu agar bot mengisi accounts.txt & login.txt, atau ketik 'accounts.txt'.")
        retry = input("   -> Coba masukkan nama file lain? (y/n) [n]: ").strip().lower()
        if retry != "y":
            return

    is_login_queue = os.path.abspath(txt_path) == os.path.abspath(LOGIN_FILE)
    total_acc = len(accounts)
    print(f"📄 Ditemukan {total_acc} akun antrean di {os.path.basename(txt_path)}:")
    print(f"   • Awal  (#1): {accounts[0][0]}")
    if total_acc > 1:
        print(f"   • Akhir (#{total_acc}): {accounts[-1][0]}")

    while True:
        raw_pos = input("2. Ambil dari urutan 'awal' atau 'akhir'? (awal/akhir) [awal]: ").strip().lower()
        if raw_pos == "":
            raw_pos = "awal"
        if raw_pos in ("awal", "akhir"):
            break
        print("   [!] Ketik 'awal' atau 'akhir'.")

    while True:
        raw_count = input(f"3. Mau login berapa akun? (all / 1-{total_acc}) [all]: ").strip().lower()
        if raw_count in ("", "all", "semua"):
            count = total_acc
            break
        if raw_count.isdigit() and 1 <= int(raw_count) <= total_acc:
            count = int(raw_count)
            break
        print(f"   [!] Ketik 'all' atau angka 1 sampai {total_acc}.")

    selected_accounts = accounts[-count:] if raw_pos == "akhir" else accounts[:count]

    print("\n------------------------------------------------------------")
    print("                 RINGKASAN LOGIN ADB (TXT)                  ")
    print("------------------------------------------------------------")
    print(f"  File Sumber : {txt_path}")
    print(f"  Auto-Hapus  : {'YA (baris sukses dihapus dari login.txt)' if is_login_queue else 'TIDAK (file arsip)'}")
    print(f"  Jumlah Akun : {len(selected_accounts)} akun (urutan {raw_pos})")
    print(f"  Target HP   : {', '.join(adb_devices)}")
    for i, (em, _) in enumerate(selected_accounts[:5], 1):
        print(f"    {i}. {em}")
    if len(selected_accounts) > 5:
        print(f"    ... (+{len(selected_accounts) - 5} akun lainnya)")
    print("------------------------------------------------------------")

    confirm = input("Mulai login akun ke HP asli? (y/n): ").strip().lower()
    if confirm != "y":
        print("[*] Dibatalkan.", flush=True)
        return

    sys.stdout = TimestampedStdout(sys.stdout)
    run_start = time.time()
    print(f"🚀 Mulai login {len(selected_accounts)} akun dari {os.path.basename(txt_path)} ke HP ADB...", flush=True)

    active_serials = list(adb_devices)
    ok_count = 0
    fail_count = 0

    for idx, (email, pw) in enumerate(selected_accounts, 1):
        logged_in_ok = False
        for serial in active_serials:
            print(f"[ADB {idx}/{len(selected_accounts)}] Login {email} ke HP ({serial})...", flush=True)
            try:
                adb_dev = ADBDevice(serial)
                ok_adb, adb_info = adb_dev.login_google_account(email, pw, open_from_gmail=False)
                if adb_info == "CAPTCHA":
                    fail_count += 1
                    print(
                        f"[ADB {idx}/{len(selected_accounts)}] Akun {email} kena CAPTCHA -> dilewati "
                        f"(TIDAK dihapus dari {os.path.basename(txt_path)}), lanjut akun selanjutnya!",
                        flush=True,
                    )
                    continue
                if ok_adb:
                    ok_count += 1
                    logged_in_ok = True
                else:
                    fail_count += 1
                print(f"[ADB {idx}/{len(selected_accounts)}] Hasil {email} di {serial}: ok={ok_adb} ({adb_info})", flush=True)
            except Exception as e:
                fail_count += 1
                print(f"[ADB] Error login {email} di {serial}: {e}", flush=True)
        if logged_in_ok and is_login_queue:
            if remove_account_from_login_file(email, LOGIN_FILE):
                print(f"[ADB {idx}/{len(selected_accounts)}] Akun {email} dihapus dari login.txt (arsip accounts.txt aman).", flush=True)

    print(
        f"🏁 Login ADB selesai! Sukses: {ok_count} | Gagal/Skip: {fail_count} | Waktu: {format_duration(time.time() - run_start)}",
        flush=True,
    )


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    is_cli_flag = any(f in sys.argv for f in ("--farm", "--target", "--setup-only", "--change-device"))
    if not is_cli_flag:
        print("\n============================================================")
        print("                  PILIH MODE BOT GMAIL FARM                 ")
        print("============================================================")
        print("  1. Bikin akun Gmail baru (VMOS Cloud)")
        print("  2. Login akun dari file login.txt ke HP asli (ADB)")
        print("============================================================")
        while True:
            mode = input("Pilih mode (1/2) [1]: ").strip()
            if mode in ("", "1"):
                break
            if mode == "2":
                run_adb_login_from_txt_mode()
                return
            print("   [!] Masukkan angka 1 atau 2.")

    print("[*] Mengecek koneksi API VMOS Cloud...", flush=True)
    try:
        probe_api = VMOSCloudAPI()
        ok_api, vmos_devices, err_msg = get_all_vmos_devices(probe_api)
        if not ok_api:
            print(f"❌ Gagal terhubung ke API VMOS Cloud ({err_msg})", flush=True)
            return
    except Exception as e:
        print(f"❌ Gagal terhubung ke API VMOS Cloud: {e}", flush=True)
        return

    print("✅ API VMOS Cloud terhubung dengan baik!", flush=True)

    if not vmos_devices:
        print("❌ Tidak ada device VMOS yang ditemukan di akun ini.", flush=True)
        return

    print(f"📱 Ditemukan {len(vmos_devices)} phone VMOS (diurutkan berdasarkan equipmentId):", flush=True)
    for idx, d in enumerate(vmos_devices, 1):
        code = d["padCode"]
        eq_id = d.get("equipmentId", 0)
        name = d.get("padName", "VMOS")
        st = probe_api.get_pad_status(code)
        st_label = probe_api.PAD_STATUS_LABELS.get(st, f"Status-{st}")
        st_icon = "✅" if st == 10 else "⏳"
        rem_m = probe_api.get_remaining_minutes(code)
        rem_h, rem_mm = divmod(int(rem_m), 60)
        print(
            f"   Slot #{idx}. {st_icon} {name} (pad={code} | eqId={eq_id}) | Status: {st_label} | Sisa sewa: {rem_h}j {rem_mm}m",
            flush=True,
        )

    if "--setup-only" in sys.argv:
        cfg = prompt_interactive_config(vmos_devices)
        print("\n[CONFIG READY]:", {k: (len(v) if k == "selected_phones" else v) for k, v in cfg.items()})
        return

    if "--change-device" in sys.argv:
        d0 = vmos_devices[0]
        handle_change_device(probe_api, d0["padCode"], "P1", equipment_id=int(d0.get("equipmentId", 0)), reason="Manual swap")
        return

    if "--target" in sys.argv:
        idx = sys.argv.index("--target")
        target_success = int(sys.argv[idx + 1]) if idx + 1 < len(sys.argv) else 1
        selected_phones = vmos_devices[:target_success] if target_success > 0 else vmos_devices
        first_name = DEFAULT_FIRST_NAME
        password = DEFAULT_PASSWORD
        adb_enabled = False
        adb_devices = []
    else:
        cfg = prompt_interactive_config(vmos_devices)
        target_success = cfg["target_success"]
        selected_phones = cfg["selected_phones"]
        first_name = cfg["first_name"]
        password = cfg["password"]
        adb_enabled = cfg["adb_enabled"]
        adb_devices = cfg["adb_devices"]

    sys.stdout = TimestampedStdout(sys.stdout)
    run_start = time.time()
    print(
        f"🚀 Bot mulai berjalan | Mode: XML/YML Selector | Target: {'Unlimited' if target_success == 0 else target_success} | "
        f"Phone VMOS: {len(selected_phones)} | Nama: {first_name} | ADB: {'YA' if adb_enabled else 'TIDAK'}",
        flush=True,
    )

    adb_q: queue.Queue = queue.Queue()
    adb_thread = None
    if adb_enabled and adb_devices:
        adb_thread = threading.Thread(target=adb_login_worker, args=(adb_q, adb_devices), daemon=True)
        adb_thread.start()

    state_lock = threading.Lock()
    state = {"created": 0, "in_flight": 0, "attempts": 0}

    def vmos_worker(slot_idx: int, initial_pad: str, eq_id: int, dev_name: str):
        worker_api = VMOSCloudAPI()
        pad_code = initial_pad
        short_name = dev_name.replace("Samsung ", "").replace("samsung ", "").strip()
        tag = f"P{slot_idx}|{short_name}"
        consec_fails = 0

        while True:
            should_wait = False
            with state_lock:
                if target_success > 0 and state["created"] >= target_success:
                    break
                if target_success > 0 and (state["created"] + state["in_flight"]) >= target_success:
                    should_wait = True
                else:
                    state["in_flight"] += 1
                    state["attempts"] += 1
                    attempt_no = state["attempts"]
            if should_wait:
                time.sleep(2.0)
                continue

            # Sinkronkan padCode dengan equipmentId slot ini sebelum mulai cycle
            pad_code = worker_api.resolve_pad_by_equipment_id(eq_id, fallback_pad=pad_code)
            cycle_start = time.time()
            print(f"[{tag}] === CYCLE #{attempt_no} | Slot#{slot_idx} eqId={eq_id} | PadCode: {pad_code} ===", flush=True)

            ok, result, pad_code = run_single_cycle(
                worker_api, pad_code, tag, equipment_id=eq_id, first_name=first_name, password=password
            )
            cycle_dur = format_duration(time.time() - cycle_start)
            total_dur = format_duration(time.time() - run_start)

            if ok:
                consec_fails = 0
                with state_lock:
                    state["in_flight"] -= 1
                    state["created"] += 1
                    done_count = state["created"]
                    more_needed = (target_success == 0) or ((state["created"] + state["in_flight"]) < target_success)
                save_account(result, password, tag=tag)
                print(
                    f"[{tag}] [SUKSES #{done_count}] Akun jadi: {result}|{password} | ⏱ Cycle: {cycle_dur} | Total: {total_dur}",
                    flush=True,
                )
                if adb_thread is not None:
                    adb_q.put((result, password))
                    print(f"[{tag}] -> Akun {result} masuk antrean ADB (VMOS langsung Change device!)", flush=True)
                pad_code = handle_change_device(
                    worker_api,
                    pad_code,
                    tag,
                    equipment_id=eq_id,
                    reason=f"Akun #{done_count} selesai",
                    wait_ready=more_needed,
                )
                if pad_code == "RENEW_REQUIRED":
                    break
            else:
                with state_lock:
                    state["in_flight"] -= 1
                if result in ("PHONE_VERIFY", "CREATE_ERROR", "DEVICE_DIRTY"):
                    consec_fails = 0
                    reason_map = {
                        "PHONE_VERIFY": "Kena Verify Phone Number",
                        "CREATE_ERROR": "Google Error (Could not create account)",
                        "DEVICE_DIRTY": "Device masih berisi akun Google lama",
                    }
                    reason_lbl = reason_map.get(result, result)
                    print(f"[{tag}] [!] Cycle #{attempt_no} -> {reason_lbl} ({cycle_dur})", flush=True)
                    pad_code = handle_change_device(
                        worker_api, pad_code, tag, equipment_id=eq_id, reason=reason_lbl
                    )
                    if pad_code == "RENEW_REQUIRED":
                        break
                else:
                    consec_fails += 1
                    if consec_fails < 2:
                        print(f"[{tag}] [!] Cycle #{attempt_no} gagal ({cycle_dur}) -> coba ulang di device sama tanpa buang kuota Change device...", flush=True)
                        time.sleep(3)
                    else:
                        consec_fails = 0
                        print(f"[{tag}] [!] Gagal 2x beruntun ({cycle_dur}), ganti device & ulangi...", flush=True)
                        pad_code = handle_change_device(
                            worker_api, pad_code, tag, equipment_id=eq_id, reason="Recovery gagal 2x"
                        )
                        if pad_code == "RENEW_REQUIRED":
                            break

    threads = []
    for idx, dev in enumerate(selected_phones, 1):
        eq_id = int(dev.get("equipmentId", 0))
        t = threading.Thread(
            target=vmos_worker,
            args=(idx, dev["padCode"], eq_id, dev.get("padName", f"Phone{idx}")),
        )
        t.start()
        threads.append(t)
        time.sleep(2.5)  # Stagger antar slot agar request API awal tidak bertumbukan

    for t in threads:
        t.join()

    if adb_thread is not None:
        print("⏳ Menunggu antrean login HP asli (ADB) selesai...", flush=True)
        adb_q.put(None)
        adb_q.join()
        adb_thread.join(timeout=10)

    print(
        f"🏁 Selesai! Total akun sukses: {state['created']} | Total waktu: {format_duration(time.time() - run_start)}",
        flush=True,
    )


if __name__ == "__main__":
    main()
