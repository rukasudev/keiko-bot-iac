"""Cloudflare, Grafana, SSM and Docker, as much of each as the playbooks call, on 127.0.0.1."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ABORT_RULE = {
    "id": "Default Multipart Abort Rule",
    "enabled": True,
    "conditions": {"prefix": ""},
    "abortMultipartUploadsTransition": {"condition": {"type": "Age", "maxAge": 604800}},
}


class FakeApis:
    """What the four services hold, and every request that changed it."""

    def __init__(self):
        self.token = "fake-token"
        self.buckets = {}
        self.records = []
        self.folders = []
        self.dashboards = {}
        self.rules = {}
        self.sources = [
            {"uid": "prom", "type": "prometheus", "name": "Prometheus"},
            {"uid": "logs", "type": "loki", "name": "Loki"},
        ]
        self.parameters = {}
        self.container = None
        self.writes = []
        self.fail_on = None
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length)
                body = json.loads(raw) if raw else {}
                url = urlparse(self.path)
                query = {key: values[0] for key, values in parse_qs(url.query).items()}
                target = self.headers.get("X-Amz-Target")
                authorized = self.headers.get("Authorization") == f"Bearer {fake.token}"
                if target:
                    status, answer = fake.ssm(target.split(".")[1], body)
                elif url.path.startswith(("/cf/", "/grafana/")) and not authorized:
                    status, answer = 403, {
                        "success": False,
                        "errors": [{"code": 10000, "message": "Authentication error"}],
                        "message": "Invalid API key",
                    }
                else:
                    status, answer = fake.route(self.command, url.path, query, body)
                payload = json.dumps(answer).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = do_POST = do_PUT = do_DELETE = answer

            def log_message(self, *_):
                pass

        return Handler

    def route(self, method, path, query, body):
        if method != "GET":
            if self.fail_on and self.fail_on in path:
                return 500, {"success": False, "errors": [{"code": 1, "message": "broken"}]}
            self.writes.append((method, path, body))
        if path.startswith("/cf/accounts/"):
            return self.r2(method, path.split("/r2/buckets", 1)[1].strip("/"), body)
        if path.startswith("/cf/zones"):
            return self.dns(method, path, query, body)
        if path.startswith("/grafana/"):
            return self.grafana(method, path[len("/grafana"):], body)
        return self.docker(path)

    def r2(self, method, path, body):
        name, _, kind = path.partition("/")
        if method == "POST":
            self.buckets[body["name"]] = {"lifecycle": [ABORT_RULE], "lock": []}
        elif name not in self.buckets:
            missing = {"code": 10006, "message": "The specified bucket does not exist."}
            return 404, {"success": False, "errors": [missing], "result": None}
        elif method == "PUT":
            self.buckets[name][kind] = body["rules"]
        rules = self.buckets.get(name, {}).get(kind, [])
        return 200, {"success": True, "errors": [], "result": {"rules": rules}}

    def dns(self, method, path, query, body):
        if path == "/cf/zones":
            zone = [{"id": "zone", "name": query["name"]}]
            return 200, {"success": True, "errors": [], "result": zone}
        if method == "POST":
            self.records.append({**body, "id": str(len(self.writes))})
        if method == "DELETE":
            self.records = [one for one in self.records if one["id"] != path.split("/")[-1]]
        found = [
            one for one in self.records
            if all(one[key] == query[key] for key in ("type", "name", "content") if key in query)
        ]
        return 200, {"success": True, "errors": [], "result": found}

    def grafana(self, method, path, body):
        if path == "/api/health":
            return 200, {"version": "13.0.0"}
        if path == "/api/datasources":
            return 200, self.sources
        if path == "/api/folders":
            if method == "POST":
                self.folders.append({"uid": "folder-1", "id": 1, "title": body["title"]})
                return 200, self.folders[-1]
            return 200, self.folders
        if path == "/api/dashboards/db":
            stored = {**body["dashboard"], "id": 7, "version": 1}
            self.dashboards[stored["uid"]] = {
                "dashboard": stored, "meta": {"folderUid": body["folderUid"]}
            }
            return 200, {"uid": stored["uid"]}
        uid = path.split("/")[-1]
        if path.startswith("/api/dashboards/uid/"):
            held = self.dashboards
        else:
            held = self.rules
            if method in ("POST", "PUT"):
                queries = [
                    {**one, "queryType": "", "model": {**one["model"], "intervalMs": 1000}}
                    for one in body["data"]
                ]
                self.rules[body["uid"]] = {**body, "data": queries, "id": 3, "provenance": ""}
                return (201 if method == "POST" else 200), self.rules[body["uid"]]
        return (200, held[uid]) if uid in held else (404, {"message": "not found"})

    def docker(self, path):
        path = re.sub(r"^/v[\d.]+", "", path)
        if path == "/version":
            return 200, {"ApiVersion": "1.47", "MinAPIVersion": "1.24"}
        if path == "/containers/json":
            listed = [{"Id": "abc", "Names": ["/keiko-bot"]}] if self.container else []
            return 200, listed
        return 200, self.container

    def ssm(self, action, body):
        name = body.get("Name")
        if action == "PutParameter":
            if name in self.parameters and not body.get("Overwrite"):
                return 400, {"__type": "ParameterAlreadyExists", "message": "exists"}
            self.writes.append((action, name, body))
            version = self.parameters.get(name, {}).get("Version", 0) + 1
            self.parameters[name] = {
                "Name": name, "Type": body["Type"], "Value": body["Value"], "Version": version
            }
            return 200, {"Version": version}
        if action == "GetParameter":
            if name not in self.parameters:
                return 400, {"__type": "ParameterNotFound", "message": name}
            return 200, {"Parameter": self.parameters[name]}
        if action == "DescribeParameters":
            wanted = body["ParameterFilters"][0]
            listed = [
                {key: value for key, value in one.items() if key != "Value"}
                for one in self.parameters.values()
                if one["Name"].startswith(wanted["Values"][0])
            ]
            return 200, {"Parameters": listed}
        return 200, {"TagList": []}
