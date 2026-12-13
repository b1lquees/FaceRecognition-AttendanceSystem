# Face Recognition Attendance System

[![Tests](https://github.com/b1lquees/FaceRecognition-AttendanceSystem/actions/workflows/tests.yml/badge.svg)](https://github.com/b1lquees/FaceRecognition-AttendanceSystem/actions/workflows/tests.yml)
![Python](https://img.shields.io/badge/python-3.12+-blue)
![License](https://img.shields.io/badge/license-MIT-green)

A web application that takes attendance by face. Students check in on their own phones by
scanning a rotating class code and passing a face check, or at a shared camera by the door.
Administrators enrol people from the browser, run classes, and export the register as CSV.

Built with Flask, ArcFace (InsightFace models on ONNX Runtime), OpenCV and SQLite.
704 automated tests run on every push, on Ubuntu and Windows, alongside `ruff` and a Docker
build.

**Live demo:** https://b1lquees-attendance.hf.space (hosted free on Hugging Face Spaces; demo data resets when the Space restarts, and it may take a minute to wake up).

![The camera page](docs/screenshots/camera.png)

## Contents

Course sections: [Problem](#problem) · [AI techniques](#ai-techniques) ·
[Data and licences](#data-and-licences) · [Evaluation against baselines](#evaluation-against-baselines) ·
[Analysis](#analysis) · [Contributions](#contributions) · [Acknowledgements](#acknowledgements-and-licence)

- [Features](#features)
- [How it works](#how-it-works)
- [Quick start](#quick-start)
- [Usage](#usage)
- [Anti-spoofing](#anti-spoofing)
- [Security](#security)
- [Privacy](#privacy)
- [Configuration](#configuration)
- [Deployment](#deployment)
- [Development](#development)
- [Known limitations](#known-limitations)
- [Roadmap](#roadmap)
- [Contributions](#contributions)
- [Acknowledgements and licence](#acknowledgements-and-licence)

Detailed documentation lives in [`docs/`](docs/):

| Page | Contents |
| --- | --- |
| [Recognition](docs/recognition.md) | Matching threshold, the LFW benchmark, check-in rules, performance |
| [Security](docs/security.md) | Threat model, check-in modes, what a check-in proves, sessions, rate limits, audit trail |
| [Liveness calibration](docs/liveness-calibration.md) | Anti-spoofing results and how to calibrate a camera |
| [Deployment](docs/deployment.md) | Certificates, the health check, running the container by hand |
| [Backup and restore](docs/backup-restore.md) | Consistent snapshots of a live database |

## Problem

Taking attendance by roll call uses class time, and paper sign-in sheets are easy to cheat
("sign me in too"). A QR code alone can be forwarded to someone at home, and face
recognition alone accepts a photo of the student.

**For whom:** teachers who want attendance taken in seconds, and students who check in on
their own phones. **Goal:** record attendance automatically and make cheating hard: the
right person (face), in the room during the class (a code that changes every 30 seconds),
and a live face rather than a photo (anti-spoofing).

## AI techniques

| Technique | Used for | Why this choice |
| --- | --- | --- |
| **Deep face embeddings (CNN, ArcFace)** | Recognising who is in front of the camera: each face becomes a 512-number vector, and faces match when the cosine distance is at most 0.65 | ArcFace's angular-margin training keeps one person's vectors close and different people's far apart, which held up on low-quality classroom images where dlib did not (see the evaluation) |
| **Face detection and alignment (SCRFD)** | Finding the face and 5 landmarks, and aligning it to 112×112 before encoding | ArcFace expects aligned faces; SCRFD finds small and dim faces that dlib's HOG detector missed |
| **Binary classification by transfer learning (MobileNetV2)** | Anti-spoofing: real face vs photo or screen | Only about 19,000 labelled images were available; fine-tuning a network pretrained on ImageNet learns well from that, and MobileNetV2 is small enough for a laptop CPU |
| **Large language model (Gemini), text to SQL** | **Ask**: a teacher's question in plain English becomes one read-only database query | Teachers should not need SQL; the generated query is checked and runs locally, and only the question and table layout are sent to Gemini |

The full check-in pipeline is under [How it works](#how-it-works).

## Data and licences

| Data | Source | Size | Used for | Licence |
| --- | --- | --- | --- | --- |
| **LCC-FASD** | Timoshenko et al., [arXiv:1812.00408](https://arxiv.org/abs/1812.00408); Kaggle copy `aleksandrpikul222/lcc-fasd` | 18,827 face images: 1,942 real, 16,885 spoof (official train/test lists) | Training and testing the anti-spoofing model | Apache 2.0 as listed on Kaggle; research dataset |
| **LFW** (deep-funnelled) | Huang et al., UMass Amherst, [vis-www.cs.umass.edu/lfw](https://vis-www.cs.umass.edu/lfw/) | 13,233 images of 5,749 people; 6,000 official test pairs | Comparing dlib and ArcFace (1:1), and the 1:N measurement | No explicit licence; published for research, images collected from the web |
| **Our webcam frames** | Recorded by the team, with consent | 40 frames (development laptop) and 160 frames (second laptop), real and phone-screen | Calibrating the anti-spoofing threshold on real cameras | Not published |

**Preprocessing:** faces are detected and aligned to 112×112 for ArcFace. For
anti-spoofing, the face crop is enlarged 1.5× and letterboxed to 128×128. "Classroom"
test images are shrunk, darkened, given sensor noise and saved as low-quality JPEG. The
anti-spoofing data is about 9 spoofs per real face, so training uses a class-weighted loss.
Its validation set is split by person, so nobody appears in both training and validation.
No dataset images, and no faces of real students, are in this repository.

## Evaluation against baselines

**Face recognition: dlib (baseline) vs ArcFace.** LFW, 6,000 pairs, 10-fold
cross-validated ([`scripts/benchmark_lfw.py`](scripts/benchmark_lfw.py)):

| Metric | dlib (baseline) | ArcFace (ours) |
| --- | --- | --- |
| Accuracy, clean photos | 98.72% | **99.85%** |
| Accuracy, classroom-quality photos | 94.47% | **99.37%** |
| Genuine matches accepted when only 0.1% of strangers may pass, classroom quality | 54.6% | **98.9%** |

**Anti-spoofing: pretrained facenox model (baseline) vs our model.** 3,000 LCC-FASD test
images, prepared exactly as the app prepares a face, threshold 0. APCER is fakes let in,
BPCER is real faces refused, ACER is their average:

| Model | APCER | BPCER | ACER |
| --- | --- | --- | --- |
| facenox (baseline) | 48.0% | 7.3% | 27.6% |
| **Ours, version 1 (shipped)** | **11.7%** | **3.3%** | **7.5%** |
| Ours, version 2 (validation split by person) | 12.2% | 1.3% | 6.8% |

**Searching everyone enrolled (1:N)**, at the 0.65 threshold
([`scripts/benchmark_1n.py`](scripts/benchmark_1n.py)): with 40 or 100 LFW people
enrolled, **none of about 1,500 strangers was accepted** and nobody got the wrong name, on clean
and classroom-quality photos. With 300 people, 0.13% (clean) and 0.27% (classroom) of
strangers were accepted.

**On real webcams:** on the second laptop, the calibrated threshold (−5.35) refused 0 of 80
real frames and accepted 0 of 80 phone-screen frames; live in the app, the phone screen was
refused 8 times out of 8. **System:** 39 students checking in at the same moment were all
done in 9.3 seconds on an 8-core laptop.

## Analysis

**What worked**
- ArcFace removed the gap on low-quality images: at strict settings dlib accepted only
  54.6% of genuine matches, ArcFace 98.9%.
- Our anti-spoofing model let in a quarter as many fakes as the pretrained one (ACER
  27.6% to 7.5%).
- The rotating code, the 15-second window and 1:1 matching stop the common ways of cheating
  without slowing honest students.

**What failed, and what we learned**
- **Domain shift:** version 2 of the anti-spoofing model was better on the dataset (test
  ACER 5.4% vs 7.15%) but worse on our webcam, where its real and fake scores overlapped. A
  better dataset score did not mean better on the camera we use, so version 1 ships.
- **Thresholds do not transfer:** the best threshold on the dataset (+1) refused every real
  face from our webcam, and the threshold from one laptop (−3) would have refused real faces
  on another. Each camera has to be calibrated.
- **Positioning matters more than expected:** how a person sits moved the anti-spoofing
  score by about 3 points, more than any threshold choice.
- Our first validation split put frames of the same person in training and validation, so
  validation looked near-perfect (ACER 0.49%) while the test set gave 7.15%. Splitting by
  person fixed the measurement.

**Limitations:** see [Known limitations](#known-limitations). In short: a video call can
relay the class code, anti-spoofing needs calibrating per camera and has not been tested
against printed photos or video replays, recognition is CPU-bound, the ArcFace weights are
for non-commercial use only, and the **Ask** answers have not been measured for accuracy.

**Possible improvements:** retrain anti-spoofing with webcam images and the app's exact
resizing (the notebook is ready); try AdaFace, which is designed for low-quality faces;
require two matching frames and a clear margin over the next-closest person in kiosk mode;
measure **Ask** on a set of questions with known answers.

## Features

**Attendance**
- **Phone check-in for classes.** The classroom screen shows a QR code that changes every
  30 seconds. Students scan it, then pass a face check against their own account within
  15 seconds.
- **Door camera (kiosk) mode.** One shared camera recognises anyone enrolled.
- **Check-in and check-out**, one record per person per day or per class, with duration.
- **Registers:** today's view, a searchable archive, and CSV export with each match's
  face distance.

**Recognition**
- **ArcFace** face recognition: 99.85% on the LFW benchmark, against 98.72% for dlib, and
  99.37% against 94.47% on photos degraded to classroom quality. Searching 100 enrolled
  people, no stranger was accepted.
- **Anti-spoofing** with our own model, trained on the LCC-FASD dataset, to refuse photos
  and screens. Off until calibrated for the camera in use.
- **Optional head-turn check** for phone check-in, which a printed or on-screen photo
  cannot pass.
- **Generative AI for teachers:** plain-English questions about attendance, turned into
  database queries by Gemini and checked before they run.
- **Enrolment from the browser**, with checks for photo quality, near-duplicate sets and
  lookalikes of people already enrolled.

**Administration and security**
- Account approval, roles (`viewer` and `admin`), and disabling accounts with immediate effect.
- CSRF protection, a strict Content Security Policy, rate limits and an audit trail.
- One-command HTTPS for phones through a Cloudflare tunnel (`start.bat`), or Docker with
  Caddy for TLS.

<table>
<tr>
<td><a href="docs/screenshots/attendance-today.png"><img src="docs/screenshots/attendance-today.png" alt="Today's register"></a><br><sub>Today's register</sub></td>
<td><a href="docs/screenshots/enrolment.png"><img src="docs/screenshots/enrolment.png" alt="Enrolment"></a><br><sub>Enrolment</sub></td>
<td><a href="docs/screenshots/admin-users.png"><img src="docs/screenshots/admin-users.png" alt="Accounts"></a><br><sub>Accounts</sub></td>
</tr>
</table>

<sub>Screenshot data is invented: no real attendance is shown.</sub>

## How it works

```mermaid
flowchart TD
    C[Browser camera] -->|JPEG frame| D[POST /recognize]
    D --> L{Anti-spoofing:<br/>real face?}
    L -->|no| S[Refused as a spoof]
    L -->|yes| E[ArcFace:<br/>detect, align, encode]
    B[(Enrolled faces<br/>512-d encodings)] --> E
    E --> F{Closest match<br/>within 0.65?}
    F -->|yes| G[Check in or out]
    F -->|no| H[Unknown]
    G --> I[(SQLite register)]
```

Each face is detected with five landmarks, aligned to a standard position, and turned into a
512-number ArcFace vector. A face matches an enrolled person when the cosine distance
between their vectors is at most `0.65`, the loosest threshold at which none of LFW's 3,000
different-person pairs was accepted. During a class, the student must first scan the
current class code, and their face is compared only with their own account (1:1).

Details, the benchmark and performance figures: [docs/recognition.md](docs/recognition.md).

## Quick start

Requires **Python 3.12+**.

```bash
git clone https://github.com/b1lquees/FaceRecognition-AttendanceSystem.git
cd FaceRecognition-AttendanceSystem
python -m venv venv
venv\Scripts\activate            # Windows; on macOS/Linux: source venv/bin/activate

pip install -r requirements.txt
pip install --no-deps face-recognition==1.3.0
pip install -e . --no-deps
```

`face-recognition` is installed without dependencies because `dlib-bin` in
`requirements.txt` already provides a prebuilt `dlib`; the last line installs the project
itself so the scripts can import it. On Linux, OpenCV also needs
`sudo apt-get install -y libgl1 libglib2.0-0`.

Download the face models (about 290 MB, once), create the database, and add accounts.
Passwords are prompted for, never passed as arguments:

```bash
python scripts/download_arcface.py
python scripts/init_db.py
python scripts/create_user.py alice --role admin
python scripts/create_user.py station          # the door camera: a viewer, never an admin
```

Run the development server and open <http://127.0.0.1:5000/login>:

```bash
python wsgi.py
```

For phones, which need HTTPS, use [`start.bat`](#for-a-class-demo-windows-laptop) instead.

## Usage

### Enrolling people

Go to **Enrol** (`/admin/enrol`) and upload 3 or more photos per person, at different
angles and in different light. The person is recognisable immediately. Enrolment refuses
faces too small to learn from and warns about blurry, dark or turned photos, near-identical
sets, and faces that look like someone already enrolled.

To set up a whole class at once (accounts, photos and links), use
[`scripts/setup_class.py`](scripts/setup_class.py) with a CSV of names and usernames and a
folder of photos per student.

### Running a class

1. Run in personal mode (`KIOSK_MODE=0`), and link each student's account to their enrolled
   face under **Accounts**.
2. The teacher opens **Classes**, enters a course name and length, and starts the class.
   The page that opens goes on the classroom screen.
3. Students open **Check in** on their phone, scan the QR code (or type the 6 digits), and
   look at the front camera. The record is saved under that class.

In kiosk mode the door camera needs no code; check-ins during a class are saved under it.
The rules behind the code and the time limits are in
[docs/recognition.md](docs/recognition.md#class-check-in-rules).

### Accounts

People request an account at `/signup`; it stays pending until an administrator approves it
under **Accounts**. Administrators can also link accounts to enrolled faces and disable or
re-enable accounts. Disabling, a role change or a password change takes effect on the
account's next request, on every device. `scripts/disable_user.py` does the same from the
command line.

### Pages

| Route | Access | Purpose |
| --- | --- | --- |
| `/login`, `/logout`, `/signup` | public | Sign in, sign out, request an account |
| `/checkin` | any user | Phone check-in: scan the class code, then a face check |
| `/camera` | any user | Door camera page |
| `/attendance/today`, `/attendance/all` | any user | Today's register and the searchable archive |
| `/account/password` | any user | Change your own password |
| `/attendance/export` | admin | CSV download |
| `/attendance/ask` | admin | Ask the register a question in plain English |
| `/classes/` | admin | Start a class and open its classroom screen |
| `/admin/enrol` | admin | Add or remove a person |
| `/admin/users` | admin | Approve, link, disable and enable accounts |
| `/healthz` | public | Health check for the container runtime |

## Anti-spoofing

Recognition alone cannot tell a person from a photo of them. A liveness model runs
**before** recognition and refuses photos and screens, so a spoof is never identified at all.

The model is our own: MobileNetV2 pretrained on ImageNet, fine-tuned on the LCC-FASD
dataset in [`notebooks/antispoof_training.ipynb`](notebooks/antispoof_training.ipynb). On
3,000 of LCC-FASD's test images, prepared exactly as the app prepares a face, at threshold 0:

| Model | Spoofs let in (APCER) | Real faces refused (BPCER) | ACER |
| --- | --- | --- | --- |
| facenox (pretrained, replaced) | 48.0% | 7.3% | 27.6% |
| **Ours** | **11.7%** | **3.3%** | **7.5%** |

**It is off by default** (`LIVENESS_ENABLED=0`), because the right threshold depends on the
camera and the lighting. On the development webcam, our model separated real faces from a
phone screen with a clear gap; a retrained version that scored better on the dataset did
worse on that webcam, so the first version ships. Calibrate your camera with
`scripts/calibrate_liveness.py` before switching it on. Full results and the procedure:
[docs/liveness-calibration.md](docs/liveness-calibration.md).

**Active liveness** (`ACTIVE_LIVENESS=1`, off by default) adds a second check to phone
check-in during a class: within the 15 seconds, the student's face must be seen both facing
the camera and turned to one side. A printed photo or a photo on a screen cannot do that,
because turning a flat picture moves the eyes and nose together; a video of the student
turning their head still could.

## Security

A summary; the threat model and reasoning are in [docs/security.md](docs/security.md).

- **Accounts:** sign-ups are pending until approved; roles cannot be chosen at sign-up;
  promotion to admin is a command-line action. Every request re-checks the account, so a
  disabled account, a role change or a password change applies at once.
- **Check-in modes:** kiosk mode marks anyone recognised; personal mode refuses a face that
  does not belong to the signed-in account. During a class, a phone must also scan the
  current class code, each scan works once, and the class secret is never on the projector.
- **Web security:** signed session cookies (HTTPS-only in production), CSRF tokens on every
  `POST`, a Content Security Policy with per-request nonces, and size limits on uploads and
  images.
- **Rate limits:** logins, password changes, sign-ups, class codes and camera frames.
- **Audit trail:** sign-ins, approvals, account changes, enrolment, removal and refused
  spoofs, each with who and from where. Passwords, tokens and face data are never logged;
  logged values cannot forge extra log lines.
- **Safe defaults:** the app runs with production settings unless
  `APP_ENV=development` is set, and an existing database is upgraded automatically at start.

> **Deployment advice:** sign the door camera in as a `viewer`, never an admin, and set
> `TRUSTED_PROXY_HOPS` to the number of proxies you actually run.

## Privacy

Face photos and encodings are biometric data.

- **Consent first:** enrol only people who have agreed, and tell them what is kept.
- **Nothing in git:** photos, encodings and the database are gitignored and stay on the
  machine running the app.
- **What is kept:** each person's photos and 512-number encodings; for each check-in the
  name, times, class and match distance; for accounts a password hash, never the password.
- **Removing someone:** **Enrol → Remove** deletes their photos and face data immediately.
  Their past attendance stays as history; `scripts/reset_attendance.py NAME` deletes that too.
- **Ask the register** sends Gemini only the question and the table layout, never names or
  records; the query it writes runs on this machine, read-only, and cannot see passwords or
  class secrets. Gemini's free tier may use prompts to improve Google's models, so teachers
  should not type personal details into a question.
- **Backups contain biometric data too:** see [docs/backup-restore.md](docs/backup-restore.md).

## Configuration

Set as environment variables.

| Variable | Default | Description |
| --- | --- | --- |
| `FLASK_SECRET_KEY` | generated in development | Signs session cookies. **Required in production.** |
| `APP_ENV` | production | `development` turns on the debugger and allows a generated key. `python wsgi.py` sets it for itself. |
| `KIOSK_MODE` | `1` | `1` for a shared door camera, `0` for personal phone check-in. |
| `LIVENESS_ENABLED` | `0` | Anti-spoofing. Calibrate before turning on. |
| `LIVENESS_THRESHOLD` | `0.0` | Score above which a face counts as real. Higher is stricter. |
| `ACTIVE_LIVENESS` | `0` | Phone check-in also needs a head turn to one side, which a photo cannot do. |
| `GEMINI_API_KEY` | unset | Turns on **Ask** (plain-English questions). Free key from [Google AI Studio](https://aistudio.google.com/apikey). |
| `GEMINI_MODEL` | latest Flash, with fallbacks | The Gemini model **Ask** uses; unset, a busy model falls back to another Flash model. |
| `CHECKIN_NETWORKS` | unset | Comma-separated networks allowed to check in, e.g. the campus Wi-Fi `10.0.0.0/8`. |
| `TRUSTED_PROXY_HOPS` | `0` (`1` under compose) | Number of reverse proxies in front. Never set it higher than the real number. |
| `ARCFACE_THREADS` | all cores (`2` in `start.bat`) | CPU threads per face check. |
| `TIMEZONE` | the machine's | IANA name, e.g. `America/Toronto`. |
| `LOG_LEVEL`, `LOG_FILE` | `INFO`, unset | Logging level, and an optional rotating log file. |
| `ATTENDANCE_DB`, `KNOWN_FACES_DIR`, `ENCODINGS_FILE` | beside the source | Where the database, photos and encodings are stored. |

Generate a production key with
`python -c "import secrets; print(secrets.token_hex(32))"`.

## Deployment

### For a class demo (Windows laptop)

Phone cameras only work on `https://` pages. `start.bat` gives the laptop a temporary
HTTPS address through a free
[Cloudflare quick tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/do-more-with-tunnels/trycloudflare/).

Install `cloudflared` once with `winget install --id Cloudflare.cloudflared`, then run:

```bat
start.bat          :: phone check-in
start.bat kiosk    :: door camera
```

It updates the database, downloads the models if needed, opens the tunnel, prints the
`https://` address with a QR code for phones, and opens the Classes page. The app runs with
production settings on waitress, listening only on `127.0.0.1`. **Ctrl+C** stops the app and
the tunnel. The address changes on every run, so stop it after the demo.

### With Docker Compose (recommended for a server)

[`docker-compose.yml`](docker-compose.yml) runs the app behind
[Caddy](https://caddyserver.com/), which provides TLS; only Caddy is exposed.

```bash
cp .env.example .env        # then put a generated FLASK_SECRET_KEY in it
docker compose up -d
docker compose run --rm app python scripts/init_db.py
docker compose run --rm app python scripts/create_user.py alice --role admin
docker compose run --rm app python scripts/create_user.py station
```

Choose a certificate in the [`Caddyfile`](Caddyfile): Caddy's own CA for a LAN, or Let's
Encrypt for a public hostname. Certificates, the health check and running without compose
are covered in [docs/deployment.md](docs/deployment.md).

**Backups:** use SQLite's backup API, not a file copy, because the database runs in WAL
mode. See [docs/backup-restore.md](docs/backup-restore.md).

## Development

```bash
pip install -r requirements-dev.txt
pytest -q          # 704 tests, each on a throwaway database
ruff check .
```

The app is built by an application factory (`create_app()`), so tests create isolated apps
with their own configuration and database.

```
attendance/
    __init__.py         create_app(): the application factory
    arcface.py          face detection, alignment and encoding
    recognition.py      matching and the encoding cache
    liveness.py         anti-spoofing
    enrolment.py        enrolment and photo checks
    auth_db.py          accounts, approval, disabling
    sessions_db.py      classes and class codes
    attendance_db.py    the register
    db.py               schema and migrations
    security.py, ratelimit.py, audit.py, decorators.py
    routes/             one module per area of the site
    templates/, static/
scripts/                command-line tools (below)
tests/                  pytest suite
notebooks/              anti-spoofing training notebook
docs/                   detailed documentation
```

| Script | Purpose |
| --- | --- |
| `init_db.py` | Create or upgrade the database |
| `create_user.py`, `reset_password.py`, `disable_user.py` | Manage accounts |
| `download_arcface.py` | Download the face models |
| `setup_class.py` | Create a whole class from a CSV and photo folders |
| `build_encodings.py` | Rebuild face encodings from `known_faces/` |
| `demo.py` | The class demo over HTTPS (run by `start.bat`) |
| `load_test.py` | Time a whole class checking in at once |
| `calibrate_liveness.py` | Measure anti-spoofing on a camera and choose a threshold |
| `collect_faces.py` | Save face crops for anti-spoofing training |
| `benchmark_lfw.py` | Compare dlib and ArcFace on LFW |
| `benchmark_1n.py` | Measure the threshold when searching everyone enrolled |
| `recognise_live.py`, `webcam_test.py` | Desktop recognition window and camera test |
| `peek_db.py`, `reset_attendance.py` | Inspect or delete attendance records |

## Known limitations

- **Anti-spoofing is off until calibrated.** Until then, a photo held up to the camera can
  check that person in. Each camera needs its own threshold.
- **Phone check-in proves the student can see the classroom screen, not that they are in
  the room.** A classmate could show the code over a video call. Campus-only networks
  (`CHECKIN_NETWORKS`), the teacher comparing the register with the room, or kiosk mode
  reduce this; closing it fully would need presence hardware such as a Bluetooth beacon.
  Outside a class, phone check-in proves who, not where.
- **Recognition runs in the request thread.** 39 simultaneous check-ins took 9.3 s on
  8 cores; a slower machine or a much larger group would need more cores, a job queue or a
  GPU.
- **SQLite** suits a single classroom-sized deployment, not multiple sites.
- **Accuracy depends on enrolment photos.** The checks at enrolment help but cannot
  guarantee good photos.
- **1:N search grows riskier with more people enrolled.** Measured on LFW, no stranger was
  accepted with up to 100 people enrolled; with 300, a few in a thousand frames were
  ([docs/recognition.md](docs/recognition.md#searching-everyone-enrolled-1n)).

## Roadmap

Done:

- [x] Application factory, browser enrolment, Docker image, CI with a Docker build
- [x] ArcFace in place of dlib, validated on LFW (1:1) and on galleries of 40 to 300 people (1:N)
- [x] Class check-in with rotating codes, one-use scans and 1:1 matching
- [x] One-command HTTPS for phones; load-tested with a full class
- [x] Our own anti-spoofing model, compared against a pretrained one and tested on the webcam
- [x] Optional head-turn check (active liveness) for phone check-in
- [x] Plain-English questions about the register, answered with Gemini
- [x] Account disabling, automatic database upgrades, photo-quality checks

Next:

- [ ] Turn anti-spoofing on after live calibration on the classroom webcam
- [ ] Retrain anti-spoofing with the app's exact resizing and webcam images (notebook ready)
- [ ] A face photo in the repository, used with consent, so CI runs the real-face tests
- [ ] Ask for two matching frames in a row, and a clear margin over the next-closest person,
      before kiosk mode names someone

## Contributions

| | Contributions |
| --- | --- |
| **Bilquees** ([b1lquees](https://github.com/b1lquees)) | <ul><li>Flask application, database, accounts and admin pages</li><li>Switch from dlib to ArcFace, with the LFW (1:1) and 1:N benchmarks</li><li>Class check-in: rotating QR codes, one-use scans, 1:1 face matching</li><li>Enrolment with photo-quality and lookalike checks</li><li>HTTPS demo with <code>start.bat</code>, Docker deployment and load testing</li><li>Security: CSRF, rate limits, audit trail, account disabling, review fixes</li><li>Integrating and testing the anti-spoofing model in the app; optional head-turn check</li></ul> |
| **Hajrah** ([HajrahEjaz](https://github.com/HajrahEjaz)) | <ul><li>Anti-spoofing model: chose the LCC-FASD dataset and fine-tuned MobileNetV2 in Google Colab</li><li>Evaluated it (APCER, BPCER, ACER) against the pretrained facenox model it replaced</li><li>Retrained a second version with validation split by person, and compared both</li><li>Exported the model to ONNX for the app and documented the results</li></ul> |

## Acknowledgements and licence

All external code, models and datasets are listed below. Our own work is the application in
`attendance/`, the scripts in `scripts/`, the tests, the training notebook, and the
experiments and results reported above.

**AI assistance:** parts of the code, tests and documentation were written with the help of
Claude (Anthropic), an AI coding assistant. The team chose the approach, ran every
experiment and checked the results reported here. The **Ask** feature calls Google's Gemini
at run time.

### Models

- **Face detection and recognition:** [InsightFace](https://github.com/deepinsight/insightface)
  `buffalo_l` (SCRFD detector, ArcFace ResNet-50 recogniser). The weights are for
  non-commercial research use only and are downloaded, not included. The pre- and
  post-processing in `attendance/arcface.py` follows InsightFace's MIT-licensed code.
- **Anti-spoofing:** our own model, fine-tuned from torchvision's ImageNet
  [MobileNetV2](https://pytorch.org/vision/stable/models/mobilenetv2.html) (BSD-3-Clause).
  The pretrained model it replaced,
  [facenox/face-antispoof-onnx](https://github.com/facenox/face-antispoof-onnx) (Apache 2.0),
  is kept for comparison with its licence in `LICENSE-antispoof.txt`.
- **Earlier recognition and the benchmark baseline:** [dlib](http://dlib.net/) via
  [`face_recognition`](https://github.com/ageitgey/face_recognition).

### Datasets

Used for training and evaluation only; none of their images are in this repository.

- **LCC-FASD** (Large Crowdcollected Facial Anti-Spoofing Dataset), Timoshenko et al.,
  [arXiv:1812.00408](https://arxiv.org/abs/1812.00408): training and testing the
  anti-spoofing model.
- **LFW** (Labeled Faces in the Wild), Huang, Ramesh, Berg and Learned-Miller, University of
  Massachusetts Amherst, 2007, [deep-funnelled version](https://vis-www.cs.umass.edu/lfw/):
  the dlib and ArcFace comparison and the 1:N measurement.

### Libraries and tools

- [Flask](https://flask.palletsprojects.com/), [OpenCV](https://opencv.org/),
  [NumPy](https://numpy.org/), [ONNX Runtime](https://onnxruntime.ai/) and
  [Pillow](https://python-pillow.org/) in the app; [PyTorch](https://pytorch.org/) and
  [Google Colab](https://colab.research.google.com/) for training.
- Class codes: [PyOTP](https://github.com/pyauth/pyotp). QR codes:
  [qrcode](https://github.com/lincolnloop/python-qrcode), and
  [jsQR](https://github.com/cozmo/jsQR) in the browser (Apache 2.0, licence in
  `attendance/static/vendor/`).
- Serving: [waitress](https://github.com/Pylons/waitress) and
  [gunicorn](https://gunicorn.org/); [Caddy](https://caddyserver.com/) for TLS;
  [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/)
  for the HTTPS demo.
- Plain-English questions: Google's [Gemini API](https://ai.google.dev/).
- Testing and CI: [pytest](https://pytest.org/), [ruff](https://docs.astral.sh/ruff/),
  GitHub Actions.

### Licence

The code is released under the MIT licence: see [LICENSE](LICENSE). The licence does not
cover the third-party model weights or datasets above, or any face images, encodings or
attendance data, none of which are in this repository.
