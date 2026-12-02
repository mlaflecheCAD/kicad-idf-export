#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 mlaflecheCAD
# This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public
# License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later
# version. It is distributed WITHOUT ANY WARRANTY; see the LICENSE file. It uses KiCad's pcbnew module (GPL-3.0-or-later)
# and is not affiliated with or endorsed by the KiCad project.
"""kicad-idf-export: write IDF 3.0 (.emn board + .emp library) from a KiCad .kicad_pcb, on the command line.

KiCad 9 can export IDF only from the PCB Editor GUI (File > Export > IDF); kicad-cli has no IDF command.
This script reads the board with KiCad's own pcbnew Python module and writes the two IDF files, so the
export can run in scripts, CI or an agent loop. Tested with Onshape PCB Studio ("Import ECAD files").

Run it with the Python interpreter that ships with KiCad (it provides pcbnew), for example on macOS:
  /Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3 \
      kicad_idf_export.py my_board.kicad_pcb -o out/my_board

What goes into the files:
  board outline   Edge.Cuts, as KiCad's own board polygon (arcs become short segments); inner cutouts become IDF cutout loops
  drilled holes   every pad drill: PTH with its reference, NPTH as MTG; vias only with --vias
  placement       every footprint with its reference, X/Y, rotation and side (TOP/BOTTOM)
  library         one outline per footprint name: the footprint's courtyard (else pads + graphics) at 0 degrees,
                  and a height (see "Component heights" below)
Coordinates: millimeters, origin at the lower-left corner of the board outline, Y up (KiCad's Y points down).

Component heights (the IDF library needs one per package), first match wins:
  1. a "Height" field on the footprint (e.g. "1.2" or "1.2mm"), set in KiCad's footprint properties
  2. a rule in --heights FILE: CSV lines "pattern,height_mm[,note]"; pattern is a footprint-name prefix or substring
  3. --default-height (1.5 mm)
The report (--report, default <out>.json) lists which rule set each height, so placeholders are easy to find.
"""
import argparse, csv, datetime, json, os, re, sys

try:
    import pcbnew
except ImportError:
    sys.exit("pcbnew not found: run this with the Python that ships with KiCad (see the README).")

__version__ = "1.0.0"
mm = pcbnew.ToMM


def load_rules(path):
    rules = []
    if not path:
        return rules
    with open(path, newline="") as f:
        for row in csv.reader(f):
            if not row or row[0].strip().startswith("#"):
                continue
            rules.append((row[0].strip(), float(row[1]), (row[2].strip() if len(row) > 2 else "")))
    return rules


def field_height(fp):
    """Height from a footprint field named Height (KiCad 8/9 fields), or None."""
    try:
        for f in fp.GetFields():
            if f.GetName().strip().lower() == "height":
                m = re.match(r"\s*([0-9.]+)\s*(mm)?\s*$", f.GetText())
                if m:
                    return float(m.group(1))
    except Exception:
        pass
    return None


def height_of(fp, name, rules, default):
    h = field_height(fp)
    if h is not None:
        return h, "footprint Height field"
    for pat, hh, note in rules:
        if name.startswith(pat) or pat in name:
            return hh, f"rule '{pat}'" + (f" ({note})" if note else "")
    return default, "DEFAULT (no field or rule)"


def local_outline(fp):
    """Package outline in the footprint's own frame at 0 degrees, top side, IDF Y-up: (left, bottom, right, top)."""
    d = fp.Duplicate()
    if d.IsFlipped():
        d.Flip(d.GetPosition(), False)
    d.SetOrientationDegrees(0)
    d.SetPosition(pcbnew.VECTOR2I(0, 0))
    bb = None
    try:   # courtyard first: it is the package envelope the designer drew
        cy = d.GetCourtyard(pcbnew.F_CrtYd)
        if cy.OutlineCount():
            bb = cy.BBox()
            l, t, r, b = mm(bb.GetLeft()), mm(bb.GetTop()), mm(bb.GetRight()), mm(bb.GetBottom())
            if r - l > 0 and b - t > 0:
                return l, -b, r, -t
    except Exception:
        pass
    bb = d.GetBoundingBox(False, False)   # pads + graphics, no text
    return mm(bb.GetLeft()), -mm(bb.GetBottom()), mm(bb.GetRight()), -mm(bb.GetTop())


def chain_loop(chain, label, X0, YB, clockwise):
    """One closed IDF loop from a SHAPE_LINE_CHAIN, in the board frame, with the requested winding."""
    pts = [(mm(chain.CPoint(i).x) - X0, YB - mm(chain.CPoint(i).y)) for i in range(chain.PointCount())]
    if len(pts) < 3:
        return []
    area = sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))
    if (area < 0) != clockwise:   # area > 0 = counter-clockwise
        pts.reverse()
    pts.append(pts[0])
    return [f"{label} {x:.3f} {y:.3f} 0.000" for x, y in pts]


def skipped(fp, name, skip):
    """Holes-only footprints (mounting holes, fiducials) and board-only items are not components."""
    try:
        if fp.IsBoardOnly() or fp.IsExcludedFromPosFiles():
            return True
    except Exception:
        pass
    return any(name.startswith(p) for p in skip)


def export(pcb, out, title=None, rules=(), default_h=1.5, omit=(), vias=False, owner="ECAD", skip=("MountingHole", "Fiducial")):
    b = pcbnew.LoadBoard(pcb)
    poly = pcbnew.SHAPE_POLY_SET()
    if not b.GetBoardPolygonOutlines(poly) or poly.OutlineCount() == 0:
        raise SystemExit("No closed board outline on Edge.Cuts (KiCad DRC 'Board has malformed outline' will say why).")
    if poly.OutlineCount() > 1:
        print(f"warning: {poly.OutlineCount()} separate outlines (a panel?): exporting the largest one only", file=sys.stderr)
    idx = max(range(poly.OutlineCount()), key=lambda i: abs(poly.Outline(i).Area()))
    outer = poly.Outline(idx)
    bb = outer.BBox()
    X0, YB = mm(bb.GetLeft()), mm(bb.GetBottom())
    W, H = mm(bb.GetWidth()), mm(bb.GetHeight())
    inside = lambda x, y: mm(bb.GetLeft()) - 0.01 <= x <= mm(bb.GetRight()) + 0.01 and mm(bb.GetTop()) - 0.01 <= y <= mm(bb.GetBottom()) + 0.01
    thick = mm(b.GetDesignSettings().GetBoardThickness())
    title = title or os.path.splitext(os.path.basename(pcb))[0]
    stamp = datetime.datetime.now().strftime("%Y/%m/%d.%H:%M:%S")
    src = f"KiCad {pcbnew.Version()} via kicad-idf-export {__version__}"

    emn = [".HEADER", f'BOARD_FILE 3.0 "{src}" {stamp} 1', f'"{title}" MM', ".END_HEADER", f".BOARD_OUTLINE {owner}", f"{thick:.3f}"]
    emn += chain_loop(outer, 0, X0, YB, clockwise=False)
    for h in range(poly.HoleCount(idx)):
        emn += chain_loop(poly.Hole(idx, h), h + 1, X0, YB, clockwise=True)
    emn += [".END_BOARD_OUTLINE", ".DRILLED_HOLES"]

    U = lambda p: (mm(p.x) - X0, YB - mm(p.y))
    lib, place, holes, why = {}, [], 0, {}
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        x, y = mm(fp.GetPosition().x), mm(fp.GetPosition().y)
        if not inside(x, y) or ref in omit:
            continue
        for p in fp.Pads():
            if p.GetDrillSize().x <= 0:
                continue
            u, v = U(p.GetPosition())
            if p.GetAttribute() == pcbnew.PAD_ATTRIB_NPTH:
                emn.append(f"{mm(p.GetDrillSize().x):.3f} {u:.3f} {v:.3f} NPTH BOARD MTG UNOWNED")
            else:
                emn.append(f"{mm(p.GetDrillSize().x):.3f} {u:.3f} {v:.3f} PTH {ref} PIN {owner}")
            holes += 1
        name = str(fp.GetFPID().GetLibItemName())
        if skipped(fp, name, skip):
            continue
        h, basis = height_of(fp, name, rules, default_h)
        if name not in lib:
            lib[name] = (local_outline(fp), h)
            why[name] = [round(h, 3), basis]
        side = "BOTTOM" if fp.IsFlipped() else "TOP"
        u, v = U(fp.GetPosition())
        place += [f'"{name}" "{name}" "{ref}"', f"{u:.3f} {v:.3f} 0.000 {fp.GetOrientationDegrees() % 360:.3f} {side} PLACED"]
    if vias:
        for t in b.GetTracks():
            if t.GetClass() == "PCB_VIA" and inside(mm(t.GetPosition().x), mm(t.GetPosition().y)):
                u, v = U(t.GetPosition())
                emn.append(f"{mm(t.GetDrillValue()):.3f} {u:.3f} {v:.3f} PTH BOARD VIA {owner}")
                holes += 1
    emn += [".END_DRILLED_HOLES", ".PLACEMENT"] + place + [".END_PLACEMENT"]

    emp = [".HEADER", f'LIBRARY_FILE 3.0 "{src}" {stamp} 1', ".END_HEADER"]
    for name, ((l, bo, r, t), h) in sorted(lib.items()):
        emp += [".ELECTRICAL", f'"{name}" "{name}" MM {h:.3f}', f"0 {l:.3f} {bo:.3f} 0.000", f"0 {r:.3f} {bo:.3f} 0.000",
                f"0 {r:.3f} {t:.3f} 0.000", f"0 {l:.3f} {t:.3f} 0.000", f"0 {l:.3f} {bo:.3f} 0.000", ".END_ELECTRICAL"]

    os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
    open(out + ".emn", "w").write("\n".join(emn) + "\n")
    open(out + ".emp", "w").write("\n".join(emp) + "\n")
    return {"board": title, "source": os.path.abspath(pcb), "outline_mm": [round(W, 3), round(H, 3)], "thickness_mm": round(thick, 3),
            "cutouts": poly.HoleCount(idx), "drilled_holes": holes, "components": len(place) // 2, "packages": len(lib),
            "default_heights": sorted(k for k, v in why.items() if v[1].startswith("DEFAULT")), "heights": why,
            "files": [out + ".emn", out + ".emp"]}


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kicad-idf-export", description="Write IDF 3.0 (.emn/.emp) from a KiCad board, without the GUI.")
    ap.add_argument("pcb", help="input .kicad_pcb")
    ap.add_argument("-o", "--out", help="output path without extension (default: next to the board)")
    ap.add_argument("-t", "--title", help="board name in the IDF header (default: file name)")
    ap.add_argument("--heights", help="CSV of height rules: pattern,height_mm[,note]")
    ap.add_argument("--default-height", type=float, default=1.5, help="height in mm when no field or rule matches (default 1.5)")
    ap.add_argument("--omit", default="", help="comma-separated references to leave out (e.g. parts modeled natively in MCAD)")
    ap.add_argument("--skip", default="MountingHole,Fiducial", help="footprint-name prefixes that are holes only, not components (their drills are still written)")
    ap.add_argument("--vias", action="store_true", help="also write vias as drilled holes (off: large files, rarely wanted in MCAD)")
    ap.add_argument("--report", help="write a JSON report here (default <out>.json; '-' = stdout only)")
    ap.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    a = ap.parse_args(argv)
    out = a.out or os.path.splitext(a.pcb)[0]
    rep = export(a.pcb, out, a.title, load_rules(a.heights), a.default_height,
                 {r.strip() for r in a.omit.split(",") if r.strip()}, a.vias, skip=tuple(x.strip() for x in a.skip.split(",") if x.strip()))
    if a.report != "-":
        json.dump(rep, open(a.report or out + ".json", "w"), indent=1)
    print(json.dumps({k: rep[k] for k in ("board", "outline_mm", "cutouts", "components", "packages", "drilled_holes", "files")}))
    if rep["default_heights"]:
        print(f"note: {len(rep['default_heights'])} package(s) got the default height; add a Height field or a --heights rule", file=sys.stderr)


if __name__ == "__main__":
    main()
