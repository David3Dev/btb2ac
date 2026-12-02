# btb2ac - Bob's Track Builder (rFactor export) -> Assetto Corsa

Converts the **rFactor-tab** export of Bob's Track Builder (BTB) into a ready-to-test Assetto Corsa (AC1) track folder.
Pure Python 3.8+, **no extra packages, no Blender, no ksEditor** - the KN5 is written directly.

```
python btb2ac.py "E:\Documenti\btb exports\MottaVisconti.zip" --verify
python btb2ac.py "E:\Documenti\btb exports\rFactorExport" --name mottavisconti --title "Motta Visconti" --author you
```
Input: the export folder (or a .zip of it) containing `GameData\Locations\<track>\<layout>\*.scn/.gmt/.aiw/.tdf/.gdb` + textures.
Output (default `.\ac_tracks\<name>\`): copy that folder to `...\steamapps\common\assettocorsa\content\tracks\` (keep the folder name = kn5 name).

| option | meaning |
|---|---|
| `--name` | AC track id and kn5 name (default: export folder name, lower-case) |
| `--title`, `--author` | text shown in the AC menu (`ui/ui_track.json`) |
| `--spawn-height` | lift of AC_START/AC_PIT above the road, default 1.0 m |
| `--double-sided alpha|all|none` | duplicate back faces of two-sided materials (default: only alpha-tested ones: fences, trees) |
| `--hotlap-distance` | metres before the finish line for the hotlap start (default 30) |
| `--walls proxy|face|double|none` | collision method (default `proxy`: simplified hidden collision walls) |
| `--collision-range` | proxy mode: only objects within this distance (m) of the racing line get collision (default 120) |
| `--steep-faces-as-walls` | turn near-vertical faces of driveable objects into WALL (default off) |
| `--description --tags --country --city --lat --lon --run --length --width --pitboxes --preview --outline` | track metadata / images (empty = automatic) |
| `--no-ai`, `--ai-spacing` | skip / tune the generated AI lines |
| `--no-pit-limiter`, `--pit-zone gates|full`, `--pit-width` | pit lane road marking for the speed limiter |
| `--no-sections` | do not write `data/sections.ini` |
| `--no-cameras`, `--camera-height` | skip the trackside cameras / raise them by N metres |
| `--verify` | re-reads the written KN5 and checks its structure |

## GUI
Double-click **`BTB2AC.pyw`** (or run `pythonw BTB2AC.pyw`). Choose the BTB export folder or .zip, check the track ID / display name,
choose where the track folder should be created, press **Convert**. It uses the native Windows controls (tkinter/ttk - no extra packages)
and runs the conversion in the background; the log shows the same report as the command line.

## Building an .exe later (not done yet)
PyInstaller cannot cross-build, so this has to run on Windows: `pip install pyinstaller`, then
`pyinstaller --windowed --name BTB2AC BTB2AC.pyw` (add `--onefile` for a single file). Untested so far.
Unsigned PyInstaller .exe files are often flagged by antivirus heuristics; the folder build (without `--onefile`) is the safer choice.

## Track details tab
The second tab edits `ui/ui_track.json` and the images: display name, author, description, tags, country, city, latitude/longitude,
direction, length, width, pit boxes, preview image and outline image (PNG). Empty length/width/direction/pit boxes are measured from the AI line;
without images, an outline and a preview are generated from the AI line.

## Trackside cameras
The rFactor `.cam` file is converted to `data/cameras.ini` (one camera set, "TV 1"): `TrackingCam` -> a camera that follows the car (`IS_FIXED=0`),
`StaticCam` -> a fixed camera (`IS_FIXED=1`) with its aim taken from the rFactor orientation; `Fov` -> `MIN_FOV`/`MAX_FOV`.
`IN_POINT`/`OUT_POINT` (0..1 along the AI line, finish line = 0) are derived from each camera's activation location and radius along the AIW racing line and
joined into one continuous series. **AC only switches track cameras when the track has an AI line** (record it in-game), and the points assume the AI line starts at
the finish line. `--camera-height` raises all cameras, `--no-cameras` skips them. BTB writes its camera heights *below* the ground (every camera of the sample export was 0.4-10 m underground), so cameras below the surface are lifted to ground + |y| (at least 1.5 m) and their pitch is mirrored; `--keep-camera-heights` turns this off. Orientation and FOV conventions are inferred from the ISI/Studio 397 camera docs, not tested in AC.

## AI lines and pit lane
`ai/fast_lane.ai` (and a copy as `data/ideal_line.ai`) is generated from the AIW racing line (branch 0): Catmull-Rom smoothed, resampled every 2.5 m, starting at the
finish line, with side distances from the AIW widths and a curvature-based speed profile. `ai/pit_lane.ai` follows the AIW pit-lane branch from just before the
entry to just after the exit. The binary layout (version 7) follows the open-source AssettoServer parser; AC itself is untested. If AC crashes or the AI behaves
oddly, delete the `ai` folder content (or use `--no-ai`) and record the lines in-game. `--ai-spacing` sets the point spacing.
The pit speed limiter works through a surface with `IS_PITLANE=1` (`PIT` in `surfaces.ini`) on road meshes named `<n>PIT`: road triangles under the pit-lane path between
the `xpitin` and `xpitout` gates (never under the racing line) are named `PIT`. `--pit-zone full` uses the whole pit-lane path, `--pit-width` sets the width, `--no-pit-limiter` skips it.

## Sectors
The `xsector` gates are projected onto the AIW racing line and written to `data/sections.ini` (`[SECTION_n]` with `IN`/`OUT` as 0..1 fractions of the
AI line, finish line = 0, `TEXT=Sector n`). As with the cameras, AC only uses these positions once the track has an AI line, and they assume it starts at the
finish line; after recording the AI line you can fine-tune the values (the AI app in AC shows the current spline position). `--no-sections` skips them.

## What is automated
* all GMT meshes -> one KN5 (merged per material / surface / 250 m cell, <= 60 000 vertices per mesh), textures embedded
* rFactor (left-handed) -> AC (right-handed) conversion incl. normals and triangle winding
* drivable surfaces named `<n>ROAD`, `<n>RUMBLE`, `<n>GRASS`, `<n>GRAVEL`, `<n>SAND` from the TDF; collidable objects -> `<n>WALL`
* markers from the AIW: `AC_START_0..31`, `AC_PIT_0..15`, `AC_HOTLAP_START_0`, `AC_TIME_0_L/R` (from `xfinish.gmt`)
* `models.ini`, `data/surfaces.ini` (starting values), `ui/ui_track.json`, `ui/outline.png`, `ui/preview.png` (outline placeholder)
* `conversion_report.txt` with counts, mappings and warnings, and `node_map.txt` (KN5 node -> material, triangles, source BTB objects; hidden collision nodes are marked) for debugging

## What is still manual
1. **AI line** - generated from the AIW racing line (see below). Record your own in-game if you want a better one; it replaces the generated file.
2. Checking / tuning `data/surfaces.ini` (grip values, sounds) and the look of materials (everything uses `ksPerPixel`, no bump/specular maps yet).
3. Optional extras: cameras, sectors (`sections.ini`), pit-lane surface, map.png.

## Assumptions made from the sample (please report anything that looks wrong)
* GMT layout reverse-engineered from BTB output (offsets are relative to byte 4; mesh blocks 132 bytes; streams: pos/normal/colour + 4 UV sets).
* rF1 material flags `0x20` / `0x800` are treated as "may use alpha / two-sided"; whether a material is cut-out, blended or opaque is decided from the real alpha channel of its DDS texture (inferred, not documented).
* Collision: only instances flagged `CollTarget` (walls, barriers, objc_, sobj_...) or `HATTarget` (ground) are physical, exactly like in rFactor. Following AC modding practice (`WALL` is the engine's built-in mesh collider; colliders must be simple, single-sided, facing the track and not overlapping), collidable objects keep their normal visual mesh and get a separate, hidden, simplified collision mesh: closed solids keep only the faces toward the driving line, open surfaces are flipped to face it, tops/bottoms are dropped, far-away objects (`--collision-range`) are skipped and overlapping duplicates are removed. `--walls face|double|none` keeps the old behaviour (using the objects themselves). Driveable objects (BTB's "driveable" flag = `HATTarget`, e.g. kerbs and sidewalks) keep their full mesh as drivable ground (ROAD/RUMBLE/GRASS from the TDF); `--steep-faces-as-walls` optionally turns their near-vertical faces into WALL (off by default - it makes kerbs behave like walls).
* Spawn nodes: local Y up, local Z along the start direction (per AC Mods forum). The AIW yaw sign is checked against the racing line (waypoint branch 0 only - the AIW also contains pit-lane, grid and pit-box points). `AC_HOTLAP_START_0` is placed 30 m before the finish line.
* AC KN5 v5 layout follows the open-source Blender exporter (moppius/blender-assetto-corsa-tools, GPL-3.0).
* Not handled: animated/moveable objects, sky, RBR/Racer/DirectX exports, lights, cameras.

## If AC does not load the track
Send `Documents\Assetto Corsa\logs\log.txt` (and Content Manager's error text) - spawn-point problems and surface-key problems are the usual suspects.
