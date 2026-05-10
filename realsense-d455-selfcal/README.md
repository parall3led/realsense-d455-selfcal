# RealSense D455 Self-Calibration — V2

Improved, functional V2 of the Intel RealSense D455 self-calibration tool.
V1 reference (working baseline) lives in `v1_reference/`.

## Hardware
- Intel RealSense D455 (serial 138322251537)
- macOS host, Python via `~/realsense_venv` (pyrealsense2 + opencv + numpy)
- Currently requires `sudo` + UVCAssistant suppression to claim USB

## V1 — what it does today
`v1_reference/realsense_selfcal.py` (378 lines):
- Backs up factory calibration table to `~/realsense_calib_backup_<serial>_<ts>.bin` on every launch
- Continuous `killall UVCAssistant` loop (every 150 ms) to keep USB claimed
- USB-2 detection → depth-only @ 480x270/15 fps fallback; USB-3 → depth+color @ 640x480/15 fps
- OpenCV viewer with side-by-side color + colorized depth
- HUD: status, center-ROI mean depth (mm), coverage %, serial, calibration health bar
- Keys: `c` calibrate (on-chip type 0), `w` write to flash, `r` restore backup, `s` snapshot, `q` quit
- Pipeline auto-restart after >5 consecutive timeouts

## V1 — known limitations (V2 should fix)
1. **Only on-chip calibration (type 0).** D455 also supports focal-length, tare, and ground-truth — none exposed.
2. **No quantitative quality benchmark.** Health score alone doesn't tell you if depth is actually better/worse after cal.
3. **No before/after comparison.** Once you write to flash, you can't see what changed.
4. **No guided capture protocol.** "Aim at textured wall" is the only hint — no distance/coverage/motion checks.
5. **`sudo` + `killall UVCAssistant` is fragile.** Permission prompts on launch; breaks if macOS perms change.
6. **Restore is last-backup-only.** 17 backup `.bin` files in `~` with no UI to pick one.
7. **No persistent log of calibration history** (which run, what params, what health, what depth-quality metrics).
8. **No sanity gate before writing to flash** — accepts any health score, any new table.
9. **No headless / scripted mode** — must use the GUI.
10. **Hardcoded paths** to `~/realsense_venv` and absolute script path in `.command` launcher.

## V2 goals (to be planned by /ultraplan)
- Multi-mode calibration (on-chip, focal-length, tare) with appropriate target/distance prompts
- Pre/post depth-quality benchmark (RMSE vs fitted plane, fill rate, temporal noise)
- Backup management UI (list + pick + delete)
- Calibration history log (JSON) with all params + metrics per run
- Sanity gate before flash-write (health threshold, RMSE improvement check, user confirm)
- Cleaner USB-claim path (avoid permanent UVCAssistant kill loop if possible)
- Headless CLI mode for scripted runs
- Portable install (no hardcoded `/Users/markreitman` paths)
