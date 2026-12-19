# PollutionWatch - Citizen Pollution Complaint Portal

Citizens photograph pollution, add the location and submit. The complaint is
auto-routed to the right department (MPCB / Municipal Corporation / Police).
Officers verify, inspect and act; the citizen tracks every step with a ticket ID.

**Stack:** Python, Flask, SQLite, Pillow, Leaflet (OpenStreetMap). No build step.

## Run locally

```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
flask --app app create-admin      # prompts for the initial admin credentials
python app.py                     # open http://localhost:5000
```

On Windows PowerShell, activate the environment with
`.\venv\Scripts\Activate.ps1`. Users can register from the first page; their
passwords are stored as hashes in the local SQLite database. Admin and officer
accounts are created privately, not through public registration. Create an
officer with `flask --app app create-officer --department MPCB` (or
`MUNICIPAL` / `POLICE`).

No sample complaints or demo accounts are inserted automatically. The Flask
backend stores complaints and accounts in `pollution.db`; `/api/map` is the
public, privacy-safe read API.

Run the tests any time: `python -m unittest discover -s tests -v`

## The flow

```
CITIZEN                         SYSTEM                          OFFICER / ADMIN
-------                         ------                          ---------------
Open /report
Take photo (camera opens
on phone), choose type,
GPS or address, describe
        |
        v
Submit  ------------------>  Validate, shrink photo,
                             make ticket PW26-XXXXXX,
                             set priority + department
                             from complaint type
        |                    (air/water/industrial -> MPCB,
        v                     garbage/construction -> Municipal,
Gets ticket ID                noise -> Police)
        |                              |
        |                              v
        |                    Status: SUBMITTED  ----------->  Officer dashboard shows it
        |                                                      (only their department;
        |                                                       admin sees all)
        |                                                              |
Track on /track  <-----------  Every change is logged   <-------  1. Under review  (verified / assigned)
(sees timeline,                with remark + optional          2. Inspection ongoing
 proof photos)                 proof photo                     3. Action taken  (notice, fine, cleanup)
                                                               4. Resolved   or   Rejected (with reason)
```

Admin can also reassign a complaint to another department/officer, and export
everything as CSV. Officers export only their own department.

### Pages

| URL | Who | What |
|-----|-----|------|
| `/` | everyone | Login choices and registration |
| `/report` | signed-in user | Photo + location + description form |
| `/track?ticket=...` | citizen | Progress bar, timeline, proof photos |
| `/map` | everyone | Public map of complaints (no personal data) |
| `/dashboard` | officer/admin | Filter, search, open a complaint |
| `/complaint/<id>` | officer/admin | Update status, assign (admin), history |
| `/export.csv` | officer/admin | Download complaints |

## Make it match your real department

All workflow settings are at the top of `app.py`:

- `DEPARTMENTS` - the departments and their display names
- `CATEGORIES` - pollution types, which department handles each, default priority
- `STATUSES` - the status steps

Create officers with `flask --app app create-officer --department <department>`.

## Security already included

CSRF tokens on every form, hashed passwords, department-scoped access, image
validation + re-encoding (strips EXIF/location from stored photos), 12 MB upload
cap, simple per-IP rate limit, safe login redirects, and a public map/API that
never exposes names, phone numbers or addresses.

## Before real deployment

1. Set `SECRET_KEY` to a long random value.
2. Serve with gunicorn behind HTTPS: `gunicorn -w 3 -b 0.0.0.0:8000 app:app`
3. Back up `pollution.db` and the `uploads/` folder.
4. Optional next steps: SMS/email on status change, Marathi/Hindi UI toggle,
   duplicate-complaint detection by location, SLA timers/escalation,
   officer password reset, PostgreSQL if traffic grows.

Env vars: `SECRET_KEY`, `DB_PATH`, `UPLOAD_DIR`, `PORT`, `RATE_LIMIT`.
