"""Kinetic Surf Report - bench stand for one rod (v1). Print three sets for S, M and L.

Two parts per rod:
  motor end : base + motor plate + bearing cradle, joined by two side walls (a box around the coupler)
  far end   : base + bearing cradle
Both print upright exactly as they stand, no supports. x = along the rod, z = up. All dimensions in mm.
"""
import numpy as np, trimesh, manifold3d as m3

# ---------------- PARAMETERS ----------------
AXIS_H      = 75.0   # rod centre above the table (largest plate swings 62)
TOP         = AXIS_H + 14.0
BASE_T      = 4.0
WALL        = 3.0    # side walls and motor plate
HALF_W      = 29.0   # outer half-width of the box
BASE_HALF_W = 35.0
# 28BYJ-48, standard published dimensions (not measured)
EAR_SPACING = 35.0   # between the two mounting holes
SHAFT_OFF   = 8.0    # shaft is this far from the body centre
BOSS_SLOT   = 10.5   # clears the 9 mm boss around the shaft
EAR_HOLE    = 3.4    # M3 screw passes through, nut behind
# 608 bearing: 22 outer, 8 bore, 7 wide
BRG_SLOT    = 22.4   # drop-in width (prints about 0.3 smaller)
BRG_CHAN    = 7.4    # channel the bearing sits in
LIP         = 1.8    # lip each side that stops the bearing sliding along the rod
ROD_SLOT    = 15.0   # clears rod and inner race, catches the outer race
BRG_X0      = 32.0   # where the bearing wall starts, measured from the motor plate
FOOT_HOLE   = 4.5    # screw-down holes in the base
# --------------------------------------------
BRG_WALL = BRG_CHAN + 2 * LIP

def box(x0, x1, y0, y1, z0, z1):
    return m3.Manifold.cube([x1 - x0, y1 - y0, z1 - z0]).translate([x0, y0, z0])

def u_slot(x0, x1, width):
    """Slot open at the top with a round bottom centred on the rod axis."""
    r = width / 2
    cyl = m3.Manifold.cylinder(x1 - x0, r, r, 96).rotate([0, 90, 0]).translate([x0, 0, AXIS_H])
    return cyl + box(x0, x1, -r, r, AXIS_H, TOP + 1)

def bearing_wall(x0):
    w = box(x0, x0 + BRG_WALL, -HALF_W, HALF_W, BASE_T, TOP)
    w -= u_slot(x0 - 1, x0 + BRG_WALL + 1, ROD_SLOT)
    w -= u_slot(x0 + LIP, x0 + LIP + BRG_CHAN, BRG_SLOT)
    return w

def foot_holes(xs):
    h = m3.Manifold()
    for x in xs:
        for y in (-BASE_HALF_W + 6, BASE_HALF_W - 6):
            h += m3.Manifold.cylinder(BASE_T + 2, FOOT_HOLE / 2, FOOT_HOLE / 2, 32).translate([x, y, -1])
    return h

def motor_end():
    x_end = BRG_X0 + BRG_WALL
    p = box(-24, x_end + 14, -BASE_HALF_W, BASE_HALF_W, 0, BASE_T)
    p += box(0, WALL, -HALF_W, HALF_W, BASE_T, TOP)                       # motor plate
    for s in (-1, 1):                                                     # side walls
        y0, y1 = sorted((s * HALF_W, s * (HALF_W - WALL)))
        p += box(0, x_end, y0, y1, BASE_T, TOP)
    p += bearing_wall(BRG_X0)
    p -= u_slot(-1, WALL + 1, BOSS_SLOT)                                  # shaft slot in motor plate
    for y in (-EAR_SPACING / 2, EAR_SPACING / 2):                         # motor screws, body up or body down
        for dz in (-SHAFT_OFF, SHAFT_OFF):
            p -= m3.Manifold.cylinder(WALL + 2, EAR_HOLE / 2, EAR_HOLE / 2, 32).rotate([0, 90, 0]).translate([-1, y, AXIS_H + dz])
    p -= foot_holes((-17, x_end + 7))
    return p

def far_end():
    p = box(-14, BRG_WALL + 38, -BASE_HALF_W, BASE_HALF_W, 0, BASE_T)
    p += bearing_wall(0)
    # buttress leans away from the plate only, so the plate can sit close to the wall
    tri = m3.CrossSection([[(0, 0), (BRG_WALL + 30, 0), (BRG_WALL, TOP - BASE_T - 20), (0, TOP - BASE_T - 20)]])
    for s in (-1, 1):                                                     # buttress each side
        rib = m3.Manifold.extrude(tri, WALL).rotate([90, 0, 0]).translate([0, s * HALF_W if s > 0 else -HALF_W + WALL, BASE_T])
        p += rib
    p -= foot_holes((-7, BRG_WALL + 31))
    return p

def to_tm(man):
    me = man.to_mesh()
    t = trimesh.Trimesh(np.asarray(me.vert_properties)[:, :3], np.asarray(me.tri_verts)); t.merge_vertices(); return t

if __name__ == "__main__":
    for name, fn in (("stand_motor_end", motor_end), ("stand_far_end", far_end)):
        man = fn(); t = to_tm(man)
        t.export(name + ".3mf")
        print(name, man.status(), "watertight", t.is_watertight, "bodies", len(t.split()), "extents", t.extents.round(1), "solid cm3", round(t.volume / 1000, 1))
