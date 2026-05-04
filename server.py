"""
AudioStudio Backend Server
Jalankan dengan: python server.py
"""

from flask import Flask, request, jsonify, send_file, send_from_directory
from flask_cors import CORS
import yt_dlp
import os
import uuid
import threading
import time
import requests

app = Flask(__name__)
CORS(app)  # Izinkan frontend akses backend

# ── FOLDER UNTUK SIMPAN HASIL AUDIO ──
DOWNLOAD_FOLDER = "downloads"
os.makedirs(DOWNLOAD_FOLDER, exist_ok=True)

# ── SIMPAN STATUS KONVERSI SEMENTARA ──
# Format: { job_id: { status, progress, file_path, error } }
jobs = {}


# ══════════════════════════════════════════
#  ROUTE: Serve index.html (halaman utama)
# ══════════════════════════════════════════
@app.route("/")
def index():
    return send_from_directory(".", "index.html")


# ══════════════════════════════════════════
#  ROUTE: Konversi dari YouTube / SoundCloud
# ══════════════════════════════════════════
@app.route("/api/convert/url", methods=["POST"])
def convert_url():
    data = request.json
    url     = data.get("url", "").strip()
    speed   = float(data.get("speed", 2.3))
    amplify = int(data.get("amplify", -4))
    max_dur = int(data.get("max_duration", 350))

    if not url:
        return jsonify({"error": "URL tidak boleh kosong"}), 400

    # Buat job ID unik
    job_id = str(uuid.uuid4())[:8]
    jobs[job_id] = {
        "status": "downloading",
        "progress": 0,
        "file_path": None,
        "filename": None,
        "error": None,
    }

    # Jalankan proses di background (supaya tidak blocking)
    thread = threading.Thread(
        target=process_url,
        args=(job_id, url, speed, amplify, max_dur)
    )
    thread.start()

    return jsonify({"job_id": job_id, "message": "Konversi dimulai"})


def process_url(job_id, url, speed, amplify, max_dur):
    """Proses download + konversi audio di background."""
    try:
        jobs[job_id]["status"] = "downloading"
        jobs[job_id]["progress"] = 10

        output_name = os.path.join(DOWNLOAD_FOLDER, f"{job_id}")

        # Hitung audio filter untuk ffmpeg
        # speed > 1 = audio lebih cepat, perlu atempo
        # Roblox butuh speed tinggi agar 7 menit muat dalam 350 detik
        atempo = build_atempo(speed)
        volume  = f"volume={amplify}dB"

        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": output_name + ".%(ext)s",
            "postprocessors": [
                {
                    "key": "FFmpegExtractAudio",
                    "preferredcodec": "vorbis",   # OGG Vorbis = format Roblox
                    "preferredquality": "64",
                },
            ],
            "postprocessor_args": [
                "-af", f"{atempo},{volume}",
                "-t", str(max_dur),             # Potong sesuai durasi maks
            ],
            "quiet": True,
        }

        jobs[job_id]["progress"] = 30

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            title = info.get("title", "audio")

        jobs[job_id]["progress"] = 80

        # Cari file hasil
        ogg_file = output_name + ".ogg"
        if not os.path.exists(ogg_file):
            # Kadang ekstensi berbeda
            for f in os.listdir(DOWNLOAD_FOLDER):
                if f.startswith(job_id):
                    ogg_file = os.path.join(DOWNLOAD_FOLDER, f)
                    break

        jobs[job_id]["status"]    = "done"
        jobs[job_id]["progress"]  = 100
        jobs[job_id]["file_path"] = ogg_file
        jobs[job_id]["filename"]  = f"{title}.ogg"

    except Exception as e:
        jobs[job_id]["status"] = "error"
        jobs[job_id]["error"]  = str(e)
        print(f"[ERROR] Job {job_id}: {e}")


def build_atempo(speed):
    """
    ffmpeg atempo hanya bisa antara 0.5–2.0.
    Kalau speed > 2, kita chain: atempo=2.0,atempo=x
    """
    filters = []
    remaining = speed
    while remaining > 2.0:
        filters.append("atempo=2.0")
        remaining /= 2.0
    filters.append(f"atempo={remaining:.4f}")
    return ",".join(filters)


# ══════════════════════════════════════════
#  ROUTE: Cek status job konversi
# ══════════════════════════════════════════
@app.route("/api/job/<job_id>", methods=["GET"])
def check_job(job_id):
    job = jobs.get(job_id)
    if not job:
        return jsonify({"error": "Job tidak ditemukan"}), 404
    return jsonify({
        "status":   job["status"],
        "progress": job["progress"],
        "filename": job["filename"],
        "error":    job["error"],
    })


# ══════════════════════════════════════════
#  ROUTE: Download file hasil konversi
# ══════════════════════════════════════════
@app.route("/api/download/<job_id>", methods=["GET"])
def download_file(job_id):
    job = jobs.get(job_id)
    if not job or job["status"] != "done":
        return jsonify({"error": "File belum siap"}), 404

    file_path = job["file_path"]
    if not os.path.exists(file_path):
        return jsonify({"error": "File tidak ditemukan di server"}), 404

    return send_file(
        file_path,
        as_attachment=True,
        download_name=job["filename"] or "audio.ogg",
        mimetype="audio/ogg"
    )


# ══════════════════════════════════════════
#  ROUTE: Upload file MP3 dari user
# ══════════════════════════════════════════
@app.route("/api/convert/upload", methods=["POST"])
def convert_upload():
    if "file" not in request.files:
        return jsonify({"error": "Tidak ada file yang diupload"}), 400

    f       = request.files["file"]
    speed   = float(request.form.get("speed", 2.3))
    amplify = int(request.form.get("amplify", -4))
    max_dur = int(request.form.get("max_duration", 350))

    if f.filename == "":
        return jsonify({"error": "Nama file kosong"}), 400

    job_id   = str(uuid.uuid4())[:8]
    ext      = os.path.splitext(f.filename)[1]
    in_path  = os.path.join(DOWNLOAD_FOLDER, f"{job_id}_input{ext}")
    out_path = os.path.join(DOWNLOAD_FOLDER, f"{job_id}.ogg")
    f.save(in_path)

    jobs[job_id] = {
        "status": "processing",
        "progress": 10,
        "file_path": None,
        "filename": os.path.splitext(f.filename)[0] + ".ogg",
        "error": None,
    }

    thread = threading.Thread(
        target=process_upload,
        args=(job_id, in_path, out_path, speed, amplify, max_dur)
    )
    thread.start()

    return jsonify({"job_id": job_id, "message": "Konversi dimulai"})


def process_upload(job_id, in_path, out_path, speed, amplify, max_dur):
    """Proses konversi file upload dengan ffmpeg."""
    try:
        import subprocess
        atempo = build_atempo(speed)
        jobs[job_id]["progress"] = 30

        cmd = [
            "ffmpeg", "-y",
            "-i", in_path,
            "-af", f"{atempo},volume={amplify}dB",
            "-t", str(max_dur),
            "-c:a", "libvorbis",
            "-q:a", "3",
            out_path
        ]
        result = subprocess.run(cmd, capture_output=True, text=True)

        jobs[job_id]["progress"] = 90

        if result.returncode != 0:
            raise Exception("ffmpeg error: " + result.stderr[-300:])

        jobs[job_id]["status"]    = "done"
        jobs[job_id]["progress"]  = 100
        jobs[job_id]["file_path"] = out_path

        # Hapus file input setelah selesai
        os.remove(in_path)

    except Exception as e:
        jobs[job_id]["status"] = "error"
        jobs[job_id]["error"]  = str(e)
        print(f"[ERROR] Job {job_id}: {e}")


# ══════════════════════════════════════════
#  ROUTE: Upload ke Roblox via Creator API
# ══════════════════════════════════════════
@app.route("/api/roblox/upload", methods=["POST"])
def roblox_upload():
    data    = request.json
    job_id  = data.get("job_id")
    api_key = data.get("api_key", "").strip()
    user_id = data.get("user_id", "").strip()
    name    = data.get("name", "AudioStudio Audio")
    group_id = data.get("group_id", "").strip()

    if not job_id or not api_key or not user_id:
        return jsonify({"error": "job_id, api_key, dan user_id wajib diisi"}), 400

    job = jobs.get(job_id)
    if not job or job["status"] != "done":
        return jsonify({"error": "File belum siap diupload"}), 400

    file_path = job["file_path"]
    if not os.path.exists(file_path):
        return jsonify({"error": "File tidak ditemukan"}), 404

    try:
        # Roblox Creator API endpoint
        endpoint = "https://apis.roblox.com/assets/v1/assets"

        headers = {
            "x-api-key": api_key,
        }

        # Metadata untuk asset Roblox
        asset_meta = {
            "assetType": "Audio",
            "displayName": name[:50],  # Maks 50 karakter
            "description": "Uploaded via AudioStudio",
            "creationContext": {
                "creator": {
                    "userId": user_id
                } if not group_id else {
                    "groupId": group_id
                }
            }
        }

        with open(file_path, "rb") as audio_file:
            files = {
                "request": (None, str(asset_meta).replace("'", '"'), "application/json"),
                "fileContent": (job["filename"] or "audio.ogg", audio_file, "audio/ogg"),
            }
            response = requests.post(endpoint, headers=headers, files=files, timeout=60)

        if response.status_code in (200, 201):
            result = response.json()
            asset_id = result.get("assetId") or result.get("id") or result.get("operationId", "")
            return jsonify({
                "success": True,
                "asset_id": str(asset_id),
                "roblox_url": f"rbxassetid://{asset_id}"
            })
        else:
            return jsonify({
                "error": f"Roblox API error {response.status_code}: {response.text[:300]}"
            }), 400

    except Exception as e:
        return jsonify({"error": str(e)}), 500


# ══════════════════════════════════════════
#  ROUTE: Cek koneksi / health check
# ══════════════════════════════════════════
@app.route("/api/ping", methods=["GET"])
def ping():
    return jsonify({
        "status": "online",
        "message": "AudioStudio backend berjalan! 🎵",
        "jobs_active": len([j for j in jobs.values() if j["status"] == "processing"])
    })


# ══════════════════════════════════════════
#  JALANKAN SERVER
# ══════════════════════════════════════════
if __name__ == "__main__":
    print("=" * 50)
    print("  🎵 AudioStudio Backend Server")
    print("  Buka browser: http://localhost:5000")
    print("=" * 50)
    app.run(debug=True, host="0.0.0.0", port=5000)
