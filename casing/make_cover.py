#!/usr/bin/env python3
"""Lift-off cover for one Kinetic Surf Report rod: stand, rod, large wave plate and electronics.

The cover is an open-bottom box that drops over the whole assembly. It is longer than the
X1 Carbon bed, so it is made as two halves that meet in the middle:

  half A : plain
  half B : four tongues at the open end that slide inside half A and keep the halves in line

Each half has an end wall with a rod slot open to the table (so the cover lifts straight up
with the rod poking out, and cables can leave through it), vent slots high on both side walls,
a foot flange along the bottom of each side wall, and a handle on the roof.

Cover coordinates: x along the rod, y across, z up, table at z = 0, end wall at x = 0.
Each half prints standing on its end wall (print Z = cover x), with no supports:
the handle legs and the tongue roots are 45 degree ramps, and vent slots bridge only 3 mm.

Sizes come from stand.py (rod axis 75 above the table, base 70 wide) and the wave L mesh
(180 long on the rod, swings 62.6 about it). The stand-to-stand length is an estimate
(about 300 mm), so the inside is 400 long to leave room for the ESP32 and ULN2003 boards.

Outputs, next to this script:
  cover_half_A.stl, cover_half_B.stl                    print-oriented meshes
  cover_half_A.gcode.3mf, cover_half_B.gcode.3mf        print files for the X1 Carbon
  cover_preview.png                                     picture of the assembled cover

The G-code body is made by the small slicer in this file (concentric walls only). The printer
start and end blocks and the 3MF layout are taken from the repo's wave S print.
Needs numpy, manifold3d, trimesh and matplotlib.
"""
import hashlib, json, math, re, shutil, zipfile
from pathlib import Path

import manifold3d as m3
import numpy as np
import trimesh

HERE = Path(__file__).resolve().parent
DONOR = HERE.parent / "wave_S_8.6mm.gcode.3mf"

# ---------------- what has to fit inside ----------------
AXIS_H   = 75.0     # rod centre above the table (stand.py)
SWING    = 62.6     # wave L, furthest point from the rod axis (measured from its mesh)
ROOM     = 9.4      # clearance beyond the swing, sides and top
IN_LEN   = 400.0    # inside length, both halves together
# ---------------- cover ----------------
LW, LH   = 0.42, 0.20
WALL     = 4 * LW   # 1.68, two loops from each face
END_T    = 2.4      # end wall, 12 solid layers
FLANGE_W = 8.0
FLANGE_T = 6 * LW
ROD_SLOT = 14.0     # 8 mm rod with room to spare
VENT_H, VENT_PITCH, VENT_ROWS, VENT_Z0 = 3.0, 8.0, 6, 96.0
VENT_COLS = ((50.0, 92.0), (108.0, 150.0))        # x ranges in each half
HANDLE_H, HANDLE_GRIP, HANDLE_W, HANDLE_T = 32.0, 75.0, 24.0, 6.0
TAB_W, TAB_T, TAB_ROOT, TAB_OUT, TAB_GAP = 30.0, 4 * LW, 18.0, 12.0, 0.3

HALF_IN_W = SWING + ROOM                 # 72 inside half width
IN_H      = AXIS_H + SWING + ROOM        # 147 inside height
HALF_W    = HALF_IN_W + WALL
TOP       = IN_H + WALL
LHALF     = END_T + IN_LEN / 2           # one half, end wall to joint

# ---------------- printer ----------------
BED = 256.0
FIL_AREA = math.pi * (1.75 / 2) ** 2
FIL_DENS = 1.26
E_PER_MM = LH * LW / FIL_AREA
F_FIRST, F_OUTER, F_INNER, F_TRAVEL, F_Z = 1800, 3600, 6000, 15000, 1200
RETRACT = 0.8


def box(x0, x1, y0, y1, z0, z1):
    return m3.Manifold.cube([x1 - x0, y1 - y0, z1 - z0]).translate([x0, y0, z0])


def prism(points, width, matrix):
    """Extrude a polygon drawn in (x, u) along v, then place it with a 3x4 matrix."""
    return m3.Manifold.extrude(m3.CrossSection([points]), width).transform(np.array(matrix, float))


def handle():
    a = (LHALF - (2 * HANDLE_H + HANDLE_GRIP)) / 2
    h, g, leg = HANDLE_H, HANDLE_GRIP, 10.0
    outer = [(a, -1), (a, 0), (a + h, h), (a + h + g, h), (a + 2 * h + g, 0), (a + 2 * h + g, -1)]
    hi = h - HANDLE_T
    inner = [(a + leg, -2), (a + leg, 0), (a + leg + hi, hi), (a + 2 * h + g - leg - hi, hi),
             (a + 2 * h + g - leg, 0), (a + 2 * h + g - leg, -2)]
    cs = m3.CrossSection([outer[::-1]]) - m3.CrossSection([inner[::-1]])   # counter-clockwise
    m = [[1, 0, 0, 0], [0, 0, 1, -HANDLE_W / 2], [0, 1, 0, TOP]]          # (x, h, w) -> (x, w, z)
    return m3.Manifold.extrude(cs, HANDLE_W).transform(np.array(m, float))


def tongue(matrix):
    L, t = LHALF, TAB_T + TAB_GAP
    pts = [(L - TAB_ROOT - t, 0), (L, 0), (L, TAB_GAP), (L + TAB_OUT, TAB_GAP), (L + TAB_OUT, t), (L - TAB_ROOT, t)]
    return prism(pts, TAB_W, matrix)


def half(tongues):
    p = box(0, LHALF, -HALF_W, HALF_W, 0, TOP)
    p -= box(END_T, LHALF + 1, -HALF_IN_W, HALF_IN_W, -1, IN_H)
    for s in (-1, 1):                                                      # foot flanges
        y0, y1 = sorted((s * HALF_W, s * (HALF_W + FLANGE_W)))
        p += box(0, LHALF, y0, y1, 0, FLANGE_T)
    p += handle()
    if tongues:
        zt = AXIS_H - TAB_W / 2
        p += tongue([[1, 0, 0, 0], [0, -1, 0, HALF_IN_W], [0, 0, 1, zt]])  # +y wall
        p += tongue([[1, 0, 0, 0], [0, 1, 0, -HALF_IN_W], [0, 0, 1, zt]])  # -y wall
        for y0 in (-55.0, 25.0):                                           # roof
            p += tongue([[1, 0, 0, 0], [0, 0, 1, y0], [0, -1, 0, IN_H]])
    r = ROD_SLOT / 2                                                       # rod slot, open to the table
    p -= box(-1, END_T + 1, -r, r, -1, AXIS_H)
    p -= m3.Manifold.cylinder(END_T + 2, r, r, 64).rotate([0, 90, 0]).translate([-1, 0, AXIS_H])
    for xa, xb in VENT_COLS:                                               # vents through both side walls
        for i in range(VENT_ROWS):
            zc = VENT_Z0 + i * VENT_PITCH
            for s in (-1, 1):
                y0, y1 = sorted((s * (HALF_IN_W - 1), s * (HALF_W + 1)))
                p -= box(xa, xb, y0, y1, zc - VENT_H / 2, zc + VENT_H / 2)
    return p


def to_print(man):
    """Stand the half on its end wall and centre it on the bed: print (X, Y, Z) = cover (y, z, x)."""
    q = man.transform(np.array([[0, 1, 0, 0], [0, 0, 1, 0], [1, 0, 0, 0]], float))
    lo, hi = q.bounding_box()[:3], q.bounding_box()[3:]
    return q.translate([BED / 2 - (lo[0] + hi[0]) / 2, BED / 2 - (lo[1] + hi[1]) / 2, -lo[2]])


def to_trimesh(man):
    me = man.to_mesh()
    t = trimesh.Trimesh(np.asarray(me.vert_properties)[:, :3], np.asarray(me.tri_verts))
    t.merge_vertices()
    return t


# ---------------- slicer: concentric loops until the section is full ----------------
def poly_area(p):
    x, y = p[:, 0], p[:, 1]
    return 0.5 * abs(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1)))


def layer_loops(section):
    """[(k, polygon)] with k = 0 for the outermost loop."""
    out = []
    for k in range(400):
        polys = section.offset(-(LW / 2 + k * LW), m3.JoinType.Miter, 2.0).to_polygons()
        polys = [np.asarray(p) for p in polys]
        polys = [p for p in polys if len(p) >= 3 and poly_area(p) > 0.02]
        if not polys:
            break
        out += [(k, p) for p in polys]
    return out


class Writer:
    def __init__(self):
        self.lines, self.pos, self.retracted = [], None, True   # the start block ends retracted
        self.length = self.time = 0.0

    def add(self, s):
        self.lines.append(s)

    def travel(self, x, y):
        d = 0.0 if self.pos is None else math.dist(self.pos, (x, y))
        if self.pos is not None and d < 1e-4:
            return
        if not self.retracted and (self.pos is None or d > 1.5):
            self.add(f"G1 E-{RETRACT} F1800")
            self.retracted = True
        self.add(f"G1 X{x:.3f} Y{y:.3f} F{F_TRAVEL}")
        self.time += d / (F_TRAVEL / 60)
        self.pos = (x, y)

    def loop(self, poly, feed):
        start = 0 if self.pos is None else int(np.argmin(np.linalg.norm(poly - np.array(self.pos), axis=1)))
        pts = np.vstack([poly[start:], poly[:start], poly[start:start + 1]])
        self.travel(*pts[0])
        if self.retracted:
            self.add(f"G1 E{RETRACT} F1800")
            self.retracted = False
        self.add(f"G1 F{feed}")
        for x, y in pts[1:]:
            d = math.dist(self.pos, (x, y))
            if d < 1e-4:
                continue
            self.add(f"G1 X{x:.3f} Y{y:.3f} E{d * E_PER_MM:.5f}")
            self.length += d
            self.time += d / (feed / 60)
            self.pos = (x, y)


def slice_body(man):
    height = man.bounding_box()[5]
    n_layers = round(height / LH)
    w, marks = Writer(), []
    for n in range(1, n_layers + 1):
        z = n * LH
        marks.append((len(w.lines), w.time))
        w.add("; CHANGE_LAYER")
        w.add(f"; Z_HEIGHT: {z:.2f}")
        w.add(f"; LAYER_HEIGHT: {LH}")
        w.add(f"; layer num/total_layer_count: {n}/{n_layers}")
        w.add(f"M73 L{n}")
        w.add(f"M991 S0 P{n - 1} ;notify layer change")
        if n == 2:
            w.add("M106 S255")
        w.add(f"G1 Z{z:.2f} F{F_Z}")
        loops = layer_loops(man.slice(z - LH / 2))
        for k in sorted({k for k, _ in loops}, reverse=True):              # inside out, outer wall last
            w.add("; FEATURE: Outer wall" if k == 0 else "; FEATURE: Inner wall")
            w.add(f"; LINE_WIDTH: {LW}")
            todo = [p for kk, p in loops if kk == k]
            while todo:                                                    # nearest loop next
                if w.pos is None:
                    i = 0
                else:
                    i = min(range(len(todo)),
                            key=lambda j: np.min(np.linalg.norm(todo[j] - np.array(w.pos), axis=1)))
                w.loop(todo.pop(i), F_FIRST if n == 1 else (F_OUTER if k == 0 else F_INNER))
    total = w.time * 1.12                                                  # allowance for accelerations
    for idx, t in reversed(marks):                                         # progress for the printer screen
        w.lines.insert(idx, f"M73 P{int(100 * t / w.time)} R{int((total - t * 1.12) / 60)}")
    return w, n_layers, height, total


# ---------------- packaging ----------------
def donor_parts():
    with zipfile.ZipFile(DONOR) as z:
        files = {n: z.read(n) for n in z.namelist()}
    lines = files["Metadata/plate_1.gcode"].decode("utf-8", errors="replace").split("\n")
    head_end = next(i for i, l in enumerate(lines) if l.startswith("; layer num/total_layer_count: 1/"))
    foot_start = next(i for i, l in enumerate(lines) if l.startswith("M400 ; wait for buffer to clear"))
    return lines[:head_end], lines[foot_start:], files


def model_xml(mesh, name):
    v = "\n".join(f'     <vertex x="{x:.4f}" y="{y:.4f}" z="{z:.4f}"/>' for x, y, z in mesh.vertices)
    t = "\n".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>' for a, b, c in mesh.faces)
    return ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n'
            ' <metadata name="Application">surfcast cover generator</metadata>\n <resources>\n'
            f'  <object id="1" name="{name}" type="model">\n   <mesh>\n    <vertices>\n{v}\n    </vertices>\n'
            f'    <triangles>\n{t}\n    </triangles>\n   </mesh>\n  </object>\n </resources>\n'
            ' <build>\n  <item objectid="1" transform="1 0 0 0 1 0 0 0 1 0 0 0" printable="1"/>\n </build>\n</model>\n')


def package(name, man, mesh, thumb):
    w, n_layers, height, total = slice_body(man)
    head, foot, files = donor_parts()
    head = [re.sub(r"^; total layer number: \d+", f"; total layer number: {n_layers}", l) for l in head]
    head = [re.sub(r"^; max_z_height: [\d.]+", f"; max_z_height: {height:.2f}", l) for l in head]
    foot = [l.replace("G1 Z180.5", f"G1 Z{height + 0.5:.1f}") for l in foot]
    gcode = "\n".join(head + w.lines + foot) + "\n"
    weight = w.length * LH * LW / 1000 * FIL_DENS
    bb = man.bounding_box()
    bbox = [bb[0], bb[1], bb[3], bb[4]]
    out = HERE / f"{name}.gcode.3mf"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for fn, data in files.items():
            if fn == "3D/3dmodel.model":
                data = model_xml(mesh, name).encode()
            elif fn == "Metadata/plate_1.gcode":
                data = gcode.encode()
            elif fn == "Metadata/plate_1.gcode.md5":
                data = hashlib.md5(gcode.encode()).hexdigest().upper().encode()
            elif fn == "Metadata/plate_1.json":
                d = json.loads(data)
                d["bbox_all"] = bbox
                d["bbox_objects"] = [{"area": (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]), "bbox": bbox, "id": 1,
                                      "layer_height": LH, "name": name}]
                data = json.dumps(d).encode()
            elif fn == "Metadata/slice_info.config":
                s = data.decode()
                s = re.sub(r'key="weight" value="[^"]*"', f'key="weight" value="{weight:.2f}"', s)
                s = re.sub(r'key="prediction" value="[^"]*"', f'key="prediction" value="{int(total)}"', s)
                s = re.sub(r'used_g="[^"]*"', f'used_g="{weight:.2f}"', s)
                s = re.sub(r'used_m="[^"]*"', f'used_m="{w.length * E_PER_MM / 1000:.2f}"', s)
                s = re.sub(r'layer_ranges="[^"]*"', f'layer_ranges="0 {n_layers - 1}"', s)
                data = s.encode()
            elif fn.endswith(".png") and thumb is not None:
                data = thumb
            z.writestr(fn, data)
    print(f"{name}: print size {bb[3]-bb[0]:.1f} x {bb[4]-bb[1]:.1f} x {height:.1f} mm, {n_layers} layers, "
          f"{weight:.0f} g, about {total/3600:.1f} h, bed x {bb[0]:.1f}-{bb[3]:.1f} y {bb[1]:.1f}-{bb[4]:.1f}")
    return gcode


def preview(a, b):
    """Picture of the assembled cover. Returns PNG bytes, or None without matplotlib."""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from mpl_toolkits.mplot3d.art3d import Poly3DCollection
    except ImportError:
        return None
    b_placed = b.mirror([1, 0, 0]).translate([2 * LHALF, 0, 0])
    fig = plt.figure(figsize=(8, 8), dpi=64)
    ax = fig.add_subplot(projection="3d")
    light = np.array([-0.35, -0.6, 0.72])
    for man, col in ((a, np.array([0.30, 0.62, 0.85])), (b_placed, np.array([0.56, 0.78, 0.93]))):
        t = to_trimesh(man)
        v, f = trimesh.remesh.subdivide_to_size(t.vertices, t.faces, max_edge=8.0)   # small faces sort correctly
        t = trimesh.Trimesh(v, f, process=False)
        shade = 0.45 + 0.55 * np.clip(t.face_normals @ light, 0, 1)
        ax.add_collection3d(Poly3DCollection(t.vertices[t.faces], facecolors=np.outer(shade, col), edgecolor="none"))
    half_span = LHALF
    ax.set_xlim(0, 2 * LHALF); ax.set_ylim(-half_span, half_span); ax.set_zlim(-half_span + 90, half_span + 90)
    ax.set_box_aspect((1, 1, 1), zoom=1.55); ax.view_init(24, -62); ax.set_axis_off()
    fig.subplots_adjust(0, 0, 1, 1)
    path = HERE / "cover_preview.png"
    fig.savefig(path)
    plt.close(fig)
    return path.read_bytes()


def main():
    a, b = half(False), half(True)
    thumb = preview(a, b)
    for name, man in (("cover_half_A", a), ("cover_half_B", b)):
        pm = to_print(man)
        mesh = to_trimesh(pm)
        assert pm.status() == m3.Error.NoError and mesh.is_watertight and len(pm.decompose()) == 1, name
        bb = pm.bounding_box()
        assert bb[0] > 20 and bb[1] > 30 and bb[3] < BED - 5 and bb[4] < BED - 5 and bb[5] < 245, (name, bb)
        mesh.export(HERE / f"{name}.stl")
        package(name, pm, mesh, thumb)
    print(f"assembled cover: outside {2*LHALF:.1f} long x {2*(HALF_W+FLANGE_W):.1f} wide x {TOP+HANDLE_H:.1f} tall; "
          f"inside {IN_LEN:.0f} x {2*HALF_IN_W:.0f} x {IN_H:.0f}")


if __name__ == "__main__":
    main()
