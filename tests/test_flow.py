"""End-to-end smoke test:  python -m unittest discover -s tests -v"""
import io
import os
import sqlite3
import sys
import tempfile
import unittest

_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(_tmp, "test.db")
os.environ["UPLOAD_DIR"] = os.path.join(_tmp, "uploads")
os.environ["RATE_LIMIT"] = "1000"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

import app as portal  # noqa: E402


def png_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (90, 120, 90)).save(buf, "PNG")
    buf.seek(0)
    return buf


class FlowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        portal.app.config["TESTING"] = True

    def token(self, c):
        c.get("/report")
        with c.session_transaction() as s:
            return s["_csrf"]

    def login(self, user, pwd="officer123"):
        c = portal.app.test_client()
        r = c.post("/login", data={"_csrf": self.token(c), "username": user, "password": pwd})
        self.assertEqual(r.status_code, 302, r.data[:200])
        return c

    def file_complaint(self, category="air", phone="9876543210"):
        c = portal.app.test_client()
        r = c.post("/report", data={
            "_csrf": self.token(c), "category": category,
            "description": "Heavy smoke from the factory every night",
            "address": "MIDC Hingna", "city": "Nagpur", "lat": "21.09", "lng": "78.99",
            "name": "Test Citizen", "phone": phone, "photo": (png_bytes(), "p.png"),
        }, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302, r.data[:300])
        return r.headers["Location"].rsplit("/", 1)[1]

    def test_pages_load(self):
        c = portal.app.test_client()
        for url in ("/", "/report", "/track", "/map", "/login", "/api/map"):
            self.assertEqual(c.get(url).status_code, 200, url)

    def test_csrf_enforced(self):
        c = portal.app.test_client()
        self.assertEqual(c.post("/report", data={"category": "air"}).status_code, 400)

    def test_validation_and_bad_image(self):
        c = portal.app.test_client()
        r = c.post("/report", data={"_csrf": self.token(c), "category": "air", "description": "short"},
                   content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        r = c.post("/report", data={
            "_csrf": self.token(c), "category": "air", "description": "A long enough description",
            "address": "x", "photo": (io.BytesIO(b"not an image"), "x.png")},
            content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertIn(b"not a valid image", r.data)

    def test_full_lifecycle(self):
        ticket = self.file_complaint("air")

        # citizen can track it
        pub = portal.app.test_client()
        r = pub.get(f"/track?ticket={ticket.lower()}")
        self.assertIn(ticket.encode(), r.data)
        self.assertNotIn(b"9876543210", r.data)  # phone never public

        # public map feed is privacy safe
        feed = pub.get("/api/map").get_json()
        self.assertTrue(any(i["ticket"] == ticket for i in feed))
        self.assertNotIn("9876543210", pub.get("/api/map").get_data(as_text=True))

        # routed to MPCB: MPCB officer sees it, Municipal officer does not
        mpcb, muni, admin = self.login("mpcb1"), self.login("muni1"), self.login("admin", "admin123")
        self.assertIn(ticket.encode(), mpcb.get("/dashboard").data)
        self.assertNotIn(ticket.encode(), muni.get("/dashboard").data)
        conn = sqlite3.connect(portal.DB_PATH)
        cid = conn.execute("SELECT id FROM complaints WHERE ticket=?", (ticket,)).fetchone()[0]
        conn.close()
        self.assertEqual(muni.get(f"/complaint/{cid}").status_code, 404)

        # officer updates status with remark + proof photo
        with mpcb.session_transaction() as s:
            tok = s["_csrf"]
        r = mpcb.post(f"/complaint/{cid}/update", data={
            "_csrf": tok, "status": "inspection", "remark": "Site visited, samples taken.",
            "photo": (png_bytes(), "proof.png")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        page = pub.get(f"/track?ticket={ticket}").data
        self.assertIn(b"Inspection ongoing", page)
        self.assertIn(b"samples taken", page)

        # officer cannot use admin-only assign
        self.assertEqual(mpcb.post(f"/complaint/{cid}/assign",
                                   data={"_csrf": tok, "department": "MUNICIPAL"}).status_code, 403)

        # admin reassigns to Municipal; muni officer now sees it
        admin.get("/dashboard")  # render a page so the session gets a fresh CSRF token
        with admin.session_transaction() as s:
            atok = s["_csrf"]
        r = admin.post(f"/complaint/{cid}/assign", data={"_csrf": atok, "department": "MUNICIPAL"})
        self.assertEqual(r.status_code, 302)
        self.assertIn(ticket.encode(), muni.get("/dashboard").data)

        # CSV export (admin sees it)
        csv_data = admin.get("/export.csv")
        self.assertEqual(csv_data.mimetype, "text/csv")
        self.assertIn(ticket, csv_data.get_data(as_text=True))

    def test_auth_required_and_safe_redirect(self):
        c = portal.app.test_client()
        self.assertEqual(c.get("/dashboard").status_code, 302)
        r = c.post("/login?next=//evil.com", data={
            "_csrf": self.token(c), "username": "admin", "password": "admin123"})
        self.assertNotIn("evil.com", r.headers["Location"])
        bad = c.post("/login", data={"_csrf": self.token(c), "username": "admin", "password": "nope"})
        self.assertEqual(bad.status_code, 401)


if __name__ == "__main__":
    unittest.main()
