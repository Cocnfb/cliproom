"""Real encoding + API contract checks, using only disposable generated footage."""
import http.client
import json
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest
from urllib.parse import quote
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server


class CliproomTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = tempfile.TemporaryDirectory(prefix="cliproom-test-")
        cls.root = Path(cls.temporary.name)
        server.DATA = cls.root / "jobs"
        server.DATA.mkdir()
        cls.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.port = cls.http.server_address[1]
        cls.thread = threading.Thread(target=cls.http.serve_forever, daemon=True)
        cls.thread.start()
        cls.video = cls.root / "reactions.mp4"
        server.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=15:duration=33", "-f", "lavfi", "-i", "aevalsrc=0.03*sin(2*PI*440*t)*(1+8*between(t\\,7\\,9)+6*between(t\\,23\\,25)):s=8000:d=33", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", str(cls.video)])

    @classmethod
    def tearDownClass(cls):
        cls.http.shutdown()
        cls.http.server_close()
        cls.temporary.cleanup()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        result = response.status, dict(response.getheaders()), response.read()
        connection.close()
        return result

    def submit(self, source, options="duration=15&count=3&format=portrait"):
        status, _, body = self.request("POST", f"/api/jobs?{options}", source.read_bytes(), {"Content-Type": "application/octet-stream", "X-File-Name": quote("Тестовый стрим.mp4")})
        self.assertEqual(status, 202, body)
        job_id = json.loads(body)["id"]
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            status, _, body = self.request("GET", f"/api/jobs/{job_id}")
            job = json.loads(body)
            if job["status"] in ("done", "error"):
                return job
            time.sleep(0.2)
        self.fail("Rendering exceeded 120 seconds")

    def test_01_portrait_encoding_audio_selection_and_download(self):
        job = self.submit(self.video)
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["method"], "audio")
        self.assertEqual(len(job["clips"]), 2)  # 33 seconds cannot supply three distinct 15-second clips.
        self.assertEqual(job["name"], "Тестовый стрим.mp4")
        first = job["clips"][0]
        second = job["clips"][1]
        self.assertLessEqual(first["start"] + first["duration"], second["start"])
        self.assertLessEqual(first["start"], 8)
        self.assertGreaterEqual(first["start"] + first["duration"], 8)
        for clip in job["clips"]:
            path = server.DATA / job["id"] / Path(clip["url"]).name
            probe = json.loads(server.run(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]))
            video = next(stream for stream in probe["streams"] if stream["codec_type"] == "video")
            audio = next(stream for stream in probe["streams"] if stream["codec_type"] == "audio")
            self.assertEqual((video["width"], video["height"], video["codec_name"]), (720, 1280, "h264"))
            self.assertEqual(audio["codec_name"], "aac")
            self.assertAlmostEqual(float(probe["format"]["duration"]), 15, delta=0.2)
            status, headers, body = self.request("GET", clip["url"], headers={"Range": "bytes=0-99"})
            self.assertEqual(status, 206)
            self.assertEqual(len(body), 100)
            self.assertTrue(headers["Content-Range"].startswith("bytes 0-99/"))
            self.assertIn(b"ftyp", body)
            status, _, body = self.request("GET", clip["url"], headers={"Range": "bytes=-30"})
            self.assertEqual((status, len(body)), (206, 30))
            status, _, body = self.request("GET", clip["url"], headers={"Range": "bytes=999999999-"})
            self.assertEqual(status, 416)
        self.assertFalse((server.DATA / job["id"] / "source.video").exists())

    def test_02_silent_short_landscape(self):
        source = self.root / "silent.mp4"
        server.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=15:d=5", "-c:v", "libx264", "-preset", "ultrafast", str(source)])
        job = self.submit(source, "duration=60&count=10&format=landscape")
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(job["method"], "even")
        self.assertEqual(len(job["clips"]), 1)
        path = server.DATA / job["id"] / "clip-01.mp4"
        probe = json.loads(server.run(["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)]))
        self.assertEqual((probe["streams"][0]["width"], probe["streams"][0]["height"]), (1280, 720))
        self.assertAlmostEqual(job["clips"][0]["duration"], 5, delta=0.1)

    def test_03_invalid_media_reports_error_and_removes_original(self):
        source = self.root / "broken.mp4"
        source.write_bytes(b"this is not a video")
        job = self.submit(source)
        self.assertEqual(job["status"], "error")
        self.assertFalse((server.DATA / job["id"] / "source.video").exists())

    def test_04_validation_origin_and_traversal(self):
        status, _, _ = self.request("POST", "/api/jobs?duration=999", b"x")
        self.assertEqual(status, 400)
        status, _, _ = self.request("POST", "/api/jobs", b"x", {"Origin": "https://untrusted.example"})
        self.assertEqual(status, 403)
        status, _, _ = self.request("GET", "/api/jobs/../../server.py")
        self.assertEqual(status, 404)
        status, _, _ = self.request("GET", "/.local/jobs/")
        self.assertEqual(status, 404)
        status, _, _ = self.request("GET", "/api/jobs", headers={"Host": "untrusted.example"})
        self.assertEqual(status, 403)

    def test_07_playlist_is_not_treated_as_uploaded_video(self):
        source = self.root / "playlist.mp4"
        source.write_text("#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:10,\nhttp://127.0.0.1:1/private\n#EXT-X-ENDLIST\n")
        job = self.submit(source)
        self.assertEqual(job["status"], "error")
        self.assertFalse((server.DATA / job["id"] / "source.video").exists())

    def test_05_silent_selection_bounds_and_no_overlap(self):
        moments, method = server.select_moments([0] * 100, 100, 30, 10)
        self.assertEqual(method, "even")
        self.assertEqual(len(moments), 3)
        for index, (start, length) in enumerate(moments):
            self.assertGreaterEqual(start, 0)
            self.assertLessEqual(start + length, 100)
            if index:
                previous, duration = moments[index - 1]
                self.assertLessEqual(previous + duration, start)

    def test_06_health_page_and_project_persistence(self):
        status, _, body = self.request("GET", "/api/health")
        self.assertEqual((status, json.loads(body)["engine"]), (200, "ffmpeg"))
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Cliproom", body)
        self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        status, _, body = self.request("GET", "/api/jobs")
        self.assertEqual(status, 200)
        jobs = json.loads(body)["jobs"]
        self.assertGreaterEqual(len(jobs), 3)
        for job in jobs:
            saved = json.loads((server.DATA / job["id"] / "state.json").read_text())
            self.assertEqual(saved["status"], job["status"])


if __name__ == "__main__":
    unittest.main()
