import os
import re
import time
import random
import subprocess
import xml.etree.ElementTree as ET

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
LOCAL_ADB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tools", "adb", "adb.exe")


def get_adb_path() -> str:
    """Prioritaskan adb.exe lokal di folder tools/adb/, fallback ke adb di PATH sistem."""
    if os.path.isfile(LOCAL_ADB_PATH):
        return LOCAL_ADB_PATH
    return "adb"


class ADBDevice:
    """Kontroler HP Android fisik via USB/Wi-Fi ADB dengan interaksi bergaya manusia."""

    def __init__(self, serial: str):
        self.serial = serial
        self.adb_bin = get_adb_path()

    def shell(self, cmd: str, timeout: int = 20) -> str:
        proc = subprocess.run(
            [self.adb_bin, "-s", self.serial, "shell", cmd],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return (proc.stdout or "").strip()

    def info(self) -> dict:
        model = self.shell("getprop ro.product.model")
        android = self.shell("getprop ro.build.version.release")
        size = self.shell("wm size")
        return {
            "serial": self.serial,
            "model": model,
            "android": android,
            "size": size,
        }

    def get_ui_nodes(self) -> list:
        """Dump UI XML langsung dari HP fisik (1x shell roundtrip) dan parse utuh di Python."""
        raw = self.shell(
            "rm -f /sdcard/ui.xml; uiautomator dump /sdcard/ui.xml >/dev/null 2>&1 && cat /sdcard/ui.xml",
            timeout=15,
        )
        start = raw.find("<?xml")
        if start == -1:
            start = raw.find("<hierarchy")
        if start == -1:
            return []
        try:
            root = ET.fromstring(raw[start:].strip())
        except ET.ParseError:
            return []

        nodes = []
        for elem in root.iter("node"):
            bounds = elem.attrib.get("bounds") or ""
            m = BOUNDS_RE.search(bounds)
            if not m:
                continue
            x1, y1, x2, y2 = map(int, m.groups())
            nodes.append({
                "text": (elem.attrib.get("text") or "").strip(),
                "desc": (elem.attrib.get("content-desc") or "").strip(),
                "id": (elem.attrib.get("resource-id") or "").strip(),
                "cls": (elem.attrib.get("class") or "").strip(),
                "clickable": elem.attrib.get("clickable") == "true",
                "center": ((x1 + x2) // 2, (y1 + y2) // 2),
                "bounds": (x1, y1, x2, y2),
            })
        return nodes

    @staticmethod
    def _texts_from_nodes(nodes: list) -> list:
        return [n["text"] or n["desc"] for n in nodes if n["text"] or n["desc"]]

    @staticmethod
    def _edits_from_nodes(nodes: list) -> list:
        fields = [n for n in nodes if "EditText" in n["cls"]]
        fields.sort(key=lambda f: f["bounds"][1])
        return fields

    def visible_texts(self) -> list:
        return self._texts_from_nodes(self.get_ui_nodes())

    def get_edit_texts(self) -> list:
        return self._edits_from_nodes(self.get_ui_nodes())

    def tap(self, x: int, y: int, jitter: int = 10) -> None:
        tx = max(1, x + random.randint(-jitter, jitter))
        ty = max(1, y + random.randint(-jitter, jitter))
        dur = random.randint(35, 65)
        self.shell(f"input swipe {tx} {ty} {tx} {ty} {dur}", timeout=10)

    def tap_and_type(self, x: int, y: int, text: str, dismiss_kb: bool = False) -> None:
        """Tap field lalu ketik cepat (chunked 4-6 karakter) dalam 1x ADB shell."""
        tx = max(1, x + random.randint(-14, 14))
        ty = max(1, y + random.randint(-6, 6))
        dur = random.randint(35, 65)
        cmds = [f"input swipe {tx} {ty} {tx} {ty} {dur}", "sleep 0.18"]
        clean = text.replace("'", "")
        i = 0
        n = len(clean)
        while i < n:
            piece = clean[i:i + 5].replace(" ", "%s")
            cmds.append(f"input text '{piece}'")
            i += 5
            if i < n:
                cmds.append("sleep 0.04")
        if dismiss_kb:
            cmds.append("sleep 0.15")
            cmds.append("if dumpsys input_method | grep -qE 'mInputShown=true|mImeWindowVis=[1-9]'; then input keyevent 4; fi")
        self.shell("; ".join(cmds), timeout=max(15, n // 2 + 8))

    def dismiss_keyboard_if_open(self) -> None:
        self.shell("if dumpsys input_method | grep -qE 'mInputShown=true|mImeWindowVis=[1-9]'; then input keyevent 4; fi", timeout=8)

    def _tap_from_nodes(self, nodes: list, patterns: list, exact: bool = True) -> tuple:
        """Cari & tap tombol langsung dari snapshot XML `nodes` tanpa dump ulang."""
        lower_pats = [p.lower() for p in patterns]
        for node in nodes:
            t = node["text"].lower()
            d = node["desc"].lower()
            for p in lower_pats:
                if exact:
                    if t == p or d == p:
                        cx, cy = node["center"]
                        self.tap(cx, cy)
                        return True, f"TAPPED ({cx},{cy}) text={node['text']!r} desc={node['desc']!r}"
                else:
                    if (t and p in t) or (d and p in d):
                        cx, cy = node["center"]
                        self.tap(cx, cy)
                        return True, f"TAPPED ({cx},{cy}) text={node['text']!r} desc={node['desc']!r}"
        return False, "NOT_FOUND"

    def find_and_tap(self, patterns: list, retries: int = 4, delay: float = 0.45, exact: bool = False) -> tuple:
        for attempt in range(1, retries + 1):
            ok, info = self._tap_from_nodes(self.get_ui_nodes(), patterns, exact=exact)
            if ok:
                return True, info
            if attempt < retries:
                time.sleep(delay)
        return False, "NOT_FOUND"


    def is_account_logged_in(self, email: str) -> bool:
        """Cek instan via dumpsys account apakah akun Google sudah terdaftar di HP fisik."""
        clean_email = email.strip().lower().replace("'", "")
        if not clean_email:
            return False
        out = self.shell(f"dumpsys account | grep -iF 'name={clean_email},'", timeout=10)
        return clean_email in out.lower()

    def open_google_login_direct(self) -> None:
        """Buka langsung layar Add Google Account dengan FLAG_ACTIVITY_NEW_TASK | FLAG_ACTIVITY_CLEAR_TASK (0x10008000)
        agar halaman CAPTCHA / login akun sebelumnya ter-reset bersih ke form Email baru."""
        self.shell(
            "am force-stop com.android.settings; sleep 0.2; "
            "am start -f 0x10008000 -a android.settings.ADD_ACCOUNT_SETTINGS --esa account_types com.google >/dev/null 2>&1",
            timeout=10,
        )

    def close_google_login_flow(self) -> None:
        """Tutup bersih layar login/CAPTCHA Google sebelum pindah ke akun berikutnya."""
        self.shell(
            "input keyevent 4; sleep 0.2; input keyevent 4; sleep 0.2; "
            "am force-stop com.android.settings; input keyevent 3",
            timeout=10,
        )

    def open_app(self, pkg_name: str) -> None:
        """Buka aplikasi berdasarkan package name di HP fisik."""
        self.shell(f"monkey -p {pkg_name} -c android.intent.category.LAUNCHER 1 >/dev/null 2>&1", timeout=10)

    def open_gmail(self) -> None:
        # Tutup instance layar add-account Gmail yang mungkin tersisa dari run sebelumnya agar buka Inbox bersih
        self.shell("am force-stop com.google.android.gm", timeout=8)
        time.sleep(0.25)
        self.open_app("com.google.android.gm")

    def open_add_google_from_gmail(self) -> list:
        """Dari Gmail: klik avatar profil -> Tambahkan akun lain -> Google (cepat)."""
        print("[1] Klik avatar profil Gmail...", flush=True)
        ok_av, info_av = self.find_and_tap(["Akun dan setelan", "Account and settings", "Login sebagai", "Signed in as"], retries=5, delay=0.5)
        print(f"    -> Avatar: {ok_av} | {info_av}", flush=True)
        if not ok_av:
            return self.visible_texts()
        time.sleep(0.55)

        print("[2] Cari & klik 'Tambahkan akun lain'...", flush=True)
        ok_add = False
        for _ in range(4):
            ok_add, info_add = self.find_and_tap(["Tambahkan akun lain", "Add another account"], retries=1, delay=0.3)
            if ok_add:
                print(f"    -> Tambahkan akun lain: True | {info_add}", flush=True)
                break
            self.shell("input swipe 540 1600 540 800 220", timeout=10)
            time.sleep(0.35)
        if not ok_add:
            print("    [-] 'Tambahkan akun lain' tidak ketemu.", flush=True)
            return self.visible_texts()
        time.sleep(0.55)

        print("[3] Pilih 'Google'...", flush=True)
        ok_g, info_g = self.find_and_tap(["Google"], retries=5, delay=0.45, exact=True)
        print(f"    -> Google: {ok_g} | {info_g}", flush=True)
        time.sleep(1.5)
        return self.visible_texts()

    def login_google_account(self, email: str, password: str, open_from_gmail: bool = False) -> tuple:
        """Login akun Google di HP fisik via ADB langsung ke Google Add Account Intent (tanpa lewat Gmail).
        Return (ok, status_code)."""
        if self.is_account_logged_in(email):
            print(f"[ADB-0] Akun {email} sudah terdaftar di HP (dumpsys account) -> langsung skip & selesai!", flush=True)
            return True, "ALREADY_ON_DEVICE"

        if open_from_gmail:
            self.open_gmail()
            time.sleep(1.1)
            self.open_add_google_from_gmail()
        else:
            print("[ADB-0] Membuka langsung layar Login Google (ADD_ACCOUNT_SETTINGS)...", flush=True)
            self.open_google_login_direct()
            time.sleep(1.8)

        # Tunggu form email muncul (1x dump UI per iterasi)
        print(f"[ADB-1] Menyiapkan input email: {email}", flush=True)
        fields = []
        reset_tried = False
        for _ in range(12):
            nodes = self.get_ui_nodes()
            texts = " | ".join(self._texts_from_nodes(nodes)).lower()
            # Jika masih tertinggal halaman CAPTCHA / Verifikasi dari sesi sebelumnya, paksa buka ulang task baru!
            if any(k in texts for k in ("bukan robot", "not a robot", "recaptcha", "verifikasi diri anda", "verify it's you")):
                if not reset_tried:
                    reset_tried = True
                    print("    [!] Terdeteksi sisa layar CAPTCHA akun sebelumnya -> reset task Login Google...", flush=True)
                    self.close_google_login_flow()
                    time.sleep(0.4)
                    self.open_google_login_direct()
                    time.sleep(1.8)
                    continue
            if "lewati" in texts or "skip" in texts:
                self.find_and_tap(["Lewati", "SKIP"], retries=1, delay=0.25, exact=True)
                time.sleep(0.9)
                continue
            fields = self._edits_from_nodes(nodes)
            if fields:
                break
            time.sleep(0.6)

        if not fields:
            print("    [-] Kolom input email tidak ditemukan.", flush=True)
            return False, self.visible_texts()

        ex, ey = fields[0]["center"]
        print(f"    -> Tap & ketik email di ({ex},{ey}): {email}", flush=True)
        self.tap_and_type(ex, ey, email, dismiss_kb=True)
        time.sleep(0.2)

        ok_n1, info_n1 = self.find_and_tap(["Berikutnya", "NEXT"], retries=4, delay=0.45, exact=True)
        print(f"    -> Berikutnya (Email): {ok_n1} | {info_n1}", flush=True)
        if not ok_n1:
            return False, self.visible_texts()
        time.sleep(1.1)

        # Tunggu form password muncul — validasi ketat layar sudah pindah dari form Email ke form Password
        print("[ADB-2] Menunggu & mengisi password...", flush=True)
        pw_fields = []
        captcha_keywords = (
            "bukan robot",
            "not a robot",
            "recaptcha",
            "tantangan gambar",
            "pilih semua gambar",
            "pilih semua kotak",
            "verifikasi diri anda",
            "verify it's you",
        )
        already_exists_keywords = (
            "akun ini sudah ada di perangkat",
            "already exists on your device",
            "this account already exists",
            "already added to your device",
        )
        email_error_keywords = (
            "masukkan email atau nomor telepon yang valid",
            "enter a valid email",
            "tidak dapat menemukan akun",
            "couldn't find your google account",
        )
        password_page_keywords = (
            "masukkan sandi",
            "enter your password",
            "lupa sandi",
            "forgot password",
            "tampilkan sandi",
            "show password",
        )
        still_email_page_keywords = (
            "email atau nomor telepon",
            "email or phone",
            "lupa email?",
            "forgot email?",
        )

        for wait_try in range(1, 12):
            nodes = self.get_ui_nodes()
            cur_texts = self._texts_from_nodes(nodes)
            cur_joined = " | ".join(cur_texts).lower()

            if any(k in cur_joined for k in captcha_keywords):
                print("    [!] CAPTCHA terdeteksi setelah input email -> Skip akun ini & tutup task login!", flush=True)
                self.close_google_login_flow()
                return False, "CAPTCHA"

            if any(k in cur_joined for k in already_exists_keywords):
                print(f"    [!] Akun {email} sudah ada di perangkat ini -> tandai selesai & lanjut!", flush=True)
                self.close_google_login_flow()
                return True, "ALREADY_ON_DEVICE"

            if any(k in cur_joined for k in email_error_keywords):
                print(f"    [-] Error validasi email di layar: {cur_texts[:5]}", flush=True)
                self.close_google_login_flow()
                return False, "EMAIL_ERROR"

            is_pw_screen = any(k in cur_joined for k in password_page_keywords)
            is_still_email = any(k in cur_joined for k in still_email_page_keywords)
            if is_pw_screen and not is_still_email:
                pw_fields = self._edits_from_nodes(nodes)
                if pw_fields:
                    break

            # Jika layar masih tertahan di halaman Email (tombol Berikutnya belum kepencet), tap ulang sekali
            if is_still_email and wait_try in (4, 8):
                print("    [!] Masih di layar Email, coba tap ulang 'Berikutnya'...", flush=True)
                self.dismiss_keyboard_if_open()
                self.find_and_tap(["Berikutnya", "NEXT"], retries=1, delay=0.3, exact=True)

            time.sleep(0.65)

        if not pw_fields:
            print("    [-] Form Password tidak muncul (layar belum pindah dari Email) -> batal ketik!", flush=True)
            self.close_google_login_flow()
            return False, "STUCK_ON_EMAIL"

        px, py = pw_fields[0]["center"]
        print(f"    -> Tap & ketik password di ({px},{py})", flush=True)
        self.tap_and_type(px, py, password, dismiss_kb=True)
        time.sleep(0.2)

        ok_n2, info_n2 = self.find_and_tap(["Berikutnya", "NEXT"], retries=4, delay=0.45, exact=True)
        print(f"    -> Berikutnya (Password): {ok_n2} | {info_n2}", flush=True)
        if not ok_n2:
            return False, "NEXT_PW_NOT_FOUND"
        time.sleep(1.5)

        # Tangani layar lanjutan: 1x dump XML per step -> langsung cocokkan & tap tombol
        print("[ADB-3] Menangani layar konfirmasi setelah password...", flush=True)
        for step in range(1, 10):
            nodes = self.get_ui_nodes()
            texts = self._texts_from_nodes(nodes)
            joined = " | ".join(texts).lower()
            print(f"    [Step {step}] Layar: {texts[:5]}", flush=True)

            if any(k in joined for k in already_exists_keywords):
                print(f"    [!] Akun {email} sudah ada di perangkat ini -> selesai!", flush=True)
                return True, "ALREADY_ON_DEVICE"

            if any(k in joined for k in ("sandi salah", "wrong password", "masukkan email atau nomor telepon yang valid")):
                print(f"    [-] Gagal login (sandi/email ditolak): {texts[:5]}", flush=True)
                self.shell("input keyevent 3", timeout=8)
                return False, "AUTH_FAILED"

            # Jika sudah kembali ke Gmail / Settings / Home dan akun sudah tercatat di HP -> langsung selesai!
            if any(k in joined for k in [
                "telusuri dalam email",
                "search in mail",
                "utama",
                "daftar akun diluaskan",
                "ciutkan daftar akun",
                "kelola akun google",
                "manage your google account",
                "login sebagai",
                "signed in as",
                "kelola akun",
                "manage accounts",
                "tambahkan akun",
                "add account",
            ]):
                print("    [+] Login selesai (kembali ke layar utama/akun)!", flush=True)
                return True, "LOGIN_OK"

            # Jika layar sudah kosong / kembali ke Home Launcher, verifikasi lewat dumpsys account
            if step >= 2 and self.is_account_logged_in(email):
                # Pastikan tidak masih ada tombol konfirmasi opsional yang harus ditutup sebelum selesai
                has_optional_btn = any(
                    k in joined
                    for k in ("saya setuju", "i agree", "setuju", "accept", "lain kali", "not now", "lewati", "skip", "batal", "cancel")
                )
                if not has_optional_btn:
                    print(f"    [+] Akun {email} terverifikasi aktif di sistem Android (dumpsys account) — login selesai!", flush=True)
                    self.shell("input keyevent 3", timeout=8)
                    return True, "LOGIN_OK"

            acted = False
            for btn_group in [
                ["Saya setuju", "I agree"],
                ["Lain kali", "Not now"],
                ["Lewati", "Skip"],
                ["Batal", "Cancel"],
                ["Lainnya", "More"],
                ["Setuju", "Terima", "ACCEPT"],
                ["Lanjutkan", "Continue"],
                ["Selesai", "Done"],
            ]:
                ok_b, info_b = self._tap_from_nodes(nodes, btn_group, exact=True)
                if ok_b:
                    print(f"    -> Klik tombol: {info_b}", flush=True)
                    acted = True
                    time.sleep(1.2)
                    break

            if not acted:
                self.shell("input swipe 540 1750 540 500 220", timeout=10)
                time.sleep(0.55)
                scroll_nodes = self.get_ui_nodes()
                for btn_group in [["Saya setuju", "I agree"], ["Setuju", "Terima", "ACCEPT"]]:
                    ok_b, info_b = self._tap_from_nodes(scroll_nodes, btn_group, exact=True)
                    if ok_b:
                        print(f"    -> Klik setelah scroll: {info_b}", flush=True)
                        acted = True
                        time.sleep(1.2)
                        break
                if not acted:
                    break

        if self.is_account_logged_in(email):
            print(f"    [+] Akun {email} terverifikasi aktif di sistem Android — login selesai!", flush=True)
            self.shell("input keyevent 3", timeout=8)
            return True, "LOGIN_OK"

        return False, "INCOMPLETE"


if __name__ == "__main__":
    import sys
    dev = ADBDevice("RRCRC01RMGN")
    print("[+] ADB Connected:", dev.info(), flush=True)
    if len(sys.argv) >= 3:
        ok, final = dev.login_google_account(sys.argv[1], sys.argv[2], open_from_gmail="--from-gmail" in sys.argv)
        print(f"[RESULT] ok={ok} | screen={final[:10]}", flush=True)
    else:
        texts = dev.open_add_google_from_gmail()
        print("[FINAL SCREEN]:", texts[:20], flush=True)
