import time
from vmos_client import VMOSCloudAPI

api = VMOSCloudAPI()
pad_code = "ACP6476KYD9ADJHT"

# Periksa posisi tombol Sign in dari ui.xml dan klik secara presisi
script = """
uiautomator dump /sdcard/ui.xml
coords=$(cat /sdcard/ui.xml | tr '>' '\\n' | grep -i 'text="Sign in"' | head -n 1 | sed -n 's/.*bounds="\\[\\([0-9]*\\),\\([0-9]*\\)\\]\\[\\([0-9]*\\),\\([0-9]*\\)\\]".*/\\1 \\2 \\3 \\4/p')
if [ -n "$coords" ]; then
  set -- $coords
  cx=$(( ($1 + $3) / 2 ))
  cy=$(( ($2 + $4) / 2 ))
  input tap $cx $cy
else
  # Dari screenshot user: Tombol Sign In berwarna biru ada di posisi vertikal sekitar 67% layar
  # Jika resolusi 720x1600 -> x=360, y=1070
  # Jika resolusi 1080x2400 -> x=540, y=1610
  input tap 360 1070
  input tap 540 1610
fi
"""

res = api.request("POST", "/vcpcloud/api/padApi/asyncCmd", json_data={"padCodes": [pad_code], "scriptContent": script})
print("Tap Sign in:", res.status_code, res.text)
