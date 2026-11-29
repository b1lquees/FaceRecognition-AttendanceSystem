# How recognition works

The [README](../README.md#how-it-works) has the summary; this page covers the matching
threshold, the benchmark behind it, check-in and check-out rules, and performance.

## From a photo to a name

Each face is found with its 5 landmarks (eyes, nose tip, mouth corners), rotated and scaled
so those land in a standard position, and turned into a **512-dimensional vector** of
length 1 by ArcFace. Two photos of the same person point in nearly the same direction;
different people point far apart. The distance between two faces is 1 minus the cosine
similarity of their vectors, and identification is finding the nearest stored encoding and
checking it is near enough: `TOLERANCE` in
[`attendance/recognition.py`](../attendance/recognition.py), set to `0.65`.

Lower is stricter, and the trade-off is the standard biometric one. A stricter threshold
lowers the **false acceptance rate** (the wrong person matched to a name) and raises the
**false rejection rate** (the right person refused). No threshold removes both.

`0.65` is the loosest cut-off at which none of LFW's 3,000 different-person pairs was
accepted, on clean photos or on photos degraded to look like a phone in a dim room. It sits
on the strict side because the two errors do not cost the same: a false rejection costs a
one-second retry; a false acceptance is a wrong name in the register that nobody would spot.

The register's match column grades the distance as a fraction of the tolerance: at `0.65`,
strong is about 0.43 and below, fair up to about 0.54, borderline above that. Rows recorded
before the switch to ArcFace hold dlib distances (cut-off 0.5), which are not comparable.

## Why ArcFace and not dlib

[`scripts/benchmark_lfw.py`](../scripts/benchmark_lfw.py) runs both on LFW's 6,000 pairs,
10-fold cross-validated, on the photos as they are and with the second photo of each pair
shrunk, darkened, given sensor noise and saved as a low-quality JPEG ("classroom-like"):

| | dlib | ArcFace |
| --- | --- | --- |
| Accuracy, clean | 98.72% | 99.85% |
| Accuracy, classroom-like | 94.47% | 99.37% |
| True accept rate at 0.1% false accepts, classroom-like | 54.6% | 98.9% |

These are 1:1 comparisons (is this pair the same person?). Kiosk mode searches every
enrolled person (1:N), where the chance of a false match grows with the number of people
enrolled; personal check-in compares only with the signed-in student, which is 1:1.

## Checking in and out

The camera page has a **Check in / Check out** switch, and the mode travels with each frame.
One row per person per day (or per class) holds both times:

| Mode | First time | Again |
| --- | --- | --- |
| Check in | records `time_in` | reports *already checked in* |
| Check out | records `time_out` | reports *already checked out* |

Checking out is a choice, not an inference: setting `time_out` on every sighting would
record a five-minute day for someone who walked past the camera after arriving. Checking out
before checking in records nothing. A missing mode falls back to check-in, because an
unwanted arrival is easier to correct than an unwanted departure.

## Class check-in rules

| Rule | Why |
| --- | --- |
| Codes last 30 seconds, with no grace period | A forwarded code expires before it is useful |
| Face check within 15 seconds of the scan | The student has to be at their phone when the code is scanned |
| One scan is one check-in | Recorded on the server, so a replayed scan is refused |
| The face is compared with the signed-in student only (1:1) | Lookalike classmates cannot be confused, and a refusal reveals nobody else |
| 10 code attempts a minute per account | A 6-digit code cannot be guessed before it changes |

The codes are standard TOTP, so a teacher can add the class to an authenticator app and read
the code on their phone if the projector is off. That QR is on a separate, teacher-only
page and never on the projector, because it holds the class's secret.

## Performance

Measured on the development laptop, to size a deployment rather than to claim throughput.

| | Value | Source |
| --- | --- | --- |
| Recognition cost | ~0.25 s per face | ArcFace detection (~0.12 s) plus alignment and encoding (~0.12 s), laptop CPU |
| Frame interval (door camera) | 1.5 s | `INTERVAL_MS` in `camera.html` |
| `/recognize` limit | 60 frames per minute | per account in personal mode |
| A class at once | 39 phones in 9.3 s on 8 cores; typical wait 5.5 s | [`scripts/load_test.py`](../scripts/load_test.py), 2 threads per face check |
| Same, every check using every core | 12.2 s | why `start.bat` sets `ARCFACE_THREADS=2` |
| One student alone | ~0.4 s | code and face, end to end |

Recognition runs in the request thread, so the CPU is the limit. A 2-core machine would be
several times slower and close to the 15-second scan-to-face limit. Run
`python scripts/load_test.py` to measure your own machine.

## Searching everyone enrolled (1:N)

The door camera compares each face with every enrolled person, so more people enrolled
means more chances for a stranger to land near someone.
[`scripts/benchmark_1n.py`](../scripts/benchmark_1n.py) enrols N LFW people (3 photos each),
then shows it other photos of them (should be named) and 1,500 people who are not enrolled
(should be "Unknown"), clean and degraded to classroom quality.

At the app's threshold of 0.65:

| Enrolled | Condition | Named correctly | Wrong name | Stranger accepted |
| --- | --- | --- | --- | --- |
| 40 | clean | 99.2% | 0% | 0% |
| 100 | clean | 99.7% | 0% | 0% |
| 300 | clean | 99.5% | 0.11% | 0.13% |
| 40 | classroom | 91.0% | 0% | 0% |
| 100 | classroom | 93.4% | 0% | 0% |
| 300 | classroom | 94.8% | 0.11% | 0.27% |

For a class-sized gallery (up to 100 people), no stranger was accepted and nobody was given
the wrong name. At 300 people, a few strangers are accepted per thousand frames; a stranger
standing at the door camera for a minute sends about 40 frames, so in that case the risk of
being named at least once is real (an upper estimate of about 10% in classroom conditions,
since frames of one person are not independent). One clean-photo stranger matched at a
distance of 0.19, closer than most genuine matches, which suggests the same person filed
under two names in LFW; that was not checked. A looser threshold (0.70) sharply increases
false accepts at every size, which supports keeping 0.65 or stricter.
