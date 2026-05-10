#!/bin/bash
# Kill UVCAssistant and immediately run calibration script
killall UVCAssistant 2>/dev/null
exec /Users/markreitman/realsense_venv/bin/python3 /Users/markreitman/realsense_selfcal.py "$@"
