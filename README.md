# NetFailover 🚀
### Aplikasi Otomatis Switch Konektor Ethernet & Wi-Fi Adapter untuk Linux Server

**NetFailover** adalah aplikasi daemon dan monitoring cerdas untuk Linux Server yang secara otomatis mengatur prioritas koneksi internet antara antarmuka **Ethernet** (utama) dan **Wi-Fi Adapter** (cadangan / failover).

Aplikasi ini terus-menerus memindai perangkat konektor jaringan fisik (PCI / USB), memeriksa ketersediaan akses internet nyata (real internet reachability) secara independen pada setiap antarmuka, dan secara otomatis melakukan pengalihan rute (*failover* / *failback*) secara instan tanpa memutus antarmuka atau koneksi lokal.

---

## 🌟 Fitur Utama

1. **Otomatis Switch ke Wi-Fi (Failover)**:
   - Jika koneksi internet pada Ethernet terputus (kabel tercabut, gateway downstream mati, atau ISP down), sistem otomatis mengalihkan *default route* ke Wi-Fi adapter.
2. **Otomatis Kembali ke Ethernet (Failback)**:
   - Begitu koneksi internet pada Ethernet pulih (dengan verifikasi debounce berturut-turut untuk mencegah *flapping*), rute otomatis dikembalikan ke Ethernet dengan latensi terendah.
3. **Pencarian & Deteksi Perangkat Berkelanjutan (Dynamic Device & Wi-Fi Discovery)**:
   - Memindai sysfs (`/sys/class/net/*`) untuk mendeteksi adapter Ethernet fisik dan Wi-Fi adapter (termasuk USB Wi-Fi dongle seperti RTL8821AU/RTL8812AU) secara dinamis tanpa perlu restart aplikasi.
   - Deteksi *hotplug*: Mengetahui saat perangkat baru dicolokkan atau dicabut.
4. **Pemeriksaan Kesehatan Internet Multi-Metode (Carrier-Grade Health Checks)**:
   - Menggunakan ICMP Ping (`-I <interface>`) ke multiple target DNS publik terpercaya (`8.8.8.8`, `1.1.1.1`, `9.9.9.9`, `208.67.222.222`).
   - Fallback HTTP 204 Connectivity Check (deteksi captive portal / blokir ICMP).
   - Pengujian berjalan secara paralel (multi-threading) sehingga tidak saling menghambat.
5. **Switching Berbasis Metrik Bersih (Non-Disruptive Route Metric Switching)**:
   - Menggunakan manipulasi Linux Route Metric (`ip route replace default via <gw> dev <iface> metric <X>`).
   - **Keunggulan**: Antarmuka Ethernet **tidak dimatikan** (*link down*). Dengan begitu, daemon tetap bisa melakukan ping/probe di latar belakang untuk mengetahui kapan internet Ethernet pulih kembali!
6. **Auto Reconnect & Multi-Wi-Fi Fallback**:
   - Ketika service berjalan di Wi-Fi lalu koneksi terputus (baik sinyal lepas maupun Wi-Fi masih tersambung tapi tidak ada akses internet), aplikasi otomatis mencoba menyambung ulang ke Wi-Fi terakhir terlebih dahulu, lalu mencoba Wi-Fi lain yang disimpan di `saved_wifi_networks` (SSID & password) maupun profil Wi-Fi lain yang sudah diketahui oleh NetworkManager, sekaligus memverifikasi koneksi internetnya.
7. **Interactive Visual Dashboard (TUI)**:
   - Tampilan visual real-time di terminal yang menampilkan status konektor, IP address, gateway, latensi ms, kekuatan sinyal Wi-Fi, dan log aktivitas failover.
8. **Systemd Service Ready**:
   - Berjalan sebagai layanan latar belakang (*daemon*) yang otomatis aktif saat server dinyalakan (*boot*).

---

## 📋 Struktur Proyek

```
/home/opeteer/net-failover/
├── config.json              # File konfigurasi utama
├── install.sh               # Skrip instalasi otomatis & systemd
├── uninstall.sh             # Skrip uninstalasi bersih
├── net-failover.service     # Unit file systemd
├── main.py                  # Entrypoint CLI aplikasi
├── tests/
│   └── test_failover.py     # Unit test simulasi state machine
└── netfailover/
    ├── __init__.py
    ├── config.py            # Parser konfigurasi
    ├── device_scanner.py    # Scanner hardware (Ethernet & Wi-Fi)
    ├── wifi_scanner.py      # Scanner SSID & auto-reconnect
    ├── health_checker.py    # Multi-target ICMP/HTTP probe
    ├── route_manager.py     # Pengelola kernel routing table & metrik
    ├── failover_service.py  # State machine koordinasi failover & debounce
    └── tui.py               # Terminal Visual Monitor Dashboard
```

---

## 🚀 Panduan Penggunaan Cepat (Quick Start)

### 1. Periksa Status Konektor Saat Ini
Menampilkan ringkasan perangkat yang terdeteksi, gateway, metrik, dan SSID Wi-Fi aktif:
```bash
python3 /home/opeteer/net-failover/main.py status
```

### 2. Jalankan Tes Diagnostik Koneksi
Menguji akses internet secara terpisah pada setiap antarmuka:
```bash
python3 /home/opeteer/net-failover/main.py test
```

### 3. Jalankan Terminal Monitor Visual (TUI Dashboard)
Melihat monitoring real-time live di terminal:
```bash
python3 /home/opeteer/net-failover/main.py monitor
```
*(Tekan `Ctrl+C` untuk keluar dari monitor).*

### 4. Pindai & Kelola Daftar Wi-Fi Tersimpan (SSID & Password)
```bash
# Pindai Wi-Fi terdekat
python3 /home/opeteer/net-failover/main.py scan-wifi

# Simpan SSID & password Wi-Fi cadangan ke config.json
python3 /home/opeteer/net-failover/main.py save-wifi "NamaWiFiCadangan" --password "PasswordRahasia"

# Lihat daftar Wi-Fi tersimpan (config.json & NetworkManager)
python3 /home/opeteer/net-failover/main.py list-wifi

# Hapus SSID dari config.json
python3 /home/opeteer/net-failover/main.py remove-wifi "NamaWiFiCadangan"
```

### 5. Jalankan Service Failover di Latar Belakang

#### Opsi A: Jalankan langsung dengan CLI
```bash
sudo python3 /home/opeteer/net-failover/main.py run
```
*(Atau gunakan flag `--dry-run` jika ingin mencoba simulasi tanpa mengubah rute sistem)*.

#### Opsi B: Pasang sebagai Layanan Systemd (Direkomendasikan untuk Server)
Jalankan skrip instalasi dengan `sudo`:
```bash
cd /home/opeteer/net-failover
sudo ./install.sh
```

Perintah pengelolaan layanan:
```bash
# Menyalakan service
sudo systemctl start net-failover

# Melihat status service
sudo systemctl status net-failover

# Melihat log failover langsung
journalctl -u net-failover -f

# Menghentikan service
sudo systemctl stop net-failover
```

Setelah diinstal, Anda dapat langsung mengetik perintah `net-failover` dari direktori manapun:
```bash
net-failover monitor
net-failover status
net-failover test
```

---

## ⚙️ Konfigurasi (`config.json`)

File `config.json` memungkinkan kustomisasi penuh:

```json
{
  "preferred_ethernet_interface": "",       // Kosongkan untuk auto-detect antarmuka Ethernet
  "preferred_wifi_interface": "",           // Kosongkan untuk auto-detect antarmuka Wi-Fi
  "check_interval_seconds": 3,              // Interval pemeriksaan kesehatan (detik)
  "probe_timeout_seconds": 2,               // Timeout ping/HTTP probe (detik)
  "failover_consecutive_failures": 2,       // Jumlah kegagalan berturut-turut sebelum switch ke Wi-Fi
  "failback_consecutive_successes": 3,      // Jumlah sukses berturut-turut pada Ethernet sebelum kembali ke Ethernet
  "ping_targets": [
    "8.8.8.8",
    "1.1.1.1",
    "9.9.9.9",
    "208.67.222.222"
  ],
  "use_http_probe": true,
  "http_probe_url": "http://connectivitycheck.gstatic.com/generate_204",
  "auto_connect_known_wifi": true,
  "wifi_scan_interval_seconds": 30,         // Interval cek standby Wi-Fi saat Ethernet aktif
  "wifi_reconnect_interval_seconds": 10,    // Interval percobaan reconnect saat semua koneksi down
  "wifi_reconnect_failures": 2,             // Jumlah gagal probe berturut-turut sebelum reconnect/pindah Wi-Fi
  "wifi_reconnect_retries": 1,              // Jumlah coba ulang Wi-Fi aktif sebelum pindah ke Wi-Fi lain
  "wifi_connect_wait_seconds": 5,           // Waktu tunggu DHCP/IP setelah tersambung ke Wi-Fi baru
  "wifi_failed_cooldown_seconds": 60,       // Cooldown SSID gagal sebelum dicoba lagi (di-reset jika semua gagal)
  "saved_wifi_networks": [
    {
      "ssid": "dosen.jarkom",
      "password": ""
    },
    {
      "ssid": "WiFi-Cadangan",
      "password": "password-wifi-cadangan"
    }
  ],
  "metrics": {
    "ethernet_primary": 100,
    "ethernet_standby": 2000,
    "wifi_primary": 50,
    "wifi_standby": 600
  },
  "log_level": "INFO",
  "log_file": "/var/log/net-failover.log"
}
```

---

## 🔄 Bagaimana Cara Kerjanya?

```
                      ┌───────────────────────────────┐
                      │    DETEKSI PERANGKAT FISIK    │
                      │  (Ethernet & Wi-Fi Scanner)   │
                      └──────────────┬────────────────┘
                                     │
                                     ▼
                      ┌───────────────────────────────┐
                      │ PROBE KONEKSI INTERNET NYATA  │
                      │ (ICMP & HTTP-204 per-iface)   │
                      └──────────────┬────────────────┘
                                     │
           ┌─────────────────────────┴─────────────────────────┐
           ▼                                                   ▼
┌──────────────────────┐                           ┌──────────────────────┐
│   ETHERNET ONLINE    │                           │   ETHERNET OFFLINE   │
│  (Metric: 100 [PRI]) │                           │  (2x gagal berturut) │
│  Wi-Fi: 600 [STDBY]  │                           └──────────┬───────────┘
└──────────▲───────────┘                                      │
           │                                                  ▼
           │                                       ┌──────────────────────┐
           │                                       │   FAILOVER KE WIFI   │
           │                                       │  (Metric: 50 [PRI])  │
           │                                       │ Ethernet: 2000[STDBY]│
           │                                       └──────────┬───────────┘
           │                                                  │
           └──────────────────────────────────────────────────┘
                      PULIH KEMBALI (FAILBACK)
                     (3x sukses berturut-turut)
```

1. **Kondisi Normal (Ethernet Aktif)**:
   - Rute default Ethernet memiliki metrik 100.
   - Rute default Wi-Fi memiliki metrik 600.
   - Linux memilih rute dengan metrik terendah (100), sehingga seluruh lalu lintas keluar melalui kabel Ethernet.
   - Daemon secara simultan terus memeriksa Wi-Fi adapter untuk memastikan Wi-Fi siap siaga (*standby*).
2. **Kondisi Gangguan (Ethernet Putus / RTO)**:
   - Jika Ethernet gagal merespons target uji selama 2 kali berturut-turut (`failover_consecutive_failures`), daemon menaikkan metrik Wi-Fi menjadi prioritas tertinggi (metrik 50).
   - Seluruh koneksi server (SSH, web, background job) langsung beralih keluar melalui Wi-Fi adapter.
3. **Kondisi Pemulihan (Ethernet Kembali Normal)**:
   - Daemon yang terus memantau antarmuka Ethernet mendeteksi sinyal pulih.
   - Setelah 3 kali pengujian berturut-turut berhasil (`failback_consecutive_successes`), rute dikembalikan ke Ethernet (metrik 100).
   - Wi-Fi kembali ke status siaga (metrik 600).

---

## 🧪 Pengujian Unit & Simulasi

Aplikasi dilengkapi unit test terotomasi untuk memastikan keandalan mekanisme state machine:
```bash
python3 /home/opeteer/net-failover/tests/test_failover.py
```
Hasil:
```
....
Ran 4 tests in 0.026s
OK
```
Semua skenario (Inisialisasi, Failover, Failback, dan Anti-Flapping Debounce) teruji 100% lulus.
