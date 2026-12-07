#!/usr/bin/env python3
"""Local Cliproom prototype. Python 3 + FFmpeg; no external Python packages."""
import argparse
import array
import concurrent.futures
import json
import math
import mimetypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit
import uuid

ROOT = Path(__file__).resolve().parent
DATA = ROOT / ".local" / "jobs"
PUBLIC = ROOT / "public"
MAX_BYTES = 4 * 1024**3
POOL = concurrent.futures.ThreadPoolExecutor(max_workers=1)
LOCK = threading.Lock()
JOBS = {}
INPUT_OPTIONS = ["-protocol_whitelist", "file,pipe", "-format_whitelist", "mov,matroska,webm,avi"]


def update(job_id, **values):
    with LOCK:
        JOBS[job_id].update(values)
        state = dict(JOBS[job_id])
        temporary = DATA / job_id / "state.tmp"
        temporary.write_text(json.dumps(state, ensure_ascii=False))
        temporary.replace(DATA / job_id / "state.json")


def run(command, timeout=1800):
    result = subprocess.run(command, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stderr.decode(errors="replace")[-1800:])
    return result.stdout


def inspect_video(path):
    data = json.loads(run(["ffprobe", "-v", "error", *INPUT_OPTIONS, "-show_format", "-show_streams", "-of", "json", str(path)], 30))
    video = next((s for s in data["streams"] if s["codec_type"] == "video" and not s.get("disposition", {}).get("attached_pic")), None)
    if not video:
        raise ValueError("В файле нет видеодорожки. Загрузите MP4, MOV, MKV или WebM.")
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    if not math.isfinite(duration) or duration < 3 or duration > 14400:
        raise ValueError("Нужно видео длительностью от 3 секунд до 4 часов.")
    return duration, any(s["codec_type"] == "audio" for s in data["streams"])


def audio_levels(path, duration):
    """One RMS value per second; bounded memory even for a four-hour stream."""
    command = ["ffmpeg", "-v", "error", *INPUT_OPTIONS, "-i", str(path), "-vn", "-ac", "1", "-ar", "4000", "-f", "f32le", "pipe:1"]
    levels = []
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        while True:
            block = process.stdout.read(16000)
            if not block:
                break
            values = array.array("f")
            values.frombytes(block[:len(block) // 4 * 4])
            levels.append(math.sqrt(sum(x * x for x in values) / max(1, len(values))))
        if process.wait(timeout=60):
            raise RuntimeError("Не удалось прочитать аудиодорожку.")
    return levels


def select_moments(levels, duration, length, count):
    length = min(float(length), duration)
    count = min(count, max(1, int(duration // length)))
    if not levels or max(levels) < 0.0001:
        starts = [round(i * (duration - length) / max(1, count - 1), 2) for i in range(count)]
        return [(start, length) for start in starts], "even"
    # Put a loud peak one third into the clip, leaving context before the reaction.
    candidates = sorted(range(len(levels)), key=lambda i: levels[i], reverse=True)
    chosen = []
    for peak in candidates:
        start = round(max(0, min(duration - length, peak - length / 3)), 2)
        if all(start + length <= other or start >= other + length for other in chosen):
            chosen.append(start)
        if len(chosen) >= count:
            break
    # Complete uncovered intervals if peak windows left awkward gaps.
    for start in range(0, max(1, int(duration - length) + 1)):
        if len(chosen) >= count:
            break
        if all(start + length <= other or start >= other + length for other in chosen):
            chosen.append(float(start))
    return [(start, length) for start in sorted(chosen)], "audio"


def process_job(job_id, source, length, count, aspect):
    try:
        update(job_id, status="analyzing", progress=8, message="Читаем видео и аудиодорожку")
        duration, has_audio = inspect_video(source)
        update(job_id, duration=duration, progress=14, message="Ищем пики громкости" if has_audio else "Размечаем видео без звука")
        levels = audio_levels(source, duration) if has_audio else []
        moments, method = select_moments(levels, duration, length, count)
        update(job_id, status="rendering", progress=25, method=method, total=len(moments), message="Собираем клипы")
        for index, (start, clip_length) in enumerate(moments):
            filename = f"clip-{index + 1:02d}.mp4"
            output = DATA / job_id / filename
            if aspect == "portrait":
                filters = "[0:v:0]split=2[bg][fg];[bg]scale=180:320:force_original_aspect_ratio=increase,crop=180:320,boxblur=5:1,scale=720:1280[back];[fg]scale=720:1280:force_original_aspect_ratio=decrease[front];[back][front]overlay=(W-w)/2:(H-h)/2,setsar=1,fps=30[v]"
            else:
                filters = "[0:v:0]scale=1280:720:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30[v]"
            command = ["ffmpeg", "-nostdin", "-v", "error", "-y", *INPUT_OPTIONS, "-ss", str(start), "-i", str(source), "-t", str(clip_length), "-filter_complex", filters, "-map", "[v]", "-map", "0:a:0?", "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(output)]
            update(job_id, message=f"Рендерим клип {index + 1} из {len(moments)}")
            run(command)
            with LOCK:
                clips = list(JOBS[job_id]["clips"])
            clips.append({"name": f"Момент {index + 1:02d}", "start": start, "duration": clip_length, "url": f"/api/jobs/{job_id}/clips/{filename}", "bytes": output.stat().st_size})
            update(job_id, clips=clips, progress=25 + round(74 * (index + 1) / len(moments)))
        update(job_id, status="done", progress=100, message="Клипы готовы")
    except Exception as error:
        print(f"Job {job_id}: {error}", flush=True)
        message = str(error) if isinstance(error, ValueError) else "Обработка не завершилась. Попробуйте другое видео или меньше клипов."
        update(job_id, status="error", message=message)
    finally:
        # Keep only output clips, never retain a multi-GB original after processing.
        source.unlink(missing_ok=True)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def parse_request(self):
        if not super().parse_request():
            return False
        host = self.headers.get("Host", "").lower()
        port = self.server.server_address[1]
        if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            self.close_connection = True
            self.json(403, {"error": "Откройте сайт через localhost или 127.0.0.1"})
            return False
        return True

    def log_message(self, fmt, *args):
        print(f"{self.address_string()} {fmt % args}", flush=True)

    def json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/health":
            return self.json(200, {"ok": True, "engine": "ffmpeg", "mode": "local"})
        if path == "/api/jobs":
            with LOCK:
                jobs = sorted((dict(job) for job in JOBS.values()), key=lambda job: job["created"], reverse=True)
            return self.json(200, {"jobs": jobs})
        match = re.fullmatch(r"/api/jobs/([a-f0-9]{32})", path)
        if match:
            with LOCK:
                state = dict(JOBS[match[1]]) if match[1] in JOBS else None
            return self.json(200, state) if state else self.json(404, {"error": "Проект не найден"})
        clip = re.fullmatch(r"/api/jobs/([a-f0-9]{32})/clips/(clip-\d{2}\.mp4)", path)
        if clip:
            return self.file(DATA / clip[1] / clip[2])
        pages = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css", "/favicon.svg": "favicon.svg"}
        if path in pages:
            return self.file(PUBLIC / pages[path])
        self.json(404, {"error": "Страница не найдена"})

    def file(self, path):
        if not path.is_file():
            return self.json(404, {"error": "Файл не найден"})
        size = path.stat().st_size
        start, end = 0, size - 1
        range_header = self.headers.get("Range")
        if range_header:
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
            if not match or not any(match.groups()):
                return self.json(416, {"error": "Неверный диапазон"})
            if match[1]:
                start = int(match[1])
                end = min(size - 1, int(match[2])) if match[2] else size - 1
            else:
                start = max(0, size - int(match[2]))
            if start > end or start >= size:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
        self.send_response(206 if range_header else 200)
        self.send_header("Content-Type", mimetypes.guess_type(str(path))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("X-Content-Type-Options", "nosniff")
        if range_header:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.end_headers()
        with path.open("rb") as source:
            source.seek(start)
            remaining = end - start + 1
            try:
                while remaining:
                    block = source.read(min(1024 * 1024, remaining))
                    if not block:
                        break
                    self.wfile.write(block)
                    remaining -= len(block)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def do_POST(self):
        parsed = urlsplit(self.path)
        if parsed.path != "/api/jobs":
            return self.json(404, {"error": "Страница не найдена"})
        origin = self.headers.get("Origin")
        if origin and origin != f"http://{self.headers.get('Host')}":
            self.close_connection = True
            return self.json(403, {"error": "Загрузка разрешена только с этого сайта"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            options = parse_qs(parsed.query)
            length = int(options.get("duration", ["30"])[0])
            count = int(options.get("count", ["3"])[0])
            aspect = options.get("format", ["portrait"])[0]
            if length not in (15, 30, 60) or count not in (1, 3, 5, 10) or aspect not in ("portrait", "landscape"):
                raise ValueError("Проверьте настройки клипов")
            if size <= 0 or size > MAX_BYTES:
                raise ValueError("Размер видео должен быть от 1 байта до 4 ГБ")
        except (ValueError, TypeError) as error:
            self.close_connection = True
            return self.json(400, {"error": str(error)})
        with LOCK:
            active = sum(job["status"] not in ("done", "error") for job in JOBS.values())
            if active >= 3:
                self.close_connection = True
                return self.json(429, {"error": "Уже обрабатываем 3 видео. Дождитесь готовности одного из них."})
            job_id = uuid.uuid4().hex
            JOBS[job_id] = {"id": job_id, "status": "uploading", "progress": 0, "clips": [], "name": unquote(self.headers.get("X-File-Name", "Видео"))[:200], "created": time.time(), "format": aspect, "message": "Принимаем видео"}
        directory = DATA / job_id
        directory.mkdir(parents=True)
        source = directory / "source.video"
        try:
            update(job_id)
            if shutil.disk_usage(DATA).free < size * 1.2 + 100 * 1024**2:
                raise ValueError("Недостаточно места на диске для обработки видео.")
            self.connection.settimeout(120)
            with source.open("wb") as output:
                remaining = size
                while remaining:
                    block = self.rfile.read(min(1024 * 1024, remaining))
                    if not block:
                        raise ValueError("Загрузка прервалась. Выберите файл ещё раз.")
                    output.write(block)
                    remaining -= len(block)
            update(job_id, status="queued", message="Видео в очереди")
            POOL.submit(process_job, job_id, source, length, count, aspect)
            self.json(202, {"id": job_id})
        except (OSError, ValueError) as error:
            source.unlink(missing_ok=True)
            message = str(error) if isinstance(error, ValueError) else "Загрузка прервалась. Выберите файл ещё раз."
            update(job_id, status="error", message=message)
            self.close_connection = True
            self.json(400, {"error": message})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8787)
    args = parser.parse_args()
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            raise SystemExit(f"Установите {tool}: brew install ffmpeg")
    DATA.mkdir(parents=True, exist_ok=True)
    for state_file in DATA.glob("*/state.json"):
        try:
            state = json.loads(state_file.read_text())
            if state["status"] not in ("done", "error"):
                state.update(status="error", message="Сервер был перезапущен. Загрузите видео повторно.")
                (state_file.parent / "source.video").unlink(missing_ok=True)
                state_file.write_text(json.dumps(state, ensure_ascii=False))
            JOBS[state["id"]] = state
        except (ValueError, KeyError):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    print(f"Cliproom → http://127.0.0.1:{args.port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()


if __name__ == "__main__":
    main()
