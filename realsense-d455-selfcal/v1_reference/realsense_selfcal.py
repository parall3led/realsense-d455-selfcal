#!/usr/bin/env python3
"""Intel RealSense D455 viewer with on-chip self-calibration.

Run with:
    sudo $HOME/realsense_venv/bin/python3 realsense_selfcal.py

Keyboard controls (in the viewer window):
    c - Run on-chip self-calibration
    w - Write last calibration to flash
    r - Restore original (backed-up) calibration
    s - Save snapshot (color + depth PNG)
    q - Quit
"""

import json
import os
import subprocess
import signal
import sys
import time
import threading
from datetime import datetime
from pathlib import Path

import numpy as np
import cv2
import pyrealsense2 as rs


# ── UVC Suppression ─────────────────────────────────────────────────────────

class UVCSuppressor:
    """Continuously kill UVCAssistant in a tight loop (requires root).

    Interval is adjustable — viewer streaming tolerates a slower cadence,
    but the cal pipeline restart and run_on_chip_calibration call need
    a tighter loop to keep UVC from winning the USB arbitration race.
    """

    DEFAULT_INTERVAL_S = 0.05  # 50 ms — viewer mode
    CAL_INTERVAL_S = 0.03      # 30 ms — during cal

    def __init__(self):
        self._stop = threading.Event()
        self._thread = None
        self._interval = self.DEFAULT_INTERVAL_S

    def start(self):
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def set_interval_s(self, seconds):
        self._interval = max(0.01, float(seconds))

    def _loop(self):
        while not self._stop.is_set():
            subprocess.run(["killall", "UVCAssistant"],
                           capture_output=True)
            self._stop.wait(self._interval)

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)


# ── Device Helpers ───────────────────────────────────────────────────────────

def find_device(suppressor):
    suppressor.start()
    time.sleep(0.5)
    for attempt in range(15):
        try:
            ctx = rs.context()
            devices = ctx.query_devices()
            if len(devices) == 0:
                print("ERROR: No RealSense device found.")
                sys.exit(1)
            dev = devices[0]
            print(f"Found: {dev.get_info(rs.camera_info.name)}  "
                  f"serial={dev.get_info(rs.camera_info.serial_number)}  "
                  f"fw={dev.get_info(rs.camera_info.firmware_version)}  "
                  f"usb={dev.get_info(rs.camera_info.usb_type_descriptor)}")
            return dev
        except RuntimeError:
            if attempt < 14:
                print(f"  attempt {attempt+1}/15...")
                time.sleep(0.5)
            else:
                raise


def backup_calibration(dev):
    serial = dev.get_info(rs.camera_info.serial_number)
    calib_table = dev.as_auto_calibrated_device().get_calibration_table()
    backup_path = Path.home() / f"realsense_calib_backup_{serial}_{datetime.now():%Y%m%d_%H%M%S}.bin"
    backup_path.write_bytes(bytearray(calib_table))
    print(f"Calibration backed up to: {backup_path}  ({len(calib_table)} bytes)")
    return calib_table


def quiesce_background_threads(dev):
    """Turn off SDK background polling threads that compete for the camera's
    control endpoint during on-chip cal. The thermal-compensation monitor
    and global-time keeper both do periodic get_xu reads; when those collide
    with run_on_chip_calibration's own control transfers, librealsense's
    macOS backend can segfault.
    """
    try:
        sensor = dev.first_depth_sensor()
        if sensor.supports(rs.option.thermal_compensation):
            sensor.set_option(rs.option.thermal_compensation, 0)
            print("  disabled thermal compensation (cal-safe)")
        if sensor.supports(rs.option.global_time_enabled):
            sensor.set_option(rs.option.global_time_enabled, 0)
            print("  disabled global time (cal-safe)")
    except Exception as e:
        print(f"  could not quiesce background threads: {e}")


def start_calib_pipeline(dev, retries=10):
    """Depth-only pipeline at the mode on-chip calibration requires.

    D4xx on-chip cal (calib type 0) needs depth 256x144 @ 90 fps and no
    color stream — otherwise the hwmon call returns -7 / HW not ready.
    """
    serial = dev.get_info(rs.camera_info.serial_number)
    for attempt in range(retries):
        try:
            pipeline = rs.pipeline()
            config = rs.config()
            config.enable_device(serial)
            config.enable_stream(rs.stream.depth, 256, 144, rs.format.z16, 90)
            pipeline.start(config)
            print("Calibration pipeline started: depth 256x144@90")
            quiesce_background_threads(dev)
            return pipeline
        except RuntimeError as e:
            if attempt < retries - 1:
                print(f"  calib pipeline attempt {attempt+1}/{retries}: {e}")
                time.sleep(0.3)
            else:
                raise


def start_pipeline(dev, retries=15):
    """Start depth+color pipeline with retries. Returns (pipeline, colorizer)."""
    serial = dev.get_info(rs.camera_info.serial_number)
    usb_type = dev.get_info(rs.camera_info.usb_type_descriptor)
    is_usb2 = usb_type.startswith("2")

    if is_usb2:
        print(f"USB {usb_type} detected — using depth-only mode (USB 2 bandwidth limit)")
        depth_w, depth_h, depth_fps = 480, 270, 15
        color_w, color_h, color_fps = 0, 0, 0  # skip color on USB 2
    else:
        depth_w, depth_h, depth_fps = 640, 480, 15
        color_w, color_h, color_fps = 640, 480, 15

    for attempt in range(retries):
        try:
            pipeline = rs.pipeline()
            config = rs.config()
            config.enable_device(serial)
            config.enable_stream(rs.stream.depth, depth_w, depth_h, rs.format.z16, depth_fps)
            if color_w > 0:
                config.enable_stream(rs.stream.color, color_w, color_h, rs.format.bgr8, color_fps)

            colorizer = rs.colorizer()
            colorizer.set_option(rs.option.color_scheme, 0)  # jet

            pipeline.start(config)
            msg = f"Pipeline started: depth {depth_w}x{depth_h}@{depth_fps}"
            if color_w > 0:
                msg += f"  color {color_w}x{color_h}@{color_fps}"
            print(msg)
            return pipeline, colorizer
        except RuntimeError as e:
            if attempt < retries - 1:
                print(f"  pipeline attempt {attempt+1}/{retries}: {e}")
                time.sleep(0.5)
            else:
                raise


# ── Main Viewer ──────────────────────────────────────────────────────────────

def main():
    if os.geteuid() != 0:
        print("Re-launching with sudo to access RealSense USB device...\n")
        os.execvp("sudo", ["sudo", sys.executable] + sys.argv)

    # Surface warnings from the librealsense native layer so a native fault
    # doesn't disappear silently.
    rs.log_to_console(rs.log_severity.warn)

    # Start continuous UVC suppression
    suppressor = UVCSuppressor()

    dev = find_device(suppressor)
    serial = dev.get_info(rs.camera_info.serial_number)

    # Backup calibration on startup
    original_table = backup_calibration(dev)
    last_new_table = None

    # Start streaming (no align — just grab independent frames)
    print("\nStarting streams...")
    pipeline, colorizer = start_pipeline(dev)
    print("Waiting for auto-exposure...")
    time.sleep(2)

    # State for HUD
    status_msg = "Ready.  [c]alibrate  [w]rite flash  [r]estore  [s]napshot  [q]uit"
    health_score = None
    cal_progress = 0.0

    # Cal state machine. All pipeline lifecycle AND the hwmon cal stay on
    # the main thread — running anything off-main against the same USB
    # device segfaults librealsense's macOS backend (IOKit/libusb).
    cal_state = "idle"  # idle → request → warmup → running → cleanup → idle
    cal_warmup_remaining = 0
    cal_warmup_misses = 0  # consecutive 500ms timeouts during warmup
    CAL_WARMUP_FRAMES = 180  # ~2 s at 90 fps — let AE / laser settle before hwmon

    last_color = None
    last_depth_color = None
    last_depth_data = None

    def on_cal_progress(p):
        nonlocal cal_progress, status_msg
        cal_progress = p
        # Print only — HUD can't refresh while main thread is in the cal call.
        print(f"\r  cal progress: {p:.0f}%   ", end="", flush=True)

    win_name = "RealSense D455 Viewer"
    cv2.namedWindow(win_name, cv2.WINDOW_AUTOSIZE)

    consecutive_timeouts = 0

    def cleanup():
        suppressor.stop()
        try:
            pipeline.stop()
        except Exception:
            pass
        cv2.destroyAllWindows()
        print("Done.")

    # Handle Ctrl+C gracefully
    signal.signal(signal.SIGINT, lambda *_: (cleanup(), sys.exit(0)))

    try:
        while True:
            # Cal state machine — all pipeline ops happen on the main thread.
            if cal_state == "request":
                suppressor.set_interval_s(UVCSuppressor.CAL_INTERVAL_S)
                try:
                    pipeline.stop()
                except Exception:
                    pass
                # Drop the last ref so the C++ pipeline destructor releases
                # USB handles before we open the cal-mode pipeline.
                pipeline = None
                time.sleep(0.2)
                try:
                    pipeline = start_calib_pipeline(dev)
                    cal_warmup_remaining = CAL_WARMUP_FRAMES
                    cal_state = "warmup"
                    status_msg = "CALIBRATING... warming up cal mode (256x144@90)"
                except Exception as e:
                    status_msg = f"Cal pipeline start failed: {str(e)[:80]}"
                    print(f"Cal pipeline start failed: {e}")
                    cal_state = "cleanup"

            elif cal_state == "warmup":
                try:
                    pipeline.wait_for_frames(timeout_ms=500)
                    cal_warmup_remaining -= 1
                    cal_warmup_misses = 0
                    if cal_warmup_remaining % 30 == 0:
                        pct = int((CAL_WARMUP_FRAMES - cal_warmup_remaining) /
                                  CAL_WARMUP_FRAMES * 100)
                        status_msg = f"CALIBRATING... warmup {pct}%  keep camera steady on textured wall"
                    if cal_warmup_remaining <= 0:
                        time.sleep(1.0)  # let control endpoint fully idle
                        cal_state = "running"
                        status_msg = "CALIBRATING... running on-chip cal (window FROZEN ~15-30s)"
                except RuntimeError:
                    cal_warmup_misses += 1
                    if cal_warmup_misses >= 60:
                        # ~30 s of 500 ms timeouts in a row → stream isn't
                        # flowing at all; bail rather than spin forever.
                        status_msg = "FAILED: no frames from cal pipeline (try power-cycling camera). [c] to retry"
                        print("\nWarmup aborted: no frames arrived in 30s. Camera may need physical replug.")
                        cal_state = "cleanup"

            elif cal_state == "running":
                # SYNCHRONOUS cal on the main thread. The OpenCV window will
                # appear frozen for the duration. Console shows progress.
                print("\nStarting on-chip calibration (synchronous)...", flush=True)
                try:
                    acd = dev.as_auto_calibrated_device()
                    cal_params = json.dumps({
                        "speed": 3,
                        "scan parameter": 0,
                    })
                    new_table, (health, _) = acd.run_on_chip_calibration(
                        cal_params, on_cal_progress, 60000
                    )
                    print()  # newline after progress carriage-returns
                    health_score = health
                    last_new_table = new_table
                    if abs(health) < 0.25:
                        qual = "GOOD"
                    elif abs(health) < 0.75:
                        qual = "MODERATE"
                    else:
                        qual = "SIGNIFICANT"
                    status_msg = f"Done! Health={health:.4f} ({qual})  [w]rite flash  [c] retry  [r]estore"
                    print(f"Calibration complete. Health={health:.4f} ({qual})")
                except Exception as e:
                    err = str(e)
                    if "power state" in err:
                        status_msg = "FAILED: USB reclaimed. Press [c] to retry."
                    else:
                        status_msg = f"FAILED: {err[:80]}. Press [c] to retry."
                    print(f"\nCalibration failed: {e}")
                cal_state = "cleanup"

            elif cal_state == "cleanup":
                try:
                    pipeline.stop()
                except Exception:
                    pass
                pipeline = None
                colorizer = None
                time.sleep(0.2)
                try:
                    pipeline, colorizer = start_pipeline(dev)
                    consecutive_timeouts = 0
                except Exception as e:
                    status_msg = f"Viewer pipeline restart failed: {str(e)[:80]}"
                    print(f"Viewer pipeline restart failed: {e}")
                    break
                cal_state = "idle"
                suppressor.set_interval_s(UVCSuppressor.DEFAULT_INTERVAL_S)

            else:  # idle — normal viewer frame grab
                try:
                    frames = pipeline.wait_for_frames(timeout_ms=5000)
                    consecutive_timeouts = 0

                    depth_frame = frames.get_depth_frame()
                    color_frame = frames.get_color_frame()

                    if depth_frame:
                        last_depth_color = np.asanyarray(colorizer.colorize(depth_frame).get_data())
                        last_depth_data = np.asanyarray(depth_frame.get_data())

                    if color_frame:
                        last_color = np.asanyarray(color_frame.get_data())

                except RuntimeError:
                    consecutive_timeouts += 1
                    if consecutive_timeouts > 5:
                        status_msg = "Stream lost — restarting..."
                        print("Stream lost, restarting pipeline...")
                        try:
                            pipeline.stop()
                        except Exception:
                            pass
                        time.sleep(1)
                        try:
                            pipeline, colorizer = start_pipeline(dev)
                            consecutive_timeouts = 0
                            status_msg = "Stream restarted."
                        except Exception as e2:
                            status_msg = f"Restart failed: {e2}"
                            print(f"Pipeline restart failed: {e2}")
                            break

            # Build display from latest frames we have
            if last_color is None and last_depth_color is None:
                blank = np.zeros((300, 800, 3), dtype=np.uint8)
                cv2.putText(blank, f"Waiting for first frame... ({consecutive_timeouts})",
                            (10, 150), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
                cv2.imshow(win_name, blank)
                if cv2.waitKey(200) & 0xFF == ord("q"):
                    break
                continue

            # Resize both to same height for side-by-side
            target_h = 360
            parts = []
            if last_color is not None:
                h, w = last_color.shape[:2]
                scale = target_h / h
                color_resized = cv2.resize(last_color, (int(w * scale), target_h))
                parts.append(color_resized)

            if last_depth_color is not None:
                h, w = last_depth_color.shape[:2]
                scale = target_h / h
                depth_resized = cv2.resize(last_depth_color, (int(w * scale), target_h))
                parts.append(depth_resized)

            if parts:
                display = np.hstack(parts) if len(parts) > 1 else parts[0]
            else:
                continue

            # Depth stats for center region
            if last_depth_data is not None:
                dh, dw = last_depth_data.shape
                cx, cy = dw // 2, dh // 2
                r = min(30, dh // 4, dw // 4)
                roi = last_depth_data[cy-r:cy+r, cx-r:cx+r]
                mean_mm = np.mean(roi[roi > 0]) if np.any(roi > 0) else 0
                coverage = np.count_nonzero(last_depth_data) / last_depth_data.size * 100
            else:
                mean_mm = 0
                coverage = 0

            # HUD bar
            bar_h = 80
            bar = np.zeros((bar_h, display.shape[1], 3), dtype=np.uint8)

            # Status line
            cv2.putText(bar, status_msg[:120], (10, 20),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)

            # Stats line
            cv2.putText(bar, f"Center: {mean_mm:.0f}mm   Coverage: {coverage:.1f}%   Serial: {serial}",
                        (10, 45), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)

            # Health + progress
            if cal_state in ("warmup", "running"):
                bar_w = 200
                bx, by = 10, 58
                cv2.rectangle(bar, (bx, by), (bx + bar_w, by + 14), (80, 80, 80), -1)
                filled = int(bar_w * cal_progress / 100)
                cv2.rectangle(bar, (bx, by), (bx + filled, by + 14), (0, 200, 255), -1)
                cv2.putText(bar, f"{cal_progress:.0f}%", (bx + bar_w + 10, by + 12),
                            cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 200, 255), 1)
            elif health_score is not None:
                h_color = ((0, 255, 0) if abs(health_score) < 0.25
                           else (0, 200, 255) if abs(health_score) < 0.75
                           else (0, 0, 255))
                cv2.putText(bar, f"Health: {health_score:.4f}",
                            (10, 70), cv2.FONT_HERSHEY_SIMPLEX, 0.5, h_color, 1)

            display = np.vstack((display, bar))
            cv2.imshow(win_name, display)

            key = cv2.waitKey(1) & 0xFF

            if key == ord("q"):
                break

            elif key == ord("c") and cal_state == "idle":
                cal_progress = 0.0
                cal_state = "request"
                status_msg = "CALIBRATING... preparing"

            elif key == ord("w"):
                if last_new_table is not None:
                    try:
                        acd = dev.as_auto_calibrated_device()
                        acd.set_calibration_table(last_new_table)
                        acd.write_calibration()
                        status_msg = "New calibration WRITTEN to flash."
                        print("New calibration written to flash.")
                    except Exception as e:
                        status_msg = f"Write failed: {e}"
                else:
                    status_msg = "No calibration to write. Press [c] first."

            elif key == ord("r"):
                try:
                    acd = dev.as_auto_calibrated_device()
                    acd.set_calibration_table(original_table)
                    acd.write_calibration()
                    last_new_table = None
                    health_score = None
                    status_msg = "Original calibration RESTORED."
                    print("Original calibration restored.")
                except Exception as e:
                    status_msg = f"Restore failed: {e}"

            elif key == ord("s"):
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                if last_color is not None:
                    cv2.imwrite(str(Path.home() / f"realsense_color_{ts}.png"), last_color)
                if last_depth_color is not None:
                    cv2.imwrite(str(Path.home() / f"realsense_depth_{ts}.png"), last_depth_color)
                status_msg = f"Snapshot saved: realsense_*_{ts}.png"
                print(f"Snapshot saved: ~/realsense_*_{ts}.png")

    finally:
        cleanup()


if __name__ == "__main__":
    main()
