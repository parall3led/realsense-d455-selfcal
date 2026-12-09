`#!/usr/bin/env python3
"""
RealSense D455 — Object Pose Alignment Tool

Streams depth + color from a D455, lets you capture a reference pose,
then continuously aligns each live frame to that reference via ICP and
shows both point clouds overlaid in an Open3D 3D viewer.

Run with:
    ~/realsense_venv/bin/python pose_align.py

Controls (click the 3D window first):
    R      — capture current frame as reference (green)
    Space  — clear reference, return to live-only mode
    Q/Esc  — quit
"""

import sys
import numpy as np
import pyrealsense2 as rs
import open3d as o3d

# ── Tuning ──────────────────────────────────────────────────────────────────
VOXEL_SIZE      = 0.005   # 5 mm voxel downsample for ICP
ICP_DISTANCE    = 0.02    # 2 cm max correspondence distance
ICP_MAX_ITER    = 30
DEPTH_MIN       = 0.10    # metres — clip near plane
DEPTH_MAX       = 2.00    # metres — clip far plane
MIN_POINTS      = 300     # skip frames with fewer valid points

# ── Colour palette ───────────────────────────────────────────────────────────
COLOR_REFERENCE = [0.20, 0.85, 0.30]   # green
COLOR_ALIGNED   = [0.20, 0.50, 1.00]   # blue
COLOR_LIVE      = [1.00, 0.30, 0.20]   # red (no reference yet)

# ── Shared state touched by key callbacks ────────────────────────────────────
state = {"capture": False, "clear": False, "quit": False}


def rs_to_o3d(depth_frame, color_frame, pc):
    """Convert aligned RS depth+color frames to an Open3D PointCloud."""
    pc.map_to(color_frame)
    points = pc.calculate(depth_frame)

    vtx = np.asanyarray(points.get_vertices()).view(np.float32).reshape(-1, 3)
    tex = np.asanyarray(points.get_texture_coordinates()).view(np.float32).reshape(-1, 2)

    z = vtx[:, 2]
    mask = (z > DEPTH_MIN) & (z < DEPTH_MAX)
    vtx = vtx[mask]
    tex = tex[mask]

    color_img = np.asanyarray(color_frame.get_data())  # BGR uint8
    h, w = color_img.shape[:2]
    u = np.clip((tex[:, 0] * w).astype(np.int32), 0, w - 1)
    v = np.clip((tex[:, 1] * h).astype(np.int32), 0, h - 1)
    rgb = color_img[v, u, ::-1].astype(np.float32) / 255.0  # BGR → RGB [0,1]

    pcd = o3d.geometry.PointCloud()
    pcd.points = o3d.utility.Vector3dVector(vtx)
    pcd.colors = o3d.utility.Vector3dVector(rgb)
    return pcd


def preprocess(pcd):
    """Voxel-downsample and estimate normals (required for point-to-plane ICP)."""
    down = pcd.voxel_down_sample(VOXEL_SIZE)
    down.estimate_normals(
        o3d.geometry.KDTreeSearchParamHybrid(radius=VOXEL_SIZE * 2, max_nn=30)
    )
    return down


def run_icp(source, target):
    """Align source → target. Returns (transform 4×4, rmse metres, fitness 0-1)."""
    result = o3d.pipelines.registration.registration_icp(
        source, target,
        max_correspondence_distance=ICP_DISTANCE,
        estimation_method=o3d.pipelines.registration.TransformationEstimationPointToPlane(),
        criteria=o3d.pipelines.registration.ICPConvergenceCriteria(max_iteration=ICP_MAX_ITER),
    )
    return result.transformation, result.inlier_rmse, result.fitness


def copy_into(dst, src):
    """Copy geometry data from src into dst in-place (avoids re-adding geometry)."""
    dst.points  = src.points
    dst.colors  = src.colors
    dst.normals = src.normals


def main():
    # ── RealSense pipeline ───────────────────────────────────────────────────
    pipeline = rs.pipeline()
    cfg = rs.config()
    cfg.enable_stream(rs.stream.depth, 640, 480, rs.format.z16,  15)
    cfg.enable_stream(rs.stream.color, 640, 480, rs.format.bgr8, 15)

    print("Starting RealSense pipeline…")
    try:
        pipeline.start(cfg)
    except RuntimeError as e:
        sys.exit(f"Could not start pipeline: {e}")

    align = rs.align(rs.stream.color)
    pc    = rs.pointcloud()

    # ── Open3D visualiser ────────────────────────────────────────────────────
    vis = o3d.visualization.VisualizerWithKeyCallback()
    vis.create_window("RealSense Pose Alignment", width=1280, height=720)

    vis.register_key_callback(ord("R"), lambda v: state.update({"capture": True}))
    vis.register_key_callback(ord("Q"), lambda v: state.update({"quit": True}))
    vis.register_key_callback(32,       lambda v: state.update({"clear": True}))  # Space
    vis.register_key_callback(256,      lambda v: state.update({"quit": True}))   # Esc

    # Two persistent geometry objects updated in-place each frame
    live_geom = o3d.geometry.PointCloud()
    ref_geom  = o3d.geometry.PointCloud()
    vis.add_geometry(live_geom)
    vis.add_geometry(ref_geom)

    ref_down = None   # preprocessed reference cloud; None = no reference yet

    print("3D window open.  Click it, then:")
    print("  R     — capture reference pose (green)")
    print("  Space — clear reference")
    print("  Q/Esc — quit")

    try:
        while True:
            if not vis.poll_events():
                break
            if state["quit"]:
                break

            # ── Grab frame ──────────────────────────────────────────────────
            try:
                frames = pipeline.wait_for_frames(timeout_ms=200)
            except RuntimeError:
                continue

            aligned     = align.process(frames)
            depth_frame = aligned.get_depth_frame()
            color_frame = aligned.get_color_frame()
            if not depth_frame or not color_frame:
                continue

            live_pcd  = rs_to_o3d(depth_frame, color_frame, pc)
            if len(live_pcd.points) < MIN_POINTS:
                continue
            live_down = preprocess(live_pcd)

            # ── Handle key actions ──────────────────────────────────────────
            if state["clear"]:
                ref_down = None
                ref_geom.points  = o3d.utility.Vector3dVector()
                ref_geom.colors  = o3d.utility.Vector3dVector()
                ref_geom.normals = o3d.utility.Vector3dVector()
                vis.update_geometry(ref_geom)
                state["clear"] = False
                print("\nReference cleared.")

            if state["capture"]:
                ref_down = preprocess(live_pcd)
                ref_down.paint_uniform_color(COLOR_REFERENCE)
                copy_into(ref_geom, ref_down)
                vis.update_geometry(ref_geom)
                state["capture"] = False
                print(f"\nReference captured — {len(ref_down.points)} points.")

            # ── Align and display ───────────────────────────────────────────
            if ref_down is not None:
                T, rmse, fitness = run_icp(live_down, ref_down)
                live_down.transform(T)
                live_down.paint_uniform_color(COLOR_ALIGNED)
                print(
                    f"\rFitness: {fitness:.3f}  RMSE: {rmse * 1000:5.1f} mm"
                    f"  Points: {len(live_down.points):5d}",
                    end="", flush=True,
                )
            else:
                live_down.paint_uniform_color(COLOR_LIVE)

            copy_into(live_geom, live_down)
            vis.update_geometry(live_geom)
            vis.update_renderer()

    except KeyboardInterrupt:
        pass
    finally:
        print("\nShutting down…")
        pipeline.stop()
        vis.destroy_window()


if __name__ == "__main__":
    main()
