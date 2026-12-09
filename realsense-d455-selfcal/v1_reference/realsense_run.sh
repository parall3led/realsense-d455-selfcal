#!/bin/bash
# Kill UVCAssistant and immediately run calibration script
killall UVCAssistant 2>/dev/null
exec "$HOME/realsense_venv/bin/python3" "$(dirname "$0")/realsense_selfcal.py" "$@"
