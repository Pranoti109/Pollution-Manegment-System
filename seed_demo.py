"""Optional: fill the database with demo complaints (Nagpur area) so the
dashboard and map look alive. Run once:  python seed_demo.py
"""
import random
import secrets

from PIL import Image, ImageDraw

import app as portal

DEMO = [
    ("air", "Thick black smoke from a factory chimney every evening, hard to breathe.", "MIDC Hingna Road", 21.0975, 78.9990, "resolved"),
    ("waste_burning", "Garbage heap set on fire near the vegetable market, toxic fumes.", "Sitabuldi Market", 21.1458, 79.0882, "inspection"),
    ("water", "Untreated sewage flowing into Nag river, foul smell and dead fish.", "Nag River, Mominpura", 21.1590, 79.0970, "action_taken"),
    ("industrial", "Chemical-smelling discharge released into drain behind a plant.", "Butibori Industrial Area", 20.9280, 78.9710, "under_review"),
    ("construction", "No water spraying or covering at a construction site, dust everywhere.", "Wardha Road, Khamla", 21.1160, 79.0680, "submitted"),
    ("noise", "Loud DJ speakers running past 11 pm in a residential lane.", "Dharampeth", 21.1380, 79.0650, "resolved"),
    ("air", "Stone crusher dust covering houses and crops.", "Kamptee Road", 21.2000, 79.1900, "inspection"),
    ("waste_burning", "Plastic waste burnt every morning behind the school.", "Manish Nagar", 21.0900, 79.0500, "submitted"),
    ("water", "Oil slick floating on Futala lake.", "Futala Lake", 21.1580, 79.0430, "under_review"),
    ("other", "Strong sewage odour from an open drain near the bus stop.", "Sadar", 21.1630, 79.0800, "rejected"),
]

REMARKS = {
    "under_review": "Complaint verified and assigned for inspection.",
    "inspection": "Inspection team visited the site and collected samples.",
    "action_taken": "Notice issued to the responsible party; follow-up scheduled.",
    "resolved": "Violation stopped and site re-inspected. Case closed.",
    "rejected": "Could not be verified on site; no violation found.",
}
FLOW = ["submitted", "under_review", "inspection", "action_taken", "resolved"]


def fake_photo(label):
    img = Image.new("RGB", (800, 520), (random.randint(70, 150),) * 3)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 360, 800, 520], fill=(60, 70, 60))
    d.text((24, 24), f"DEMO PHOTO - {label}", fill=(255, 255, 255))
    name = f"{secrets.token_hex(10)}.jpg"
    img.save(f"{portal.UPLOAD_DIR}/{name}", "JPEG", quality=80)
    return name


def main():
    with portal.app.app_context():
        db = portal.get_db()
        if db.execute("SELECT COUNT(*) FROM complaints").fetchone()[0]:
            print("Complaints already exist - skipping demo seed.")
            return
        officers = {r["department"]: r for r in db.execute("SELECT * FROM users WHERE role='officer'")}
        for cat, desc, addr, lat, lng, status in DEMO:
            meta = portal.CATEGORIES[cat]
            ts = portal.now()
            ticket = portal.new_ticket(db)
            officer = officers.get(meta["dept"])
            assigned = officer["id"] if officer and status != "submitted" else None
            cur = db.execute(
                "INSERT INTO complaints (ticket, category, description, address, city, lat, lng, photo, "
                "status, priority, department, assigned_to, created_at, updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ticket, cat, desc, addr, "Nagpur", lat, lng, fake_photo(cat), status,
                 meta["priority"], meta["dept"], assigned, ts, ts))
            db.execute("INSERT INTO updates (complaint_id,status,remark,by_name,created_at) VALUES (?,?,?,?,?)",
                       (cur.lastrowid, "submitted",
                        f"Complaint received and routed to {portal.DEPARTMENTS[meta['dept']]}.", "System", ts))
            steps = FLOW[1:FLOW.index(status) + 1] if status in FLOW else [status]
            for s in steps:
                db.execute("INSERT INTO updates (complaint_id,status,remark,by_name,created_at) VALUES (?,?,?,?,?)",
                           (cur.lastrowid, s, REMARKS[s], officer["full_name"] if officer else "Officer", ts))
        db.commit()
        print(f"Seeded {len(DEMO)} demo complaints.")


if __name__ == "__main__":
    main()
