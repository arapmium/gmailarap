import time
from vmos_client import VMOSCloudAPI

def click_by_text(api: VMOSCloudAPI, pad_code: str, search_texts: list, fallback_coords: tuple = None):
    """
    Dump UI Android, cari teks elemen (case-insensitive), ambil bounds [x1,y1][x2,y2],
    hitung center (cx, cy), lalu tap. Jika gagal, gunakan fallback_coords jika ada.
    """
    regex = "\\|".join([f"text=\\\"[^\\\"]*{t}[^\\\"]*\\\"" for t in search_texts])
    
    script = (
        "uiautomator dump /sdcard/ui.xml\n"
        f"coords=$(cat /sdcard/ui.xml | tr '>' '\\n' | grep -i -E '({regex})' | head -n 1 | sed -n 's/.*bounds=\"\\[\\([0-9]*\\),\\([0-9]*\\)\\]\\[\\([0-9]*\\),\\([0-9]*\\)\\]\".*/\\1 \\2 \\3 \\4/p')\n"
        "if [ -n \"$coords\" ]; then\n"
        "  set -- $coords\n"
        "  cx=$(( ($1 + $3) / 2 ))\n"
        "  cy=$(( ($2 + $4) / 2 ))\n"
        "  input tap $cx $cy\n"
    )
    if fallback_coords:
        script += (
            "else\n"
            f"  input tap {fallback_coords[0]} {fallback_coords[1]}\n"
        )
    script += "fi\n"

    return api.request(
        "POST",
        "/vcpcloud/api/padApi/asyncCmd",
        json_data={"padCodes": [pad_code], "scriptContent": script}
    )

def main():
    api = VMOSCloudAPI()
    pad_code = "ACP6476KYD9ADJHT"

    print("=== Alur: Create Account -> For my personal use ===")
    
    # 1. Tutup keyboard jika sedang terbuka agar tombol Create Account terlihat jelas
    print("\n[1/3] Menutup soft keyboard jika ada...")
    api.request(
        "POST",
        "/vcpcloud/api/padApi/asyncCmd",
        json_data={"padCodes": [pad_code], "scriptContent": "input keyevent 111"} # KEYCODE_ESCAPE
    )
    time.sleep(1)

    # 2. Klik "Create account" / "Buat akun"
    print("\n[2/3] Mengklik 'Create account'...")
    click_by_text(api, pad_code, ["create account", "buat akun"], fallback_coords=(180, 1000))
    
    # Tunggu popup/dropdown muncul
    time.sleep(2)

    # 3. Klik "For my personal use" / "Untuk penggunaan pribadi saya"
    print("\n[3/3] Mengklik 'For my personal use'...")
    click_by_text(api, pad_code, ["personal use", "pribadi saya"], fallback_coords=(240, 1140))

    print("\n[SELESAI] Perintah klik 'Create account' dan 'For my personal use' berhasil dikirim!")

if __name__ == "__main__":
    main()
