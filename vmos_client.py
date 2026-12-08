import os
import re
import time
import json
import random
import hashlib
import threading
from typing import Optional
import requests
import yaml
from dotenv import load_dotenv

load_dotenv()

BOUNDS_RE = re.compile(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]")
UI_STEPS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui_steps.yml")

# Lock global khusus saat mutasi/query daftar device & Change device agar antar-slot tidak pernah tabrakan
DEVICE_API_LOCK = threading.Lock()

# Hapus ui.xml lama sebelum dump & retry hingga file XML benar-benar segar
DUMP_UI_CMD = (
    "rm -f /sdcard/ui.xml; "
    "for _i in 1 2 3; do "
    "  uiautomator dump /sdcard/ui.xml >/dev/null 2>&1 && [ -s /sdcard/ui.xml ] && break; "
    "  sleep 0.25; "
    "done"
)

# Tutup soft keyboard secara akurat di Android 13/14/15
HIDE_KB_CMD = (
    "if dumpsys input_method | grep -qE 'mInputShown=true|mImeWindowVis=[1-9]'; then "
    "  input keyevent 4; sleep 0.30; "
    "fi"
)


def load_ui_config() -> dict:
    if os.path.isfile(UI_STEPS_PATH):
        with open(UI_STEPS_PATH, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


class VMOSCloudAPI:
    PAD_STATUS_LABELS = {
        10: "Online/Running",
        11: "Restarting",
        12: "Resetting",
        13: "Image Upgrading",
        14: "Abnormal",
        15: "Not Ready",
    }

    def __init__(self):
        self.base_url: str = os.getenv("VMOS_HOST", "https://api.vmoscloud.com").rstrip("/")
        self.access_key: str = os.getenv("VMOS_ACCESS_KEY") or ""
        self.secret_key: str = os.getenv("VMOS_SECRET_KEY") or ""
        self.session = requests.Session()
        self.ui_cfg = load_ui_config()
        self._a13_templates_cache: list[dict] = []

        if not self.access_key or not self.secret_key or "MASUKKAN_SECRET_KEY" in self.secret_key:
            raise ValueError("VMOS_ACCESS_KEY / VMOS_SECRET_KEY belum diisi di .env")

    def _generate_v2_headers(self, path: str, body_str: str) -> dict[str, str]:
        timestamp = str(int(time.time()))
        raw_to_sign = f"{self.secret_key}{timestamp}{path}{body_str}"
        signature = hashlib.sha256(raw_to_sign.encode("utf-8")).hexdigest()
        return {
            "X-Access-Key": self.access_key,
            "X-Sign": signature,
            "X-Timestamp": timestamp,
            "Content-Type": "application/json; charset=utf-8",
        }

    def request(self, method: str, endpoint: str, json_data: Optional[dict] = None, retries: int = 3) -> requests.Response:
        path = "/" + endpoint.lstrip("/")
        url = f"{self.base_url}{path}"
        body_str = json.dumps(json_data, separators=(",", ":"), ensure_ascii=False) if json_data is not None else ""
        last_err: Optional[Exception] = None
        for attempt in range(retries):
            headers = self._generate_v2_headers(path, body_str)
            try:
                return self.session.request(
                    method=method.upper(),
                    url=url,
                    headers=headers,
                    data=body_str.encode("utf-8"),
                    timeout=25,
                )
            except requests.RequestException as e:
                last_err = e
                if attempt < retries - 1:
                    time.sleep(1.5)
        if last_err is not None:
            raise last_err
        raise RuntimeError(f"Request gagal setelah {retries} percobaan: {url}")

    def get_group_devices(self, group_id: Optional[int] = None) -> requests.Response:
        payload = {"type": 0}
        if group_id is not None:
            payload["groupId"] = group_id
        return self.request("POST", "/vcpcloud/api/padApi/padGroupDevices", json_data=payload)

    def resolve_pad_by_equipment_id(self, equipment_id: int, fallback_pad: str = "") -> str:
        """Pastikan padCode selalu sinkron dengan equipmentId slot perangkat (anti tertukar/tabrakan antar-device)."""
        if not equipment_id:
            return fallback_pad
        try:
            with DEVICE_API_LOCK:
                resp = self.get_group_devices()
            if resp.status_code == 200:
                body = resp.json()
                for grp in body.get("data") or []:
                    for dev in grp.get("devices") or []:
                        if int(dev.get("equipmentId", 0)) == int(equipment_id):
                            return dev.get("padCode") or fallback_pad
        except Exception:
            pass
        return fallback_pad

    def start_app(self, pad_code: str, pkg_name: str):
        return self.request("POST", "/vcpcloud/api/padApi/startApp", json_data={"pkgName": pkg_name, "padCodes": [pad_code]})

    def get_foreground_app(self, pad_code: str) -> str:
        res = self.request("POST", "/vcpcloud/api/padApi/foreground-app", json_data={"padCode": pad_code})
        if res.status_code == 200:
            return res.json().get("data", {}).get("foreground", "")
        return ""

    def run_cmd(self, pad_code: str, script: str, timeout: int = 20) -> str:
        """Jalankan shell command di device dan tunggu stdout-nya via padTaskDetail."""
        res = self.request("POST", "/vcpcloud/api/padApi/asyncCmd", json_data={"padCodes": [pad_code], "scriptContent": script})
        if res.status_code != 200:
            return f"HTTP_ERR:{res.status_code}:{res.text}"
        data = res.json().get("data") or []
        if not data or not data[0].get("taskId"):
            return f"NO_TASK:{res.text}"
        task_id = data[0]["taskId"]

        deadline = time.time() + timeout
        while time.time() < deadline:
            detail = self.request("POST", "/vcpcloud/api/padApi/padTaskDetail", json_data={"taskIds": [task_id]})
            if detail.status_code == 200:
                items = detail.json().get("data") or []
                if items:
                    status = items[0].get("taskStatus")
                    if status in (3, 4, 5):
                        return items[0].get("taskResult") or items[0].get("errorMsg") or ""
            time.sleep(0.12)
        return "TIMEOUT"

    def get_xml_dom_nodes(self, pad_code: str, hide_kb_first: bool = False, filter_grep: str = "") -> list[dict]:
        """Ekstrak seluruh atribut penting node XML (text, content-desc, resource-id, class, clickable, bounds)
        langsung dari /sdcard/ui.xml secara akurat."""
        kb_prefix = f"{HIDE_KB_CMD}; " if hide_kb_first else ""
        grep_pipe = f"grep -iE '{filter_grep}' | " if filter_grep else ""
        shell = (
            f"{kb_prefix}{DUMP_UI_CMD}; "
            "if [ -s /sdcard/ui.xml ]; then "
            "  tr '>' '\\n' < /sdcard/ui.xml | grep '<node ' | "
            f"  {grep_pipe}"
            "  sed -n 's/.*text=\"\\([^\"]*\\)\".*resource-id=\"\\([^\"]*\\)\".*class=\"\\([^\"]*\\)\".*content-desc=\"\\([^\"]*\\)\".*clickable=\"\\([^\"]*\\)\".*bounds=\"\\([^\"]*\\)\".*/\\1|\\2|\\3|\\4|\\5|\\6/p'; "
            "fi"
        )
        raw = self.run_cmd(pad_code, shell, timeout=20)
        nodes = []
        for line in raw.splitlines():
            parts = line.split("|")
            if len(parts) < 6:
                continue
            m = BOUNDS_RE.search(parts[5])
            if not m:
                continue
            x1, y1, x2, y2 = map(int, m.groups())
            if x2 <= x1 or y2 <= y1:
                continue
            nodes.append({
                "text": parts[0].strip(),
                "id": parts[1].strip(),
                "cls": parts[2].strip(),
                "desc": parts[3].strip(),
                "clickable": parts[4].strip() == "true",
                "center": ((x1 + x2) // 2, (y1 + y2) // 2),
                "bounds": (x1, y1, x2, y2),
            })
        return nodes

    def get_ui_nodes(self, pad_code: str, filter_patterns: Optional[list] = None) -> list:
        grep_str = ""
        if filter_patterns:
            grep_str = "|".join(re.escape(p).replace("'", "") for p in filter_patterns)
        nodes = self.get_xml_dom_nodes(pad_code, filter_grep=grep_str)
        return [n for n in nodes if n["text"] or n["desc"]]

    def get_edit_texts(self, pad_code: str, hide_kb_first: bool = False) -> list:
        nodes = self.get_xml_dom_nodes(pad_code, hide_kb_first=hide_kb_first, filter_grep="EditText")
        edits = [n for n in nodes if "EditText" in n["cls"]]
        edits.sort(key=lambda f: (f["bounds"][1], f["bounds"][0]))
        return edits

    def get_spinners(self, pad_code: str, hide_kb_first: bool = False) -> list:
        nodes = self.get_xml_dom_nodes(pad_code, hide_kb_first=hide_kb_first, filter_grep="Spinner")
        spinners = [n for n in nodes if "Spinner" in n["cls"]]
        spinners.sort(key=lambda f: (f["bounds"][1], f["bounds"][0]))
        return spinners

    def get_interactive_nodes(self, pad_code: str, hide_kb_first: bool = False) -> list:
        return self.get_xml_dom_nodes(
            pad_code,
            hide_kb_first=hide_kb_first,
            filter_grep="EditText|Spinner|Button|clickable=\"true\"",
        )

    @staticmethod
    def find_edit_node(nodes: list[dict], resource_id: str = "", fallback_index: int = 0) -> Optional[dict]:
        edits = [n for n in nodes if "EditText" in n["cls"]]
        edits.sort(key=lambda f: (f["bounds"][1], f["bounds"][0]))
        if resource_id:
            hit = next((e for e in edits if e["id"] == resource_id), None)
            if hit is not None:
                return hit
        if len(edits) > fallback_index:
            return edits[fallback_index]
        return None

    @staticmethod
    def find_spinner_nodes(nodes: list[dict]) -> list[dict]:
        spinners = [n for n in nodes if "Spinner" in n["cls"]]
        spinners.sort(key=lambda f: (f["bounds"][1], f["bounds"][0]))
        return spinners

    @staticmethod
    def find_text_node(nodes: list[dict], patterns: list[str], exact: bool = False) -> Optional[dict]:
        low_pats = [p.lower() for p in patterns]
        for n in nodes:
            x1, y1, x2, y2 = n["bounds"]
            if x2 <= x1 or y2 <= y1:
                continue
            cx, cy = n["center"]
            if cx <= 10 or cy <= 50:
                continue
            t = n["text"].lower()
            d = n["desc"].lower()
            for p in low_pats:
                if exact:
                    if t == p or d == p:
                        return n
                else:
                    if (t and p in t) or (d and p in d):
                        return n
        return None

    @staticmethod
    def build_tap_cmd(x: int, y: int, jitter: int = 8) -> str:
        tx = max(1, x + random.randint(-jitter, jitter))
        ty = max(1, y + random.randint(-jitter, jitter))
        return f"input tap {tx} {ty}"

    def tap(self, pad_code: str, x: int, y: int, jitter: int = 8) -> str:
        return self.run_cmd(pad_code, self.build_tap_cmd(x, y, jitter=jitter), timeout=10)

    def dismiss_keyboard_if_open(self, pad_code: str) -> None:
        self.run_cmd(pad_code, HIDE_KB_CMD, timeout=10)

    def _build_natural_strokes(self, x: int, y: int, text: str) -> list[str]:
        """Tap bounds XML lalu ketik dengan suku kata 1-2 karakter alami (anti-phone-verify)."""
        tx = max(1, x + random.randint(-12, 12))
        ty = max(1, y + random.randint(-6, 6))
        dur = random.randint(60, 110)
        cmds = [f"input swipe {tx} {ty} {tx} {ty} {dur}", f"sleep {random.uniform(0.35, 0.65):.2f}"]
        clean = text.replace("'", "")
        if not clean:
            return cmds

        i = 0
        n = len(clean)
        while i < n:
            rem = n - i
            if n <= 5 or rem <= 2:
                step = 1
            else:
                step = random.choice([1, 2, 2])
            piece = clean[i:i + step].replace(" ", "%s")
            cmds.append(f"input text '{piece}'")
            i += step
            if i < n:
                if random.random() < 0.15:
                    cmds.append(f"sleep {random.uniform(0.28, 0.45):.2f}")
                else:
                    cmds.append(f"sleep {random.uniform(0.12, 0.28):.2f}")
        return cmds

    def xml_type_into_field(
        self,
        pad_code: str,
        text: str,
        resource_id: str = "",
        fallback_index: int = 0,
        dismiss_kb: bool = True,
        retries: int = 5,
    ) -> tuple[bool, str]:
        """Cari EditText langsung dari XML segar berdasarkan resource-id atau urutan index di XML,
        ambil bounds XML terbarunya, lalu tap & ketik. Anti meleset walaupun layar sempat bergeser."""
        for attempt in range(1, retries + 1):
            edits = self.get_edit_texts(pad_code, hide_kb_first=(attempt == 1))
            target = None
            if resource_id:
                target = next((e for e in edits if e["id"] == resource_id), None)
            if target is None and len(edits) > fallback_index:
                target = edits[fallback_index]
            if target is not None:
                cx, cy = target["center"]
                cmds = self._build_natural_strokes(cx, cy, text)
                if dismiss_kb:
                    cmds.append(f"sleep {random.uniform(0.30, 0.50):.2f}")
                    cmds.append(HIDE_KB_CMD)
                self.run_cmd(pad_code, "; ".join(cmds), timeout=25)
                return True, f"XML_TYPED id={target['id'] or fallback_index} ({cx},{cy})"
            time.sleep(0.7)
        return False, "EDITTEXT_NOT_IN_XML"

    def xml_tap_spinner(self, pad_code: str, index: int = 0, retries: int = 5) -> tuple[bool, str]:
        """Cari node android.widget.Spinner ke-index langsung dari XML segar lalu tap."""
        for attempt in range(1, retries + 1):
            spinners = self.get_spinners(pad_code, hide_kb_first=(attempt == 1))
            if len(spinners) > index:
                cx, cy = spinners[index]["center"]
                self.tap(pad_code, cx, cy)
                return True, f"XML_SPINNER[{index}] ({cx},{cy})"
            time.sleep(0.7)
        return False, "SPINNER_NOT_IN_XML"

    def get_screen_size(self, pad_code: str) -> tuple[int, int]:
        """Ambil resolusi fisik layar device (width, height) dari `wm size` agar swipe akurat di semua resolusi."""
        out = self.run_cmd(pad_code, "wm size", timeout=10)
        m = re.search(r"(\d+)x(\d+)", out)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            if w > 300 and h > 500:
                return w, h
        return 1080, 2400

    def find_and_tap(
        self,
        pad_code: str,
        patterns: list,
        retries: int = 6,
        delay: float = 0.4,
        exact: bool = False,
        hide_kb_first: bool = False,
    ) -> tuple:
        """Single-shot: dump UI XML segar + cari node XML yang BENAR-BENAR terlihat di layar (bounds > 0 & on-screen)
        + tap bounds XML dalam 1x asyncCmd. Anti klik offscreen [0,0][0,0]."""
        safe_pats = "|".join(re.escape(p).replace("\\ ", " ").replace("'", "") for p in patterns)
        jx = random.randint(-8, 8)
        jy = random.randint(-6, 6)
        dur = random.randint(55, 100)
        if exact:
            match_expr = f"(text|content-desc)=\"({safe_pats})\""
        else:
            match_expr = f"(text|content-desc)=\"[^\"]*({safe_pats})[^\"]*\""

        kb_prefix = f"{HIDE_KB_CMD}; " if hide_kb_first else ""
        shell = (
            f"{kb_prefix}{DUMP_UI_CMD}; "
            "sz=$(wm size 2>/dev/null | grep -oE '[0-9]+x[0-9]+' | tail -n 1); "
            "sw=${sz%x*}; sh=${sz#*x}; [ -z \"$sw\" ] && sw=1080; [ -z \"$sh\" ] && sh=2400; "
            "if [ -s /sdcard/ui.xml ]; then "
            "  found=0; "
            f"  tr '>' '\\n' < /sdcard/ui.xml | grep -iE '{match_expr}' | while IFS= read -r line; do "
            "    b=$(echo \"$line\" | sed -n 's/.*bounds=\"\\[\\([0-9]*\\),\\([0-9]*\\)\\]\\[\\([0-9]*\\),\\([0-9]*\\)\\]\".*/\\1 \\2 \\3 \\4/p'); "
            "    set -- $b; "
            "    if [ -n \"$4\" ] && [ \"$3\" -gt \"$1\" ] && [ \"$4\" -gt \"$2\" ]; then "
            "      cx=$(( ($1 + $3) / 2 )); cy=$(( ($2 + $4) / 2 )); "
            "      if [ \"$cx\" -gt 10 ] && [ \"$cx\" -lt $((sw - 10)) ] && [ \"$cy\" -gt 50 ] && [ \"$cy\" -lt $((sh - 10)) ]; then "
            f"        tx=$(( cx + ({jx}) )); ty=$(( cy + ({jy}) )); "
            "        [ \"$tx\" -lt 1 ] && tx=1; [ \"$ty\" -lt 1 ] && ty=1; "
            "        sleep 0.15; "
            "        input tap $tx $ty; "
            "        echo \"TAPPED ($tx,$ty)\"; "
            "        exit 0; "
            "      fi; "
            "    fi; "
            "  done; "
            "fi"
        )
        for attempt in range(1, retries + 1):
            out = self.run_cmd(pad_code, shell, timeout=18).strip()
            if "TAPPED" in out and "Failure calling service input" not in out and "Failed transaction" not in out:
                return True, out
            if attempt < retries:
                time.sleep(delay)
        return False, "NOT_FOUND"

    def tap_selector(
        self,
        pad_code: str,
        selector_key: str,
        retries: int = 6,
        delay: float = 0.4,
        hide_kb_first: bool = False,
    ) -> tuple[bool, str]:
        """Tap elemen berdasarkan definisi selector di ui_steps.yml."""
        sel = (self.ui_cfg.get("xml_selectors") or {}).get(selector_key) or {}
        texts = sel.get("texts") or []
        exact = bool(sel.get("exact", False))
        return self.find_and_tap(pad_code, texts, retries=retries, delay=delay, exact=exact, hide_kb_first=hide_kb_first)

    def scroll_and_tap_selector(self, pad_code: str, selector_key: str, max_scrolls: int = 5) -> tuple[bool, str]:
        """Single-shot per scroll: 2x swipe dinamis (sesuai wm size) + dump UI XML + tap tombol target yang on-screen."""
        sel = (self.ui_cfg.get("xml_selectors") or {}).get(selector_key) or {}
        patterns = sel.get("texts") or []
        exact = bool(sel.get("exact", False))
        safe_pats = "|".join(re.escape(p).replace("\\ ", " ").replace("'", "") for p in patterns)
        match_expr = f"(text|content-desc)=\"({safe_pats})\"" if exact else f"(text|content-desc)=\"[^\"]*({safe_pats})[^\"]*\""

        for s in range(1, max_scrolls + 1):
            jx = random.randint(-8, 8)
            jy = random.randint(-6, 6)
            dur = random.randint(55, 95)
            sw_dur = random.randint(230, 320)
            shell = (
                "sz=$(wm size 2>/dev/null | grep -oE '[0-9]+x[0-9]+' | tail -n 1); "
                "sw=${sz%x*}; sh=${sz#*x}; [ -z \"$sw\" ] && sw=1080; [ -z \"$sh\" ] && sh=2400; "
                "sx=$(( sw / 2 )); sy1=$(( sh * 80 / 100 )); sy2=$(( sh * 18 / 100 )); "
                f"input swipe $sx $sy1 $sx $sy2 {sw_dur}; sleep 0.22; input swipe $sx $sy1 $sx $sy2 {sw_dur}; sleep 0.25; "
                f"{DUMP_UI_CMD}; "
                "if [ -s /sdcard/ui.xml ]; then "
                f"  tr '>' '\\n' < /sdcard/ui.xml | grep -iE '{match_expr}' > /sdcard/u.match; "
                "  while IFS= read -r line; do "
                "    b=$(echo \"$line\" | sed -n 's/.*bounds=\"\\[\\([0-9]*\\),\\([0-9]*\\)\\]\\[\\([0-9]*\\),\\([0-9]*\\)\\]\".*/\\1 \\2 \\3 \\4/p'); "
                "    set -- $b; "
                "    if [ -n \"$4\" ] && [ \"$3\" -gt \"$1\" ] && [ \"$4\" -gt \"$2\" ]; then "
                "      cx=$(( ($1 + $3) / 2 )); cy=$(( ($2 + $4) / 2 )); "
                "      if [ \"$cx\" -gt 10 ] && [ \"$cx\" -lt $((sw - 10)) ] && [ \"$cy\" -gt 50 ] && [ \"$cy\" -lt $((sh - 10)) ]; then "
                f"        tx=$(( cx + ({jx}) )); ty=$(( cy + ({jy}) )); "
                "        sleep 0.35; "
                f"        input tap $tx $ty; "
                f"        echo \"SCROLL_{s}:TAPPED ($tx,$ty)\"; exit 0; "
                "      fi; "
                "    fi; "
                "  done < /sdcard/u.match; "
                "fi"
            )
            out = self.run_cmd(pad_code, shell, timeout=20).strip()
            if "TAPPED" in out and "Failure calling service input" not in out and "Failed transaction" not in out:
                return True, out
        return False, "NOT_FOUND"

    def tap_first_matching_group(self, pad_code: str, groups: list[tuple[str, list[str]]]) -> tuple[str, str]:
        """Single-shot: 1x dump UI XML segar, cek daftar grup tombol berurutan yang on-screen, langsung tap yang pertama muncul."""
        jx = random.randint(-8, 8)
        jy = random.randint(-6, 6)
        dur = random.randint(55, 100)
        parts = [
            DUMP_UI_CMD,
            "if [ ! -s /sdcard/ui.xml ]; then echo NONE; exit 0; fi",
            "sz=$(wm size 2>/dev/null | grep -oE '[0-9]+x[0-9]+' | tail -n 1); sw=${sz%x*}; sh=${sz#*x}; [ -z \"$sw\" ] && sw=1080; [ -z \"$sh\" ] && sh=2400",
            "tr '>' '\\n' < /sdcard/ui.xml > /sdcard/u.lines",
        ]
        for label, pats in groups:
            safe_pats = "|".join(re.escape(p).replace("\\ ", " ").replace("'", "") for p in pats)
            parts.append(
                f"grep -iE '(text|content-desc)=\"({safe_pats})\"' /sdcard/u.lines > /sdcard/u.match; "
                "while IFS= read -r line; do "
                "  b=$(echo \"$line\" | sed -n 's/.*bounds=\"\\[\\([0-9]*\\),\\([0-9]*\\)\\]\\[\\([0-9]*\\),\\([0-9]*\\)\\]\".*/\\1 \\2 \\3 \\4/p'); "
                "  set -- $b; "
                "  if [ -n \"$4\" ] && [ \"$3\" -gt \"$1\" ] && [ \"$4\" -gt \"$2\" ]; then "
                "    cx=$(( ($1 + $3) / 2 )); cy=$(( ($2 + $4) / 2 )); "
                "    if [ \"$cx\" -gt 10 ] && [ \"$cx\" -lt $((sw - 10)) ] && [ \"$cy\" -gt 50 ] && [ \"$cy\" -lt $((sh - 10)) ]; then "
                f"      tx=$(( cx + ({jx}) )); ty=$(( cy + ({jy}) )); "
                f"      input swipe $tx $ty $tx $ty {dur}; "
                f"      echo \"HIT:{label}:($tx,$ty)\"; exit 0; "
                "    fi; "
                "  fi; "
                "done < /sdcard/u.match"
            )
        parts.append("echo NONE")
        out = self.run_cmd(pad_code, "; ".join(parts), timeout=18).strip()
        for line in out.splitlines():
            if line.startswith("HIT:"):
                segs = line.split(":", 2)
                return segs[1], segs[2] if len(segs) > 2 else ""
        return "", out

    def visible_texts(self, pad_code: str) -> list:
        nodes = self.get_ui_nodes(pad_code)
        return [n["text"] or n["desc"] for n in nodes if n["text"] or n["desc"]]

    def get_remaining_minutes(self, pad_code: str) -> float:
        """Cek sisa waktu sewa device (menit) via /vcpcloud/api/padApi/userPadList (signExpirationTimeTamp)."""
        try:
            res = self.request("POST", "/vcpcloud/api/padApi/userPadList", json_data={"padCode": pad_code})
            if res.status_code == 200:
                body = res.json()
                data = body.get("data") or []
                now_ms = int(body.get("ts") or (time.time() * 1000))
                if data and data[0].get("signExpirationTimeTamp"):
                    exp_ms = int(data[0]["signExpirationTimeTamp"])
                    return max(0.0, (exp_ms - now_ms) / 60000.0)
        except Exception:
            pass
        return 9999.0

    def get_android13_high_machine_templates(self) -> list[dict]:
        """Ambil daftar template Phone High Machine (Cloud Real Machine) khusus Android 13 dari /vcpcloud/api/padApi/templateList.
        Prioritaskan model Global GMS (Samsung Galaxy / Google Pixel) agar tidak kena error GMS China-ROM."""
        if self._a13_templates_cache:
            return self._a13_templates_cache
        try:
            res = self.request("POST", "/vcpcloud/api/padApi/templateList", json_data={"page": 1, "rows": 500})
            if res.status_code == 200:
                records = (res.json().get("data") or {}).get("records") or []
                global_phones = []
                other_phones = []
                for item in records:
                    ver = str(item.get("goodAndroidVersion") or "").strip()
                    name = str(item.get("goodFingerprintName") or "").strip()
                    tpl_id = item.get("goodFingerprintId")
                    if ver == "13" and tpl_id and name:
                        low_name = name.lower()
                        # Hindari Tablet/Pad, seri S20 (S20/S20+/S20 Ultra/FE), dan ROM seri CN-only
                        if any(bad in low_name for bad in ("tablet", " pad", "s20", "sm-g98", "honor", "iqoo", "k60", "k70", "cn")):
                            continue
                        entry = {"id": int(tpl_id), "name": name, "androidVersion": ver}
                        if any(brand in low_name for brand in ("samsung", "galaxy", "pixel")):
                            global_phones.append(entry)
                        else:
                            other_phones.append(entry)
                phones = global_phones or other_phones
                if phones:
                    self._a13_templates_cache = phones
                    return phones
        except Exception:
            pass
        # Fallback daftar phone High Machine Android 13 Global GMS resmi VMOS (tanpa seri S20)
        return [
            {"id": 44, "name": "Samsung Galaxy A53", "androidVersion": "13"},
            {"id": 54, "name": "Samsung Galaxy A71", "androidVersion": "13"},
            {"id": 36, "name": "Google Pixel 7 Pro", "androidVersion": "13"},
            {"id": 50, "name": "Samsung Galaxy A32", "androidVersion": "13"},
            {"id": 60, "name": "Samsung Galaxy Note 20", "androidVersion": "13"},
            {"id": 251, "name": "Samsung Galaxy A23", "androidVersion": "13"},
            {"id": 598, "name": "Samsung Galaxy A54 5G", "androidVersion": "13"},
            {"id": 597, "name": "Google Pixel 7", "androidVersion": "13"},
        ]

    def get_pad_detail_info(self, pad_code: str) -> dict:
        """Ambil detail instance (padStatus, padType, imageId, realPhoneTemplateId, dll.) dari /vcpcloud/api/padApi/infos."""
        try:
            res = self.request("POST", "/vcpcloud/api/padApi/infos", json_data={"padCodes": [pad_code]})
            if res.status_code == 200:
                page_data = (res.json().get("data") or {}).get("pageData") or []
                if page_data:
                    return page_data[0]
        except Exception:
            pass
        return {}

    def change_config_high_machine_android13(self, pad_code: str) -> tuple[bool, str, dict]:
        """Reset penuh & ganti identitas High Machine (Phone Android 13 Global GMS) saat /replacement tidak bisa dipakai (< 10 jam).
        Prioritas #1: /vcpcloud/api/padApi/replacePad (ganti model Android 13 + randomize IMEI, WiFi MAC, BT MAC, Android ID + countryCode ID + wipeData).
        Fallback #2: /vcpcloud/api/padApi/replaceRealAdiTemplate -> Fallback #3: /vcpcloud/api/padApi/virtualRealSwitch."""
        info = self.get_pad_detail_info(pad_code)
        cur_tpl_id = int(info.get("realPhoneTemplateId") or 0)
        cur_image_id = info.get("imageId") or "img-26112013740"
        cur_img_ver = str(info.get("imageVersion") or "").lower()
        if "13" not in cur_img_ver:
            cur_image_id = "img-26112013740"

        templates = self.get_android13_high_machine_templates()
        candidates = [t for t in templates if t["id"] != cur_tpl_id] or templates
        chosen = random.choice(candidates)
        tpl_id = chosen["id"]
        tpl_desc = f"{chosen['name']} (Android 13 | High Machine | tplId={tpl_id})"

        # 1. Jalur utama: One-Click New Device (/vcpcloud/api/padApi/replacePad) — mengubah model + IMEI + MAC + Android ID + SIM ID + wipe data
        with DEVICE_API_LOCK:
            res1 = self.request(
                "POST",
                "/vcpcloud/api/padApi/replacePad",
                json_data={
                    "padCodes": [pad_code],
                    "countryCode": "ID",
                    "realPhoneTemplateId": tpl_id,
                    "replacementRealAdiFlag": True,
                    "wipeData": True,
                },
            )
            time.sleep(1.5)
        if res1.status_code == 200:
            body1 = res1.json()
            if body1.get("code") == 200:
                return True, tpl_desc, body1

        # 2. Fallback: Modify Real Machine ADI Template (/vcpcloud/api/padApi/replaceRealAdiTemplate)
        with DEVICE_API_LOCK:
            res2 = self.request(
                "POST",
                "/vcpcloud/api/padApi/replaceRealAdiTemplate",
                json_data={
                    "padCodes": [pad_code],
                    "wipeData": True,
                    "realPhoneTemplateId": tpl_id,
                },
            )
            time.sleep(1.5)
        if res2.status_code == 200:
            body2 = res2.json()
            if body2.get("code") == 200:
                return True, tpl_desc, body2

        # 3. Fallback: Upgrade Physical Machine Image (/vcpcloud/api/padApi/virtualRealSwitch)
        with DEVICE_API_LOCK:
            res3 = self.request(
                "POST",
                "/vcpcloud/api/padApi/virtualRealSwitch",
                json_data={
                    "padCodes": [pad_code],
                    "imageId": cur_image_id,
                    "wipeData": True,
                    "realPhoneTemplateId": tpl_id,
                    "upgradeImageConvertType": "real",
                },
            )
            time.sleep(1.5)
        if res3.status_code == 200:
            body3 = res3.json()
            if body3.get("code") == 200:
                return True, tpl_desc, body3
            return False, tpl_desc, body3

        return False, tpl_desc, {"http_status": res3.status_code, "text": res3.text}

    def sync_sim_indonesia(self, pad_code: str) -> bool:
        """Sinkronkan operator SIM & timezone ke Indonesia (ID / Asia/Jakarta) agar tidak bentrok dengan IP ID-Jakarta
        (mencegah Google Verify Phone karena SIM tertinggal di HK/SingTel setelah replacePad)."""
        try:
            iso = self.run_cmd(pad_code, "getprop gsm.sim.operator.iso-country", timeout=8).strip().lower()
            if iso.startswith("id"):
                return True
        except Exception:
            pass
        try:
            with DEVICE_API_LOCK:
                res = self.request("POST", "/vcpcloud/api/padApi/updateSIM", json_data={"padCode": pad_code, "countryCode": "ID"})
                self.request("POST", "/vcpcloud/api/padApi/updateTimeZone", json_data={"padCodes": [pad_code], "timeZone": "Asia/Jakarta"})
                self.request("POST", "/vcpcloud/api/padApi/updateLanguage", json_data={"padCodes": [pad_code], "language": "en", "country": "US"})
                time.sleep(1.0)
            if res.status_code == 200 and res.json().get("code") == 200:
                return True
        except Exception:
            pass
        return False

    def one_click_new_machine(self, pad_code: str) -> tuple[bool, dict]:
        """Wrapper kompatibilitas ke change_config_high_machine_android13."""
        ok, _, body = self.change_config_high_machine_android13(pad_code)
        return ok, body

    def replace_device(self, pad_code: str, equipment_id: int = 0) -> tuple:
        """Panggil Change device (/vcpcloud/api/padApi/replacement) dengan lock terurut agar multi-device tidak tabrakan."""
        with DEVICE_API_LOCK:
            res = self.request("POST", "/vcpcloud/api/padApi/replacement", json_data={"padCode": pad_code})
            time.sleep(1.5)  # Jeda aman antar-request replace di server VMOS
        if res.status_code != 200:
            return False, pad_code, {"http_status": res.status_code, "text": res.text}
        body = res.json()
        if body.get("code") != 200:
            return False, pad_code, body
        data = body.get("data") or {}
        new_pad = data.get("padCode") or ""
        if not new_pad and equipment_id:
            new_pad = self.resolve_pad_by_equipment_id(equipment_id, fallback_pad=pad_code)
        return True, (new_pad or pad_code), body

    def get_pad_status(self, pad_code: str) -> int:
        res = self.request("POST", "/vcpcloud/api/padApi/infos", json_data={"padCodes": [pad_code]})
        if res.status_code == 200:
            page_data = (res.json().get("data") or {}).get("pageData") or []
            if page_data:
                try:
                    return int(page_data[0].get("padStatus", -1))
                except (TypeError, ValueError):
                    return -1
        return -1

    def wait_device_ready(
        self,
        pad_code: str,
        timeout: int = 300,
        initial_wait: int = 0,
        tag: str = "",
        require_stable: bool = False,
        equipment_id: int = 0,
    ) -> tuple[bool, str]:
        """Tunggu cloud phone sampai padStatus=10 + Android, GMS & UI XML siap, sekaligus pastikan padCode
        sinkron dengan equipmentId slot tersebut."""
        prefix = f"[{tag}] " if tag else "    "
        if initial_wait > 0:
            print(f"{prefix}[WAIT] Menunggu {initial_wait}d proses awal Change device / Image Upgrading...", flush=True)
            time.sleep(initial_wait)

        if equipment_id:
            pad_code = self.resolve_pad_by_equipment_id(equipment_id, fallback_pad=pad_code)

        deadline = time.time() + timeout
        last_status = None
        stable_hits = 0
        needed_hits = 2 if require_stable else 1

        while time.time() < deadline:
            if equipment_id:
                pad_code = self.resolve_pad_by_equipment_id(equipment_id, fallback_pad=pad_code)
            status = self.get_pad_status(pad_code)
            label = self.PAD_STATUS_LABELS.get(status, f"Status-{status}")
            if status != 10:
                stable_hits = 0
                if status != last_status:
                    print(f"{prefix}[WAIT] Device {pad_code} belum siap ({label}, code={status}) — menunggu sampai selesai...", flush=True)
                    last_status = status
                time.sleep(5)
                continue

            out = self.run_cmd(
                pad_code,
                f"getprop sys.boot_completed; pm path com.android.vending; pidof com.google.android.gms; {DUMP_UI_CMD} && [ -s /sdcard/ui.xml ] && echo UI_OK",
                timeout=15,
            ).strip()
            lines = [ln.strip() for ln in out.splitlines() if ln.strip()]
            boot_ok = bool(lines) and lines[0] == "1"
            vending_ok = "package:" in out
            gms_ok = any(ln.split()[0].isdigit() for ln in lines[1:])
            ui_ok = "UI_OK" in out

            if boot_ok and vending_ok and gms_ok and ui_ok:
                stable_hits += 1
                if stable_hits >= needed_hits:
                    print(f"{prefix}[+] Device {pad_code} READY (Online/Running, GMS & UI XML siap)!", flush=True)
                    return True, pad_code
                time.sleep(6)
                continue

            stable_hits = 0
            if last_status != 10:
                print(f"{prefix}[WAIT] Device {pad_code} Online, menunggu sistem Android / GMS / UI selesai booting...", flush=True)
                last_status = 10
            time.sleep(4)
        return False, pad_code


if __name__ == "__main__":
    client = VMOSCloudAPI()
    res = client.get_group_devices()
    print(res.status_code, res.text)
