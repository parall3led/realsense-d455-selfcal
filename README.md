# realsense-d455-selfcal

Intel RealSense **D455** on-chip self-calibration viewer for macOS. Backs up
the factory table, runs the camera's built-in self-cal, verifies health, and
writes the result to flash — with a live OpenCV depth/color viewer alongside
so you can watch what's changing.

Firmware validated: **5.17.0.10** on D455. Host: Apple Silicon macOS.

The actual code lives in [`realsense-d455-selfcal/`](realsense-d455-selfcal/).
V1 (working baseline) is in `realsense-d455-selfcal/v1_reference/`; V2 is an
in-flight redesign documented in that subdir's README.

## Quick run (V1)

```bash
# One-time venv: pyrealsense2 + opencv + numpy
python3 -m venv ~/realsense_venv
~/realsense_venv/bin/pip install pyrealsense2 opencv-python numpy

cd realsense-d455-selfcal/v1_reference
chmod +x realsense_run.sh
sudo ./realsense_run.sh
```

In the viewer:
- `c` — run on-chip self-cal
- `w` — write calibration to flash
- `r` — restore backup
- `s` — snapshot (PNG)
- `q` — quit

Full details, limitations, and the V2 plan are in
[`realsense-d455-selfcal/README.md`](realsense-d455-selfcal/README.md).
