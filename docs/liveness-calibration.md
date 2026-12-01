# Liveness calibration

The anti-spoofing gate (our MobileNetV2 fine-tuned on LCC-FASD, `antispoof_ours.onnx`)
scores a face and refuses it if the score falls below `LIVENESS_THRESHOLD`.
The threshold is the whole feature: too low and it admits the photograph it exists to
refuse, too high and it refuses the person standing there. It depends on your camera and
your lighting, which is why the feature ships disabled and why this page is a measurement
procedure rather than a recommended number.

Two terms, used throughout:

- **False acceptance** — a spoof scored as real. Someone is marked present who was never
  there.
- **False rejection** — a real face scored as a spoof. Someone present is refused and has
  to try again.

A threshold trades one directly against the other. The only question worth asking of a
camera is whether there is any threshold where the false-acceptance rate is zero and the
false-rejection rate is still small enough to live with.

The [anti-spoofing section of the README](../README.md#anti-spoofing) is the summary; this
is the method and the full results.

## Our model on the development webcam

20 real frames and 20 of a phone screen, cropped and resized exactly as the app does:

| Model | Real faces | Phone screen | One threshold separates them? |
| --- | --- | --- | --- |
| **Version 1** (shipped) | −2.31 to +0.22, median −0.72 | at most −3.84 | **Yes**: at −3, every real frame passes and no spoof does |
| Version 2 (validation split by person) | −7.76 to −3.59 | up to −5.42 | No: blocking every spoof refuses half the real frames |

Version 2 is better on LCC-FASD's test set (ACER 5.4% against 7.15%) and worse on this
webcam, which is why version 1 ships: a better dataset score did not carry over to a
different camera. The threshold with the lowest error on the dataset, `+1`, refused every
real face from this webcam with either version.

Training resized faces with PIL and the app resizes with OpenCV; on these frames the two
scores differed by at most 0.85 (median about 0.2), small next to the gap. Forty frames
from one sitting is not a calibration, so the live procedure below decides the threshold
before the feature is switched on.

## Second webcam: a different laptop

Measured on a second laptop's built-in webcam with the shipped model (version 1), using a phone screen showing the person's own face as the spoof. Two sessions of 40 real and 40 spoof frames each: a first, casual one, and a second with deliberate positioning (light on the face from the front, face filling about a third of the frame, phone held steady at the same distance).

| Session | Real faces | Phone screen |
| --- | --- | --- |
| First (casual) | −4.89 to −0.01, median −1.63 | −9.45 to −5.81, median −8.39 |
| Second (careful positioning) | −0.49 to +3.19, median +1.52 | −11.09 to −6.49, median −9.76 |

Pooled (80 real, 80 spoof frames), the ranges separate cleanly and `--compare` suggests `-5.81`, refusing 0 of 80 real frames and admitting 0 of 80 spoof frames. The gap is only about 0.9 wide (worst real frame −4.89, best spoof frame −5.81), so a value near its middle, about `-5.35`, leaves room on both sides. In the app with `LIVENESS_ENABLED=1` and `LIVENESS_THRESHOLD=-5.35`, the real face checked in and the phone screen was refused on 8 of 8 frames (scores −5.79 to −8.79).

What this adds to the measurement above:

- **The threshold from the first webcam did not transfer.** `-3` separated everything on the development webcam, but here the first session's 10th percentile was −3.61, so at least 4 of 40 real frames would have been refused. The default `0.0` refused 46 of 80 real frames, and the dataset's `+1` refused more still.
- **Positioning moved the real scores by about 3 points** (median −1.63 to +1.52), more than any threshold choice, which agrees with the finding above that the score moves with lighting more than with liveness.
- **Limits:** one laptop and webcam, one spoof type (a phone screen), no printed photo or video replay, one lighting condition. Frame-to-frame correlation was +0.37 and +0.68 (real) and +0.21 and +0.26 (spoof), worth about 26 and 50 independent samples.
## With the facenox model (replaced)

On the laptop webcam this was developed on, 40 samples each, a phone screen as the spoof:

| | min | median | max |
| --- | --- | --- | --- |
| Real face | −3.18 | **+1.21** | +6.61 |
| Photo / screen | −6.19 | **−3.31** | +1.05 |

**Those ranges overlap, and the overlap is fatal.** Half the genuine frames score below
the best spoof frame. Blocking every spoof needs a threshold of `+1.06`, which refuses
**20 of 40 real frames**; leaving the default `0.0` refuses 40% of real frames *and*
admits 8% of spoof frames. No setting on this camera was worth having with that model,
which is why we trained our own.

Two findings from that measurement generalise:

- **No middle setting helps, because both sides retry.** A threshold admitting 22% of
  spoof frames looks like a compromise until you remember the attacker is still holding
  the phone up: at one check every 1.5 seconds, a photo is through in under five seconds.
  Only 0% admitted is worth anything, and that is the expensive end.
- **The score moves more with lighting than with liveness.** Two runs of the same face on
  the same camera an hour apart gave `+0.87 → +7.22` with nothing negative, then
  `−3.18 → +6.61` with 40% negative. A threshold tuned in one lighting condition is wrong
  in the next — a stronger argument against depending on this than the overlap itself.

## Calibrating your own camera

Your camera may separate cleanly. Measure before assuming either way. Run it as yourself,
then again holding up a printed photo or a face on a phone screen:

```bash
python scripts/calibrate_liveness.py --label real
```

```bash
python scripts/calibrate_liveness.py --label spoof
```

Each run saves its raw scores, in capture order, next to the script. Then, with no camera
needed:

```bash
python scripts/calibrate_liveness.py --compare
```

`--compare` pools every saved run, and reports first how much each one actually measured.
That part matters more than the thresholds it prints. Frames captured back to back are
nearly the same measurement — on the runs in this repository the frame-to-frame correlation
is **+0.91**, which makes 40 samples worth about **two** independent observations. A
threshold priced on two observations is an anecdote with decimal places, and it explains the
instability between two runs an hour apart better than lighting alone does.

So capture across time rather than in one burst, and tag each condition:

```bash
python scripts/calibrate_liveness.py --label real --tag morning --interval 5
```

Repeat for `spoof`, then again with `--tag midday`, `--tag dusk`, `--tag dark`. Runs
accumulate instead of overwriting each other, and `--compare` pools the lot — which is the
point, since one threshold has to survive every condition the door sees.

```bash
python scripts/calibrate_liveness.py --consecutive
```

prices a gate that requires several frames in a row to agree rather than judging one at a
time. It does not compound the way independent sampling would — with correlation that high,
a frame that passed makes the next one likely to pass too — but it still helps, for a
different reason: a spoof must *sustain* a score rather than touch it once, so the threshold
can come down, and a lower threshold refuses fewer real people. On the runs here that moves
real acceptance from 50% to 69% at zero spoofs admitted, across five frames.

That prices every threshold behaving differently from its neighbours — real frames refused
against spoof frames admitted — and names the cheapest one that blocked every spoof, with
what it costs. If that cost exceeds a quarter of genuine frames it tells you to leave the
feature off rather than handing you a number, because a gate refusing a quarter of
someone's frames has stopped being a gate.

If it does give you a threshold:

```bash
export LIVENESS_ENABLED=1
export LIVENESS_THRESHOLD=<the number it printed>
```

If it starts refusing you, set `LIVENESS_ENABLED=0` and recalibrate rather than lowering
the threshold until everything passes. Lowering it until you get in is exactly the motion
that leaves the gate switched on and doing nothing.

