# kicad-idf-export

Write **IDF 3.0** (`.emn` board + `.emp` library) from a KiCad `.kicad_pcb` **on the command line**.

KiCad can export IDF only from the PCB Editor (File → Export → IDF). `kicad-cli` has no IDF command (not in 9.0, and
not in the [10.0 CLI reference](https://docs.kicad.org/10.0/en/cli/cli.html) either), so you can't script it. This tool reads the board with KiCad's own `pcbnew` Python module and writes the two IDF files, so the
board-to-MCAD step can run in a script, in CI, or inside an AI agent's loop.

It was written for a CubeSat demo: seven boards designed in KiCad and imported into
**Onshape PCB Studio** ("Import ECAD files" → IDF 3.0), then synced into Onshape as a Part Studio and Assembly per
board. Every board revision went through the same export and import. It should work with any MCAD tool that reads IDF 3.0.

> Not affiliated with or endorsed by the KiCad project. "KiCad" is used here only to say what the tool works with.

## Requirements

- KiCad 9 (tested with **KiCad 9.0.5** on macOS). KiCad 8 and 10 should work but are untested; reports welcome. No other packages.
- Run it with **the Python that ships with KiCad**, because that one has `pcbnew`:
  - macOS: `/Applications/KiCad/KiCad.app/Contents/Frameworks/Python.framework/Versions/Current/bin/python3`
  - Linux: usually the system `python3` once KiCad is installed from your package manager
  - Windows: `C:\Program Files\KiCad\9.0\bin\python.exe`

The `kicad-idf-export` wrapper finds it for you on macOS and Linux (or set `KICAD_PYTHON`).

## Usage

```sh
./kicad-idf-export my_board.kicad_pcb -o out/my_board --heights heights.example.csv -t "My Board rev B"
# -> out/my_board.emn, out/my_board.emp, out/my_board.json (report)
```

| option | what it does |
|---|---|
| `-o, --out` | output path without extension (default: next to the board) |
| `-t, --title` | board name in the IDF header (default: the file name) |
| `--heights FILE` | CSV height rules, `pattern,height_mm[,note]` (see below) |
| `--default-height` | height when nothing else matches (1.5 mm) |
| `--omit R1,J5` | leave these references out, e.g. a connector you model natively in MCAD |
| `--skip` | footprint-name prefixes that are holes only (default `MountingHole,Fiducial`); their drills are still written |
| `--vias` | also write vias as drilled holes (off by default: big files that MCAD rarely needs) |
| `--report` | JSON report path (default `<out>.json`; `-` = none) |

## What goes into the files

- **Board outline**: Edge.Cuts, as KiCad's own board polygon. Arcs become short segments, and inner cutouts (slots,
  windows) become IDF cutout loops. Origin = lower-left corner of the outline, Y up (KiCad's Y points down), millimeters.
- **Drilled holes**: every pad drill. Plated holes carry their component reference; non-plated holes are `MTG`.
- **Placement**: each footprint with its reference, X/Y, rotation and side (`TOP`/`BOTTOM`).
- **Library**: one outline per footprint name: the courtyard (else pads and graphics) at 0°, plus a height.

### Component heights

IDF needs a height for every package and KiCad doesn't store one, so the first match wins:

1. a **`Height` field** on the footprint (`1.2` or `1.2mm`), set in KiCad's footprint properties
2. a rule in `--heights` (a footprint-name prefix or substring)
3. `--default-height`

The report lists which rule set each height, and the tool warns about packages that got the default, so
placeholders are easy to find. `heights.example.csv` holds **nominal** package heights for a first pass; replace them
with the datasheet maximum for your exact parts before you check clearances.

## Limits

- One board per file. On a panel with several outlines, only the largest is exported (with a warning).
- Package outlines are rectangles (the courtyard's bounding box), not true body shapes. That's enough for PCB Studio
  to place a box per component; map detailed vendor models in your MCAD tool.
- No keep-outs, placement groups or `.OTHER_OUTLINE` sections.
- `pcbnew` prints a harmless wxWidgets assert when loaded without the GUI; the wrapper filters it out.

## License

**GPL-3.0-or-later**, the same license as KiCad, because this program uses KiCad's `pcbnew` module. See
[LICENSE](LICENSE). The IDF files it writes are your design data and aren't covered by this license.

Issues and pull requests are welcome. If you'd rather have IDF export in `kicad-cli` itself, that request belongs
with the KiCad project: https://gitlab.com/kicad/code/kicad/-/issues
