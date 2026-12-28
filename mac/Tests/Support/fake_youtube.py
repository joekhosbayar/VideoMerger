"""A stand-in for Google's servers, for tests and for trying the app without an account.

Prints its port, then serves until stdin closes. POST /control sets faults, GET /state shows what arrived.
"""
import hashlib
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

S = {"titles": [], "drop_at": None, "expire": 0, "revoked": False, "fail": None, "fail_count": 0, "lose_sessions": False,
     "lose_answer": False, "upload_status": "processed", "scope": None, "no_channel": False, "slow": 0}
sessions, videos, log = {}, [], []


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def reply(self, code, body=None, **headers):
        data = json.dumps(body).encode() if body is not None else b""
        self.send_response(code)
        for key, value in headers.items():
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def problem(self, code, reason):
        self.reply(code, {"error": {"code": code, "message": reason, "errors": [{"reason": reason}]}})

    def body(self):
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def allowed(self):
        if S["expire"] > 0:
            S["expire"] -= 1
            self.problem(401, "authError")
        elif self.headers.get("Authorization") != "Bearer access":
            self.problem(401, "authError")
        else:
            return True

    def do_GET(self):
        url = urlparse(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        if url.path == "/state":
            return self.reply(200, {"videos": videos, "log": log})
        if not self.allowed():
            return
        if url.path.endswith("/channels"):
            item = {"id": "UC1", "snippet": {"title": "Family Videos"},
                    "contentDetails": {"relatedPlaylists": {"uploads": "UU1"}}}
            self.reply(200, {} if S["no_channel"] else {"items": [item]})
        elif url.path.endswith("/playlistItems"):
            everything = [(f"old{i}", t) for i, t in enumerate(S["titles"])] + [(v["id"], v["title"]) for v in videos]
            start = int(query.get("pageToken", 0))
            page = {"items": [{"snippet": {"title": t, "resourceId": {"videoId": i}}} for i, t in everything[start:start + 2]]}
            if start + 2 < len(everything):
                page["nextPageToken"] = str(start + 2)
            self.reply(200, page)
        elif url.path.endswith("/videos"):
            self.reply(200, {"items": [{"status": {"uploadStatus": S["upload_status"]}}]})

    def do_POST(self):
        url, body = urlparse(self.path), self.body()
        if url.path == "/control":
            S.update(json.loads(body))
            return self.reply(200, {})
        if url.path == "/revoke":
            S["revoked"] = True
            return self.reply(200, {})
        if url.path == "/token":
            fields = {k: v[0] for k, v in parse_qs(body.decode()).items()}
            log.append(fields)
            if S["revoked"]:
                return self.reply(400, {"error": "invalid_grant"})
            answer = {"access_token": "access", "expires_in": 3600}
            if fields["grant_type"] == "authorization_code":
                scopes = "https://www.googleapis.com/auth/youtube.upload https://www.googleapis.com/auth/youtube.readonly"
                answer.update(refresh_token="refresh", scope=S["scope"] or scopes)
            return self.reply(200, answer)
        if not self.allowed():
            return
        if S["fail_count"] > 0:
            S["fail_count"] -= 1
            return self.problem(*S["fail"])
        key = str(len(sessions) + 1)
        sessions[key] = {"size": int(self.headers["X-Upload-Content-Length"]), "data": bytearray(), "video": None,
                         "meta": json.loads(body), "query": url.query}
        self.reply(200, Location=f"http://127.0.0.1:{self.server.server_port}/session/{key}")

    def do_PUT(self):
        key = self.path.rsplit("/", 1)[1]
        if S["lose_sessions"]:
            sessions.clear()
            S["lose_sessions"] = False
        session = sessions.get(key)
        content = self.headers["Content-Range"]
        time.sleep(S["slow"])
        length = int(self.headers.get("Content-Length") or 0)
        if session and not content.startswith("bytes */"):
            first = int(content.split()[1].split("-")[0])
            log.append(first)
            assert first == len(session["data"]), (first, len(session["data"]))
            if S["drop_at"] is not None and first + length > S["drop_at"]:
                # Part of this chunk arrives, then the connection dies.
                session["data"] += self.rfile.read(max(0, S["drop_at"] - first) // 262144 * 262144)
                S["drop_at"] = None
                self.close_connection = True
                self.connection.close()
                return
            session["data"] += self.rfile.read(length)
        else:
            self.body()
        if not self.allowed():
            return
        if not session:
            return self.problem(404, "notFound")
        if len(session["data"]) < session["size"]:
            have = len(session["data"])
            return self.reply(308, **({"Range": f"bytes=0-{have - 1}"} if have else {}))
        if not session["video"]:
            meta = session["meta"]
            session["video"] = {"id": f"vid{len(videos) + 1}", "title": meta["snippet"]["title"],
                                "privacy": meta["status"]["privacyStatus"], "query": session["query"],
                                "sha": hashlib.sha256(session["data"]).hexdigest()}
            videos.append(session["video"])
        if S["lose_answer"]:
            S["lose_answer"] = False
            self.close_connection = True
            self.connection.close()
            return
        self.reply(200, {"id": session["video"]["id"], "status": {"privacyStatus": session["video"]["privacy"]}})


server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
print(server.server_port, flush=True)
sys.stdin.read()
