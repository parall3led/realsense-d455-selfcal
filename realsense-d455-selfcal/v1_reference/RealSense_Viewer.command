#!/bin/bash
# RealSense D455 Viewer + Calibration Tool
# Double-click to launch. Press 'c' in viewer to calibrate.
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
"$HOME/realsense_venv/bin/python3" "$SCRIPT_DIR/realsense_selfcal.py"
