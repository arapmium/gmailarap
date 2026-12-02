import time
from vmos_client import VMOSCloudAPI

def click_skip():
    api = VMOSCloudAPI()
    pad_code = "ACP6476KYD9ADJHT"
    
    print("[*] Mengirim perintah klik tombol SKIP...")
    
    # Script shell cerdas di Android:
    # 1. Dump UI layar saat ini
    # 2. Cari elemen dengan text 'SKIP' atau 'Skip' atau 'LEWATI' atau 'Lewati'
    # 3. Ambil koordinat bounds [x1,y1][x2,y2], hitung titik tengah (center X, center Y), lalu tap
    # 4. Fallback jika uiautomator tidak merespon: tap area pojok kiri bawah (lokasi tombol SKIP)
    shell_script = (
        "uiautomator dump /sdcard/ui.xml\n"
        "coords=$(cat /sdcard/ui.xml | tr '>' '\\n' | grep -i 'text=\"[^\"]*skip[^\"]*\"' | head -n 1 | sed -n 's/.*bounds=\"\\[\\([0-9]*\\),\\([0-9]*\\)\\]\\[\\([0-9]*\\),\\([0-9]*\\)\\]\".*/\\1 \\2 \\3 \\4/p')\n"
        "if [ -n \"$coords\" ]; then\n"
        "  set -- $coords\n"
        "  cx=$(( ($1 + $3) / 2 ))\n"
        "  cy=$(( ($2 + $4) / 2 ))\n"
        "  input tap $cx $cy\n"
        "else\n"
        "  input tap 130 1520\n"
        "  input tap 180 2280\n"
        "fi\n"
    )

    res = api.request(
        "POST",
        "/vcpcloud/api/padApi/asyncCmd",
        json_data={
            "padCodes": [pad_code],
            "scriptContent": shell_script
        }
    )
    print("Status:", res.status_code, res.text)

if __name__ == "__main__":
    click_skip()
