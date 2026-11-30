#!/usr/bin/env python3
"""Extend tilted outlets of a capped case so that every outlet cap faces along a coordinate axis.

snappyHexMesh cuts a pressure-outlet cap that is diagonal to its background grid into thin rim cells; with a
Windkessel outlet one of those cells can grow a jet that collapses the time step in diastole (ladder L1,
23 Nov 2026; G3 branches, 25 Nov 2026). A single rotation can align one outlet, not three branches pointing in
different directions. This script adds a tube to each listed outlet: a circular bend that turns the cap normal
onto the nearest coordinate axis, then a straight piece. The tube's cross-section is the cap's own rim, moved
rigidly, so the extension joins the wall without a seam and keeps the outlet diameter.

Usage:
    python scripts/gallery/arch/extend_outlets.py cases_input/G3 cases_input/G3ext \
        --outlets outlet2 outlet3 outlet4 --bend-radius 3 --straight 2

--bend-radius is in outlet diameters (bend radius of the centreline), --straight in outlet diameters.
STL files are read and written in the case's own units (mm). Every other file in the source folder is copied.
The script checks that wall plus caps form a closed, manifold surface and writes extensions.json with the
added lengths and the new cap centres and normals.
"""
import argparse
import json
import shutil
from pathlib import Path

import numpy as np
from stl import mesh


def read(path):
    m = mesh.Mesh.from_file(str(path))
    # STL stores float32; round so that shared rim vertices of wall and caps compare equal.
    return np.round(m.vectors.astype(float), 4)


def write(path, tris):
    m = mesh.Mesh(np.zeros(len(tris), dtype=mesh.Mesh.dtype))
    m.vectors[:] = tris
    m.update_normals()
    m.save(str(path))


def rim_loop(cap):
    """Ordered boundary loop of a planar cap (vertices in order around the rim)."""
    v = cap.reshape(-1, 3)
    u, inv = np.unique(v, axis=0, return_inverse=True)
    f = inv.reshape(-1, 3)
    e = np.sort(np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    ue, cnt = np.unique(e, axis=0, return_counts=True)
    b = ue[cnt == 1]
    nbr = {}
    for a, c in b:
        nbr.setdefault(a, []).append(c)
        nbr.setdefault(c, []).append(a)
    assert all(len(x) == 2 for x in nbr.values()), "cap rim is not a single loop"
    loop = [b[0][0]]
    prev = None
    while True:
        nxt = [x for x in nbr[loop[-1]] if x != prev][0]
        if nxt == loop[0]:
            break
        prev = loop[-1]
        loop.append(nxt)
    assert len(loop) == len(nbr), "cap rim has more than one loop"
    return u[loop]


def rotation(axis, angle):
    k = axis / np.linalg.norm(axis)
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + np.sin(angle) * K + (1 - np.cos(angle)) * K @ K


def extend(cap, bend_d, straight_d, ring_step):
    rim = rim_loop(cap)
    c = rim.mean(0)
    n = np.cross(cap[:, 1] - cap[:, 0], cap[:, 2] - cap[:, 0]).sum(0)
    n /= np.linalg.norm(n)  # outward normal of the cap as stored
    d = 2 * np.linalg.norm(rim - c, axis=1).mean()
    i = int(np.argmax(np.abs(n)))
    a = np.zeros(3)
    a[i] = np.sign(n[i])
    theta = float(np.arccos(np.clip(n @ a, -1, 1)))
    frames = []  # (rotation about the pivot, pivot point, translation) per ring
    if theta > 1e-6:
        k = np.cross(n, a)
        m = a - (a @ n) * n
        m /= np.linalg.norm(m)
        Rb = bend_d * d
        pivot = c + Rb * m
        nb = max(2, int(np.ceil(Rb * theta / ring_step)))
        for phi in np.linspace(0, theta, nb + 1)[1:]:
            frames.append((rotation(k, phi), pivot, np.zeros(3)))
        Rend, Oend = frames[-1][0], pivot
    else:
        Rend, Oend = np.eye(3), c
    L = straight_d * d
    ns = max(1, int(np.ceil(L / ring_step)))
    for t in np.linspace(0, L, ns + 1)[1:]:
        frames.append((Rend, Oend, a * t))

    def move(p, f):
        R, pivot, t = f
        return (p - pivot) @ R.T + pivot + t

    rings = [rim] + [move(rim, f) for f in frames]
    tris = []
    N = len(rim)
    for r0, r1 in zip(rings[:-1], rings[1:]):
        for j in range(N):
            j1 = (j + 1) % N
            tris.append([r0[j], r0[j1], r1[j1]])
            tris.append([r0[j], r1[j1], r1[j]])
    tris = np.array(tris)
    # Orient the tube wall outward: compare a face normal with the radial direction from the axis.
    t0 = tris[0]
    fn = np.cross(t0[1] - t0[0], t0[2] - t0[0])
    if fn @ (t0.mean(0) - c) < 0:
        tris = tris[:, [0, 2, 1]]
    new_cap = np.array([move(tri, frames[-1]) for tri in cap])
    # The tube's last ring and the new cap rim come from the same rigid move of the same points.
    arc = (bend_d * d * theta) if theta > 1e-6 else 0.0
    info = dict(
        diameter=d,
        tilt_deg=float(np.degrees(theta)),
        axis=a.tolist(),
        bend_length=arc,
        straight_length=L,
        old_centre=c.tolist(),
        new_centre=move(c[None], frames[-1])[0].tolist(),
        new_normal=(Rend @ n).tolist(),
    )
    return tris, new_cap, info


def check_closed(parts):
    v = np.concatenate(parts).reshape(-1, 3)
    u, inv = np.unique(np.round(v, 3), axis=0, return_inverse=True)
    f = inv.reshape(-1, 3)
    e = np.sort(np.vstack([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]]), axis=1)
    _, cnt = np.unique(e, axis=0, return_counts=True)
    return int((cnt == 1).sum()), int((cnt > 2).sum())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--outlets", nargs="+", required=True)
    ap.add_argument("--wall", default="wall_aorta")
    ap.add_argument("--bend-radius", type=float, default=3.0)
    ap.add_argument("--straight", type=float, default=2.0)
    ap.add_argument("--ring-step", type=float, default=1.0, help="ring spacing along the extension, STL units")
    args = ap.parse_args()
    src, dst = Path(args.src), Path(args.dst)
    dst.mkdir(parents=True, exist_ok=True)
    for f in src.iterdir():
        if f.is_file() and not f.name.startswith("config"):
            shutil.copy2(f, dst / f.name)
    wall = read(src / f"{args.wall}.stl")
    parts_before = [wall] + [read(p) for p in sorted(src.glob("*.stl")) if p.stem != args.wall]
    open0, multi0 = check_closed(parts_before)
    print(f"source: open edges {open0}, edges on more than two faces {multi0}")
    extra, report = [], {}
    for name in args.outlets:
        tube, new_cap, info = extend(read(src / f"{name}.stl"), args.bend_radius, args.straight, args.ring_step)
        extra.append(tube)
        write(dst / f"{name}.stl", new_cap)
        report[name] = info
        print(
            f"{name}: diameter {info['diameter']:.2f}, tilt {info['tilt_deg']:.1f} deg -> axis {info['axis']}, "
            f"bend {info['bend_length']:.1f} + straight {info['straight_length']:.1f}, "
            f"new centre {np.round(info['new_centre'], 1)}"
        )
    write(dst / f"{args.wall}.stl", np.concatenate([wall] + extra))
    parts_after = [read(dst / f"{args.wall}.stl")] + [read(p) for p in sorted(dst.glob("*.stl")) if p.stem != args.wall]
    open_e, multi_e = check_closed(parts_after)
    print(f"result: open edges {open_e}, edges on more than two faces {multi_e}")
    report["_settings"] = dict(
        bend_radius_diameters=args.bend_radius,
        straight_diameters=args.straight,
        source=str(src),
        open_edges=open_e,
        nonmanifold_edges=multi_e,
        nonmanifold_edges_in_source=multi0,
    )
    (dst / "extensions.json").write_text(json.dumps(report, indent=1))
    # The extensions must close exactly and add no non-manifold edge; edges already in the source are reported.
    if open_e or multi_e > multi0:
        raise SystemExit("the extended surface has open or new non-manifold edges")


if __name__ == "__main__":
    main()
