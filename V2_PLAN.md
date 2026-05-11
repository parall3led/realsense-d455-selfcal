# V2 Implementation Plan — RealSense D455 Self-Calibration

## 1. Context

V1 (`v1_reference/realsense_selfcal.py`, 378 lines) is a single-file OpenCV GUI script that
handles device discovery, streaming, on-chip calibration, and flash-write in one monolithic
`main()` function. It works today and is frozen as the baseline. V2 restructures this into a
proper package, fixes all 10 known limitations, and delivers the 8 README V2 goals — without
breaking the working V1 workflow until V2 reaches parity.

---

## 2. Proposed Module Layout

```
realsense-d455-selfcal/
├── v1_reference/               # frozen — never modify
│   ├── realsense_selfcal.py
│   ├── realsense_run.sh
│   └── RealSense_Viewer.command
├── v2/
│   ├── __init__.py
│   ├── config.py               # tunables + path resolution
│   ├── capture.py              # device discovery, pipeline, UVC suppression
│   ├── calibration.py          # multi-mode calibration runner + sanity gate
│   ├── metrics.py              # pre/post depth-quality benchmark
│   ├── history.py              # JSON history log + backup manager
│   ├── ui.py                   # OpenCV GUI viewer + HUD
│   └── cli.py                  # headless CLI entry point (argparse)
├── realsense_selfcal_v2.py     # thin launcher — delegates to cli.py
├── pyproject.toml              # editable install, declared deps
└── README.md
```

**Rationale:** Each module owns exactly one axis of concern: *what the hardware does* (`capture`),
*how calibration runs* (`calibration`), *how quality is measured* (`metrics`), *what gets
persisted* (`history`), *how the user interacts* (`ui`/`cli`), and *how parameters are
configured* (`config`). This boundary lets pure-logic modules (`config`, `history`, and the
computation half of `metrics` and `calibration`) be built and unit-tested by remote agents
without hardware, while hardware-coupled code stays isolated in `capture` and the acquisition
half of `metrics`.

---

## 3. File-by-File Responsibilities and Public APIs

### `v2/config.py`

Owns all tunables. Ships with defaults so V2 runs out-of-the-box without a config file.
Eliminates every hardcoded path from V1.

```python
@dataclass
class Config:
    data_dir: Path                        # default: Path.home() / ".realsense_d455"
    flash_min_health: float               # default: 0.75  (GOOD + MODERATE pass)
    flash_require_rmse_improvement: bool  # default: True
    flash_require_confirm: bool           # default: True  (interactive confirm before write)
    cal_speed: int                        # 0–4, default: 2  (matches V1)
    uvc_kill_loop: bool                   # default: True   (opt-out for non-macOS)
    uvc_interval_s: float                 # default: 0.15
    pipeline_timeout_ms: int              # default: 5000
    pipeline_restart_threshold: int       # default: 5

def load_config(path: Path | None = None) -> Config:
    """Load JSON config, falling back to defaults for any missing key."""
```

**V1 limitations fixed:** #10 (hardcoded `/Users/markreitman` paths).

---

### `v2/capture.py`

Wraps all `pyrealsense2` I/O. Nothing in this module is testable without hardware.

```python
class UVCSuppressor:
    """Periodic `killall UVCAssistant`. Enabled/disabled via Config.uvc_kill_loop."""
    def __init__(self, interval_s: float, enabled: bool): ...
    def start(self) -> None: ...
    def stop(self) -> None: ...

@dataclass
class FrameBundle:
    depth_frame: rs.depth_frame | None
    color_frame: rs.frame | None
    depth_data: np.ndarray | None       # (H, W) uint16
    depth_color_img: np.ndarray | None  # (H, W, 3) uint8 jet-colorized
    color_img: np.ndarray | None        # (H, W, 3) uint8 BGR

def find_device(suppressor: UVCSuppressor, retries: int = 15) -> rs.device: ...
def start_pipeline(dev: rs.device, retries: int = 15) -> tuple[rs.pipeline, rs.colorizer]: ...
def grab_frame(pipeline: rs.pipeline, colorizer: rs.colorizer,
               timeout_ms: int) -> FrameBundle | None: ...
```

> **[HARDWARE FLAG]** `find_device`, `start_pipeline`, and `grab_frame` all require a live D455.
> The USB-2 depth-only fallback (480×270@15 fps) requires a physical USB-2 connection to exercise.

**V1 limitations fixed:** #5 (fragile UVC — `uvc_kill_loop=False` skips the kill loop for
non-macOS or future macOS permission models), #10 (serial not hardcoded).

---

### `v2/calibration.py`

Multi-mode calibration runner and the flash-write sanity gate. The gate logic is pure Python
and fully unit-testable; the runner is hardware-dependent.

```python
class CalMode(Enum):
    ON_CHIP      = "on_chip"
    FOCAL_LENGTH = "focal_length"
    TARE         = "tare"

@dataclass
class CalParams:
    mode: CalMode
    speed: int                    # 0–4
    scan_parameter: int           # 0–1
    white_wall_mode: int          # 0–1
    target_distance_mm: float | None  # required for TARE mode only

@dataclass
class CalResult:
    new_table: bytes
    health_score: float
    health_qual: str              # "GOOD" / "MODERATE" / "SIGNIFICANT"
    mode: CalMode
    params: CalParams
    timestamp: datetime

def run_calibration(
    dev: rs.device,
    params: CalParams,
    progress_cb: Callable[[float], None],
    timeout_ms: int = 60_000,
) -> CalResult: ...

def validate_flash_write(
    result: CalResult,
    pre_metrics: "DepthMetrics | None",
    post_metrics: "DepthMetrics | None",
    config: Config,
) -> tuple[bool, list[str]]:
    """Sanity gate. Returns (ok, list_of_failure_reasons). Pure logic."""

def write_to_flash(dev: rs.device, table: bytes) -> None: ...
```

> **[HARDWARE FLAG]** `run_calibration` with `FOCAL_LENGTH` or `TARE` modes calls librealsense
> APIs (`run_focal_length_calibration`, `run_tare_calibration`) that require specific firmware
> versions. These must be verified locally on serial 138322251537 — see Open Question Q1.
>
> **[HARDWARE FLAG]** `write_to_flash` is an irreversible hardware operation without a prior
> backup. The sanity gate must be proven effective before this is called in production.

**V1 limitations fixed:** #1 (multi-mode calibration), #8 (sanity gate before flash-write).

---

### `v2/metrics.py`

Depth quality measurement. Computation functions are pure numpy — fully testable offline with
synthetic arrays. `measure_metrics` is hardware-dependent (requires live frames).

```python
@dataclass
class DepthMetrics:
    rmse_mm: float           # RMS residual vs least-squares plane fit
    fill_rate: float         # fraction of non-zero pixels, 0.0–1.0
    temporal_noise_mm: float # mean per-pixel std dev over n frames, valid pixels only
    frame_count: int
    timestamp: datetime

# Hardware-dependent — needs live pipeline
def measure_metrics(
    pipeline: rs.pipeline,
    colorizer: rs.colorizer,
    config: Config,
    n_frames: int = 30,
) -> DepthMetrics: ...

# Pure numpy — testable offline
def fit_plane_rmse(depth_data: np.ndarray, depth_scale: float) -> float: ...
def fill_rate(depth_data: np.ndarray) -> float: ...
def temporal_noise(frames: list[np.ndarray]) -> float: ...
def center_roi_mean(depth_data: np.ndarray, r: int = 30) -> float: ...
```

> **[HARDWARE FLAG]** `measure_metrics` requires live D455 frames. The plane-fit approach
> assumes a relatively flat scene; validate with the same wall target used during calibration.
>
> **[HARDWARE FLAG]** `depth_scale` (mm per unit, typically 0.001 for RealSense) must be read
> from the active stream profile. The exact librealsense API path needs hardware verification.

**V1 limitations fixed:** #2 (quantitative benchmark), #3 (before/after comparison — pre/post
`DepthMetrics` stored in `CalibrationRecord`).

---

### `v2/history.py`

Pure file I/O. No hardware dependency anywhere in this module.

```python
@dataclass
class BackupEntry:
    path: Path
    serial: str
    timestamp: datetime
    size_bytes: int

@dataclass
class CalibrationRecord:
    run_id: str                 # uuid4
    timestamp: datetime
    mode: str
    params: dict                # CalParams serialized for JSON portability
    health_score: float
    health_qual: str
    pre_metrics: dict | None    # DepthMetrics serialized
    post_metrics: dict | None
    wrote_flash: bool
    backup_path: str | None
    gate_pass: bool
    gate_reasons: list[str]     # empty list when gate_pass is True

class BackupManager:
    def __init__(self, data_dir: Path): ...
    def save(self, calib_table: bytes, serial: str) -> Path: ...
    def list_backups(self, serial: str | None = None) -> list[BackupEntry]: ...
    def load(self, path: Path) -> bytes: ...
    def delete(self, path: Path) -> None: ...

class HistoryLog:
    def __init__(self, path: Path): ...
    def append(self, record: CalibrationRecord) -> None: ...
    def list_records(self, limit: int | None = None) -> list[CalibrationRecord]: ...
    def get_record(self, run_id: str) -> CalibrationRecord | None: ...
```

> **[HARDWARE FLAG]** `BackupManager.save` is called with `calib_table: bytes` already fetched
> from hardware (by the caller in `calibration.py`). The file I/O itself is pure, but the caller
> needs hardware to produce the bytes.

**V1 limitations fixed:** #6 (backup picker — `list_backups` replaces scanning `~/`), #7
(persistent calibration history log).

---

### `v2/ui.py`

OpenCV-based GUI viewer. Requires live hardware and a display.

```python
class Viewer:
    def __init__(
        self,
        pipeline: rs.pipeline,
        colorizer: rs.colorizer,
        dev: rs.device,
        config: Config,
        backup_mgr: BackupManager,
        history_log: HistoryLog,
    ): ...

    def run(self) -> None:
        """Main event loop. Blocks until user quits."""
```

**Key bindings — superset of V1 (all V1 keys preserved):**

| Key | Action |
|-----|--------|
| `c` | Run calibration in current mode |
| `m` | Cycle calibration mode: on-chip → focal-length → tare |
| `w` | Write to flash (runs sanity gate; shows pass/fail reasons; requires confirm) |
| `r` | Open backup picker overlay (list + select; last backup is default) |
| `s` | Save color + depth PNG snapshots to `config.data_dir` |
| `h` | Show last 10 history records in HUD overlay |
| `?` | Toggle help overlay |
| `q` | Quit with cleanup |

> **[HARDWARE FLAG]** All of `ui.py` requires a live D455 and a display. Integration testing
> must be done locally. The backup picker and history overlay are rendered inside the OpenCV
> window — responsiveness under the `waitKey(1)` loop needs local verification.

**V1 limitations fixed:** #3 (before/after HUD), #6 (backup picker), #9 (headless via separate
CLI path — `ui.py` is not the only entry point).

---

### `v2/cli.py`

Argparse CLI. Argument parsing and routing are pure logic; the commands themselves are
hardware-dependent.

```
realsense_selfcal_v2.py capture
    Start the GUI viewer (delegates to ui.py).

realsense_selfcal_v2.py calibrate
    --mode {on-chip,focal-length,tare}   default: on-chip
    --speed 0–4                          default: 2
    --write-if-pass                      write to flash if sanity gate passes
    --no-confirm                         skip interactive confirm (for scripts)
    --pre-metrics / --no-pre-metrics     measure RMSE before calibration
    --post-metrics / --no-post-metrics   measure RMSE after calibration

realsense_selfcal_v2.py history list [--limit N]
realsense_selfcal_v2.py history show <run_id>

realsense_selfcal_v2.py backup list
realsense_selfcal_v2.py backup restore <path>
realsense_selfcal_v2.py backup delete <path>

realsense_selfcal_v2.py metrics [--frames N]
```

**Exit codes:** `0` = written to flash (or calibrated when `--write-if-pass` not set),
`1` = calibration ran but sanity gate blocked write, `2` = hardware / pipeline error.

> **[HARDWARE FLAG]** Exit code behavior for `--write-if-pass` must be validated with a live
> sensor to confirm the gate fires correctly under real health/RMSE conditions.

**V1 limitations fixed:** #9 (headless CLI mode), #10 (no hardcoded paths; `--config` flag
points to any JSON config).

---

## 4. Build Order

Dependencies drive order: pure-logic modules first (remote-buildable, no hardware), hardware
modules second, integration last.

### Phase 0 — Pure Logic Foundation (remote agents, no hardware)

| Step | Module | Deliverable |
|------|--------|-------------|
| 0.1 | `config.py` | `Config` dataclass + `load_config`; unit tests for defaults and JSON override |
| 0.2 | `history.py` | `BackupManager` + `HistoryLog`; unit tests with `tmp_path` fixtures |
| 0.3 | `metrics.py` (compute only) | `fit_plane_rmse`, `fill_rate`, `temporal_noise`, `center_roi_mean`; unit tests with synthetic numpy arrays |
| 0.4 | `calibration.py` (gate only) | `CalMode`, `CalParams`, `CalResult`, `validate_flash_write`; unit tests covering all gate conditions |

### Phase 1 — Hardware Integration (requires local D455)

| Step | Module | Deliverable |
|------|--------|-------------|
| 1.1 | `capture.py` | `UVCSuppressor`, `find_device`, `start_pipeline`, `grab_frame`; smoke test |
| 1.2 | `calibration.py` (ON_CHIP runner) | `run_calibration` for on-chip mode; verify health score matches V1 range |
| 1.3 | `metrics.py` (measurement) | `measure_metrics` with live frames; verify RMSE and fill_rate are plausible |
| 1.4 | `calibration.py` (multi-mode) | Add `FOCAL_LENGTH` + `TARE` runners after firmware/API verification (Q1) |

### Phase 2 — Integration (local D455 + display)

| Step | Module | Deliverable |
|------|--------|-------------|
| 2.1 | `cli.py` | `calibrate` sub-command + headless mode; smoke test without display |
| 2.2 | `ui.py` | Full GUI viewer; V1 parity test — all V1 key bindings pass |
| 2.3 | End-to-end | `calibrate --write-if-pass` with gate, history log, backup picker working together |

### Phase 3 — Polish

| Step | Deliverable |
|------|-------------|
| 3.1 | `pyproject.toml` with `[project.scripts]` entry point and declared deps |
| 3.2 | V1 parity regression checklist signed off locally |
| 3.3 | README updated with V2 install/usage |

---

## 5. V2 Goal → Module Map and PURE-LOGIC vs HARDWARE-DEPENDENT Classification

Only PURE-LOGIC items can be built and validated by remote agents without a D455.
HARDWARE-DEPENDENT items require local sensor access to confirm correctness.

| # | V2 Goal | Primary Module(s) | Classification |
|---|---------|-------------------|----------------|
| 1 | Multi-mode calibration (on-chip, focal-length, tare) | `calibration.py`, `cli.py`, `ui.py` | **HARDWARE-DEPENDENT** — dispatches to librealsense focal-length/tare APIs; firmware and parameter behavior require local D455 verification |
| 2 | Pre/post depth-quality benchmark (RMSE, fill rate, temporal noise) | `metrics.py`, `history.py` | **MIXED** — computation functions (`fit_plane_rmse`, `fill_rate`, `temporal_noise`) are PURE-LOGIC; `measure_metrics` acquisition is HARDWARE-DEPENDENT |
| 3 | Backup management UI (list + pick + delete) | `history.py` (`BackupManager`), `ui.py`, `cli.py` | **MIXED** — `BackupManager` file I/O and `cli.py` routing are PURE-LOGIC; `save()` caller needs hardware to fetch the calibration table bytes |
| 4 | Calibration history log (JSON, all params + metrics) | `history.py` (`HistoryLog`), `calibration.py`, `metrics.py` | **PURE-LOGIC** — pure JSON serialization; data structures and I/O fully testable offline |
| 5 | Sanity gate before flash-write | `calibration.py` (`validate_flash_write`), `ui.py`, `cli.py` | **MIXED** — gate logic (threshold comparisons, RMSE check) is PURE-LOGIC and fully unit-testable; the inputs (health score, RMSE values) come from HARDWARE-DEPENDENT measurement |
| 6 | Cleaner USB-claim path | `capture.py` (`UVCSuppressor`) | **HARDWARE-DEPENDENT** — any change to UVC suppression must be validated with live D455 on macOS; safe default is opt-in kill loop |
| 7 | Headless CLI mode | `cli.py`, all non-UI modules | **MIXED** — CLI argument parsing/routing is PURE-LOGIC; the commands themselves are HARDWARE-DEPENDENT |
| 8 | Portable install (no hardcoded paths) | `config.py`, `realsense_selfcal_v2.py`, `pyproject.toml` | **PURE-LOGIC** — path resolution, packaging, and entry points are all pure |

---

## 6. Migration Strategy: V1 → V2

**Principle:** V1 is the safety net. V2 must not retire V1 until it passes full parity.

1. **V1 stays frozen.** `v1_reference/` is never modified. Users can always fall back by running
   `python v1_reference/realsense_selfcal.py` directly.

2. **V2 develops in parallel.** New code lives in the `v2/` package. `realsense_selfcal_v2.py`
   is the V2 entry point; both exist simultaneously.

3. **V1 behavior contract** (V2 must preserve all of the following):
   - Calibration backup saved on every launch (was `~/realsense_calib_backup_<serial>_<ts>.bin`;
     V2 saves to `config.data_dir/<serial>_<ts>.bin`).
   - `c` key: run on-chip calibration; display health score and quality label.
   - `w` key: write to flash. **V2 adds sanity gate here** but still writes on pass.
   - `r` key: restore backup. V2 opens picker with last backup as default selection.
   - `s` key: save PNG snapshots.
   - `q` key: clean shutdown.
   - Pipeline auto-restart after >5 consecutive timeouts.

4. **Parity milestone.** V2 is V1-equivalent when all behavior contract items pass a local smoke
   test with real D455. At that point `realsense_selfcal_v2.py` becomes the recommended entry
   point and the README is updated.

5. **No flag day.** Both entry points coexist until the user explicitly retires V1.

---

## 7. Sanity Gate Design for Flash-Write

The gate lives entirely in `calibration.validate_flash_write()`. It is pure Python and fully
unit-testable without hardware. The caller (`ui.py` or `cli.py`) decides what to do with the
result.

```
validate_flash_write(result, pre_metrics, post_metrics, config) -> (bool, list[str])
```

**Gate checks (all must pass; evaluated in order):**

| # | Check | Configurable via | Failure message |
|---|-------|------------------|-----------------|
| G1 | `result.new_table` is non-empty bytes | — | `"New calibration table is empty"` |
| G2 | `result.new_table != current_table` (detects no-op write) | — | `"New table identical to current — no write needed"` |
| G3 | `abs(result.health_score) <= config.flash_min_health` | `flash_min_health` | `f"Health {score:.4f} exceeds threshold {threshold:.2f}"` |
| G4 | If both metrics available and `flash_require_rmse_improvement`: `post.rmse_mm < pre.rmse_mm` | `flash_require_rmse_improvement` | `f"RMSE did not improve: pre={pre:.1f}mm post={post:.1f}mm"` |

**Confirmation step (separate from gate, always shown in interactive mode):**
- If `config.flash_require_confirm`: print or display all gate check results and require the
  user to type "yes" before `write_to_flash` is called. Gate pass alone does not trigger write.
- In headless `--no-confirm` mode: confirmation skipped; gate pass triggers write automatically.

**Gate outcome always logged** to `HistoryLog` (`gate_pass`, `gate_reasons` fields), even if
the user cancels at the confirmation step.

> **[HARDWARE FLAG]** The default `flash_min_health = 0.75` accepts GOOD and MODERATE results
> (matching V1's labelling). Whether this is the right default gate threshold should be informed
> by several real calibration runs on the D455 to understand the health score distribution in
> practice. Tightening to 0.25 (GOOD only) may be too conservative for typical field conditions.
>
> **[HARDWARE FLAG]** G4 assumes the scene hasn't moved between pre and post measurement (same
> wall, same distance). In practice the camera may move slightly during calibration. Consider
> allowing up to +5% RMSE degradation as noise tolerance, or skipping G4 when the scene is
> dynamic. This tolerance value needs empirical tuning with a live sensor.

---

## 8. Open Questions (decisions needed before building begins)

**Q1 — Firmware compatibility for multi-mode calibration**
Which calibration modes does the firmware on serial 138322251537 actually support? librealsense
exposes `run_focal_length_calibration` and `run_tare_calibration` but older firmware may reject
them. *Action: check `dev.get_info(rs.camera_info.firmware_version)` and cross-reference Intel
SDK release notes for minimum firmware requirements per mode.*

**Q2 — Sanity gate `flash_min_health` default**
Should the default be `0.25` (GOOD only) or `0.75` (GOOD + MODERATE)? The V1 code uses 0.25
and 0.75 as display labels, but the right gate value needs empirical data. *Action: run several
calibrations with V1, record the health scores, and pick a threshold that blocks genuinely bad
results while allowing normal field variation.*

**Q3 — UVC suppression strategy**
Is the goal (a) eliminate `sudo` entirely via macOS USB entitlements/LaunchDaemon, (b) keep the
kill loop but make it opt-in and less aggressive, or (c) investigate whether IOUSBHost handoff
can replace it? Option (a) likely requires a signed app or developer entitlement. *Action:
confirm macOS version and whether a signed-app approach or a LaunchDaemon is acceptable.*

**Q4 — Backup and history directory**
Should backups and history live in `~/.realsense_d455/` (portable, hidden, single-user) or
alongside the script (easier manual inspection, closer to V1 mental model)? *Action: user
preference. The plan defaults to `~/.realsense_d455/` as the more portable choice.*

**Q5 — Exit code semantics for `--write-if-pass`**
Should exit `0` mean "calibration ran successfully" or "calibration ran AND was written to
flash"? The latter is more useful for scripted pipelines but conflates two distinct outcomes.
*Action: choose exit code convention before `cli.py` is built. Current plan: `0` = written to
flash, `1` = gate blocked write, `2` = hardware error.*

**Q6 — RMSE benchmark scene requirements**
The pre/post RMSE comparison assumes a flat target wall. Should V2 actively reject measurements
where the plane-fit residual is too high (indicating non-planar scene), or just report the value
and let the user judge? *Action: define an acceptable plane-fit quality threshold, or accept
that RMSE is advisory-only.*

**Q7 — Platform scope**
Is V2 macOS-only or should it also support Linux and Windows (where UVCAssistant does not
exist)? The kill loop is macOS-specific; other platforms use different USB permission models.
*Action: confirm whether portability beyond macOS is in scope for V2 before any UVC refactor.*

**Q8 — Tare calibration target**
`run_tare_calibration` requires a known target distance in mm. Is a reference target (known
object at a measured distance) available, or will V2 accept a user-supplied distance and note
that accuracy depends on measurement quality? *Action: confirm test rig availability and whether
tare mode is a priority or a stretch goal.*
