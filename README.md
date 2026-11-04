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
| `--walls face|double|none` | how collision walls are oriented (default `face`) |
| `--keep-steep-ground` | keep near-vertical faces of driveable objects as ROAD/RUMBLE |
| `--description --tags --country --city --lat --lon --run --length --width --pitboxes --preview --outline` | track metadata / images (empty = automatic) |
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

## What is automated
* all GMT meshes -> one KN5 (merged per material / surface / 250 m cell, <= 60 000 vertices per mesh), textures embedded
* rFactor (left-handed) -> AC (right-handed) conversion incl. normals and triangle winding
* drivable surfaces named `<n>ROAD`, `<n>RUMBLE`, `<n>GRASS`, `<n>GRAVEL`, `<n>SAND` from the TDF; collidable objects -> `<n>WALL`
* markers from the AIW: `AC_START_0..31`, `AC_PIT_0..15`, `AC_HOTLAP_START_0`, `AC_TIME_0_L/R` (from `xfinish.gmt`)
* `models.ini`, `data/surfaces.ini` (starting values), `ui/ui_track.json`, `ui/outline.png`, `ui/preview.png` (outline placeholder)
* `conversion_report.txt` with counts, mappings and warnings, and `node_map.txt` (KN5 node -> material, triangles, source BTB objects) for debugging

## What is still manual
1. **AI line** - not generated. Record it in-game with AC's built-in AI-line recorder (AC Mods forum: "how can i make AI path"). Without it you can still drive Practice/Hotlap.
2. Checking / tuning `data/surfaces.ini` (grip values, sounds) and the look of materials (everything uses `ksPerPixel`, no bump/specular maps yet).
3. Optional extras: cameras, sectors (`sections.ini`), pit-lane surface, map.png.

## Assumptions made from the sample (please report anything that looks wrong)
* GMT layout reverse-engineered from BTB output (offsets are relative to byte 4; mesh blocks 132 bytes; streams: pos/normal/colour + 4 UV sets).
* rF1 material flags `0x20` / `0x800` are treated as "may use alpha / two-sided"; whether a material is cut-out, blended or opaque is decided from the real alpha channel of its DDS texture (inferred, not documented).
* Collision: only instances flagged `CollTarget` (walls, barriers, objc_) or `HATTarget` (ground) become physical, exactly like in rFactor. BTB's wall meshes are single-sided and about half of them face away from the track (rFactor collides on both sides, AC only on the facing side), so by default each wall mesh is flipped to face the nearest driving line (`--walls face`; `double` adds reversed copies, `none` leaves them as exported). Near-vertical faces of driveable objects (kerbs, sidewalks) become WALL while their tops stay driveable (`--keep-steep-ground` turns this off).
* Spawn nodes: local Y up, local Z along the start direction (per AC Mods forum). The AIW yaw sign is checked against the racing line (waypoint branch 0 only - the AIW also contains pit-lane, grid and pit-box points). `AC_HOTLAP_START_0` is placed 30 m before the finish line.
* AC KN5 v5 layout follows the open-source Blender exporter (moppius/blender-assetto-corsa-tools, GPL-3.0).
* Not handled: animated/moveable objects, sky, RBR/Racer/DirectX exports, lights, cameras.

## If AC does not load the track
Send `Documents\Assetto Corsa\logs\log.txt` (and Content Manager's error text) - spawn-point problems and surface-key problems are the usual suspects.
