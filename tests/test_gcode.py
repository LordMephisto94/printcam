import io

import gcode_model as gm

SQUARE = [(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]


def gcode(start, absolute_e=False):
    e, out = 0, start + "G92 E0\n;LAYER_CHANGE\nG1 Z0.2\n;TYPE:Outer wall\nG1 X0 Y0\n"
    for x, y in SQUARE[1:]:
        e = e + 0.4 if absolute_e else 0.4
        out += f"G1 X{x} Y{y} E{e:.2f}\n"
    return io.BytesIO(out.encode())


def outline(f):
    paths = [p for p in gm.read_paths(f) if p]
    assert len(paths) == 1, "the wall was broken up"
    layer, z, kind = paths[0][:3]
    assert (layer, z, kind) == (1, 0.2, gm.OUTER)
    return [p[:2] for p in paths[0][5]]


def test_relative_extrusion_survives_g90():
    for start in ("M83\nG90\n", "G90\nM83\n", "M83\nG91\nG90\n"):
        assert outline(gcode(start)) == SQUARE


def test_absolute_extrusion():
    assert outline(gcode("G90\nM82\n", absolute_e=True)) == SQUARE


def test_simplify_stays_close():
    line = [(x / 10, 0.001 * (x % 2), x) for x in range(100)]
    assert gm.simplify(line, 0.03) == [line[0], line[-1]]
