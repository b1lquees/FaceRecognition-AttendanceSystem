"""How safe is the matching threshold when the camera searches everyone enrolled (1:N)?

    python scripts/benchmark_1n.py --lfw PATH/TO/lfw-deepfunneled --out benchmark_results

The LFW benchmark (benchmark_lfw.py) compares pairs of photos (1:1). The door camera does
something harder: it compares each face with every enrolled person and takes the closest,
so the more people are enrolled, the more chances a stranger has to land near somebody.

This enrols N people from LFW with 3 photos each, exactly as the app would, then shows it:
  genuine probes  - other photos of the enrolled people (should be named correctly)
  impostor probes - one photo each of people who are NOT enrolled (should be "Unknown")
Probes are tested clean and degraded to look like a phone at the back of a dim room.

For each threshold it reports:
  correct    - genuine probes given the right name
  wrong name - genuine probes given somebody else's name
  stranger   - impostor probes given anybody's name (false accept)
and the chance a stranger is accepted at least once in a minute of a door camera
(40 frames), which is what matters for kiosk mode.

Uses the app's own ArcFace code (attendance/arcface.py), so the models must be downloaded.
"""

import argparse
import json
import random
import sys
import zlib
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from attendance import arcface  # noqa: E402

ENROL_PHOTOS = 3
MAX_GENUINE_PER_PERSON = 5
THRESHOLDS = [0.50, 0.55, 0.60, 0.65, 0.70]
FRAMES_PER_MINUTE = 40  # the door camera posts a frame every 1.5 s


def degrade(bgr, seed):
    """Small, dark, noisy and heavily compressed, like benchmark_lfw.py's classroom set."""
    rng = np.random.default_rng(seed)
    small = cv2.resize(bgr, None, fx=0.4, fy=0.4, interpolation=cv2.INTER_AREA)
    dark = small.astype(np.float32) * 0.5 + rng.normal(0, 6, small.shape)
    ok, jpeg = cv2.imencode(".jpg", np.clip(dark, 0, 255).astype(np.uint8),
                            [cv2.IMWRITE_JPEG_QUALITY, 50])
    return cv2.imdecode(jpeg, cv2.IMREAD_COLOR)


def embed(bgr):
    """The face nearest the middle of an LFW photo, as the app encodes it; None if none."""
    rgb = np.ascontiguousarray(bgr[:, :, ::-1])
    faces = arcface.detect(rgb)
    if not faces:
        return None
    h, w = rgb.shape[:2]
    centre = np.array([w / 2, h / 2])
    _, landmarks = min(faces, key=lambda f: np.linalg.norm(f[1].mean(axis=0) - centre))
    return arcface.encode(rgb, landmarks)


def main():
    parser = argparse.ArgumentParser(description="Measure the threshold for 1:N search.")
    parser.add_argument("--lfw", required=True, type=Path, help="folder of LFW person folders")
    parser.add_argument("--sizes", default="40,100,300", help="numbers of people enrolled")
    parser.add_argument("--impostors", type=int, default=1500)
    parser.add_argument("--out", type=Path, default=Path("benchmark_results"))
    args = parser.parse_args()
    sizes = [int(n) for n in args.sizes.split(",")]

    people = {p.name: sorted(p.glob("*.jpg")) for p in args.lfw.iterdir() if p.is_dir()}
    random.seed(0)
    candidates = sorted(n for n, photos in people.items() if len(photos) >= ENROL_PHOTOS + 1)
    random.shuffle(candidates)
    enrolled_all = candidates[:max(sizes)]
    strangers = sorted(set(people) - set(enrolled_all))
    random.shuffle(strangers)
    strangers = strangers[:args.impostors]
    print(f"{len(candidates)} LFW people have {ENROL_PHOTOS + 1}+ photos; "
          f"enrolling up to {max(sizes)}, testing {len(strangers)} strangers")

    cache = {}

    def get(path, degraded):
        key = (str(path), degraded)
        if key not in cache:
            bgr = cv2.imread(str(path))
            if degraded:
                bgr = degrade(bgr, seed=zlib.crc32(path.name.encode()))
            cache[key] = embed(bgr)
        return cache[key]

    results = {}
    for condition in ("clean", "classroom"):
        degraded = condition == "classroom"
        for size in sizes:
            gallery_names = enrolled_all[:size]
            names, vectors = [], []
            for name in gallery_names:  # enrolment photos are always clean, as in the app
                for path in people[name][:ENROL_PHOTOS]:
                    vector = get(path, False)
                    if vector is not None:
                        names.append(name)
                        vectors.append(vector)
            gallery = np.array(vectors)
            names = np.array(names)

            def nearest(vector):
                distances = 1 - gallery @ vector
                best = int(np.argmin(distances))
                return names[best], float(distances[best])

            genuine = []
            for name in gallery_names:
                for path in people[name][ENROL_PHOTOS:ENROL_PHOTOS + MAX_GENUINE_PER_PERSON]:
                    vector = get(path, degraded)
                    if vector is not None:
                        genuine.append((name, *nearest(vector)))
            impostor = []
            for name in strangers:
                vector = get(people[name][0], degraded)
                if vector is not None:
                    impostor.append(nearest(vector)[1])
            impostor = np.array(impostor)

            rows = []
            for t in THRESHOLDS:
                correct = np.mean([g == p and d <= t for g, p, d in genuine])
                wrong = np.mean([g != p and d <= t for g, p, d in genuine])
                stranger = float(np.mean(impostor <= t))
                per_minute = 1 - (1 - stranger) ** FRAMES_PER_MINUTE
                rows.append({"threshold": t, "correct": float(correct), "wrong_name": float(wrong),
                             "stranger_accepted": stranger,
                             "stranger_per_minute": float(per_minute)})
            results[f"{condition}_{size}"] = {
                "enrolled": size, "genuine_probes": len(genuine),
                "impostor_probes": len(impostor), "rows": rows,
                "closest_stranger": float(impostor.min()),
            }

            print(f"\n{condition}, {size} people enrolled "
                  f"({len(genuine)} genuine, {len(impostor)} stranger probes; "
                  f"closest stranger {impostor.min():.3f})")
            print("  threshold  correct  wrong name  stranger  stranger in 1 min")
            for r in rows:
                print(f"  {r['threshold']:.2f}       {r['correct']:6.1%}  {r['wrong_name']:9.2%}"
                      f"  {r['stranger_accepted']:7.2%}  {r['stranger_per_minute']:9.1%}")

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "benchmark_1n.json").write_text(json.dumps(results, indent=2))
    print(f"\nSaved {args.out / 'benchmark_1n.json'}")


if __name__ == "__main__":
    main()
