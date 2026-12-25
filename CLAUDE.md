# Working on this repo

A viewer that runs the RealSense D455's built-in self-calibration on a Mac and can save the result to the camera.
Start with [README.md](README.md), then [realsense-d455-selfcal/README.md](realsense-d455-selfcal/README.md) for V1's limits and
the V2 goals. The full V2 plan is `V2_PLAN.md` on the `v2/plan` branch.

**This code can change a real camera permanently.** The first section matters more than the rest.

## Protect the camera
- **Never write to the camera's flash yourself.** `w` (write) and `r` (restore) both do. Only the owner presses them, at the camera.
- Never remove, skip or reorder the backup taken at launch. If it fails, stop before calibrating.
- That backup is whatever is on the camera at launch, which is not always the factory table. Never delete `realsense_calib_backup_*.bin`
  files: the oldest one may be the only factory copy.
- V1 saves any result, however bad. New code that writes needs a gate: a health limit, a before-and-after depth check, and a typed yes.
- A health score alone doesn't show that depth got better. Measure it against a flat wall before and after.
- Don't add firmware updates. Only firmware 5.17.0.10 has been validated.

## Layout
- `v1_reference/` is the working baseline. Leave it as it is, except for safety fixes. V2 goes in its own folder.
- Keep the maths (metrics, gate, history) separate from the camera code, so it can be tested without one.
- The scripts run with `sudo` and keep stopping `UVCAssistant` to hold the USB link. Keep what runs as root small, and stop
  the loop on every way out, crashes included.
- No personal paths. Use `$HOME` or a setting.

## Checks
There are no tests yet. This only catches typing mistakes:

```bash
python3 -m py_compile realsense-d455-selfcal/v1_reference/realsense_selfcal.py
bash -n realsense-d455-selfcal/v1_reference/realsense_run.sh
```

New V2 maths needs real tests, using made-up depth images with a known answer.

## What counts as done
- Say plainly if it was not run on a Mac with a D455. Nothing here can be proven without one.
- End with what changed, which checks ran, and what was not tested.
- Commits are authored by the person you're working for, under their own GitHub account. Only Mark's go under parall3led.
  Before your first commit, `gh api user --jq .login` shows whose session this is. Set `git config user.name` and `user.email` to match.
  If you can't tell, ask. No co-author trailers.
