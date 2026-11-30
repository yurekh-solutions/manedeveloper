# -*- coding: utf-8 -*-
"""The one promise that matters: a link already with a buyer never dies.

A fake GitHub stands in for the real one, keeping commits in memory. The
test saves a project with the same kind of link a buyer holds, throws the
database and the photo away exactly as a restart does, boots the app again
and checks that the project — same slug, same photo — came back and that
the link answers 200 once more.
"""
import base64
import json
import os
import re
import shutil
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

SLUG = "vihang-ventura-tower-2-1d6d"
PHOTO = "1-abc123.jpg"


class FakeGitHub:
    """Just enough of the Git Data API to write and read a branch."""

    def __init__(self):
        self.blobs, self.trees, self.commits, self.refs = {}, {}, {}, {}
        self.count = 0
        tree = self._sha("tree")
        self.trees[tree] = {}
        commit = self._sha("commit")
        self.commits[commit] = tree
        self.refs["main"] = commit

    def _sha(self, kind):
        self.count += 1
        return "%s%04d" % (kind, self.count)

    def blob(self, content):
        sha = self._sha("blob")
        self.blobs[sha] = content
        return sha

    def tree(self, base_tree, entries):
        tree = self._sha("tree")
        files = dict(self.trees.get(base_tree, {}))
        for item in entries:
            files[item["path"]] = item["sha"]
        self.trees[tree] = files
        return tree

    def commit(self, tree):
        sha = self._sha("commit")
        self.commits[sha] = tree
        return sha

    def files_at(self, ref):
        return self.trees.get(self.commits.get(self.refs.get(ref, ""), ""), {})

    def content(self, ref, path):
        sha = self.files_at(ref).get(path)
        return None if sha is None else self.blobs[sha]


class Handler(BaseHTTPRequestHandler):
    fake = None

    def log_message(self, *_):
        pass

    def _send(self, code, payload):
        body = b"" if payload is None else json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        size = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(size) or b"{}")

    def do_GET(self):
        f = self.fake
        url = urllib.parse.urlparse(self.path)
        path, query = url.path, urllib.parse.parse_qs(url.query)
        if path == "/repos/desk/mane":
            return self._send(200, {"default_branch": "main"})

        match = re.match(r"^/repos/desk/mane/git/ref/heads/(.+)$", path)
        if match:
            sha = f.refs.get(match.group(1))
            return self._send(200, {"object": {"sha": sha}}) if sha else self._send(404, {})

        match = re.match(r"^/repos/desk/mane/git/commits/(.+)$", path)
        if match:
            tree = f.commits.get(match.group(1))
            return self._send(200, {"tree": {"sha": tree}}) if tree else self._send(404, {})

        match = re.match(r"^/repos/desk/mane/contents/(.+)$", path)
        if match:
            rel = urllib.parse.unquote(match.group(1))
            ref = (query.get("ref") or ["main"])[0]
            files = f.files_at(ref)
            if rel == "photos":
                names = sorted(k[7:] for k in files if k.startswith("photos/"))
                if not names:
                    return self._send(404, {})
                return self._send(200, [{"name": n} for n in names])
            if rel not in files:
                return self._send(404, {})
            return self._send(200, {"content": base64.b64encode(f.blobs[files[rel]]).decode(),
                                    "encoding": "base64"})
        return self._send(404, {"message": "no route " + path})

    def do_POST(self):
        f = self.fake
        path = urllib.parse.urlparse(self.path).path
        body = self._body()
        if path == "/repos/desk/mane/git/blobs":
            return self._send(201, {"sha": f.blob(base64.b64decode(body["content"]))})
        if path == "/repos/desk/mane/git/trees":
            return self._send(201, {"sha": f.tree(body.get("base_tree"), body.get("tree") or [])})
        if path == "/repos/desk/mane/git/commits":
            return self._send(201, {"sha": f.commit(body["tree"])})
        if path == "/repos/desk/mane/git/refs":
            f.refs[body["ref"].split("/")[-1]] = body["sha"]
            return self._send(201, {})
        return self._send(404, {"message": "no route " + path})

    def do_PATCH(self):
        f = self.fake
        path = urllib.parse.urlparse(self.path).path
        match = re.match(r"^/repos/desk/mane/git/refs/heads/(.+)$", path)
        if match:
            f.refs[match.group(1)] = self._body()["sha"]
            return self._send(200, {})
        return self._send(404, {"message": "no route " + path})


def serve():
    Handler.fake = FakeGitHub()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, Handler.fake


def wait_for(path, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if os.path.isfile(path):
            return True
        time.sleep(0.1)
    return False


def main():
    server, fake = serve()
    os.environ["GH_API"] = "http://127.0.0.1:%d" % server.server_address[1]
    os.environ["GH_TOKEN"] = "test-token"
    os.environ["GH_REPO"] = "desk/mane"
    os.environ["GH_BRANCH"] = "desk-data"
    os.environ["GH_POLL"] = "3600"          # the saver thread stays out of this test
    os.environ["GH_MAX_MB"] = "20"

    import mirror
    import app as A

    box = tempfile.mkdtemp(prefix="mane-mirror-")
    A.DB = os.path.join(box, "desk.db")
    A.UPLOAD_DIR = os.path.join(box, "uploads")
    os.makedirs(A.UPLOAD_DIR, exist_ok=True)
    A.BRAND_FILE = os.path.join(box, "brand.json")
    mirror.STATE.update({"ready": False, "last": "", "names": set(), "saved": "", "error": ""})
    A.init_db()
    con = A.sqlite3.connect(A.DB)          # start from an empty desk of our own
    con.execute("DELETE FROM properties")
    con.execute("DELETE FROM enquiries")
    con.commit()
    con.close()

    # 1. the office publishes a project and sends its link to buyers
    with open(os.path.join(A.UPLOAD_DIR, PHOTO), "wb") as fh:
        fh.write(b"\xff\xd8\xff\xe0" + b"x" * 500)
    con = A.sqlite3.connect(A.DB)
    con.execute("""INSERT INTO properties (name, developer, locality, property_type, media,
                   slug, published, created_at) VALUES (?,?,?,?,?,?,1,?)""",
                ("Vihang Ventura Tower 2", "Vihang", "Mira Road (E)", "Residential",
                 json.dumps([{"kind": "photo", "path": "uploads/" + PHOTO}]), SLUG,
                 "2026-11-30T10:00:00"))
    pid = con.execute("SELECT id FROM properties WHERE slug=?", (SLUG,)).fetchone()[0]
    con.execute("""INSERT INTO enquiries (property_id, name, phone, message, created_at,
                   stage, source) VALUES (?,?,?,?,?,?,?)""",
                (pid, "Rahul", "9820012345", "2 BHK?", "2026-11-30T10:05:00", "New", "link"))
    con.commit()
    con.close()

    c = A.app.test_client()
    assert c.get("/l/" + SLUG).status_code == 200, "the link has to work before anything happens"
    print("1. project published, its link answers 200")

    # 2. it is written up into the repository branch
    res = mirror.save_now(A.DB, A.UPLOAD_DIR, A.BRAND_FILE)
    assert res["written"] == 2, res            # desk.json + the one photo
    saved = json.loads(fake.content("desk-data", "desk.json").decode("utf-8"))
    assert [p["slug"] for p in saved["properties"]] == [SLUG]
    assert len(saved["enquiries"]) == 1
    assert fake.content("desk-data", "photos/" + PHOTO), "the photo has to be in the branch"
    print("2. saved to the branch: %d project, 1 enquiry, 1 photo" % len(saved["properties"]))

    # 3. a restart throws the disk away — database and photo are gone
    os.remove(A.DB)
    os.remove(os.path.join(A.UPLOAD_DIR, PHOTO))
    A.init_db()                                # the boot that used to end in "page closed"
    assert wait_for(os.path.join(A.UPLOAD_DIR, PHOTO)), "the photo has to come back too"
    print("3. disk wiped, then the app booted again")

    # 4. same project, same link, same photo, enquiries intact
    con = A.sqlite3.connect(A.DB)
    row = con.execute("SELECT id, name, slug, published FROM properties WHERE slug=?",
                      (SLUG,)).fetchone()
    enq = con.execute("SELECT COUNT(*) FROM enquiries WHERE property_id=?", (pid,)).fetchone()[0]
    con.close()
    assert row is not None, "the project has to come back with its slug"
    assert row[0] == pid and row[1] == "Vihang Ventura Tower 2" and row[3] == 1
    assert enq == 1, "the enquiry record has to come back"
    page = c.get("/l/" + SLUG)
    assert page.status_code == 200, "the link a buyer already has must answer again"
    assert "Vihang Ventura Tower 2" in page.get_data(as_text=True)
    print("4. same slug, same photo, enquiry intact — the old link answers 200 again")

    # 5. booting twice does not duplicate anything
    A.init_db()
    con = A.sqlite3.connect(A.DB)
    assert con.execute("SELECT COUNT(*) FROM properties").fetchone()[0] == 1
    con.close()
    print("5. a second boot does not duplicate the desk")

    # 6. the save is quiet when nothing changed
    assert mirror.save_now(A.DB, A.UPLOAD_DIR, A.BRAND_FILE)["written"] == 0
    print("6. no new commit when nothing changed")

    shutil.rmtree(box, ignore_errors=True)
    mirror.STATE.update({"ready": False, "last": "", "names": set(), "saved": "", "error": ""})
    print("\nMIRROR TESTS PASSED")


if __name__ == "__main__":
    main()
