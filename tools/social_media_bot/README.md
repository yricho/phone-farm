# SocialMediaBot — Kerangka Otomasi Phone Farm (Appium + Python)

Kerangka class `SocialMediaBot` untuk mengendalikan satu rak phone farm
(contoh: **20 HP Android**) sekaligus lewat Appium. Mendukung **Facebook,
Instagram, Threads, X, dan TikTok** lewat registry platform dengan capability
matrix (follow, post teks, comment) dan live screen per device di dashboard.
Satu HP = satu Appium server (satu port), semua session disimpan dalam satu
objek berdasarkan UDID.

> **Baru pertama kali?** Ikuti panduan lengkap dari perakitan rack, setting
> Android, ADB, Appium per port, sampai dashboard:
> **[RACK_SETUP.md](RACK_SETUP.md)**.
>
> **Urutan menjalankan harian (Windows):** **[RUNBOOK.md](RUNBOOK.md)** —
> env → Appium → verifikasi → dashboard → Connect all.

> **Status MVP dan urutan pekerjaan:** lihat
> **[MVP_PRIORITIES.md](MVP_PRIORITIES.md)**.
> **Acceptance device nyata:** lihat
> **[MVP_ACCEPTANCE.md](MVP_ACCEPTANCE.md)**.

## Struktur

```
tools/social_media_bot/
├── __init__.py                 # re-export public API
├── social_media_bot.py         # SocialMediaBot, DeviceConnection, DeviceTaskResult
├── facebook.py                 # aksi Facebook (legacy, stabil)
├── models.py                   # FollowResult, PostResult, CommentResult
├── errors.py                   # hierarki exception bersama
├── platforms/                  # registry + adapter 5 platform
│   ├── __init__.py             # default_platforms, platform_catalog
│   ├── base.py                 # engine flow Appium generik
│   ├── facebook.py             # wrapper facebook.py
│   ├── instagram.py
│   ├── threads.py
│   ├── x.py
│   └── tiktok.py
├── rack.py                     # DeviceSpec, Rack, load_rack, sequential_rack
├── generate_rack.py            # buat manifest dari `adb devices -l`
├── console.py                  # helper encoding console (Windows-safe)
├── dashboard.py                # server HTTP + job manager dashboard
├── dashboard_ui/               # index.html, styles.css, app.js
├── diagnose.py                 # cek manifest -> adb -> Appium per port
├── dump_ui.py                  # dump page source Appium (cari locator UI)
├── start-appium.bat            # Windows: satu window Appium per port
├── start-appium.sh             # macOS/Linux: Appium per port (background + log)
├── start-dashboard.bat         # Windows: jalankan dashboard (pakai .venv)
├── start-dashboard.sh          # macOS/Linux: jalankan dashboard (pakai .venv)
├── run_rack.py                 # CLI: connect 1 rak dari manifest JSON
├── RACK_SETUP.md               # panduan fisik → ADB → Appium → dashboard
├── RUNBOOK.md                  # urutan singkat menjalankan farm harian
├── PERFORMANCE.md              # cara kerja live screen adb, tuning jeda, fast mode
├── MVP_PRIORITIES.md           # prioritas P0/P1/P2 dan checklist rilis
├── MVP_ACCEPTANCE.md           # checklist acceptance device nyata
├── rack-01.example.json        # contoh manifest 20 HP (port 4723-4742)
├── example_multi_device.py     # contoh singkat 4 HP
├── requirements.txt
├── README.md
└── tests/
    ├── test_social_media_bot.py
    ├── test_rack.py
    ├── test_facebook.py
    ├── test_platforms.py
    ├── test_console.py
    ├── test_generate_rack.py
    └── test_dashboard.py
```

## Kompatibilitas platform

Aplikasi berjalan di **Windows 10/11, macOS, dan Linux** dengan **Python 3.9+**.
Kode tidak memakai `fcntl`, `termios`, `os.fork`, signal POSIX, atau path
`/usr/...`; path memakai `pathlib` dan server memakai `http.server` dari
stdlib. Khusus Windows:

- perintah Python memakai `py -3` atau `python` (bukan `python3`);
- console otomatis di-set UTF-8 agar log berisi `·`, `…`, dan teks Indonesia
  tidak error di code page lama;
- manifest JSON boleh disimpan sebagai **UTF-8 with BOM** (default Notepad);
- import bulk `.txt`/`.csv` juga otomatis membuang BOM dari baris pertama.

Khusus macOS/Linux:

- file `.bat` **tidak bisa** dijalankan (itu batch script Windows); padanannya
  `start-appium.sh` (Appium per port) dan `start-dashboard.sh` (dashboard).
  Tanpa helper: `appium -p 4723` dan `python dashboard.py ...`;
- pemanggilan script di direktori aktif memakai `./`, bukan `.\`; di `zsh`/`bash`
  backslash adalah escape sehingga `.\start-appium.sh` menjadi
  `command not found: .start-appium.sh`;
- jika `.sh` hasil clone belum executable, jalankan sekali
  `chmod +x start-appium.sh`.

## Instalasi

### Windows — PowerShell

```powershell
cd tools\social_media_bot
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

Jika PowerShell menolak aktivasi script, jalankan sekali untuk sesi itu:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### Windows — Command Prompt (cmd)

```bat
cd tools\social_media_bot
py -3 -m venv .venv
.venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

### macOS / Linux

```bash
cd tools/social_media_bot
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
```

> Setelah venv aktif, gunakan `python` di semua platform. Di macOS/Linux,
> `python3` juga tersedia; di Windows gunakan `python` atau `py -3`.

Appium server 2.x/3.x + driver `uiautomator2` (butuh **Node.js LTS**).
Perintahnya sama di Windows, macOS, dan Linux:

```bash
appium driver install uiautomator2
appium -p 4723   # HP slot 01
appium -p 4724   # HP slot 02
# ... sampai -p 4742 untuk 20 HP
```

Di Windows, buka terminal baru untuk setiap port, atau pakai helper (satu window
`cmd` per port, aman terhadap execution policy PowerShell):

```bat
start-appium.bat                          :: 4723 4724 4725
start-appium.bat 4723 4724 4725 4726      :: daftar port sendiri
```

Di macOS/Linux file `.bat` tidak bisa dijalankan (itu batch script Windows);
pakai `start-appium.sh` yang menjalankan tiap server di background, menulis
`appium-<port>.log`, lalu menunggu `/status` sampai siap:

```bash
./start-appium.sh                         # 4723 4724 4725
./start-appium.sh 4723                    # satu port saja
./start-appium.sh --host 0.0.0.0 4723     # bisa diakses dari PC lain (LAN)
kill "$(cat appium-4723.pid)"             # stop satu server
```

Tanpa helper, cukup `appium -p 4723` per terminal — perintahnya sama di semua
platform.

Alternatif PowerShell (background jobs):

```powershell
1..20 | ForEach-Object {
  $port = 4722 + $_
  Start-Job -Name "appium-$port" -ScriptBlock { param($p) appium -p $p } -ArgumentList $port
}
Get-Job
```

Jika muncul `appium.ps1 cannot be loaded because running scripts is disabled`,
lihat **Troubleshooting Windows** di bagian bawah.

Pastikan `adb devices` menampilkan semua HP (contoh: 20) dengan status `device`
sebelum menjalankan bot. Di Windows, tambahkan folder **Android platform-tools**
ke `PATH` agar `adb` dikenali. Untuk farm, gunakan USB hub bertenaga (powered
hub) dan jangan menjalankan `adb kill-server` saat session aktif.

## Konsep rak 20 HP

- **Port**: secara bawaan 20 HP memakai port berurutan `4723..4742` (lihat
  `rack-01.example.json`), yaitu satu server Appium per HP. Dengan
  `"shared_appium": true` di manifest, semua HP memakai satu server (misalnya
  semua `4723`), yang jauh lebih hemat RAM (lihat *Server Appium & deteksi HP
  otomatis*).
- **File rack per komputer**: `rack-01.json` dan `rack-01.state.json` tidak
  disimpan di git, karena isinya berbeda di setiap komputer (HP, port, akun,
  pemakaian harian). Di komputer baru, salin `rack-01.example.json` menjadi
  `rack-01.json`, atau jalankan dashboard tanpa file itu lalu biarkan deteksi
  HP otomatis mengisinya.
- **Host**: satu host Appium (mis. `192.168.1.20`) dipakai semua HP; yang
  membedakan hanya port.
- **Paralelisme**: `connect_devices()` meng connect HP secara paralel
  (default 8 worker, bisa diatur via `max_workers=` atau `SocialMediaBot(max_workers=...)`).
- **Isolasi kegagalan**: `continue_on_error=True` membuat 18 HP tetap terhubung
  walau 2 HP gagal; daftar HP yang gagal tetap bisa dihitung dari hasil return.
- **Lock per UDID**: connect/reconnect/disconnect untuk HP yang sama
  diserialisasi, sehingga aman dipanggil dari beberapa thread worker.

## Manifest rak

`rack-01.json`:

```json
{
  "rack": "rack-01",
  "host": "192.168.1.20",
  "devices": [
    {"udid": "R58M00000001", "appium_port": 4723, "device_name": "slot-01"},
    {"udid": "R58M00000002", "appium_port": 4724, "device_name": "slot-02"}
  ]
}
```

- `udid` dan `appium_port` wajib; `port` diterima sebagai alias.
- Key lain (`device_name`, `platform_version`, `app_package`, `app_activity`,
  `no_reset`, `new_command_timeout`, `server_path`, `implicit_wait`,
  `extra_capabilities`) diteruskan ke `connect_device()` khusus HP tersebut.
- UDID dan port duplikat ditolak saat manifest dibaca.

### Generate manifest otomatis dari ADB

Daripada menyalin UDID manual, buat `rack-01.json` dari HP yang sedang
terhubung:

```bash
cd tools/social_media_bot
python generate_rack.py --output rack-01.json
```

Script hanya mengambil device berstatus `device`, memberi port berurutan mulai
`4723`, dan menamai slot `slot-01`, `slot-02`, dst. Device
`unauthorized`/`offline` akan dilaporkan dan dilewati. File lama tidak ditimpa
tanpa `--force`.

Windows PowerShell:

```powershell
python generate_rack.py --output rack-01.json
```

Jumlah port mengikuti jumlah HP yang terdeteksi. Setelah generate, sesuaikan
`device_name` dengan label fisik slot di rack.

Jalankan seluruh rak.

macOS / Linux:

```bash
cd tools/social_media_bot
python3 run_rack.py --manifest rack-01.example.json --workers 8
python3 run_rack.py --manifest rack-01.json --workers 10 --hold   # biarkan terbuka
```

Windows PowerShell / cmd:

```powershell
cd tools\social_media_bot
python run_rack.py --manifest rack-01.example.json --workers 8
python run_rack.py --manifest rack-01.json --workers 10 --hold
```

Path absolut Windows juga didukung; bungkus dengan tanda kutip:

```powershell
python run_rack.py --manifest "C:\gads\rack-01.json"
```

Manifest boleh memakai UTF-8 biasa maupun **UTF-8 with BOM**.

Output ringkas: jumlah HP terhubung, port, session id, dan daftar HP yang gagal.
Exit code `0` bila semua terhubung, `1` bila ada yang gagal, `2` bila manifest
atau Appium bermasalah.

## Pemakaian cepat (tanpa manifest)

```python
from social_media_bot import SocialMediaBot, sequential_rack

bot = SocialMediaBot(host="192.168.1.20", max_workers=8)

# 20 HP dengan port 4723..4742
rack = sequential_rack(
    "rack-01",
    [f"R58M{index:08d}" for index in range(1, 21)],
    first_port=4723,
)

try:
    connected = bot.connect_devices(rack, continue_on_error=True)
    print(f"{len(connected)}/{len(rack)} HP terhubung")

    # satu HP spesifik
    driver = bot.get_driver("R58M00000001")
    print(driver.session_id)
finally:
    bot.disconnect_all()
```

Atau satu per satu sesuai signature awal:

```python
bot.connect_device("R58M00000001", 4723)
bot.connect_device("R58M00000002", 4724, app_package="com.instagram.android")
bot.disconnect_all()
```

Semua session juga otomatis ditutup bila memakai context manager:

```python
with SocialMediaBot(host="192.168.1.20") as bot:
    bot.connect_devices(rack)
    ...
```

## Aksi massal di 20 HP

`run_on_devices()` menjalankan satu callable `(driver, udid)` secara paralel dan
mengembalikan hasil/exception per HP tanpa menghentikan HP lain:

```python
results = bot.run_on_devices(
    lambda driver, udid: driver.activate_app("com.instagram.android"),
    max_workers=8,
)

failed = [udid for udid, result in results.items() if not result.ok]
for udid in failed:
    print(udid, "->", results[udid].error)
```

Gunakan `raise_on_error=True` bila ingin error pertama langsung dilempar setelah
semua HP selesai diproses.

## Platform yang didukung

Registry `platforms/` menyatukan 5 jaringan dengan capability matrix. Aksi yang
tidak didukung tidak muncul sebagai pilihan di dashboard dan ditolak server
(HTTP 400).

| Platform | Key | Package | Follow | Post teks | Comment | Like / Save | Report | Switch akun |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Facebook | `facebook` | `com.facebook.katana` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| Instagram | `instagram` | `com.instagram.android` | ✅ | ❌ butuh media | ✅ | ✅ | ❌ | ❌ |
| Threads | `threads` | `com.instagram.barcelona` | ✅ | ✅ maks 500 char | ✅ | ✅ | ❌ | ❌ |
| X | `x` | `com.twitter.android` | ✅ | ✅ maks 280 char | ✅ | ✅ | ❌ | ❌ |
| TikTok | `tiktok` | `com.zhiliaoapp.musically` | ✅ | ❌ butuh video | ✅ | ✅ | ❌ | ❌ |

Catatan:

- Instagram dan TikTok **tidak mendukung posting teks murni**; posting butuh
  flow pemilihan media/upload yang terpisah. Karena itu aksi `post` sengaja
  ditolak untuk kedua platform tersebut. **Keputusan MVP:** media posting
  (foto/video) berada di luar scope sampai ada flow upload khusus.
- Package TikTok dapat berbeda per region (`com.ss.android.ugc.trill`); ubah
  `package` pada `platforms/tiktok.py` bila perlu.
- Semua adapter memakai jeda acak **3–7 detik** antar langkah dan mengembalikan
  model yang sama (`FollowResult`, `PostResult`, `CommentResult`,
  `EngagementResult`, `SwitchResult`).
- **Switch akun** hanya untuk Facebook: bot membuka menu (hamburger) atau
  avatar profil bila layout tidak menampilkan hamburger, menekan chevron di
  samping nama profil, memilih **Akun lainnya**, lalu memilih profil yang
  diminta (atau profil berikutnya dengan nilai `next`). Lihat
  **Switch akun Facebook**.
- Locator **like/save** bersifat generik (Like/Suka, Save/Simpan).
  Verifikasi ulang di device dan versi aplikasi produksi sebelum dipakai
  massal. Aksi **reply** sudah dilebur ke **comment** (lihat bagian
  **Reply ke postingan Facebook**). **Report** punya flow khusus Facebook
  (lihat bagian **Report postingan Facebook**); platform lain menolak aksi
  `report`.
- **Facebook Reels** (dan video player) tidak memakai tombol berlabel teks:
  like adalah ikon dengan `content-desc` panjang, mis.
  `"Tombol suka. Ketuk dua kali dan tahan untuk bereaksi."`, dan setelah
  ditekan berubah jadi `"Tombol Suka, ditekan. …"`. Adapter Facebook karena itu
  mencocokkan `content-desc` (bukan teks) dan **memeriksa status sudah-liked
  lebih dulu**: label kedua state sama-sama mengandung "suka", jadi klik ulang
  akan membatalkan like. Untuk video, aksi `save`/`comment` masih memakai
  locator teks dan belum diuji — laporkan bila gagal.

Pemakaian langsung:

```python
from social_media_bot import default_platforms

platforms = default_platforms()

platforms["instagram"].follow_user(driver, "target.account")
platforms["threads"].create_post(driver, "Halo Threads")
platforms["x"].comment_on_post(
    driver, "https://x.com/example/status/123", "Halo X"
)
```

Atau lewat bot multi-device:

```python
platforms = default_platforms()
ig = platforms["instagram"]

results = bot.run_on_devices(
    lambda driver, udid: ig.follow_user(driver, "target.account"),
    max_workers=8,
)
```

Facebook tetap kompatibel: `follow_user`, `create_post`, dan `comment_on_post`
di `facebook.py` masih bisa dipanggil langsung; `FacebookPlatform` hanya
membungkusnya agar seragam dengan platform lain.

## Follow user di Facebook

`follow_user(driver, target_username)` membuka Facebook, mencari username,
membuka profilnya, lalu menekan tombol **Follow**. Di antara setiap langkah
diberi jeda acak **3–7 detik** (default) agar alurnya tidak terlalu cepat.

```python
from social_media_bot import SocialMediaBot, follow_user

bot = SocialMediaBot(host="192.168.1.20")
try:
    bot.connect_device("R58M00000001", 4723)
    driver = bot.get_driver("R58M00000001")

    result = follow_user(driver, "target.account")
    print(result.username, result.status)   # followed / already_following
    print(result.followed)                  # True bila benar-benar menekan Follow
finally:
    bot.disconnect_all()
```

Untuk satu rak sekaligus, kombinasikan dengan `run_on_devices()`:

```python
results = bot.run_on_devices(
    lambda driver, udid: follow_user(driver, "target.account", logger=logger),
    max_workers=8,
)

for udid, task in results.items():
    if task.ok:
        print(udid, "->", task.result.status)
    else:
        print(udid, "gagal:", task.error)
```

Parameter `follow_user`:

| Parameter | Default | Keterangan |
| --- | --- | --- |
| `driver` | wajib | Driver Appium, mis. `bot.get_driver(udid)` |
| `target_username` | wajib | Username/handle, boleh diawali `@` |
| `delay_range` | `(3.0, 7.0)` | Rentang jeda acak antar langkah, dalam detik |
| `timeout` | `20.0` | Batas tunggu tiap elemen UI |
| `package` | `com.facebook.katana` | Ganti ke `com.facebook.lite` untuk FB Lite |
| `logger` | module logger | Logger opsional; UDID sebaiknya dicantumkan di luar |

Alur yang dijalankan:

1. `activate_app` + tunggu app masuk foreground
2. buka ikon/kotak pencarian (`Search`/`Cari`)
3. ketik username lalu tekan Enter
4. buka tab `People`/`Orang` bila ada
5. tap hasil profil yang cocok
6. tekan `Follow`/`Ikuti`, atau laporkan `already_following` bila tombol
   `Following`/`Mengikuti` sudah tampil

Nilai balik `FollowResult` berisi `username`, `status`
(`"followed"`/`"already_following"`), `button_text`, dan properti `followed`.
Jika satu langkah gagal, `FacebookAutomationError` dilempar dengan konteks
username dan package.

**Catatan:** selektor UI Facebook mudah berubah. Kalau flow gagal setelah
update aplikasi, sesuaikan daftar locator di bagian bawah `facebook.py`
(`_search_entry_locators`, `_search_box_locators`, `_follow_locators`, dst.).
`follow_user` mengandalkan teks hasil pencarian yang memuat username, jadi
pastikan handle yang dicari muncul di hasil `People`/`Orang`. Tetap patuhi
ketentuan layanan Facebook saat mengotomatiskan akun.

## Buat postingan di Facebook

`create_post(driver, post_text)` membuka Facebook, menekan composer
"What's on your mind?", mengetikkan `post_text`, lalu menekan tombol **Post**.
Jeda acak **3–7 detik** juga diterapkan di antara langkah.

```python
from social_media_bot import create_post

result = create_post(driver, "Halo dari phone farm!\n#otomasi")
print(result.status)      # posted
print(result.posted)      # True
print(result.post_text)   # teks yang diketik
```

Untuk satu rak sekaligus:

```python
results = bot.run_on_devices(
    lambda driver, udid: create_post(driver, "Halo dari rak 01"),
    max_workers=8,
)
failed = [udid for udid, task in results.items() if not task.ok]
```

Parameter `create_post`:

| Parameter | Default | Keterangan |
| --- | --- | --- |
| `driver` | wajib | Driver Appium, mis. `bot.get_driver(udid)` |
| `post_text` | wajib | Teks postingan; tidak boleh kosong, maks 63.206 karakter, newline dipertahankan |
| `delay_range` | `(3.0, 7.0)` | Rentang jeda acak antar langkah, dalam detik |
| `timeout` | `20.0` | Batas tunggu tiap elemen UI |
| `package` | `com.facebook.katana` | Ganti ke `com.facebook.lite` untuk FB Lite |
| `logger` | module logger | Logger opsional |

Alur yang dijalankan:

1. bangunkan layar (`KEYCODE_WAKEUP` 224) + `activate_app` + tunggu app
   foreground. Kalau HP masih terkunci, bot mencoba swipe keyguard dan menulis
   peringatan; status lock juga ikut di pesan error kalau posting gagal.
2. cari pill composer `What's on your mind` / `Apa yang Anda pikirkan` /
   `Bagikan sesuatu` / `Tulis sesuatu` / `Buat postingan` / `Create post`.
   Kalau layar composer dari percobaan sebelumnya masih terbuka, field-nya
   langsung dipakai. Kalau pill tidak terlihat (feed sering mengingat posisi
   scroll), bot swipe sekali untuk memunculkan header yang tersembunyi, lalu
   **tap tab Home/Beranda** (bar bawah, tab bar atas di layout baru, atau rail
   kiri tablet; Facebook otomatis scroll ke paling atas) dan swipe sampai pill
   terlihat. Kalau belum ketemu, UiAutomator di HP diminta men-scroll feed ke
   awal dan mencari pill-nya sendiri (`UiScrollable.scrollIntoView`), yang
   tetap berhasil walau feed sudah di-scroll jauh. Kalau masih tidak ada, bot
   membuka **`fb://feed`**, menutup popup “Nanti”/“Not now”, dan scroll lagi
   sebelum menyerah — jadi layar sisa run sebelumnya tidak langsung jadi
   timeout.
   Kalau versi Facebook tidak lagi menampilkan pill composer dan memakai
   tombol **“+”** di header, bot menekan tombol itu lalu memilih
   **`Postingan`** / **`Post`** pada sheet yang muncul (sheet berisi
   `Postingan`, `Cerita`, `Reel`, `Siaran langsung`). Tile `Cerita`/`Reel`/
   `Siaran langsung` tidak pernah ditekan; `Postingan` hanya dipercaya kalau
   tile lain ikut terlihat, jadi kartu feed berlabel “Postingan” aman. Sheet
   yang masih terbuka dari run sebelumnya juga langsung dipakai.
3. tunggu editor muncul (build baru membuka halaman terpisah
   **“Postingan baru” / “Buat postingan baru”**), lalu **tap field tersebut**
   agar fokus. Kalau editor belum muncul, composer di-tap ulang dan field yang
   sedang fokus dipakai, jadi langkah ini juga tidak langsung timeout.
4. ketik `post_text` di editor
5. kalau build Facebook membuka **layar teks terpisah**, tap tombol
   **`Selesai`** / **`Done`** di kanan atas untuk mengunci teks (keyboard tidak
   ditutup dengan Back dulu supaya layar teks tidak ikut tertutup). Kalau
   tombol itu tidak ada, keyboard disembunyikan seperti biasa.
6. tombol final `Post` / `Posting` / `Bagikan` / `Kirim` / `Share`, termasuk
   label terbungkus (`Posting sekarang`, `Posting sebagai …`). Judul layar
   `Postingan baru` tidak pernah dianggap tombol. Kandidat yang
   `clickable="false"` dicoba lewat tap koordinat. Pada Facebook **588+**
   alurnya dua langkah: tombol **`Berikutnya`** di layar pertama, lalu tombol
   **`Posting`** di layar pengaturan postingan — keduanya ditangani otomatis.

Nilai balik `PostResult` berisi `post_text`, `status` (`"posted"`),
`button_text`, dan properti `posted`. Jika satu langkah gagal,
`FacebookAutomationError` dilempar dengan konteks package.

**Saat gagal (diagnosa):** page source dan screenshot layar otomatis disimpan,
lalu path-nya ditempel di pesan error bersama konteks device, mis.
`Timed out after 20s waiting for the post composer (current_package=com.facebook.katana; current_activity=.LoginActivity; locked=True; visible=Masuk ke Facebook | …; UI dump: …xml, …png)`.
Konteks `locked`/`visible` langsung menunjukkan apakah HP terkunci, kena
login/checkpoint, atau ada dialog lain. Kirim file XML itu untuk analisis
locator. Set `GADS_UI_DUMP_DIR` bila ingin menyimpan dump di folder lain.

**Hanya sebagian slot yang gagal (versi Facebook sama):** alur sekarang
membangunkan layar lebih dulu dan **mengulang sekali** kalau gagal sebelum
tombol Post ditekan (tidak akan membuat posting dobel). Kalau masih ada slot
yang gagal, baca konteks di pesan error:

- `locked=True` → HP terkunci/PIN; matikan lock screen atau unlock manual;
- `current_activity` bukan `com.facebook.katana` → ada app/dialog lain di depan;
- `visible=Masuk ke Facebook` / `Konfirmasi identitas` → akun kena login/checkpoint;
- `visible=` menampilkan dialog/popup lain → tutup manual, lalu ulangi;
- slot yang sedang dibuka **live view**-nya juga lebih lambat karena stream
  memakai sesi Appium yang sama — tekan **Stop** dulu saat mengetes slot itu.

**Catatan:** tombol Post tidak akan tertukar dengan editor walaupun isi
postingan persis `"Post"` (kandidat `EditText` difilter). Pill composer di feed
(“Apa yang Anda pikirkan?”) juga sering berupa `EditText`; pill tersebut
dikecualikan berdasarkan **element id** Appium (fallback ke
`resource-id`/`bounds` bila id tidak tersedia) sehingga teks tidak pernah
diketik ke feed, sementara editor baru yang kebetulan punya `bounds` sama tetap
ditemukan. Locator composer dan tombol Post ada di
`_composer_prompt_locators()` / `_post_button_locators()` pada `facebook.py`
bila perlu disesuaikan; locator sheet create (“Postingan”) ada di
`_CREATE_MENU_POST_LABELS` / `_find_create_menu_post()`.

Kalau versi Facebook di HP berbeda (mis. 588.x) dan langkah di atas masih
timeout, buka dulu file `UI dump: …xml` yang otomatis disimpan saat gagal (path
ada di pesan error), atau dump manual hierarki layarnya dengan `dump_ui.py`
(lihat bagian **Dump UI**), lalu sesuaikan locator berdasarkan
`class`/`text`/`content-desc` yang muncul.

### Teks postingan dengan AI (OpenRouter)

Panel **Aksi** punya tombol **Buat teks dengan AI** saat aksi *Posting teks*
dipilih. Tombol itu meminta satu status singkat berbahasa Indonesia ke model
gratis OpenRouter, lalu mengisi kolom Teks. Teks bisa diedit sebelum
**Jalankan**.

1. Buat API key di <https://openrouter.ai/keys>.
2. Isi variabel lingkungan sebelum menjalankan dashboard (jangan lewat argumen
   command line, karena bisa terlihat di daftar proses):

   ```bash
   # macOS/Linux
   export OPENROUTER_API_KEY="sk-or-..."
   ./start-dashboard.sh
   ```

   ```powershell
   # Windows PowerShell
   $env:OPENROUTER_API_KEY = "sk-or-..."
   .\start-dashboard.bat
   ```

3. Atau simpan key di file `openrouter.key` di folder ini (sudah diabaikan
   git); variabel lingkungan tetap didahulukan jika keduanya ada.
4. Saat start, konsol menulis
   `AI teks aktif (model google/gemma-4-31b-it:free, key dari ...)`.

Model default `google/gemma-4-31b-it:free` menghasilkan Bahasa Indonesia yang
lebih konsisten. Jika model itu sedang dibatasi (HTTP 429) atau sudah tidak
tersedia (404), bot mencoba sekali lagi dengan `openrouter/free`, router
OpenRouter yang memilih model gratis lain. Model bisa diganti dengan
`OPENROUTER_MODEL` atau `--openrouter-model`.

API: `POST /api/ai/post-text` dengan `{"topic": "kopi pagi", "count": 3}`
(topik opsional, `count` 1–5, default 1) → `{"text": "...", "texts": [...],
"model": "...", "fallback": false}`. Beberapa versi diminta dalam satu request;
`fallback: true` berarti teks ditulis model cadangan. Kode 503 berarti key belum
diisi, 502 berarti OpenRouter menolak atau gagal (pesannya menjelaskan sebabnya).

## Komentari postingan Facebook

`comment_on_post(driver, target_url, comment_text)` membuka link postingan
**di dalam aplikasi Facebook**, membuka kotak komentar, mengetik komentar, lalu
mengirimnya. Jeda acak **3–7 detik** diterapkan antar langkah.

```python
from social_media_bot import comment_on_post

result = comment_on_post(
    driver,
    "https://www.facebook.com/example/posts/1234567890",
    "Nice post!\n#otomasi",
)
print(result.commented)     # True
print(result.status)        # commented
print(result.button_text)   # Send / Kirim / IME_SEND / ENTER
```

Pilihan alasan disamakan dengan layar **“Mengapa Anda melaporkan video ini?”**
di aplikasi (Reel):

| Nilai `reason` | Label di aplikasi |
| --- | --- |
| `under_18` | Masalah yang melibatkan seseorang berusia di bawah 18 tahun |
| `harassment` | Perundungan (bullying), pelecehan, atau kekerasan |
| `self_harm` | Bunuh diri atau melukai diri sendiri |
| `violence` | Konten kekerasan, kebencian, atau mengganggu |
| `illegal_goods` | Menjual atau mempromosikan barang terlarang |
| `nudity` | Konten dewasa |
| `false_information` | Penipuan, penggelapan, atau informasi palsu |
| `intellectual_property` | Kekayaan intelektual |
| `i_dont_like` | Saya tidak ingin melihat ini (default) |

Untuk Reel, entry **“Cari dukungan atau laporkan reel”** berada di bawah
daftar menu; bot scroll menu otomatis sebelum menekannya. Konfirmasi Reel
**“Terima kasih sudah memberi tahu kami”** dikenali, lalu bot menutup dengan
tombol **Selesai**.

Untuk satu rak:

```python
results = bot.run_on_devices(
    lambda driver, udid: comment_on_post(driver, post_url, "Halo dari farm"),
    max_workers=8,
)
```

Parameter `comment_on_post`:

| Parameter | Default | Keterangan |
| --- | --- | --- |
| `driver` | wajib | Driver Appium, mis. `bot.get_driver(udid)` |
| `target_url` | wajib | URL postingan `http(s)://...` atau deep link `fb://...` |
| `comment_text` | wajib | Isi komentar; tidak boleh kosong, maks 8.000 karakter, newline dipertahankan |
| `delay_range` | `(3.0, 7.0)` | Rentang jeda acak antar langkah, dalam detik |
| `timeout` | `20.0` | Batas tunggu tiap elemen UI |
| `package` | `com.facebook.katana` | Ganti ke `com.facebook.lite` untuk FB Lite |
| `logger` | module logger | Logger opsional |

Cara membuka link:

1. `mobile: deepLink` (`url` + `package`) — jalur utama agar link masuk ke app.
2. `mobile: startActivity` dengan `action=android.intent.action.VIEW`,
   `uri`, dan `package` — fallback bila deep link gagal.
3. `driver.get(url)` — fallback terakhir (mis. driver non-UiAutomator2).

Setelah itu bot memastikan Facebook berada di foreground. Jika browser yang
terbuka, fungsi berhenti dengan `FacebookAutomationError`; gunakan URL app-link
Facebook atau deep link `fb://post/<id>`.

Alur komentar:

1. buka URL postingan + tunggu Facebook foreground
2. cari kotak komentar; jika belum tampil, tap tombol `Comment`/`Komentari`
3. fokus ke editor, ketik `comment_text`
4. kirim lewat tombol `Send`/`Kirim`; jika tidak ada, `mobile: performEditorAction`
   (`send`), lalu fallback tombol Enter

Nilai balik `CommentResult` berisi `target_url`, `comment_text`, `status`
(`"commented"`), `button_text`, dan properti `commented`. Locator komentar ada
di `_comment_button_locators()`, `_comment_editor_locators()`, dan
`_send_button_locators()` pada `facebook.py`.

### Reply ke postingan Facebook (dihapus, = komentar)

Aksi **Reply to post** sudah **dihapus** dari dashboard dan API karena tidak ada
bedanya dengan **Comment on post**: balasan ke sebuah postingan Facebook adalah
komentar biasa. Keduanya membuka URL yang sama, menekan tombol/placeholder
komentar, mengetik, lalu mengirim — tidak ada mode "balas komentar tertentu".

Untuk kode lama, `reply_to_post()` masih tersedia sebagai **alias deprecated**
yang memanggil `comment_on_post()` lalu membungkus hasilnya menjadi
`EngagementResult` dengan status `replied`:

```python
from social_media_bot import reply_to_post  # deprecated

result = reply_to_post(driver, "https://www.facebook.com/photo/?fbid=123", "Nice photo!")
print(result.status)  # replied  (sebenarnya sebuah komentar)
```

Gunakan `comment_on_post()` (aksi **Comment on post**) untuk semua kebutuhan
komentar/balasan; dokumentasi URL, locator, dan UI dump-nya ada di bagian
**Komentari postingan Facebook** di atas. Di dashboard, batas harian dan
analytics **reply** juga dihapus — pemakaiannya masuk ke `comment`.

## Report postingan Facebook

`report_post(driver, target_url, reason="i_dont_like")` membuka postingan di app
Facebook, menekan menu **“…”** → **Report post** / **Laporkan postingan**,
memilih alasan, lalu menekan tombol konfirmasi sampai Facebook menampilkan
layar **“Thanks for reporting”** / **“Terima kasih telah melaporkan”**. Jeda
acak **3–7 detik** diterapkan antar langkah.

```python
from social_media_bot import report_post

result = report_post(
    driver,
    "https://www.facebook.com/example/posts/1234567890",
    reason="i_dont_like",
)
print(result.status)      # reported / already_reported
print(result.done)        # True
print(result.button_text) # teks konfirmasi Facebook
```

Untuk satu rak:

```python
results = bot.run_on_devices(
    lambda driver, udid: report_post(driver, post_url, "scam"),
    max_workers=4,
)
```

Parameter `report_post`:

| Parameter | Default | Keterangan |
| --- | --- | --- |
| `driver` | wajib | Driver Appium, mis. `bot.get_driver(udid)` |
| `target_url` | wajib | URL postingan `http(s)://...` atau deep link `fb://...` |
| `reason` | `spam` | Kunci alasan atau label persis yang muncul di layar |
| `delay_range` | `(3.0, 7.0)` | Rentang jeda acak antar langkah, dalam detik |
| `timeout` | `20.0` | Batas tunggu tiap elemen UI |
| `package` | `com.facebook.katana` | Ganti ke `com.facebook.lite` untuk FB Lite |
| `logger` | module logger | Logger opsional |

Alasan yang dikenali (Inggris/Indonesia): `spam`, `harassment`,
`false_information`, `scam`, `hate_speech`, `violence`, `nudity`, dan
`i_dont_like`. Alasan lain bisa dikirim sebagai label persis dari layar
Facebook (mis. `"Something else"`).

Alur:

1. buka URL postingan + tunggu Facebook foreground;
2. jika postingan sudah pernah dilaporkan, langsung mengembalikan
   `already_reported`;
3. tap tombol overflow **“More options”** / **“Opsi lainnya”**;
4. tap **“Report post”** / **“Laporkan postingan”**; bila muncul pilihan
   **“Report to Facebook”**, itu dipilih dulu;
5. pilih alasan yang diminta, lalu tap **Submit/Kirim/Next/Done** sampai
   konfirmasi muncul;
6. kembalikan `EngagementResult(action="report", status="reported")`.

Peringatan:

- Report adalah aksi **destruktif dan sensitif**; uji dulu di satu akun/HP.
- Dialog report Facebook berbeda antar versi app, negara, dan bahasa. Jika
  alasan tidak ditemukan, fungsi gagal dengan pesan berisi label yang terlihat
  (`visible: ...`), bukan memilih alasan lain secara diam-diam.
- Jika konfirmasi tidak muncul, fungsi melempar `FacebookAutomationError`.
- Locator ada di `_post_menu_locators()`, `_report_menu_locators()`,
  `_report_reason_locators()`, `_report_progress_locators()`, dan
  `_report_confirmation_locators()` pada `facebook.py`.

## Aktivitas manusia (anti-bot)

Tombol cepat **Aktivitas manusia** + pilihan **Durasi** (panel **Run action**,
grup "Aksi cepat") menjalankan sesi browsing acak pada HP terpilih, lalu
berhenti — HP dibiarkan diam di layar terakhir. Durasi yang tersedia
**5 / 10 / 15 / 30 / 60 menit** (default 5 menit) dan pilihan terakhir diingat
di browser. Cocok untuk menjaga akun terlihat aktif tanpa melakukan action apa
pun.

Yang dilakukan bot (tanpa klik/tap acak, supaya tidak ada like/follow tak
sengaja):

| Langkah | Bobot | Detail |
| --- | --- | --- |
| Scroll feed ke atas | 60% | jarak 24–38% tinggi layar, durasi 220–700 ms, x di tengah |
| Tonton sebentar | 22% | diam 6–18 detik di konten |
| Scroll balik | 8% | kembali ke atas |
| Back | 10% | tekan Android Back; dilewati saat sudah di Beranda (agar app tidak tertutup), dan app dibuka lagi kalau Back menutupnya |

Jeda kecil (1,5–6,5 detik) disisipkan setelah scroll supaya terlihat seperti
membaca. Semua durasi acak, dan seluruh sesi dibatasi `minutes` (default 5,
maksimal 60).

Lewat dashboard: pilih target di **Target** dan durasi di select **Durasi**
(5/10/15/30/60 menit, diingat di browser), lalu klik tombol **Aktivitas
manusia**. Lewat API:

```bash
curl -s -X POST http://127.0.0.1:8080/api/human \
  -H 'Content-Type: application/json' \
  -d '{"target":"all","minutes":5}'
```

**Aplikasi** (select di panel *Aktivitas manusia*, API `"platform"`):

| Pilihan | Perilaku |
| --- | --- |
| `facebook`, `instagram`, `threads`, `x` | aplikasi dibuka di beranda, lalu pola feed di atas |
| `tiktok` | pola **video**: satu swipe = video berikutnya, ditonton 4–28 detik, Back sangat jarang; TikTok regional (`com.ss.android.ugc.trill`) dikenali |
| `mix` (*Campuran*) | pindah acak antar aplikasi yang terpasang, 1–3 menit per aplikasi, tidak dua kali berturut-turut di aplikasi yang sama |

Aplikasi selalu dibuka dulu. Kalau aplikasinya tidak terpasang, job gagal
dengan pesan "tidak terpasang", supaya tidak scroll di layar lain. Untuk
setiap aplikasi, Back dilewati saat sudah di layar utamanya
(`InstagramMainActivity`, `BarcelonaActivity`, `MainActivity`,
`SplashActivity`), sehingga aplikasi tidak tertutup. `target` bisa berisi
`"all"`, satu udid, atau daftar udid: dashboard mengirim HP yang dipilih di
grid.

```bash
curl -s -X POST http://127.0.0.1:8080/api/human \
  -H 'Content-Type: application/json' \
  -d '{"target":["R58M0001","R58M0002"],"platform":"mix","minutes":10}'
```

Hasil job menyertakan statistik, mis.
`Aktivitas manusia 5 menit: 1 ok, 0 failed · 41 scroll, 9 tonton, 4 back`.
Untuk mode campuran, waktu per aplikasi ikut dicantumkan, mis.
`· X 2m, Instagram 2m`.
Job `human` bisa dibatalkan dari tombol **Cancel** (dicek di tengah jeda,
jadi berhenti dalam < 1 detik) dan tidak memakai daily limit.

Dari kode:

```python
from human_activity import human_browse

human_browse(driver, seconds=300, package="com.facebook.katana")
```

## Switch akun Facebook

Satu HP sering sudah login beberapa profil Facebook. Aksi `switch` memindahkan
app ke profil lain tanpa logout, mengikuti jalur yang sama dengan operator:

1. buka Facebook (home/feed);
2. tekan ikon **hamburger** di kiri atas — bila layout akun tersebut
   menampilkan avatar profil, bot menekan avatar itu dulu;
3. tekan **chevron** di samping nama profil (`Buka pengalih profil`);
4. pilih **Akun lainnya**;
5. pilih profil tujuan, atau profil **berikutnya** dengan nilai `next` (lihat
   catatan rotasi di bawah).

```python
from social_media_bot import switch_account

# profil berikutnya setelah profil yang aktif
switch_account(driver, "next")

# profil tertentu (case-insensitive; exact dulu, lalu substring)
result = switch_account(driver, "Bernard Algozhali")
print(result.status, result.from_account, "->", result.to_account)
# switched Jerry Atma -> Bernard Algozhali
```

Hasil `SwitchResult`:

| Status | Arti |
| --- | --- |
| `switched` | Profil berpindah; `from_account` → `to_account` |
| `already_active` | Profil yang diminta memang sedang aktif (tidak ada tap) |

Dari dashboard: **Run action → platform Facebook → Switch account → Akun**
(isi `next` atau nama profil), lalu pilih target device. Lewat API:

```bash
curl -s -X POST http://127.0.0.1:8080/api/action \
  -H 'Content-Type: application/json' \
  -d '{"platform":"facebook","action":"switch","target":"all","params":{"account":"next"}}'
```

Catatan:

- **Arti `next` (rotasi)**: Facebook menyusun daftar "Akun lainnya" sebagai
  *[profil aktif, lalu profil lain menurut pemakaian terakhir]*, sehingga baris
  tepat di bawah profil aktif adalah akun yang baru saja dipakai — memilihnya
  membuat rotasi bolak-balik antara dua akun. Karena itu bot memilih **baris
  terakhir** (akun yang paling lama tidak dipakai), sehingga `next` berputar
  melalui **semua** profil yang login sebelum kembali ke awal. Kalau profil
  aktif ternyata tidak di baris pertama (urutan statis), bot memakai baris
  tepat setelahnya.
- **Layar reel/video fullscreen** tidak punya hamburger maupun avatar. Bot
  menekan **Back sekali** untuk kembali ke feed; bila app sampai tertutup, bot
  membukanya lagi lewat `activate_app` (tanpa deep link dingin, karena itu bisa
  membuka pemilih akun logged-out).
- Semua profil harus **sudah login** di HP itu; bot tidak mengetik
  email/password. Baris **Login ke akun lain** sengaja dilewati.
- Konfirmasi memakai splash `Login sebagai <Nama>...`; bila nama yang muncul
  berbeda dari yang diminta, aksi gagal (bukan dilaporkan sukses).
- Daftar akun dibaca dari page source, jadi urutan baris dan koordinat tap
  tetap akurat; label baris boleh berakhiran `, 3 notifikasi` (dibuang).
- `switch` tidak memakai daily limit, dan tidak tersedia di mode **bulk**
  (satu switch per HP, bukan per item).

## Recovery HP yang drop

```python
try:
    bot.reconnect_device("R58M00000007", attempts=3, delay=2.0)
except DeviceConnectionError:
    # semua percobaan gagal: HP perlu di-connect ulang secara manual
    bot.connect_device("R58M00000007", 4729)
```

`reconnect_device()` memakai port, server URL, capabilities, dan implicit wait
yang tersimpan, jadi tidak perlu mengulang konfigurasi awal.

## Dashboard UI (web)

Dashboard lokal untuk memantau dan mengendalikan satu rak tanpa CLI. Server
memakai **Python stdlib** (`http.server`), UI-nya HTML/CSS/JS tanpa build step
dan tanpa dependency tambahan.

```bash
cd tools/social_media_bot
python3 dashboard.py
# default manifest: rack-01.json
# jika file belum ada, dashboard masuk mode setup — lengkapi lewat UI
```

Windows (PowerShell atau cmd):

```powershell
cd tools\social_media_bot
python dashboard.py
```

Atau langsung `start-dashboard.bat` — script memilih `.venv\Scripts\python.exe`
bila ada, memberi catatan bila `rack-01.json` belum ada (dashboard masuk mode
setup), dan meneruskan argumen tambahan (mis. `start-dashboard.bat --workers 4`).

Di macOS/Linux padanannya `start-dashboard.sh` (perilaku sama, `.bat` tidak bisa
dijalankan di sana):

```bash
./start-dashboard.sh                          # 127.0.0.1:8080
./start-dashboard.sh --workers 4
./start-dashboard.sh --host 0.0.0.0 --port 8080   # wajib GADS_DASHBOARD_TOKEN
```

Tanpa helper cukup `python dashboard.py` dengan venv aktif. Ctrl+C menghentikan
server.

Jika ingin memakai nama manifest lain:

```bash
python3 dashboard.py --manifest rack-lab.json
```

Opsi lain — **akses dari PC lain di WiFi/LAN** (dashboard tetap di PC server).
Bind non-loopback sekarang **wajib memakai token**:

```bash
export GADS_DASHBOARD_TOKEN="ganti-dengan-token-panjang"
python3 dashboard.py --host 0.0.0.0 --port 8080
```

Token juga bisa diberikan lewat `--auth-token`. Buka `http://IP-PC-SERVER:8080`
dari PC lain, lalu masukkan token pada halaman login. Appium host di **Setup
rack** tetap `127.0.0.1`; hanya port dashboard `8080` yang perlu dibuka di
firewall.

Jika **proses dashboard dipindah** ke PC lain dan Appium ada di PC server:

```bash
python3 dashboard.py --manifest rack-01.json \
  --appium-host 192.168.1.20 --workers 8
```

Model ini memerlukan semua port Appium (`4723..4742`) terbuka di LAN dan lebih
berisiko karena Appium tidak punya autentikasi.

Windows PowerShell memakai backtick untuk lanjutan baris:

```powershell
python dashboard.py --manifest rack-01.json `
  --appium-host 192.168.1.20 --workers 8
```

- `--connect` langsung mengantrekan job connect seluruh rak saat startup.
- Untuk membuka dashboard dari PC lain di WiFi yang sama, set
  `GADS_DASHBOARD_TOKEN` (atau `--auth-token`), jalankan dengan `--host 0.0.0.0`,
  izinkan port `8080` di firewall **Private**, lalu buka
  `http://IP-PC-SERVER:8080` dan masukkan token. Langkah lengkap ada di
  [RACK_SETUP.md](RACK_SETUP.md) bagian 11.3.
- `--client-secret` atau env `GADS_CLIENT_SECRET` untuk endpoint GADS.
  PowerShell: `$env:GADS_CLIENT_SECRET = "secret"`; cmd:
  `set GADS_CLIENT_SECRET=secret`.
- Secara default hanya listen di `127.0.0.1` dan tidak meminta token. Bind ke
  alamat non-loopback **ditolak** bila token belum diisi. Token dikirim lewat
  HTTP, jadi untuk akses remote tetap gunakan SSH tunnel/reverse proxy HTTPS.
  Saat memakai `--host 0.0.0.0` di Windows, izinkan port tersebut di Windows
  Defender Firewall.

Fitur:

- **live screen** selalu tampil di atas dashboard; pilih HP lewat **strip kartu
  horizontal** di bawah layar (slot, UDID, status Online/Offline, port, session)
  — klik kartu untuk mulai/pindah live tanpa scroll ke daftar lain;
- strip bisa digeser dengan tombol **‹/›** atau scroll horizontal; kartu device
  yang sedang live diberi highlight amber dan otomatis di-center;
- tombol **Stop** menghentikan stream, tetapi panel live dan strip device tetap
  tersedia untuk memilih HP lain;
- pilihan ukuran live screen: **Fit / Kecil / Sedang / Besar / 1:1 asli** —
  rasio device selalu terjaga, mode **1:1** menampilkan resolusi asli dan bisa
  discroll; resolusi screenshot ditampilkan di header;
- panel live **interaktif** (tap, swipe, ketik, Back/Home/Enter, **Mute/Unmute**
  suara HP, dan **Close apps** untuk HP yang sedang live);
- tombol **Connect all** / **Disconnect all**;
- tombol **Close apps** di topbar: menutup Facebook/Instagram/Threads/X/TikTok
  di semua HP terhubung lalu kembali ke home screen (lihat bagian
  **Close apps**);
- **mode gelap/terang** lewat tombol matahari/bulan di topbar; pilihan disimpan
  di browser dan default mengikuti `prefers-color-scheme` sistem;
- **layout dua kolom**: live screen di kiri dan panel **Control** di kanan berisi
  accordion **Setup rack / Run action / Campaign / Automation / Jobs / Activity**
  (hanya satu panel terbuka pada satu waktu);
- **Console V3 (opsional)**: tombol **Console V3** di topbar membuka tampilan
  grid semua HP — sidebar filter + nomor HP, toolbar aksi massal, live
  thumbnail, pencarian, dan slider ukuran tile. Tampilan klasik V2 tetap
  default dan tidak berubah; pilihan view disimpan di browser dan bisa
  dibuka langsung lewat `?view=v3`;
- **Setup rack di UI**: klik **Scan ADB**, edit slot/UDID/port, tambah/hapus
  device, lalu **Simpan & terapkan** — user tidak perlu mengedit JSON. Dashboard
  bisa start tanpa manifest dan membuatnya dari UI;
- **Scheduler**: setiap action/bulk/campaign bisa diberi waktu eksekusi
  (`datetime-local`); job berstatus `scheduled`, tersimpan di
  `<manifest>.state.json`, dan tetap ada setelah dashboard restart. File state
  ini di-ignore Git dan juga menyimpan daily limit/analytics serta status mute
  suara per device;
- **Run action**: pilih **platform** (Facebook, Instagram, Threads, X,
  TikTok); aksi follow/post/comment/**like/save/report/switch** muncul
  sesuai capability platform, target semua device atau satu device (switch
  akun memakai field **Akun**, hanya di mode single);
- **Campaign**: kirim satu teks post ke beberapa platform sekaligus dengan jeda
  antar platform, target device, dan jadwal opsional;
- **Automation**: batas harian per device (follow/post/comment/like/save/report),
  tombol **Reset limit** untuk mengosongkan pemakaian hari ini (batas yang
  dikonfigurasi & analytics tidak ikut hilang), health check Appium, analytics
  hari ini, dan browser notification;
- **Bulk campaign**: mode Single/Bulk, tempel/import daftar target
  (`.txt`/`.csv`), jeda antar item, retry otomatis, progress bar, cancel, dan
  retry item gagal;
- **Aktivitas manusia (anti-bot)**: tombol cepat **Aktivitas manusia** +
  select **Durasi** di grup "Aksi cepat" menjalankan sesi browsing acak —
  scroll, tonton sebentar, scroll balik, sesekali Back — selama durasi yang
  dipilih (**5/10/15/30/60 menit**, default 5) untuk HP target, lalu **diam**.
  Job bisa dibatalkan dari tombol **Cancel**; lihat bagian **Aktivitas
  manusia**;
- **Kembali ke Beranda setelah action**: setiap job action
  (follow/post/comment/like/save/report/switch) — termasuk tiap item bulk dan
  tiap langkah campaign, baik sukses maupun gagal — mengembalikan HP ke home
  feed platform, jadi HP tidak tertinggal di postingan, kotak komentar, profil,
  atau pemilih akun. Facebook memakai deep link `fb://feed`/`fb://home`
  (terverifikasi); Instagram/Threads/X/TikTok memakai home link platform lalu
  fallback `activate_app`. Bisa dipanggil manual dari kode:
  `platforms["facebook"].go_home(driver)`;
- daftar job terbaru beserta status dan pesan hasil;
- **toast error per job**: setiap job yang gagal (status `failed`, atau selesai
  dengan item/device gagal) langsung memunculkan kartu toast di kanan bawah
  berisi judul `job · platform · action · target` dan pesan errornya, mis.
  `Facebook like: 0 ok, 1 failed · RR8M30E2WXA: Like button not found`. Beberapa
  job yang gagal berdekatan tampil bertumpuk (maksimal 4 kartu), tiap kartu
  punya tombol **×**, hilang sendiri setelah 30 detik, dan bisa diklik untuk
  scroll ke job tersebut di daftar. Job yang sudah ada saat halaman dibuka tidak
  di-toast ulang (riwayat), hanya kegagalan baru;
- **Activity** log real-time (polling 2 detik, pause/clear);
- banner offline otomatis bila server tidak terjangkau.

Live screen memakai screenshot Appium (`driver.get_screenshot_as_png()`) yang
dikirim sebagai **MJPEG** (`multipart/x-mixed-replace`), jadi browser cukup
menampilkan `<img src="...">` tanpa library tambahan. Satu HP hanya punya **satu
capture loop** untuk panel live, dan loop otomatis berhenti saat tombol **Stop**
ditekan atau device gagal 5× berturut-turut.

Catatan performa: hanya device yang sedang dipilih yang di-stream. Interval
default otomatis (0.3 detik untuk frame adb/MJPEG, 1 detik untuk screenshot
Appium) dan bisa diatur lewat `--stream-interval` (clamp 0.3–10 detik). Frame
dikecilkan ke lebar 720 px dan dikirim sebagai JPEG bila Pillow terpasang.
Baris **Stream** di panel menampilkan sumber frame dan fps.

### Fitur keamanan & pemantauan di dashboard

- **Uji tanpa kirim** (komentar dan posting): teks diketik dan dicek di HP lalu
  dihapus; tidak ada yang terkirim. Tidak memakai batas harian dan tidak
  menandai target sebagai "sudah dikerjakan". API: `"dry_run": true` di
  `POST /api/action`. Audit log mencatat `"dry_run": true`.
- **Konfirmasi** sebelum laporan, posting/komentar ke lebih dari satu HP, dan
  aksi massal ≥ 10 aksi (item × HP).
- **Detail job**: klik job di Aktivitas untuk melihat hasil per HP, parameter,
  durasi, dan screenshot saat gagal. API: `GET /api/jobs/<id>` (field
  `artifacts`) dan `GET /api/artifacts/<nama-file>` (hanya file dump
  `facebook-<aksi>-<tanggal>-<jam>.png|xml` dari `GADS_UI_DUMP_DIR`).
- **Cek akun**: membaca akun Facebook yang login di tiap HP (hanya membaca,
  tidak mengganti). Hasil disimpan di `<manifest>.state.json` dan tampil di
  tile; switch akun juga memperbaruinya. API: `POST /api/accounts/check`
  `{"target": "all"}`.
- **Status ADB/Appium** per HP di `/api/status` (`adb`: `device`/`missing`/
  `unauthorized`/`offline`; `appium`: port menjawab atau tidak), dicek di latar
  setiap 5 detik. `new_devices` berisi HP di USB yang belum ada di rack; banner
  di dashboard menawarkan **Ganti slot** / **Tambah slot** (memutus semua HP,
  menyimpan manifest, lalu menyambung lagi).
- **Sesi dipulihkan**: `reconnected_at` di tile saat sesi Appium yang mati
  dibuat ulang otomatis (tampil 10 menit).
- **Layar penuh**: tombol di pojok tile (atau klik dua kali) membuka live view.
- **Tema**: tombol di sidebar (otomatis / terang / gelap).

### Posting dengan teks acak per HP (AI, cadangan otomatis)

Di form **Posting**, nyalakan **Teks acak per HP**. Setiap HP mendapat teks
yang berbeda, jadi 20 HP tidak memposting status yang sama.

1. **AI dulu** (OpenRouter, bila kunci terpasang): teks diminta sekaligus di
   awal job, 5 versi per request. 20 HP berarti 4 request, bukan 20.
   **Topik** boleh diisi, misalnya `kopi sore`; kalau kosong, AI menulis
   status sesuai waktu.
2. **Cadangan otomatis:** kalau AI tidak aktif, gagal (rate limit, kunci
   salah, jaringan), mengulang teks yang sama, atau lewat batas 75 detik,
   HP yang belum dapat teks memakai teks acak offline. Bank frasa offline
   berisi ±160 aktivitas sesuai waktu (pagi/siang/sore/malam), perasaan,
   pertanyaan, renungan, sapaan, doa, kalimat khusus setiap hari, emoji, dan
   hashtag. Dari 5.000 percobaan, ±4.500 teks berbeda, dan teks yang baru
   dipakai dihindari.

Pesan job menyebutkan sumber teks, misalnya
`Facebook post: 7 ok, 0 failed · teks: 5 AI, 2 cadangan (OpenRouter: 429 …)`.
Detail job mencatat `text_source` (`ai`/`dummy`) per HP. Bisa digabung
dengan **Uji tanpa kirim**.

API: `POST /api/action {"action": "post", "text_mode": "random",
"params": {"topic": "opsional"}, ...}`.

### Posting teks sendiri tanpa kembar (Variasi teks per HP)

Kalau Anda ingin memposting **teks Anda sendiri** (promo, pengumuman) ke
banyak HP tanpa 20 salinan yang persis sama, nyalakan **Variasi teks per HP**
di form **Posting**. Saklar ini tidak bisa menyala bersamaan dengan **Teks acak
per HP**.

- Untuk target *semua HP*, satu HP memposting teks asli. HP lain mendapat
  versi parafrase.
- **AI dulu:** AI menulis ulang teks Anda, 5 versi per request. Versi yang
  kehilangan atau mengubah **tautan** (`https://…`, `wa.me/…`, `bit.ly/…`),
  **@mention**, **#tagar**, atau **angka** (harga, nomor HP, tanggal) dibuang
  otomatis.
- **Cadangan offline:** HP yang belum mendapat versi (AI mati, gagal, atau
  lewat 75 detik) memakai variasi offline. Variasi ini mengganti pembuka,
  penutup, emoji, sinonim sehari-hari (`tidak`/`nggak`, `terima kasih`/
  `makasih`, …), dan tanda baca akhir. Tautan dan angka tidak pernah disentuh.
- Kalau Anda memilih beberapa HP tertentu, UI mengirim satu job per HP.
  Setiap HP tetap mendapat versi berbeda, karena dashboard mengingat versi
  yang sudah dipakai untuk teks yang sama.

Pesan job menyebutkan sumbernya, misalnya
`teks: 1 asli, 15 AI, 4 cadangan (…)`. Detail job mencatat `text_source`
(`original`/`ai`/`dummy`) per HP.

API: `POST /api/action {"action": "post", "text_mode": "vary",
"params": {"text": "Teks Anda"}, ...}`.

### Pengaturan HP yang menghalangi bot (dimatikan saat connect)

Setiap kali HP disambungkan (Connect, deteksi otomatis, atau setelah restart
Appium), dashboard memeriksa pengaturan berikut lewat `adb` dan mematikannya:

| Pengaturan | Kunci | Masalahnya |
| --- | --- | --- |
| Samsung **Perlindungan dari sentuhan tidak sengaja** | `system screen_off_pocket` → `0` | Saat sensor jarak tertutup (HP ditumpuk di rak, tempat gelap), layar memblokir semua sentuhan. Posting berhenti di "Apa yang Anda pikirkan?". |

HP yang tidak punya pengaturan ini (bukan Samsung) dilewati. Pesan job
connect menyebutkan apa yang dimatikan, misalnya
`1/1 device(s) connected · dimatikan: Perlindungan dari sentuhan tidak sengaja`.
Kalau layar kunci itu sedang tampil, usap gembok sekali atau matikan lalu
nyalakan layar. Setelah itu layar tersebut tidak muncul lagi.

### Mute / mute semua

- **Per HP:** tombol speaker di tile (di bawah tombol layar penuh). Saat HP
  di-mute, tombol ini selalu tampil dengan warna merah.
- **Mute semua:** tombol di header. Kalau masih ada HP yang bersuara, semua
  di-mute; kalau semua sudah mute, tombol menjadi **Bunyikan semua**. Target
  mengikuti HP yang dipilih di grid, atau semua HP online kalau tidak ada yang
  dipilih. Prosesnya berjalan paralel dan langsung, tanpa antre di belakang
  job lain.
- **Cara kerja:** volume **media** (stream musik/video) di-set ke 0 lewat
  `adb`. Saat dibunyikan, setiap HP kembali ke volume sebelumnya; kalau HP
  sudah 0 sejak awal, dipakai nilai tengah. HP yang tidak terlihat di `adb`
  memakai tombol mute Android lewat Appium. Status mute disimpan di file
  state.

API: `POST /api/audio {"muted": true|false, "target": "all"|udid|[udid,…]}`
(semua sekaligus) dan `POST /api/devices/<udid>/audio {"muted": …}` (satu HP).

### Buka & tutup aplikasi (menu **Aplikasi** di header)

Target menu ini adalah HP yang dipilih di grid. Kalau tidak ada yang dipilih,
semua HP online.

- **Buka** Facebook / Instagram / Threads / TikTok / X:
  - aplikasi dicek sudah terpasang, lalu dibuka di beranda;
  - job baru dianggap ok kalau aplikasi benar-benar tampil di layar;
  - TikTok regional (`com.ss.android.ugc.trill`, misalnya Indonesia) dikenali
    otomatis.
- **Tutup aplikasi sosmed**: kelima aplikasi di atas dihentikan lewat Appium.
- **Tutup semua aplikasi** (dengan konfirmasi):
  - semua aplikasi yang sedang berjalan dihentikan paksa lewat `adb`, satu
    perintah per HP;
  - yang dihentikan: aplikasi pihak ketiga, aplikasi di Recents, dan
    aplikasi sosmed (Facebook bawaan Samsung adalah aplikasi sistem);
  - keyboard, launcher, dan layanan Appium (`io.appium.*`) tidak ikut
    ditutup, sehingga sesi tetap tersambung;
  - HP lalu kembali ke layar utama;
  - HP yang tidak terlihat di `adb` mesin ini hanya ditutup aplikasi sosmednya.

API: `POST /api/apps/open {"platform", "target"}` dan
`POST /api/apps/close-all {"scope": "all"|"social", "target"}`. `target` bisa
berisi `"all"`, satu udid, atau daftar udid.

### Server Appium & deteksi HP otomatis (rack besar, mis. 20 HP)

Dashboard bisa menjalankan server Appium sendiri, jadi `start-appium.sh`
tidak wajib lagi. Ini hanya berlaku bila host Appium di manifest adalah
mesin ini (`127.0.0.1`/`localhost`).

- **Start** (sidebar, *Server Appium*): menyalakan server yang mati untuk
  semua port di rack. Server yang sudah jalan dibiarkan.
- **Restart**: mematikan lalu menyalakan semua server, 4 sekaligus. HP yang
  tersambung diputus dulu lalu disambungkan lagi. Untuk satu HP saja, pakai
  tombol **Restart Appium** di layar penuh, atau klik tanda *Appium mati* di
  tile.
- Setiap server menulis `appium-<port>.log` dan `appium-<port>.pid` di folder
  manifest (sama seperti `start-appium.sh`). Server tetap jalan walau
  dashboard di-restart.
- Hanya proses Appium yang dihentikan. Kalau port dipakai program lain,
  dashboard menolak dan menampilkan alasannya.
- `appium` dicari di `PATH`. Folder node dari nvm ditambahkan otomatis, dan
  `ANDROID_HOME` diisi dari `~/Library/Android/sdk` bila kosong. Untuk
  executable lain, isi `GADS_APPIUM_BIN=/path/ke/appium`.

**Mode server** (pilihan di kartu *Server Appium*):

| Mode | Proses Appium untuk 20 HP | RAM server (diukur menganggur, ±169 MB per server) | Cocok untuk |
| --- | --- | --- | --- |
| **Satu server untuk semua HP** (`"shared_appium": true`) | 1 (port 4723) | ±170 MB + sedikit per sesi | laptop/PC dengan RAM kecil (4–8 GB) |
| Satu server per HP | 20 (4723–4742) | ±3,4 GB | PC dengan RAM besar; satu server macet tidak memengaruhi HP lain |

Saat mode diganti, HP diputus, manifest ditulis ulang, server yang tidak
terpakai dimatikan, lalu HP disambungkan lagi. Di mode bersama, **Restart**
memengaruhi semua HP, dan HP baru dari deteksi otomatis memakai server yang
sama. Setiap HP tetap mendapat `systemPort` sendiri berdasarkan urutannya di
rack (8200, 8201, …), sehingga sesi tidak bentrok.

**Deteksi HP otomatis** (sakelar di sidebar, aktif secara bawaan) memeriksa
`adb devices` tiap ~5 detik:

1. **HP baru** dengan status `device` → ditambahkan ke manifest dengan slot
   dan port berikutnya (`slot-03`, `4725`, …). Server Appium-nya dinyalakan,
   lalu HP disambungkan. HP lain tidak diputus.
2. **Server Appium mati** untuk HP yang terlihat di ADB → dinyalakan lagi
   (paling cepat sekali per 90 detik per port). Server yang Anda hentikan
   sendiri tidak dinyalakan otomatis sampai Anda menekan Start.
3. HP `unauthorized`/`offline` muncul di banner beserta petunjuknya (misalnya
   ketuk *Izinkan* pada dialog USB debugging di HP).

Matikan lewat sakelar, atau jalankan dashboard dengan `--no-auto-devices`.
Pilihan terakhir di sakelar diingat di file state.

Agar 20 sesi tidak berebut port, setiap HP lokal mendapat `systemPort`
UiAutomator2 sendiri berdasarkan urutannya di rack: HP ke-1 → 8200, HP ke-2
→ 8201, dan seterusnya. Ini berlaku juga di mode satu server.
Sebelum membuat sesi, forward `adb` lama milik HP itu (sisa sesi yang tidak
ditutup, misalnya saat dashboard crash) dihapus. Tanpa itu muncul error
*"local port #8200 is busy"*.

Catatan untuk 20 HP:
- **RAM:** setiap server Appium adalah proses Node (~100–200 MB); 20 server
  ≈ 2–4 GB.
- **Connect:** `--workers` menentukan berapa HP yang disambungkan bersamaan.
  Untuk 20 HP, `--workers 6`–`8` jauh lebih cepat daripada `3`.
- **Hub:** pakai hub USB berdaya sendiri. Kalau HP sering berstatus
  `offline`, biasanya penyebabnya daya atau kabel.
- **Antrean job:** job dijalankan satu per satu. Penambahan HP otomatis
  menunggu job yang sedang berjalan selesai.

### Console V3 (grid semua HP)

Tampilan alternatif untuk memantau dan mengendalikan banyak HP sekaligus tanpa
mengganti dashboard klasik. Buka lewat tombol **Console V3** di topbar, lalu
kembali lewat **Classic dashboard (V2)** di sidebar. Pilihan view disimpan di
`localStorage` (`gads.view`); `?view=v3` / `?view=v2` membuka view tertentu
tanpa mengubah pilihan tersimpan.

Isi tampilan:

- **sidebar**: ringkasan `<online>/<total> online`, toggle **Live preview** dan
  **Low bandwidth**, filter **All / Online / Offline / Muted**, chip nomor HP
  (klik untuk fokus ke satu HP), tombol connect, **Add USB phones** (membuka
  Setup rack di V2 + scan ADB), tema, help, dan tombol balik ke V2;
- **toolbar**: **Home, Back, Enter, Text, Screenshot, Mute, Close apps,
  Connect, Off** untuk HP yang dipilih; tanpa pilihan, aksi berlaku ke semua HP
  online (Connect tanpa pilihan menghubungkan semua HP);
- **selection bar**: jumlah `N selected`, **Select all online**, **Invert**,
  **Clear**, dan slider **Tile size** (110–300 px, disimpan di browser);
- **grid**: setiap tile menampilkan nomor, nama slot, status online/offline,
  checkbox pilihan, dan thumbnail layar HP. Klik layar membuka modal besar
  dengan tap/swipe, key Back/Home/Enter, kirim teks, Mute, Close apps, dan
  Snapshot;
- **pencarian** di kanan toolbar memfilter berdasarkan slot, UDID, atau port;
- **Live preview** hanya menyalakan thumbnail untuk tile yang terlihat
  (IntersectionObserver) dan maksimal **24 tile** sekaligus; tile lain
  menunggu giliran. Thumbnail diambil lewat
  `GET /api/devices/<udid>/thumbnail` — satu frame JPEG kecil per permintaan
  yang di-poll tiap **4 detik** (10 detik saat **Low bandwidth**), bukan satu
  koneksi MJPEG per tile. Ini penting karena browser membatasi koneksi
  HTTP/1.1 per host, jadi puluhan stream MJPEG akan antre selamanya. Bila modal
  live HP itu sedang terbuka, frame stream yang sudah ada dipakai ulang.
  Matikan **Live preview** bila ingin menghemat CPU/bandwidth; tile tetap bisa
  dibuka satu per satu lewat modal.

Console memakai `/api/status` dan endpoint yang sudah ada
(`/api/devices/<udid>/input`, `/audio`, `/screenshot`, `/api/connect`,
`/api/disconnect`, `/api/apps/close`), ditambah satu endpoint baru
`/api/devices/<udid>/thumbnail` untuk thumbnail grid. Aksi massal dibatasi
**4 permintaan paralel** dan hasilnya diringkas di toast (`N HP berhasil`,
`N gagal`).

### Live screen interaktif

Klik gambar live screen = **tap** di titik tersebut, drag = **swipe** (durasi
mengikuti gerakan), isi kolom teks lalu **Kirim** = mengetik ke field yang
sedang fokus, dan tombol **Back/Home/Enter** mengirim keyevent Android.

Browser mengirim koordinat sebagai fraksi 0–1; server mengalikannya dengan
`driver.get_window_size()` perangkat, sehingga tetap akurat berapa pun ukuran
window browser. Input dieksekusi **langsung** (bukan antrean job):

```http
POST /api/devices/<udid>/input
{"type":"tap","x":0.5,"y":0.5}
{"type":"swipe","from":{"x":0.5,"y":0.8},"to":{"x":0.5,"y":0.2},"duration":300}
{"type":"text","text":"Halo"}
{"type":"key","key":"back"}      # back|home|enter|delete
```

Device offline → `409`; driver/Appium gagal → `502`. Endpoint ini bisa dipakai
untuk debugging manual maupun test otomasi UI.

### Mute suara device di live session

Tombol **Mute** / **Unmute** di panel live membisukan audio media HP tanpa
menghentikan live screen, berguna saat memantau banyak HP sekaligus:

- HP yang terhubung ke komputer dashboard (adb tersedia) diatur lewat
  `adb shell` — volume stream media diset ke `0`, lalu **dikembalikan ke level
  sebelumnya** saat Unmute (`cmd media_session volume`, fallback `media volume`);
- HP remote (mis. lewat GADS/Appium) memakai keycode `VOLUME_MUTE` (164) lewat
  sesi Appium;
- status mute disimpan di `<manifest>.state.json`, jadi label tombol tetap benar
  setelah dashboard restart, dan `/api/status` menyertakan `muted` per device.

```http
POST /api/devices/<udid>/audio
{"muted": true}     # atau {"muted": false}
```

Respons berisi `ok`, `muted`, plus `method` (`adb`/`appium`) dan `volume` bila
tersedia. Device offline → `409`; body tidak valid → `400`; gagal di
driver/adb → `502`.

### Generate teks post

Tombol **Generate** di bawah field *Post text* (aksi `post`) dan di form
**Campaign** mengisi teks dengan kata-kata harian acak, misalnya:

> Ngopi dulu sebelum mulai kerja. Hal kecil begini yang bikin bahagia. ☀️

- Dibuat lokal oleh [`post_generator.py`](post_generator.py) dari kumpulan
  frasa: tanpa internet dan tanpa API key.
- Menyesuaikan waktu (pagi/siang/sore/malam) dan hari (Senin, Jumat, akhir
  pekan). Aktivitas yang melelahkan (macet, begadang) mendapat perasaan dan
  emoji yang cocok. Kadang ditambah pertanyaan ke teman, emoji, atau hashtag.
- Teks yang baru dibuat tidak diulang dalam 100 generate terakhir. Teks tetap
  bisa diedit sebelum **Jalankan**; kalau field sudah berisi, dashboard
  meminta konfirmasi sebelum menimpanya.
- **Teks acak berbeda per HP**: centang opsi ini di bawah field *Post text*
  (aksi `post`). Field teks dinonaktifkan dan server membuat teks baru untuk
  **setiap HP saat aksi dijalankan**, jadi target *All connected devices*
  dengan 20 HP menghasilkan 20 postingan berbeda, bukan 20 teks identik yang
  mudah dianggap spam. Teks yang dipakai tiap HP tercatat di Activity log
  (`Random post text for <udid>: ...`) dan di hasil job. Jadwal dan **Retry**
  juga membuat teks baru. API: `POST /api/action` dengan
  `{"action": "post", "target": "all", "params": {}, "text_mode": "random"}`.
- API: `GET /api/generate/post-text?count=1..50` →
  `{"text": "...", "texts": ["...", ...]}`.
- Frasa bisa ditambah/diubah langsung di `post_generator.py`
  (`_ACTIVITIES`, `_FEELINGS`, `_QUESTIONS`, `_REFLECTIONS`).

### Close apps

Tombol **Close apps** di topbar (semua HP terhubung) dan di panel live (satu HP)
menutup aplikasi platform lewat Appium `terminateApp` (UiAutomator2 memakai
`am force-stop`), lalu menekan **Home**. Cocok untuk mereset HP sebelum run
berikutnya atau saat sebuah slot tertahan di layar aplikasi.

- paket yang ditutup: `com.facebook.katana`, `com.instagram.android`,
  `com.instagram.barcelona`, `com.twitter.android`, `com.zhiliaoapp.musically`
  (bisa dibatasi per platform lewat `platforms`);
- aplikasi yang tidak terpasang / tidak sedang berjalan dilaporkan sebagai
  `skipped`, bukan membuat job gagal;
- berjalan sebagai **job** (202 + `job.id`) dengan hasil per device:
  `closed`, `skipped`, `failed`.

```http
POST /api/apps/close
{"target": "all"}          # atau {"target": "<udid>"}
{"platforms": ["facebook", "instagram"]}   # opsional
```

Aksi tidak dieksekusi di request HTTP. Semua masuk **antrean job** dan diproses
satu per satu oleh worker background, sehingga:

- request `POST` langsung mengembalikan `202 Accepted` + `job.id`;
- UI cukup polling `/api/status` dan `/api/logs`;
- connect 20 HP tetap memakai paralelisme internal `SocialMediaBot`
  (`max_workers`), sedangkan job lain menunggu agar tidak saling mengunci;
- kegagalan per device dilaporkan di `job.result.devices`, bukan mematikan job.

API yang dipakai UI:

| Method | Path | Keterangan |
| --- | --- | --- |
| `GET` | `/api/status` | Snapshot rak, device, summary, 10 job terakhir |
| `GET` | `/api/config` | Konfigurasi rack yang bisa diedit dari UI |
| `GET` | `/api/config/scan` | Scan `adb devices` untuk setup rack |
| `POST` | `/api/config` | Simpan rack + device + port ke manifest dan terapkan |
| `GET` | `/api/logs?since=<id>` | Log baru sejak id tertentu |
| `GET` | `/api/devices/<udid>/stream?interval=1` | MJPEG live screen (dipakai `<img>`) |
| `GET` | `/api/devices/<udid>/screenshot` | Satu snapshot PNG (debug/fallback) |
| `GET` | `/api/devices/<udid>/thumbnail` | Satu frame JPEG kecil untuk live preview grid Console V3 (di-poll, bukan MJPEG) |
| `POST` | `/api/devices/<udid>/input` | Tap/swipe/teks/key interaktif dengan koordinat fraksi 0–1 |
| `POST` | `/api/devices/<udid>/audio` | `{"muted": true\|false}` — mute/unmute suara media HP untuk live session |
| `POST` | `/api/apps/close` | `{"target": "all"\|"<udid>", "platforms": ["facebook", ...]}` — tutup aplikasi platform (job) |
| `POST` | `/api/connect` | Body `{}` atau `{"udids": [...]}`; antrekan connect |
| `POST` | `/api/disconnect` | Antrekan disconnect all |
| `POST` | `/api/action` | `{"platform": "...", "action": "follow\|post\|comment\|like\|save\|report\|switch", "target": "all\|<udid>", "params": {...}, "schedule_at": "ISO-8601 optional"}` |
| `POST` | `/api/bulk` | `{"platform": ..., "action": ..., "target": ..., "items": ["..."], "interval": 0, "retries": 0, "schedule_at": "optional"}` |
| `POST` | `/api/campaign` | `{"text": "...", "platforms": ["facebook", "x"], "target": "all", "interval": 5, "schedule_at": "optional"}` |
| `POST` | `/api/human` | `{"target": "all\|<udid>\|[udid,…]", "platform": "facebook\|instagram\|threads\|tiktok\|x\|mix", "minutes": 5, "schedule_at": "optional"}` — buka aplikasi, sesi aktivitas manusia (scroll/tonton/back) lalu ke layar utama; `minutes` 0–60 |
| `POST` | `/api/health` | Health check Appium untuk device ter-connect |
| `GET` | `/api/automation` | Limits, usage, dan analytics hari ini |
| `POST` | `/api/automation` | Body `{"limits": {"follow": 30, ...}}` |
| `POST` | `/api/automation/reset` | `{"device": "all"\|"<udid>"}` — reset pemakaian limit hari ini (batas & analytics tetap) |
| `POST` | `/api/jobs/<id>/cancel` | Batalkan bulk/campaign/human/scheduled job |
| `POST` | `/api/jobs/<id>/retry` | Ulangi job gagal / item bulk yang gagal total |

Contoh body `POST /api/config`:

```json
{
  "rack": "rack-01",
  "host": "127.0.0.1",
  "devices": [
    {"udid": "R58M00000001", "appium_port": 4723, "device_name": "slot-01"}
  ]
}
```

Konfigurasi hanya bisa disimpan saat tidak ada device ter-connect dan tidak ada
job queued/running.

Contoh:

```bash
curl -s http://127.0.0.1:8080/api/status | python3 -m json.tool

curl -s -X POST http://127.0.0.1:8080/api/connect \
  -H 'Content-Type: application/json' -d '{}'

curl -s -X POST http://127.0.0.1:8080/api/action \
  -H 'Content-Type: application/json' \
  -d '{"platform":"instagram","action":"follow","target":"all","params":{"username":"target.account"}}'

curl -s -X POST http://127.0.0.1:8080/api/bulk \
  -H 'Content-Type: application/json' \
  -d '{"platform":"instagram","action":"follow","target":"all","items":["user.one","user.two"],"interval":5,"retries":1}'
```

Windows PowerShell (tersedia di Windows 10+; gunakan `curl.exe` bila ingin
memakai contoh curl di atas, karena `curl` di PowerShell adalah alias):

```powershell
Invoke-RestMethod http://127.0.0.1:8080/api/status | ConvertTo-Json -Depth 8

Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/api/connect `
  -ContentType "application/json" -Body "{}"

$body = @{
  platform = "instagram"
  action = "follow"
  target = "all"
  params = @{ username = "target.account" }
} | ConvertTo-Json -Depth 4
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8080/api/action `
  -ContentType "application/json" -Body $body
```

### Bulk campaign

Aktifkan mode **Bulk** di panel Run action, lalu isi daftar target:

- **Follow**: satu username per baris.
- **Create post**: satu teks post per baris.
- **Comment**: `https://post-url | komentar` per baris.

File `.txt`/`.csv` bisa diimpor lewat file picker (satu item per baris).
Batas: **200 item**, `interval` 0–300 detik, `retries` 0–5.

Job bulk berjalan item demi item pada target device yang dipilih. Panel **Jobs**
menampilkan progress bar (`done/total`, ok, gagal, item saat ini). Tombol
**Cancel** menghentikan job di antara item; **Retry** hanya mengulang item yang
gagal total, sehingga device yang sudah sukses tidak diulang (menghindari
follow/comment ganda).

File utama: `dashboard.py` (state/job queue/HTTP API/CLI) dan `dashboard_ui/`
(`index.html`, `styles.css`, `app.js`).

## API

| Method / property | Keterangan |
| --- | --- |
| `SocialMediaBot(host, *, scheme, client_secret, platform_name, automation_name, implicit_wait, new_command_timeout, max_workers=8)` | Konfigurasi global untuk satu rak. |
| `connect_device(udid, appium_port, **opsi)` | Membuat satu session Appium. UDID yang sama akan menutup session lama lebih dulu. |
| `connect_devices(devices, *, continue_on_error=False, max_workers=None)` | Menerima `Rack`, `{udid: port}`, iterable `(udid, port)`, atau iterable `DeviceSpec`. Paralel dan mengembalikan `udid -> driver` sesuai urutan input. |
| `run_on_devices(action, udids=None, *, max_workers=None, raise_on_error=False)` | Menjalankan aksi massal; hasil `udid -> DeviceTaskResult` (`ok`, `result`, `error`). |
| `default_platforms()`, `platform_catalog()` | Registry 5 adapter platform + capability matrix untuk dashboard/API. |
| `platforms["instagram"].follow_user(driver, username, *, delay_range=(3, 7), timeout=20)` | Flow Instagram: buka app, cari akun, buka profil, tekan Follow. |
| `platforms["threads"].create_post(driver, text, ...)` | Flow Threads: composer, ketik teks, tekan Post. |
| `platforms["x"].comment_on_post(driver, url, text, ...)` | Buka URL status X, buka kotak balasan, ketik, kirim. |
| `platforms["tiktok"].follow_user(...)` / `.comment_on_post(...)` | Follow & komentar TikTok (posting video belum didukung). |
| `follow_user(driver, username, *, delay_range=(3, 7), timeout=20, package=...)` | Flow Facebook: buka app, cari username, buka profil, tekan Follow; jeda acak 3–7 detik antar langkah. Mengembalikan `FollowResult`. |
| `create_post(driver, post_text, *, delay_range=(3, 7), timeout=20, package=...)` | Flow Facebook: buka app, tap composer "What's on your mind", ketik `post_text`, tekan Post; jeda acak 3–7 detik. Mengembalikan `PostResult`. |
| `comment_on_post(driver, target_url, comment_text, *, delay_range=(3, 7), timeout=20, package=...)` | Buka URL/deep link postingan di app Facebook, buka kotak komentar, ketik dan kirim komentar; jeda acak 3–7 detik. Mengembalikan `CommentResult`. |
| `reply_to_post(driver, target_url, reply_text, ...)` | **Deprecated** — alias `comment_on_post` (mengembalikan `EngagementResult` status `replied`). Tidak lagi tersedia sebagai aksi dashboard/API. |
| `report_post(driver, target_url, reason="i_dont_like", *, delay_range=(3, 7), timeout=20, package=...)` | Buka postingan Facebook, menu "Report post", pilih alasan, submit sampai konfirmasi; mengembalikan `EngagementResult` (`reported`/`already_reported`). |
| `reconnect_device(udid, *, attempts=3, delay=2.0)` | Menutup driver lama dan membuat session baru dengan retry. |
| `disconnect_device(udid, *, ignore_missing=False)` | Menutup satu session. |
| `disconnect_all()` | Menutup semua session; kegagalan satu HP hanya di-log. Mengembalikan jumlah session yang ditutup. Idempotent. |
| `get_driver(udid)`, `get_connection(udid)` | Driver/booking koneksi; raise `DeviceNotConnectedError` bila belum terhubung. |
| `drivers`, `connections`, `device_ids` | Snapshot registry. Setelah batch connect, urutannya mengikuti urutan rak. |
| `len(bot)`, `udid in bot`, `for udid in bot` | Akses cepat ke registry. |

`DeviceSpec(udid, appium_port, connect_options)` dan `Rack(name, devices, host)`
membantu menyusun konfigurasi 20 HP secara eksplisit.

## Tuning untuk 20 HP

- **Worker**: mulai dari 8. Naikkan ke 10–12 bila host Appium masih longgar;
  turunkan bila CPU/RAM host tinggi atau banyak HP gagal timeout.
- **RAM/CPU**: tiap proses Appium (Node) biasanya makan ~150–300 MB. Untuk 20 HP,
  siapkan minimal 6–8 GB RAM khusus Appium + Android platform tools, di luar
  aplikasi media sosial yang berjalan di HP.
- **Startup bertahap**: saat menyalakan rak, jalankan Appium server bergiliran
  (mis. 4–5 proses per batch) agar `adb` dan USB controller tidak kewalahan.
- **Port**: pastikan tidak ada proses lain di `4723..4742`
  (`lsof -iTCP:4723-4742 -sTCP:LISTEN`).
- **Timeout**: `new_command_timeout` default 300 detik. Untuk sesi farm yang lama,
  naikkan (mis. 600) atau kirim command periodik agar session tidak expired.
- **`no_reset=True`** (default) mempertahankan login akun media sosial antar-run.
  Jangan set `fullReset` di farm produksi karena akan menghapus data akun.
- **Log**: satu logger untuk 20 HP bisa ramai. Gunakan
  `SocialMediaBot(logger=logging.getLogger("rack-01"))` dan format yang memuat
  nama device (log connect/disconnect sudah menyertakan UDID).

## Mode cepat (tuning performa)

Aplikasi ini selalu lebih lambat daripada kontrol manual di GADS — itu memang
sifat Appium: setiap aksi adalah beberapa round-trip UiAutomator2, sementara
GADS hanya streaming video + injeksi tap. Kalau terasa terlalu lambat, ada tiga
tuas berikut (semuanya opsional, default tetap aman).

> Detail mekanisme, alur frame, prioritas nilai, batasan, dan troubleshooting:
> **[PERFORMANCE.md](PERFORMANCE.md)**.

### 1. Live screen: `adb` alih-alih Appium (default `auto`)

```bash
python3 -m pip install -r requirements.txt   # Pillow: frame JPEG kecil, bukan PNG penuh
# Windows: .\.venv\Scripts\python.exe -m pip install -r requirements.txt
python3 dashboard.py --manifest rack-01.json
```

- `auto` (default) memakai `adb -s <udid> exec-out screencap` untuk HP/emulator
  yang menempel di host dashboard (format raw/PNG dipilih otomatis mana yang
  lebih cepat), lalu **jatuh otomatis ke Appium** untuk device remote. Jalur
  adb yang sempat gagal dicoba lagi tiap 30 detik.
- Frame dikecilkan (`--stream-max-width`, default 720) dan di-encode JPEG
  (`--stream-quality`, default 70): ~80 KB per frame, bukan PNG 0,5–3 MB.
- Device GADS remote: isi `--mjpeg-url
  "http://<provider>:<port>/device/{udid}/android-stream-mjpeg"` (opsional
  `--mjpeg-token` untuk hub dengan auth) supaya frame diambil dari stream GADS,
  bukan screenshot Appium.
- Keuntungannya bukan hanya fps lebih tinggi: screenshot Appium memakai server
  UiAutomator2 yang sama dengan aksi, jadi polling live screen ikut memperlambat
  posting/comment. Jalur adb sepenuhnya di luar itu.
- `--screen-source appium` memaksa perilaku lama (semua frame lewat Appium).
- `--stream-interval` minimum `0.3` detik. Tanpa flag, interval otomatis 0.3
  detik untuk adb/MJPEG dan 1 detik untuk Appium.

### 2. Capability performa: `--fast-mode`

```bash
python3 dashboard.py --manifest rack-01.json --fast-mode
```

Setara dengan `SocialMediaBot(fast_mode=True)`:

- capability `appium:disableWindowAnimation` (animasi window dimatikan), dan
- setting UiAutomator2 `waitForIdleTimeout=0` + `waitForSelectorTimeout=1000`
  yang di-push setelah sesi dibuat.

`waitForIdleTimeout` default-nya 10 detik dan ditunggu **sebelum setiap
command**; di feed yang selalu beranimasi (Facebook/Instagram) ini penyebab
utama aksi terasa menggantung. Risikonya: tap bisa terjadi sedikit lebih awal
dari animasi selesai — uji dulu di satu HP sebelum seluruh rak.

### 3. Jeda antar langkah: `--action-delay-min/--action-delay-max`

```bash
# default platform (3-7 detik per langkah, post = 4 langkah = 12-28 detik diam)
python3 dashboard.py --manifest rack-01.json

# lebih cepat, masih ada jeda manusiawi
python3 dashboard.py --manifest rack-01.json \
  --action-delay-min 1 --action-delay-max 2.5
```

Nilai ini diteruskan sebagai `delay_range` ke setiap aksi (follow/post/comment/
like/save/report/switch), baik job tunggal, bulk, maupun campaign. Bisa juga diatur dari
kode: `SocialMediaBot(action_delay_range=(1.0, 2.5))`.

> Jeda 3–7 detik itu **disengaja untuk anti-ban**. Menurunkannya menaikkan
> risiko checkpoint platform. Turunkan bertahap dan pantau akun.

Nilai tuning yang aktif terlihat di `GET /api/status` pada blok `tuning`
(`fast_mode`, `action_delay_range`, `screen_source`).

### Rekomendasi hybrid dengan GADS

Untuk hasil paling enak dilihat: **pakai GADS untuk live view/manual control**
(MJPEG/WebRTC di sisi device, jauh lebih halus), sementara SocialMediaBot tetap
menjalankan aksi terjadwal + live screen seperlunya. Kalau ingin semuanya di
dashboard, pasang Pillow, jalankan dengan `--fast-mode`, dan untuk device GADS
isi `--mjpeg-url` agar live screen memakai stream MJPEG GADS.

## Catatan GADS

**GADS bersifat opsional.** Untuk rack lokal dengan kabel USB + Appium per port
seperti panduan ini, Anda tidak perlu GADS, client secret, atau `server_path`.
Kode ini kompatibel dengan GADS bila ingin memakai hub/provider remote:

- **Endpoint Appium per device** (port berbeda per HP): isi
  `server_path="device/<device-id>/appium"` dan `client_secret="..."` pada
  `SocialMediaBot(...)`; capability `gads:clientSecret` otomatis dikirim.
- **Appium grid** (`http://<hub>:10000/grid`): gunakan satu host + `server_path`
  yang sama, lalu targetkan HP lewat `extra_capabilities={"appium:udid": ...}`.
  Grid memilih device bebas; `gads:queueTimeout` bisa ditambahkan lewat
  `extra_capabilities` bila ingin menunggu device tersedia.
- Semua `gads:*` capability di-strip sebelum request diteruskan ke Appium,
  sehingga secret tidak muncul di log Appium.

## Capability yang dikirim

```python
{
    "platformName": "Android",
    "appium:automationName": "UiAutomator2",
    "appium:udid": "<udid>",
    "appium:deviceName": "<udid atau device_name dari manifest>",
    "appium:noReset": True,
    "appium:newCommandTimeout": 300,
    # opsional:
    "appium:platformVersion": "14",
    "appium:appPackage": "com.instagram.android",
    "appium:appActivity": ".activity.MainTabActivity",
    # hanya bila client_secret diisi (GADS):
    "gads:clientSecret": "***",
}
```

Session dibuat dengan API modern `UiAutomator2Options` +
`webdriver.Remote(..., options=...)` (W3C).

## Catatan operasional

- Registry dilindungi `threading.RLock`; connect/reconnect/disconnect untuk UDID
  yang sama diserialisasi lewat lock per device, jadi aman untuk 20 worker.
- Selalu panggil `disconnect_all()` di `finally` agar tidak ada session
  menggantung di 20 Appium server.
- Satu instance `SocialMediaBot` per rak/proses. Untuk beberapa rak, buat
  instance terpisah per host Appium.
- Patuhi ketentuan layanan platform media sosial yang Anda otomatiskan.

## Diagnosa koneksi (`diagnose.py`)

Kalau `Connect all` menghasilkan `0/3 device(s) connected`, jalankan diagnosa
untuk melihat penyebabnya per HP (manifest → adb → Appium per port):

```bash
cd tools/social_media_bot
python3 diagnose.py --manifest rack-01.json
python3 diagnose.py --manifest rack-01.json --live-test   # coba session Appium sungguhan
python3 diagnose.py --manifest rack-01.json --no-adb --appium-host 192.168.1.20
```

Script mencetak status tiap slot (`OK`/`MASALAH`) beserta alasannya, misalnya
`tidak ada Appium di http://127.0.0.1:4724/status (Connection refused)` atau
`UDID 'R58M00000001' tidak ada di adb devices`, lalu menutup dengan saran
perbaikan. Exit code `0` = semua siap, `1` = ada masalah, `2` = manifest tidak
terbaca.

Baris pertama output adalah cek dependency, mis.
`Python 3.12.4: Appium-Python-Client 6.1.7, selenium 4.53.0 [OK]`. Jika tertulis
`TIDAK TERPASANG`/`[MASALAH]`, jalankan install memakai interpreter yang sama
dengan yang dipakai dashboard (`sys.executable` ikut dicetak di pesan saran).

Baris kedua memeriksa environment Android yang dibutuhkan driver
`uiautomator2`, mis. `ANDROID_HOME C:\Users\Andi\AppData\Local\Android\Sdk ·
ANDROID_SDK_ROOT ... · adb ... [OK]`. Bila `[MASALAH]`, Appium akan menolak
membuat session dengan pesan *Neither ANDROID_HOME nor ANDROID_SDK_ROOT …
was exported* — set variabel tersebut ke folder SDK (bukan folder
`platform-tools`), lalu restart Appium.

- `--input adb-devices.txt` memeriksa output `adb devices -l` yang disimpan dari
  PC rack (berguna saat dashboard dijalankan di PC lain).
- `--no-adb` melewati cek UDID.
- `--live-test` benar-benar membuat session Appium per HP dan mencetak error
  aslinya, sama seperti yang dilakukan dashboard. Error umum (Appium belum
  jalan, UDID salah, adb tidak ditemukan, driver uiautomator2 gagal) otomatis
  diberi saran perbaikan.

Pesan job connect di dashboard kini juga menyertakan alasan per device, contoh
`0/3 device(s) connected; failed: R58M0001 (Could not create an Appium session
at http://127.0.0.1:4723: ...)`, dan `result.errors` memuat pesan lengkapnya
lewat `GET /api/jobs/<id>`.

## Dump UI (`dump_ui.py`)

Kalau tampilan aplikasi berubah (mis. halaman **Buat postingan baru** di
Facebook) dan aksi gagal karena elemen tidak ditemukan, buka layar tersebut di
HP lalu dump hierarkinya:

```bash
python3 dump_ui.py --manifest rack-01.json --slot slot-01
python3 dump_ui.py --manifest rack-01.json --udid R58M00000001 --out fb-post.xml
```

Output mencantumkan `class`, `text`, `content-desc`, `resource-id`, dan `bounds`
untuk setiap elemen berlabel, sehingga locator di `platforms/*.py` bisa
disesuaikan. File XML penuh (`--out`) bisa dikirim untuk analisis.

## Menjalankan test

macOS / Linux (dari root repo):

```bash
python3 -m unittest discover -s tools/social_media_bot/tests -v
```

Windows PowerShell (dari root repo, atau `cd tools\social_media_bot` lalu
`python -m unittest discover -s tests -v`):

```powershell
python -m unittest discover -s tools\social_media_bot\tests -v
```

Test memakai `unittest` dan mem-mock `webdriver.Remote`, sehingga tidak butuh HP
sungguhan. Cakupan: koneksi 20 HP paralel, isolasi kegagalan, lock per UDID,
aksi massal, reconnect, parsing manifest (termasuk UTF-8 BOM), alur `follow_user`
(happy path, `already_following`, tombol Follow tidak ditemukan, validasi
argumen, delay acak 3–7 detik), alur `create_post` (happy path, label Indonesia,
multiline, tombol Post hilang, validasi teks, delay acak, bounds pill/editor
identik, layar composer sudah terbuka, tap composer diulang, label tombol
terbungkus + tap koordinat, editor berbasis `View`, auto UI dump saat gagal,
reuse layar composer sisa run, deep link `fb://feed` saat pill hilang, scroll
feed ke atas lewat tab Home (bawah/atas) + swipe + `UiScrollable`, dismiss popup, wake screen, retry sekali
sebelum submit, tidak
retry setelah tombol Post, konteks device di pesan error, tap `Selesai`/`Done`
di layar teks), alur
`comment_on_post` (deep link, kotak komentar tersembunyi, label Indonesia,
fallback IME/Enter, URL gagal dibuka, foreground gagal, validasi, delay acak),
registry & capability 5 platform (Instagram, Threads, X, TikTok), flow
follow/post/comment/like/save/report lintas platform, penolakan post media-only,
dashboard (job connect/disconnect/close apps/action, bulk campaign follow/comment +
progress, retry item gagal, cancel, platform dispatch, **scheduler persisten,
campaign lintas platform, daily limit, **reset pemakaian limit harian**,
analytics, health check**, status/log
API, static assets, validasi request, log capture, live stream MJPEG, snapshot
PNG, share capture per device, interactive input tap/swipe/text/key dengan
scaling koordinat, **mute/unmute suara via adb dan fallback keycode Appium +
persistensi state**, auto-stop stream), encoding console Windows, pembuatan
manifest dari output adb, **switch akun Facebook** (parsing daftar akun, pilih
`next`/nama, status `already_active`, validasi API & form dashboard), **kembali
ke Beranda setelah action** (deep link Facebook, fallback `activate_app`, per
item bulk), **aktivitas manusia** (scroll/tonton/back tanpa tap acak, batas
durasi, cancel, statistik job, tombol cepat dashboard),
**UI dashboard di headless Chrome** (tema, tab, console V3, toast error per
job, dan field switch akun), serta round-trip capability lewat
`UiAutomator2Options` asli bila `Appium-Python-Client` terpasang.

## Troubleshooting Windows

- **`python` / `py` tidak dikenali** — install Python 3.9+ dari python.org dan
  centang **Add python.exe to PATH**, lalu buka terminal baru.
- **`Activate.ps1 cannot be loaded`** — jalankan
  `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`, atau gunakan
  `.venv\Scripts\activate.bat` dari Command Prompt.
- **`program 'pip.exe' failed to run: An application control policy has
  blocked this file`** — Windows Application Control/AppLocker memblokir
  `pip.exe`. Panggil pip lewat Python venv:
  `.\.venv\Scripts\python.exe -m pip install -r requirements.txt`. Bila Pillow
  tetap tidak bisa dipasang/dimuat, dashboard tetap jalan dengan frame PNG
  (lebih lambat).
- **`adb` tidak dikenali** — tambahkan folder Android `platform-tools` ke
  `PATH`, lalu buka terminal baru.
- **`Neither ANDROID_HOME nor ANDROID_SDK_ROOT … was exported`** — `adb` di
  `PATH` saja tidak cukup. Set `ANDROID_HOME` **dan** `ANDROID_SDK_ROOT` ke
  folder yang berisi `platform-tools`:
  - Android Studio: `%LOCALAPPDATA%\Android\Sdk`
  - platform-tools dari winget: folder induknya, mis.
    `%LOCALAPPDATA%\Microsoft\WinGet\Packages\Google.PlatformTools_Microsoft.Winget.Source_8wekyb3d8bbwe`

  Driver `uiautomator2` juga butuh JDK 17+: set `JAVA_HOME` ke folder JDK
  (mis. `C:\Program Files\Microsoft\jdk-17...`). Tutup dan buka ulang window
  Appium setelah mengubah variabel; cek hasilnya dengan `diagnose.py`.
- **`appium` tidak dikenali** — install Node.js LTS, jalankan
  `npm install -g appium`, lalu buka terminal baru.
- **`appium.ps1 cannot be loaded because running scripts is disabled`** —
  kebijakan eksekusi PowerShell memblokir shim npm, bukan masalah instalasi.
  Pilih salah satu:
  - jalankan `start-appium.bat` (satu window cmd per port, policy tidak dipakai);
  - per sesi: `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass`;
  - permanen untuk user: `Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned`;
  - tanpa mengubah policy: `appium.cmd -p 4723`, `cmd /c appium -p 4723`, atau
    `cmd /c appium driver install uiautomator2`.
- **Port Appium sudah dipakai** — cek dengan
  `netstat -ano | findstr :4723`; hentikan proses lama atau ganti port di
  manifest.
- **`.venv` disalin dari macOS/Linux** — hapus folder `.venv`, lalu buat ulang
  dengan `py -3 -m venv .venv`. Venv Windows memakai `Scripts\`, bukan `bin/`.
