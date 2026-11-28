import base64
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

import volcengine_seedance_web as app


class MemoryConnection:
    """Exercise BaseHTTPRequestHandler's wire parser without opening a network socket."""
    def __init__(self, request):
        self.request = io.BytesIO(request)
        self.response = bytearray()

    def makefile(self, *args):
        return self.request

    def sendall(self, data):
        self.response.extend(data)


class SecurityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / "outputs"
        self.root.mkdir()
        self.start_patch(patch.dict(os.environ, {"ARK_API_KEY": "offline-fixture"}, clear=True))
        self.start_patch(patch.multiple(app, OUTPUT_ROOT=self.root, LOG_DIR=self.root / "_logs",
            CONFIG_PATH=self.root.parent / "settings.json", HOST="127.0.0.1",
            WEB_AUTH_PASSWORD="", WEB_AUTH_USERNAME="operator", WEB_AUTH_ALLOW_ANY_USERNAME=False,
            SEEDANCE_ALLOW_BROWSER_API_KEY="", ACCESS_TEAM="", ACCESS_AUDIENCE="",
            TSUN_USAGE_ENDPOINT="", TASKS={}))
        self.start_patch(patch.object(app.Handler, "log_message"))
        self.media = self.start_patch(patch.object(app, "urlopen", side_effect=AssertionError("Unexpected network call")))
        self.upstream = self.start_patch(patch.object(app.ARK_HTTP, "open", side_effect=AssertionError("Unexpected network call")))

    def start_patch(self, context):
        value = context.start()
        self.addCleanup(context.stop)
        return value

    def request(self, method, path, data=None, headers=None, peer="127.0.0.1"):
        body = json.dumps(data).encode() if data is not None else b""
        hdrs = {"Host": "localhost", "Content-Length": str(len(body)), "Content-Type": "application/json"}
        hdrs.update(headers or {})
        lines = [f"{method} {path} HTTP/1.0", *(f"{k}: {v}" for k, v in hdrs.items()), "", ""]
        wire = MemoryConnection("\r\n".join(lines).encode() + body)
        app.Handler(wire, (peer, 12000), SimpleNamespace())
        header, payload = bytes(wire.response).split(b"\r\n\r\n", 1)
        self.status = int(header.split()[1])
        return payload

    def test_server_owned_destination_and_redirect(self):
        self.request("POST", "/api/check-connection", {"baseUrl": "https://example.invalid/api/v3"})
        self.assertEqual(self.status, 400)
        self.upstream.assert_not_called()
        with self.assertRaises(ValueError):
            app.http_json("GET", "https://example.invalid/", "stub")
        self.assertEqual(app.normalize_base_url(app.DEFAULT_BASE_URL.removesuffix("/api/v3")), app.DEFAULT_BASE_URL)
        opener = app.build_opener(app.RejectCredentialRedirect())
        guard = next(handler for handler in opener.handlers if isinstance(handler, app.RejectCredentialRedirect))
        for status in (301, 302, 303, 307, 308):
            with self.subTest(status=status), self.assertRaises(app.HTTPError):
                guard.redirect_request(app.Request(app.DEFAULT_BASE_URL), None, status, "", {}, "https://example.invalid")
        self.upstream.assert_not_called()

    def test_origin_auth_and_basic(self):
        self.request("GET", "/", peer="192.0.2.1", headers={"X-Forwarded-Email":"someone@example.invalid"})
        self.assertEqual(self.status, 401)
        self.request("GET", "/", headers={"Host":"example.invalid"})
        self.assertEqual(self.status, 401)
        self.request("POST", "/api/tasks", {}, headers={"Origin":"https://example.invalid"})
        self.assertEqual(self.status, 403)
        self.request("GET", "/")
        self.assertEqual(self.status, 200)
        with patch.multiple(app, HOST="0.0.0.0", WEB_AUTH_PASSWORD="unit-only"):
            self.request("GET", "/", headers={"Cf-Access-Authenticated-User-Email":"someone@example.invalid"})
            self.assertEqual(self.status, 401)
            auth = base64.b64encode(b"operator:unit-only").decode()
            self.request("GET", "/", headers={"Authorization": "Basic " + auth})
            self.assertEqual(self.status, 200)
        self.upstream.assert_not_called()

    def test_retired_basic_password_stops_startup_and_rejects_requests(self):
        retired = "previous-public-test-fixture"
        digest = hashlib.sha256(retired.encode()).hexdigest()
        header = {"Authorization": "Basic " + base64.b64encode(("operator:" + retired).encode()).decode()}
        with patch.multiple(app, RETIRED_BASIC_PASSWORD_SHA256=digest, WEB_AUTH_PASSWORD=retired):
            for host in ("0.0.0.0", "127.0.0.1"):
                with self.subTest(host=host), patch.object(app, "HOST", host), patch.object(app, "ThreadingHTTPServer") as server:
                    with self.assertRaisesRegex(RuntimeError, "retired example"):
                        app.main()
                    server.assert_not_called()
                    self.request("POST", "/api/tasks", {"payload": {"model": "fixture", "content": [1]}}, headers=header)
                    self.assertEqual(self.status, 401)
            with patch.multiple(app, HOST="0.0.0.0", WEB_AUTH_PASSWORD="新的测试口令"):
                self.request("GET", "/", headers=header)
                self.assertEqual(self.status, 401)
                fresh = base64.b64encode("operator:新的测试口令".encode()).decode()
                self.request("GET", "/", headers={"Authorization": "Basic " + fresh})
                self.assertEqual(self.status, 200)
        self.upstream.assert_not_called()

    def test_real_signature_and_claims(self):
        team = "fixture-team"
        issuer = "https://fixture-team.cloudflareaccess.com"
        signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = int(time.time())
        base = dict(iss=issuer, aud="fixture-app", sub="fixture-user", iat=now, exp=now+300)
        keys = Mock()
        keys.get_signing_key_from_jwt.return_value.key = signing.public_key()
        with patch.multiple(app, ACCESS_TEAM=team, ACCESS_AUDIENCE="fixture-app"), patch.object(app, "access_key_client", return_value=keys):
            for updates, key, expected in (({}, signing, 200), ({"aud":"another"}, signing, 401),
                                          ({"exp":now-1}, signing, 401), ({"iss":"wrong"}, signing, 401), ({}, other, 401)):
                with self.subTest(updates=updates, expected=expected):
                    assertion = jwt.encode({**base, **updates}, key, algorithm="RS256", headers={"kid":"fixture"})
                    self.request("GET", "/", headers={"Cf-Access-Jwt-Assertion":assertion})
                    self.assertEqual(self.status, expected)
            self.request("GET", "/", headers={"X-Forwarded-Email": "wrong@example.invalid"})
            self.assertEqual(self.status, 401)

    def test_generate_poll_download_restart_and_file_isolation(self):
        def response(request, timeout):
            self.assertTrue(request.full_url.startswith(app.DEFAULT_BASE_URL + "/"))
            self.assertEqual(request.get_header("Authorization"), "Bearer offline-fixture")
            doc = ({"id":"cgt-fixture", "status":"queued"} if request.get_method()=="POST"
                   else {"id":"cgt-fixture", "status":"succeeded", "video_url":"https://media.example.invalid/fixture.mp4"})
            return io.BytesIO(json.dumps(doc).encode())
        self.upstream.side_effect = response
        self.media.side_effect = lambda *a, **k: io.BytesIO(b"offline-video")
        data = {"payload":{"model":"fixture","content":[{"type":"text","text":"test"}]},
                "_owner":"access:forged","_authUser":"forged"}
        created = json.loads(self.request("POST", "/api/tasks", data))
        self.assertEqual(self.status, 200)
        run = created["runId"]
        self.assertEqual(app.read_run_access(run)["owner"], "workspace")
        self.assertEqual(app.TASKS[run]["auth_user"], "local")
        polled = json.loads(self.request("GET", f"/api/tasks/{run}"))
        self.assertTrue(polled["done"])
        downloaded = json.loads(self.request("POST", f"/api/tasks/{run}/download", {}))
        self.assertEqual(self.request("GET", downloaded["fileUrl"]), b"offline-video")
        app.TASKS.clear()
        self.assertEqual(self.request("GET", downloaded["fileUrl"]), b"offline-video")
        for invalid in (".run-access.json", "run_metadata.json", "create_response.json", "..", "a/b.mp4"):
            with self.subTest(name=invalid):
                self.request("GET", f"/outputs/{run}/{invalid}")
                self.assertEqual(self.status, 404)
        video = Path(downloaded["filePath"])
        video.unlink()
        secret = self.root.parent / "secret"
        secret.write_text("private fixture")
        video.symlink_to(secret)
        self.request("GET", downloaded["fileUrl"])
        self.assertEqual(self.status, 404)
        self.assertEqual(self.upstream.call_count, 2)
        self.assertEqual(self.media.call_count, 1)

    def test_path_boundaries_and_legacy_files(self):
        outside = self.root.parent / "outside"
        self.request("POST", "/api/tasks", {"outputRoot":str(outside),"payload":{"model":"f","content":[1]}})
        self.assertEqual(self.status, 400)
        self.assertFalse(outside.exists())
        self.upstream.assert_not_called()
        directory = self.root / "20261128_010203_123456"
        directory.mkdir()
        (directory / "legacy.mp4").write_bytes(b"old")
        for path in ("/outputs/../settings.json", "/outputs/%2e%2e/settings.json",
                     f"/outputs/{directory.name}/legacy.mp4", "/outputs/_logs/events.jsonl"):
            self.request("GET", path)
            self.assertEqual(self.status, 404)
        (directory / "legacy.mp4").unlink()
        directory.rmdir()
        directory.symlink_to(self.root.parent, target_is_directory=True)
        self.request("GET", f"/outputs/{directory.name}/config.mp4")
        self.assertEqual(self.status, 404)

    def test_access_task_scope_for_queries_lists_and_downloads(self):
        run = "20261128_010203_123456"
        (self.root / run).mkdir()
        app.write_run_access(run, "access:owner", "cgt-owner", "export.mp4")
        (self.root / run / "export.mp4").write_bytes(b"mine")
        with patch.object(app, "ACCESS_TEAM", "fixture"), patch.object(app, "cloudflare_access_identity",
                return_value=("access:other","other@example.invalid")):
            for method, path, body in (("GET",f"/outputs/{run}/export.mp4",None), ("GET",f"/api/tasks/{run}",None),
                    ("POST",f"/api/tasks/{run}/download",{}), ("POST",f"/api/tasks/{run}/cancel",{}),
                    ("POST","/api/query-task",{"taskId":"cgt-owner","_owner":"access:owner"}),
                    ("POST","/api/cancel-task",{"taskId":"cgt-owner"})):
                with self.subTest(path=path):
                    self.request(method,path,body)
                    self.assertEqual(self.status,404)
            recent = json.loads(self.request("POST", "/api/list-tasks", {}))
            self.assertEqual(recent["response"]["items"], [])
            batch = json.loads(self.request("POST", "/api/query-local-tasks", {}))
            self.assertEqual(batch.get("count"), 0, batch)
        self.upstream.assert_not_called()
        self.media.assert_not_called()

    def test_shared_tos_destination(self):
        with patch.dict(os.environ, {"TOS_SECRET_ACCESS_KEY":"fixture","TOS_ACCESS_KEY_ID":"fixture","TOS_BUCKET":"storage"}):
            self.assertEqual(app.tos_config_from_body({})["bucket"], "storage")
            with self.assertRaises(ValueError):
                app.tos_config_from_body({"endpoint":"https://example.invalid"})
