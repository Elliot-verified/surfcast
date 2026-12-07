#!/usr/bin/env python3
"""Casing (sleeve) for the large wave plate, printable on a Bambu Lab X1 Carbon.

The casing is a box with a solid 3 mm floor, four walls and an open top. The wave stands
on the floor inside it, with 3 mm of clearance on every side and 3 mm above its tip.

Geometry comes from wave_L (uploaded as wave_plate_v1_project.3mf): footprint 89.1 x 70.8 mm,
height 180 mm, measured from its mesh bounds. Its outline leans with height, so the cavity is
sized to the full bounding box, which covers every height.

Outputs (written next to this script):
  wave_L_casing.stl                 mesh, for checking in any viewer
  wave_L_casing_8.6mm.gcode         plain G-code body with the printer's own start and end blocks
  wave_L_casing_8.6mm.gcode.3mf     the file to send to the printer (Bambu Studio / printer "Print")

Start and end blocks, printer settings and the 3MF layout come from the repo's wave S print
(same X1 Carbon, 0.4 nozzle, PLA profile). Only the body is generated here.
Run with the venv that has trimesh, manifold3d and numpy installed.
"""
import hashlib, io, math, re, zipfile
from pathlib import Path

import manifold3d as m3
import numpy as np
import trimesh

HERE = Path(__file__).resolve().parent
SRC_3MF = HERE.parent / "wave_S_8.6mm.gcode.3mf"   # donor for start/end G-code and printer metadata

# ---- wave L (measured) ----
WAVE_X, WAVE_Y, WAVE_Z = 89.1, 70.8, 180.0
# ---- casing ----
CLEAR    = 3.0          # clearance each side of the wave envelope
TOP_CLR  = 3.0          # space above the wave tip
FLOOR    = 3.0          # solid bottom
WALL_N   = 4            # perimeter loops per wall
LW       = 0.42         # extrusion width (0.4 nozzle)
LH       = 0.20         # layer height
CX, CY   = 128.0, 128.0 # centre of the X1 Carbon bed (256 x 256)
FIL_D    = 1.75
FIL_DENS = 1.26         # g/cm3, same value the donor profile uses
FIL_AREA = math.pi * (FIL_D / 2) ** 2
E_PER_MM = LH * LW / FIL_AREA

INNER_X = WAVE_X + 2 * CLEAR
INNER_Y = WAVE_Y + 2 * CLEAR
WALL    = WALL_N * LW
OUTER_X = INNER_X + 2 * WALL
OUTER_Y = INNER_Y + 2 * WALL
H       = FLOOR + WAVE_Z + TOP_CLR
N_LAYERS = round(H / LH)
X0, X1 = CX - OUTER_X / 2, CX + OUTER_X / 2
Y0, Y1 = CY - OUTER_Y / 2, CY + OUTER_Y / 2

# speeds, mm/min
F_OUTER, F_INNER, F_FILL, F_FIRST, F_TRAVEL, F_Z = 3000, 4500, 4800, 1800, 12000, 1200


def build_mesh():
    """Watertight casing: outer box minus cavity, open at the top."""
    outer = m3.Manifold.cube([OUTER_X, OUTER_Y, H]).translate([X0, Y0, 0])
    cavity = m3.Manifold.cube([INNER_X, INNER_Y, H - FLOOR + 1]).translate(
        [CX - INNER_X / 2, CY - INNER_Y / 2, FLOOR])
    me = (outer - cavity).to_mesh()
    t = trimesh.Trimesh(np.asarray(me.vert_properties)[:, :3], np.asarray(me.tri_verts))
    t.merge_vertices()
    return t


class Gcode:
    def __init__(self):
        self.lines, self.pos, self.length, self.time = [], None, 0.0, 0.0

    def add(self, s):
        self.lines.append(s)

    def _travel(self, x, y):
        if self.pos is None or math.dist(self.pos, (x, y)) < 1e-6:
            self.pos = (x, y)
            return
        d = math.dist(self.pos, (x, y))
        if d > 2.0:  # retract over longer hops so nothing oozes across the walls
            self.add("G1 E-0.6 F1800")
        self.add(f"G1 X{x:.3f} Y{y:.3f} F{F_TRAVEL}")
        self.time += d / (F_TRAVEL / 60)
        if d > 2.0:
            self.add("G1 E0.6 F1800")
        self.pos = (x, y)

    def path(self, pts, feed):
        """Extruded polyline through pts (first point is reached by travel)."""
        self._travel(*pts[0])
        for x, y in pts[1:]:
            d = math.dist(self.pos, (x, y))
            e = d * E_PER_MM
            self.add(f"G1 X{x:.3f} Y{y:.3f} E{e:.5f} F{feed}")
            self.length += d
            self.time += d / (feed / 60)
            self.pos = (x, y)


def rect_loop(inset):
    a, b, c, d = X0 + inset, Y0 + inset, X1 - inset, Y1 - inset
    return [(a, b), (c, b), (c, d), (a, d), (a, b)]


def fill_serpentine(layer_n, inset):
    """Solid infill for a floor layer: parallel lines, 0.42 mm apart, rotated 90 deg each layer."""
    lo_x, hi_x = X0 + inset, X1 - inset
    lo_y, hi_y = Y0 + inset, Y1 - inset
    pts = []
    if layer_n % 2:  # lines along X, stepped in Y
        n = math.ceil((hi_y - lo_y) / LW) + 1
        for i, y in enumerate(np.linspace(lo_y, hi_y, n)):
            xs = (lo_x, hi_x) if i % 2 == 0 else (hi_x, lo_x)
            pts += [(xs[0], y), (xs[1], y)]
    else:            # lines along Y, stepped in X
        n = math.ceil((hi_x - lo_x) / LW) + 1
        for i, x in enumerate(np.linspace(lo_x, hi_x, n)):
            ys = (lo_y, hi_y) if i % 2 == 0 else (hi_y, lo_y)
            pts += [(x, ys[0]), (x, ys[1])]
    return pts


def body():
    g = Gcode()
    fill_inset = LW / 2 + (WALL_N - 1) * LW   # centreline of the innermost wall loop
    for n in range(1, N_LAYERS + 1):
        z = n * LH
        g.add(f";LAYER_CHANGE")
        g.add(f";Z:{z:.2f}")
        g.add(f";HEIGHT:{LH}")
        g.add(f"; layer num/total_layer_count: {n}/{N_LAYERS}")
        g.add(f"M73 L{n}")
        if n == 3:
            g.add("M106 S178")            # part fan on from the third layer
        g.add(f"G1 Z{z:.2f} F{F_Z}")
        first = n == 1
        feed_loop = lambda k: F_FIRST if first else (F_OUTER if k == 0 else F_INNER)
        # walls: inner loop first, outer last
        for k in range(WALL_N - 1, -1, -1):
            ins = LW / 2 + k * LW
            g.add(";TYPE:Outer wall" if k == 0 else ";TYPE:Inner wall")
            g.path(rect_loop(ins), feed_loop(k))
        if n <= FLOOR / LH:
            g.add(";TYPE:Solid infill")
            g.path(fill_serpentine(n, fill_inset), F_FIRST if first else F_FILL)
    return g


def read_donor():
    with zipfile.ZipFile(SRC_3MF) as z:
        gcode = z.read("Metadata/plate_1.gcode").decode("utf-8", errors="replace")
        names = z.namelist()
        files = {n: z.read(n) for n in names}
    lines = gcode.split("\n")
    head_end = next(i for i, l in enumerate(lines) if l.startswith("; layer num/total_layer_count: 1/"))
    foot_start = next(i for i, l in enumerate(lines) if l.startswith("M400 ; wait for buffer to clear"))
    return lines[:head_end], lines[foot_start:], files


def mesh_xml(mesh):
    v = "\n".join(f'     <vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>' for x, y, z in mesh.vertices)
    t = "\n".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in mesh.faces)
    return f'''<?xml version="1.0" encoding="UTF-8"?>
<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
 <metadata name="Application">surfcast casing generator</metadata>
 <resources>
  <object id="1" name="wave_L_casing" type="model">
   <mesh>
    <vertices>
{v}
    </vertices>
    <triangles>
{t}
    </triangles>
   </mesh>
  </object>
 </resources>
 <build>
  <item objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0" printable="1"/>
 </build>
</model>
'''


def main():
    mesh = build_mesh()
    assert mesh.is_watertight, "casing mesh is not watertight"
    mesh.export(HERE / "wave_L_casing.stl")

    # the wave must fit inside the cavity (its footprint and height, with clearance)
    cav_lo = np.array([CX - INNER_X / 2, CY - INNER_Y / 2, FLOOR])
    cav_hi = np.array([CX + INNER_X / 2, CY + INNER_Y / 2, H + 1])
    assert np.all(cav_hi - cav_lo >= np.array([WAVE_X, WAVE_Y, WAVE_Z]))

    g = body()
    head, foot, files = read_donor()
    foot = [re.sub(r"G1 Z180\.5", f"G1 Z{H + 3:.1f}", l) for l in foot]
    gcode = "\n".join(head + g.lines + foot) + "\n"
    (HERE / "wave_L_casing_8.6mm.gcode").write_text(gcode)

    bead_cm3 = g.length * LH * LW / 1000                      # extruded bead volume, mm3 -> cm3
    weight_g = bead_cm3 * FIL_DENS                            # g
    bbox = [X0, Y0, X1, Y1]
    md5 = hashlib.md5(gcode.encode()).hexdigest().upper()

    # 3MF: donor structure, with our casing model, our G-code and our bbox
    out = HERE / "wave_L_casing_8.6mm.gcode.3mf"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items():
            if name == "3D/3dmodel.model":
                data = mesh_xml(mesh).encode()
            elif name == "Metadata/plate_1.gcode":
                data = gcode.encode()
            elif name == "Metadata/plate_1.gcode.md5":
                data = md5.encode()
            elif name == "Metadata/plate_1.json":
                import json
                d = json.loads(data)
                d["bbox_all"] = bbox
                d["bbox_objects"] = [{"area": OUTER_X * OUTER_Y, "bbox": bbox, "id": 1,
                                      "layer_height": LH, "name": "wave_L_casing"}]
                data = json.dumps(d).encode()
            elif name == "Metadata/slice_info.config":
                s = data.decode()
                s = re.sub(r'key="weight" value="[^"]*"', f'key="weight" value="{weight_g:.2f}"', s)
                s = re.sub(r'used_g="[^"]*"', f'used_g="{weight_g:.2f}"', s)
                data = s.encode()
            z.writestr(name, data)

    print(f"outer {OUTER_X:.2f} x {OUTER_Y:.2f} x {H:.1f} mm | inner {INNER_X:.2f} x {INNER_Y:.2f} | "
          f"wall {WALL:.2f} | floor {FLOOR} | layers {N_LAYERS}")
    print(f"watertight {mesh.is_watertight} volume {mesh.volume/1000:.1f} cm3 | "
          f"filament {g.length/1000:.2f} m, {weight_g:.1f} g | est. body time {g.time/60:.0f} min")
    print(f"bed footprint x {X0:.2f}-{X1:.2f}  y {Y0:.2f}-{Y1:.2f}")


if __name__ == "__main__":
    main()
