# Suno Downloader — Web App

**Bahasa Indonesia** · [Русский](README.ru.md)

Aplikasi web lokal untuk mengunduh lagu dari **Suno** dalam format:

| Format | Encoder | Kualitas |
|---|---|---|
| **MP3** | libmp3lame | 320 kbps, ID3v2 + cover + lirik |
| **M4A** | AAC (native ffmpeg) | 256 kbps, faststart + cover + lirik |
| **WAV** | PCM signed 16-bit | lossless (metadata dasar) |

Fitur: unduh tunggal & **batch** (banyak link sekaligus), **unduh semua sebagai .zip**,
**metadata & lirik tertanam** (judul, artist, album, genre/tags, tanggal, cover art, lirik),
pratinjau metadata sebelum unduh, pemutar audio langsung di halaman, dan **riwayat unduhan** (SQLite).

Antarmuka tersedia dalam **Bahasa Indonesia** dan **Русский** (Rusia); ganti bahasa lewat tombol di kanan atas halaman.

---

## Menjalankan

Persyaratan: **Python 3.10+** dan **ffmpeg/ffprobe** di PATH.

```bash
# Ubuntu/Debian: sudo apt install ffmpeg
python3 server.py
```

Lalu buka **http://127.0.0.1:8765** di browser.

Alternatif: double-click file **`suno-downloader.html`** di folder utama — halaman yang sama yang langsung terbuka dari file dan otomatis terhubung ke server lokal di atas (server tetap harus jalan agar bisa mengunduh).

Tidak ada dependensi pip yang perlu diinstall — aplikasi hanya memakai pustaka standar Python
(`http.server`, `sqlite3`, `urllib`) dan memanggil `ffmpeg` sebagai subprocess.

Port & host bisa diubah lewat environment variable:

```bash
PORT=9000 HOST=127.0.0.1 python3 server.py
```

Server secara default hanya bind ke `127.0.0.1` (lokal).

---

## Cara Pakai

1. Di halaman utama, pilih mode **Tanpa Cookie** atau **Dengan Cookie Suno**.
2. Tempel link lagu Suno (satu link per baris untuk batch), contoh:
   `https://suno.com/song/xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx` — UUID-nya saja juga bisa. Link pendek `https://suno.com/s/{code}` juga bisa dan otomatis diubah ke link lagu aslinya.
3. Pratinjau judul/cover/durasi lagu akan muncul otomatis.
4. Pilih format **MP3 / M4A / WAV**, centang opsi metadata & lirik bila diinginkan.
5. Klik **Mulai Unduh**, pantau progresnya, lalu klik **Unduh** (atau **Unduh Semua (.zip)** untuk batch).
6. Hasil tersimpan di folder `downloads/` dan tercatat di **Riwayat Unduhan**.

### Mode Tanpa Cookie (Publik)
Metadata lagu publik (judul, artist, cover, lirik, tags, durasi) bisa diambil tanpa login
dari `GET https://studio-api.prod.suno.com/api/clip/{id}`.

Namun **audio publik tidak bisa diunduh langsung**: untuk request anonim Suno mengembalikan
`audio_url: .../api/forbidden`, file streaming `.m4a` publik terenkripsi, dan URL MP3 CDN lama
kini wajib bertanda tangan (signed CloudFront). Karena itu mode publik akan menampilkan
badge **“Perlu Cookie”** dan job gagal dengan pesan yang jelas — bukan file rusak.

### Mode Dengan Cookie Suno (disarankan)

Cara termudah: klik **Deteksi Otomatis dari Browser** di halaman. Server membaca cookie `__client` dari profil browser di komputer yang sama (Firefox: semua OS; Chrome/Chromium/Brave/Edge: Linux), memvalidasinya ke Suno, dan menyimpannya hanya di memori server — nilai cookie tidak pernah dikirim ke halaman. Halaman web biasa memang tidak bisa membaca cookie `suno.com` langsung (same-origin policy), karena itu deteksi dilakukan server lokal dari file profil browsermu sendiri. Kalau deteksi gagal (mis. keyring browser tidak bisa dibaca), tempel manual:
1. Login di [suno.com](https://suno.com), tekan **F12** → tab **Application** (Chrome) / **Storage** (Firefox).
2. Pilih **Cookies → https://suno.com**, salin **Value** dari cookie bernama `__client`.
   (Bisa juga dari tab Network → Headers → Cookie pada request ke `studio-api.prod.suno.com`.)
3. Tempel ke kolom cookie di aplikasi (cukup nilai `__client`-nya, atau cookie lengkap).

Aplikasi menukar `__client` menjadi JWT sesi Clerk (sama seperti web Suno sendiri),
lalu meminta file ke endpoint unduhan resmi Suno (`/api/download/clip/{id}`) untuk lagu milikmu, atau — untuk lagu publik siapa pun — mengunduh stream Mango Suno dan mendekripsinya (lisensi anon `/api/mango/rights`, cara yang sama seperti pemutar web), lalu mengonversi ke format pilihanmu.

**Keamanan cookie:** cookie hanya dipakai untuk request tersebut dan diteruskan lewat body JSON
ke server lokalmu sendiri. Cookie **tidak pernah disimpan** ke disk/database oleh server.
Opsi “Ingat cookie di browser ini” hanya menyimpannya di `localStorage` browsermu sendiri.
Jangan pernah membagikan cookie `__client` ke orang lain — itu sama dengan akses ke akunmu.

---

## Struktur Proyek

```
sunodownloader/
├── server.py          # HTTP server, routing API, manajemen job unduhan (thread per job)
├── suno.py            # Klien API Suno: metadata publik, tukar cookie→JWT, unduh audio
├── convert.py         # Konversi ffmpeg (mp3/m4a/wav) + probe ffprobe + metadata
├── cookie_detect.py   # Deteksi otomatis cookie __client dari profil browser lokal
├── store.py           # Riwayat unduhan (SQLite)
├── static/
│   └── index.html     # Antarmuka web (satu file, tanpa dependensi eksternal)
├── suno-downloader.html # Salinan standalone dari index.html (bisa dibuka langsung dari file)
├── downloads/         # File hasil unduhan (+ .tmp untuk file sementara)
├── data/
│   └── history.db     # Database riwayat SQLite (otomatis dibuat)
├── README.md          # Dokumentasi (Bahasa Indonesia)
└── README.ru.md       # Dokumentasi (Bahasa Rusia)
```

### API lokal (ringkas)

| Method | Endpoint | Keterangan |
|---|---|---|
| GET | `/api/health` | Status ffmpeg/ffprobe |
| POST | `/api/clipinfo` | `{url, cookie?}` → metadata lagu |
| POST | `/api/detect-cookie` | Deteksi cookie `__client` dari browser lokal & validasi ke Suno |
| GET | `/api/cookie-status` | Status cookie hasil deteksi otomatis |
| POST | `/api/jobs` | Buat 1 job unduhan `{url\|id, format, cookie?, embedMetadata, embedLyrics}` |
| POST | `/api/batch` | Buat banyak job dari teks `{text, format, ...}` (1 link per baris) |
| GET | `/api/jobs` | Daftar job & progresnya |
| GET | `/api/jobs/{id}/lyrics` | Unduh lirik job sebagai `.txt` |
| POST | `/api/zip` | `{job_ids[]}` → buat `.zip` dari job selesai |
| GET | `/files/{nama}` | Stream file hasil (`?download=1` untuk unduh paksa) |
| GET / DELETE | `/api/history` [+ `/{id}`] | Daftar / hapus riwayat |
| POST | `/api/history/clear` | Kosongkan tabel riwayat (file tidak ikut terhapus) |

---

## Catatan & Troubleshooting

- **“Audio publik terenkripsi…”** → lagu publik tidak bisa diunduh tanpa login. Pakai mode Cookie.
- **“Kamu tidak punya izin mengunduh lagu ini di Studio”** → endpoint unduhan resmi Suno memang hanya untuk lagu milikmu sendiri. Untuk lagu publik milik pengguna lain, aplikasi otomatis beralih ke jalur streaming Mango (dekripsi AES lisensi anon) — cara yang sama dengan pemutar web seperti joi.stb.biz.id — lalu mengonversinya. Format WAV langsung dari Suno juga ditolak (403); aplikasi mengambil MP3/stream lalu mengonversi ke WAV.
- **“Cookie tidak valid/kedaluwarsa”** → login lagi di suno.com, salin ulang `__client`.
- **“Lagu tidak ditemukan atau bersifat pribadi”** → cek link-nya, atau lagu memang privat (pakai Cookie pemiliknya).
- **“Lagu masih dalam proses pembuatan…”** → tunggu Suno selesai membuat lagu itu, coba lagi.
- **WAV berukuran besar** itu normal (PCM lossless ±10 MB untuk lagu 3 menit).
- Lirik hanya tertanam untuk MP3/M4A (USLT / ©lyr). WAV tidak mendukung cover/lirik bawaan.

## Legal

Gunakan hanya untuk mengunduh lagu milikmu sendiri atau yang secara sah diizinkan untuk diunduh,
dan patuhi Ketentuan Layanan Suno. Aplikasi ini merupakan proyek tidak resmi yang memakai
endpoint web Suno yang tersedia publik; API dapat berubah sewaktu-waktu oleh Suno.

---

## Deploy via Docker (opsional)

```bash
docker build -t suno-downloader .
docker run -d --name suno-downloader -p 8765:8765 \
  -v suno-downloads:/app/downloads -v suno-data:/app/data \
  suno-downloader
```

Buka `http://localhost:8765`. Catatan: deteksi cookie otomatis dari browser **tidak tersedia di
dalam container** (tidak ada profil browser desktop) — gunakan mode tempel cookie manual.
Jangan expose port ini ke publik tanpa perlindungan tambahan (mis. reverse proxy dengan auth),
karena siapa pun yang bisa mengaksesnya bisa memakai instance ini untuk mengunduh.

---

## Linux: AppImage & .deb

Dari halaman **Releases** (atau artifact build di tab Actions) tersedia untuk Linux x86_64:

- `SunoDownloader-x86_64.AppImage` — portable, tanpa instalasi:
  `chmod +x SunoDownloader-x86_64.AppImage && ./SunoDownloader-x86_64.AppImage`
- `suno-downloader_<versi>_amd64.deb` — paket Debian/Ubuntu:
  `sudo apt install ./suno-downloader_<versi>_amd64.deb`

Keduanya satu file executable (ffmpeg sudah dibundel) dan memasang entri menu
**Suno Downloader**; setelah jalan buka `http://127.0.0.1:8765`. Data tersimpan di
`~/.local/share/sunodownloader/`.

Catatan: pada sebagian sistem Ubuntu/GNOME, AppImage gagal ter-mount karena FUSE
(`fusermount: mount failed`) sehingga double-click tampak tidak terjadi apa-apa.
Jalankan dari terminal dengan `./SunoDownloader-x86_64.AppImage --appimage-extract-and-run`,
atau pasang `libfuse2t64` (`sudo apt install libfuse2t64`). Paket `.deb` tidak butuh FUSE:
pasang dengan `sudo apt install ./suno-downloader_<versi>_amd64.deb` lalu luncurkan dari menu aplikasi.
