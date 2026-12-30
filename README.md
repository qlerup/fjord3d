# Fjord3D

Fjord3D is a self-hosted library and toolbox for 3D models, with browser previews,
per-model metadata and Bambu Studio slicing for NAS and Docker workflows.

## Upgrading an existing installation

Update FjordHub first, then update Fjord3D. FjordHub migrates the previous app ID,
login permissions and installation registration. It preserves the actual mounted
database, model and thumbnail directories, builds the new image before stopping
the previous container, and checks the new container's health before retiring it.
If startup fails, the previous container is restarted.

For a manually managed installation, pull the repository and run
`sh "Useful Scripts/fjord3d-update.sh"` from the existing checkout. This script
also preserves existing mounts and performs the container transition. Existing
databases and installation markers retain their stored filenames when needed;
new installations use `fjord3d.db` and `fjord3d.install.json`.

The previous app ID, environment setting and Docker name are accepted only as
migration aliases. Existing NAS folder names do not need to be changed.

## What Is Implemented

### Core features

- Login and first-run setup (first user becomes admin)
- Folder/file browser in the web UI with side panel
- TUS resumable upload (large files / unstable networks)
- Create folder, rename, delete, and file metadata editing
- Share one or more folders with permissions:
  - `view`
  - `upload`
  - `manage`
- Share options:
  - Expiry (days/hours)
  - Password protection
  - Require visitor name
  - External DNS base URL

### Print projects and production workflow

- Submit selected models as print-ready projects, review project files and production metadata, and download project ZIPs or production-info PDFs.
- Administrators track printed/unprinted files, attach production project files, complete/cancel projects, and review finished projects.
- Merge draft/ready submissions belonging to the same user. Files, associated project assets and project-linked shares move to the target; distinct title parts combine with ` & `. Completed/cancelled or cross-user projects cannot be merged.
- Optional GatewayAPI SMS setup/test and user phone-verification onboarding.

### MakerWorld print profiles

Open a writable library folder, choose **Add link** and paste a MakerWorld model URL. A linked profile is preselected when available. Choose a replacement if the profile was removed. **Save link only** works without a Bambu account. Open a saved link's file details and choose **Download 3MF** to revisit the profiles.

**Save to folder** saves one 3MF with its source link, author and license. **Open in slicer** also saves the file and opens it for administrators with slicing enabled. Existing files are kept. Each download requires the recipient's upload permission and their own Bambu Cloud connection. The import accepts 3MF projects up to 512 MiB. Raw STL files and sliced G-code require a different workflow.

Use HTTPS or localhost. The server forwards the sign-in details to Bambu Lab and supports email or authenticator codes. It stores a short-lived verification challenge or an encrypted access token per user. The password is discarded. Choose **Disconnect** in **Add link** to remove the saved connection. Legacy administrator credentials are never used for imports.

The [community-documented MakerWorld interface](https://wiki.bambuddy.cool/features/makerworld/) may change. If Bambu Lab requests an additional check, use **Open on MakerWorld**, download the file there and upload it in the library.

### Library organization, shipping and administration

- Store external model-source links and per-file attachments; edit metadata individually or in batches and download selected files together.
- Track printed state and organize presupported models through dedicated batch actions.
- Administrators manage shipment records, extract tracking details from shipping labels, refresh status, assign shipments to users and create scoped tracking links. Users see their assigned tracking records; shared tracking views support refresh/translation through their token routes.
- Profile-signup links collect requests for administrator approval/cancellation. Managed account access remains subject to Hub grants.
- Logs and rejected-file-type reports support troubleshooting, alongside slicer job debug traces and thumbnail controls.

### Shared FjordHub accounts

Managed installations use Hub users, app permissions and single-use SSO. First-login email confirmation and temporary-password replacement can be completed in the app. Five-attempt lockout and active-session membership checks protect access. Removing a grant invalidates the session; a Hub outage blocks protected requests.

Hub administrators can require a fresh email update. Opening or returning to an updated app shows a mandatory form for existing logins too. Saving a valid, unique address clears the shared requirement throughout the suite without replacing the account. Update Hub before Fjord3D, retaining the existing model/database mounts and migration aliases described above.

### 3D and preview

- The file grid shows 3D thumbnails for STL, OBJ, self-contained GLB/GLTF, STEP/STP, 3MF, LYS/LYT and PWSCENE models.
- Open an STL, OBJ, self-contained GLB/GLTF or unsliced 3MF file to inspect it. Use the view buttons, zoom, auto-rotation, wireframe and dimensions, or compare the model to a 122 × 66 mm can. STL and OBJ measurements use the selected unit.
- On upload the Docker worker creates one lightweight mesh of up to 200,000 triangles. It saves the first frame from the same Three.js turntable used by the browser. Hovering over a card loads only the compressed mesh, regardless of the size of the original upload. Motion preferences, data saving, touch and list views keep the static image. This works in the library and in shared folders.
- When Fjord3D upgrades it rebuilds missing image and mesh pairs across the library. Existing images remain visible during processing. An **Ufuldstændig** badge identifies an incomplete STL preview. The slicer still requires a valid source file.
- 3MF cards use the first populated plate. LYS, LYT and PWSCENE cards show the embedded model meshes together without reconstructing the resin supports or print layout. An image-only print archive can display its embedded plate image and has no geometry to rotate.

### Slicer integration (Bambu Studio)

- The release image includes the Bambu Studio CLI and its BBL profiles. A fresh installation can slice with the built-in printers, processes and filaments immediately. No profile upload or desktop installation is required.
- The current catalog covers 16 printer models, 64 model and nozzle combinations, 265 process presets and 2,247 filament presets. These counts exclude internal templates. The selectors show the presets compatible with the current machine.
- Choose **Slicer** under **Printere** in the sidebar, use a model's shortcut or choose **Åbn slicer** on a printer card. The selected paired printer supplies its model profile for new jobs. Use **Brug i slicer** on the Printer tab to change devices or select an offline profile in **Opsætning**.
- Select the printer model once. The diameter selects the matching Studio machine, process and material presets. The Register tab lists 306 editable fields from Studio's 314 FFF process keys. Compatibility metadata, extruder routing, file naming and scripts are reserved. **Support** and **Register** both edit the same support setting. **Eksperimentelle indstillinger** groups process settings that Studio labels experimental. All views share the same overrides.
- Drop STL or 3MF models on the slicer, or choose **Indlæs model**. The picker offers local upload and existing server folders. Local models are saved in the user's Slicer folder. The workspace shows the numbered build plates together, including the plates in an imported project. The pencil next to the plate numbers edits the active plate's name. This name is shown above the plate and saved with the 3MF project. Fit the selected plate or use **Alle** to see all plates again. Use **Gem projekt** to keep a layout. Slice one active plate at a time.
- Click a model or part in the scene or object tree to select it and switch to **Flyt**. Drag it parallel to the bed or use an axis arrow. Use **Rotér** and the three rings to rotate. The toolbar overlay also accepts numeric input. A part edit leaves the other parts in place. Slicing keeps the plate coordinates shown in the editor, including a zero XY offset at bed centre. The object list also offers automatic arrangement when requested. Studio requires contact with the bed. The slicer checks placement and rejects floating objects.
- Use **Skær** to cut on X, Y or Z. Choose a fixed plug or loose dowel and hover over the cut face. The translucent connector shows its actual size and depth. Red means it intersects a surface, comes too close to another joint or leaves too little material. The wall setting starts at 1 mm and can be increased to 10 mm. The check includes hole clearance and extra depth. **Auto-plug** proposes a diameter, depth and up to 24 locations on the actual cross-section. Review or edit them before cutting.
- Use **Skalér** to enter a target dimension in millimetres or a scale in percent. Keep proportions locked to set, for example, a figure's height and adjust its width and depth with it. The split planner works in final print coordinates after scaling and rotation. A source at 100% and a smaller source enlarged to the same physical size use the same print limits.
- Choose **Opdel** in the top toolbar to isolate a model and set the maximum X, Y and Z dimensions per part in mm. Each model part must measure at least 15 mm on every axis. This minimum also applies to disconnected pieces. Loose assembly plugs are exempt. If the model is too thin or no arrangement meets both limits, rotate or scale the model, increase the maximum dimensions or use **Skær** to cut manually.
- The planner checks the original triangles after choosing cuts. If a cut clips a small tip, it can move an earlier plane or add a subdivision. Nearby rows can share a plane when a narrow strip would prevent engraving. The same size and assembly checks apply to every revised layout.
- Red markers identify detached fragments already present in the input that are too small to print as individual parts. Review the count and dimensions of the largest fragment. Excluding them from the temporary split requires a separate confirmation. The original file stays intact. If you need the small pieces, cancel and adjust the scale or orientation.
- **Løse plugs** is on by default. Each plug prints separately and fits into matching holes on both parts. Turn it off for plain joins. The planner can use a single plug on a contact to leave room for its number or to fit the plug batches into the project. When a pair has insufficient room for a plug, the preview lists the affected parts and requires explicit confirmation to leave those faces without plugs.
- Press **Start analyse** when the settings are ready. Opening the panel or editing the settings does not start a calculation. Changing dimensions, connector settings or engraving clears the preview. Run the analysis again before pressing **Opdel**. Toggling connector visibility or the PDF leaves the plan intact. Hover over or tap a part for its dimensions, plate and joints.
- The planner measures the occupied cross-sections and compares different cut orders and spacings. The dimensions are upper limits. For example, it can use three parts when a cut into two would leave too little room for a number or a plug. On large assemblies it plans adjacent rows together and can align cuts across several rows to avoid narrow contact strips. It can angle individual seams by up to 32° to avoid projections and narrow joints. It checks the neighbouring contact faces before accepting an angle. Loose plugs are grouped for printing within the same maximum dimensions.
- For large models the worker streams the original triangles in blocks and tests alternatives on a smaller analysis mesh. If that mesh cannot represent the shape reliably, it uses balanced cuts. The worker cuts the original surface, stores matching faces on disk and checks the resulting parts. When a small tip is detached, it can retry nearby cuts on the original geometry. A very dense region may need an extra seam. The preview shows these seams and warns about remaining disconnected pieces.
- Open **Samlerækkefølge** to inspect assembly one step at a time. Hold the blue parts together and slide the orange parts into place. For a tilted face the preview and PDF give the insertion axis, angle and direction. The planner builds the groups in reverse cutting order. It checks clearance across each plane, including connectors belonging to other steps. Each group can be inserted along a single direction. Independent shells in the original model stay separate.
- **Indgrav samlenumre** cuts a unique whole number 0.5 mm deep into both sides of each contact. Match 1 to 1, 2 to 2 and so on, with the underline at the bottom. A single face can carry several numbers where it meets different parts. The assembly guide groups the pairs by step. Line up all pairs in a step before sliding the parts together.
- With engraving on, every matching pair must have room for its number. The planner aims for an 8 × 8 mm patch and checks the actual digits, underline, wall, engraving depth and clearance from plugs on both sides. A smaller patch can work for a short number. The planner can shift aligned cuts together, tilt a seam or reserve a tight label before fitting pins. If no tested layout fits every number, preview and export stop. Try larger parts, rotate the model or uncheck **Indgrav samlenumre**. Accepting a joint without plugs only waives the plug requirement.
- The planner tries both orientations and fits the digit height in 0.1 mm increments, normally between 3.2 and 5.6 mm. It increases the minimum for larger nozzles so the strokes and gap above the underline are at least 1.05 times the largest selected nozzle diameter on the plate. On tight faces it can narrow the digits while keeping the strokes intact. **Samlerækkefølge** shows the digit height. Review small lettering in the sliced layers if you change nozzles.
- Select **Gem samlevejledning (PDF)** to save a separate printable guide in the original model’s folder when you choose **Opdel**. The checkbox is off by default. The Danish guide includes exploded views, part and plate numbers and connector sizes. It is also available on the Objects tab immediately after the split. Plate references describe the initial layout.
- Opening a model checks for open or multiply shared edges, winding issues and degenerate triangles. Use **Kontrollér** in the camera toolbar to repeat the check. **Nej** leaves the model alone. **Ja** attempts a local repair, checks the result again and saves a separate STL in the same folder. If you repair a temporary cut part, its replacement stays temporary. The copy contains only the selected object or plate geometry. Keep the original project for its paint and settings. Complex tears and intersecting shells can still require a mesh editor.
- **Opdel** and surface checks accept STL files up to 768 MiB, including files with over 2 million triangles. **Skær** and individual output parts retain a 2 million triangle limit. The 3MF cut input limits are 128 MiB for the archive, 192 MiB of XML per selection and 2 million selected triangles. Large projects keep individual meshes in separate members of the same 3MF archive. This lets Fjord3D load one part at a time and save plates with up to 4 million triangles across all their models. Model XML is limited to 384 MiB per plate and 1 GiB per project.
- Preview, split and repair jobs run one at a time in a shared queue. You can return to a pending analysis of a library file in the same browser through **Opdel** or cancel it with **Stop opgave**. Keep the editor open while creating the parts. Closing its tab cancels unfinished work on the temporary project.
- The worker defaults to two CPU cores, 1,536 MiB of resident memory, 3,072 MiB of temporary storage and 1,200 seconds per calculation. Set `CUT_CPUS`, `CUT_MEMORY_MB`, `CUT_DISK_MB` and `CUT_TIMEOUT_SEC` in `.env` to adjust the limits. The supervisor samples memory and disk usage during each calculation. Allow extra headroom for the web app, thumbnails and Studio.
- **Skær** and **Opdel** keep the original intact and put the new parts and loose connectors in one temporary 3MF per editor tab, outside the library. You can move the parts, cut them again or slice the plate. Cuts lose surface paint. **Gem projekt** saves the current plates and objects together in one editable 3MF in your chosen folder. Closing the slicer or leaving the page releases the temporary 3MF. If the browser loses contact, the draft expires after 15 minutes. A queued or running slice retains access until it finishes.
- **Opdel** keeps other objects in place, leaves 5 mm between footprints and creates extra plates as needed. The split supports up to 512 model parts and 4,096 connectors within the overall project limits. Check bed exclusions, supports and joint fit before printing the full set.
- Arrange up to 32 instances, including additional STL files from the folder. Set each object's scale, Z rotation, filament, walls, infill and shell layers. Auto orientation ranks candidate faces by bed contact and height. Manual XY values are offsets in mm from bed center. Intersecting bounding boxes are rejected. Inspect the combined toolpaths after slicing.
- **Gem projekt** (Ctrl/Cmd+S) creates a new editable `.3mf` in a writable library folder and registers the file in the database. Download it from the confirmation dialog or reopen it through the slicer. Reusing the name creates another copy. The archive embeds the models, their placements and colors, plus a small editor manifest for up to 144 plates, 640 models and 18 distinct project filaments. Studio uses one project-wide printer and process by default. Fjord3D restores each plate's own settings. Keep the corresponding profiles installed. Explicit AMS preferences stay with the owner's local pairing and are checked again before slicing.
- Geometry import resolves component transforms and repeated instances. Copies use the selected plate. **Hent indstillinger fra 3MF** reads compatible presets and scalar settings, plus either material roles or surface colors. When an object has one solid and matching negative components, Fjord3D subtracts the holes before placement. Use Studio for other modifiers, ambiguous volume assignments and imported face paint on subtracted geometry. Projects mixing explicit role assignments and painted surfaces on one plate require Studio. The server rebuilds slicing inputs using installed presets and approved account profiles. Uploaded scripts are excluded.
- Use **Gemte opsætninger** to save and edit named printer, process, material and nozzle selections in this browser under the current user. Geometry, object lists, face painting and LAN credentials are separate.
- **Skær**, **Opdel** and **Farvelæg** temporarily hide all print beds and other models so you can orbit below the active model. Leaving the tool restores the workspace.
- For a 3MF with several objects on one plate, select an object or part before opening **Farvelæg**. Without a selection the tool opens the first object. Brush strokes, fills, clearing paint and the triangle count apply only to the visible selection. Selecting a different part starts a new paint undo history.
- **Farvelæg** brings all painting controls into the top toolbar and uses the plate's filament palette. Use **Smart spand** to grow a filled region up to an adjustable angle or color boundary. Pick a connected part, flat face, single triangle or height interval, fill a matching color, or draw with a round or spherical brush. The round brush paints front-facing surface fragments. The sphere reaches both sides of thin walls. F1 erases, Ctrl/Cmd+Z undoes a stroke, and Shift adds redo. The 3MF writer preserves Studio's subdivided colors. The editor supports up to 250,000 painted source triangles per plate, subject to detail limits.
- The slicer filters Standard, High Flow, E3D High Flow, TPU High Flow and TPU285 by hardware and filament. Multi-material slicing uses the installed multi-nozzle rules. H3C exposes nine slots and P3C seven in **Dyser**. H3C, P3C, H2D and H2D Pro support mixed diameters in the pinned release. H2C and X2D use a common diameter. Single-nozzle AMS jobs support up to four colors. Offline slicing retains the separate manual AMS checklist.
- In H3C material routing, choose the primary nozzle and separate assignments for sparse infill, support, support interface and solid infill including top and bottom. A diameter limits the compatible filaments. Automatic selection prefers the primary material, filament profile and color. Review alternatives if no exact match is available. Enable support when assigning a support nozzle.
- For H3C, enable **Proces → Dysevalg** to choose nozzle diameters by print area. **Primær** supplies the walls and the default for other areas. **Kontaktlag** follows support. Choose colors and materials in the plate palette. A saved project keeps the assignments as filament roles. Switch off area routing to use painting or object assignments.
- With **Uden printer · kun profil**, select **Bambu Lab H3C** and choose from the installed Studio profiles. If an area needs a new diameter, Fjord3D looks for the same filament profile at that diameter and keeps its color. You can slice, preview and download without a printer or AMS. Check the actual hardware yourself before printing. For LAN printing, select a connected H3C and slice again to confirm spools and hotends.
- With a connected H3C the panel shows only sizes reported by the printer. Selecting the same diameter explicitly can request another matching hotend. Use **Opdatér** after changing hardware. At slice time, review the suggested spools and physical hotends, adjust any assignments and confirm. The server checks the printer when queueing and again when the job starts. A different connection requires a fresh match and slice.
- Studio determines layer heights. Leave **Infill combination** off with mixed diameters. Open **Dyser og laghøjder** in the result to see heights on extruding moves, filament numbers or confirmed hotends, tool changes and prime tower trips. Fjord3D checks the archive against the selected routes and profile limits and rejects missing lifts or a return below previously deposited layers. These checks cover the generated toolpaths. They cannot verify actual machine motion, clearance or print quality.
- **Vis lag** opens at the last layer with all deposited material in 3D and filament colors. Switch to feature colors, orbit, play the layers or show a single layer in 2D. Travel is optional. Paths use their local line width and layer height. If width is missing, the preview estimates it from extruded volume and path length when possible. The preview approximates the expected shape, including arcs and round ends. It does not simulate deformation. Limits are 128 MiB of G-code and 4.5 million segments. The viewer reduces surface detail while moving and retains every path.
- Download the sliced plate as `.gcode.3mf`. Repeat jobs keep the same extension. Fjord3D checks the plate G-code and its checksum when provided.
- Failed slice jobs expose the error and latest debug trace from the file drawer.
- The server does not run user-supplied post-processing scripts.

#### Bambu Lab printers over LAN

Use **Printere → Forbind printer** as an administrator over HTTPS. The same setup guide appears in the slicer's **Printer** tab. You can dismiss it and slice offline. See [Første forbindelse og print](docs/printere.md) for screen names, firmware differences, activation, troubleshooting and a supervised first test.

- **Printere** and the slicer's **Printer** tab share one live dashboard. On a phone, use the printer name to switch devices and swipe left on the image to view the camera. Tap a temperature, nozzle or spool for details. The print card shows a local preview only for a matching, accessible Fjord3D file. The printer image comes from the installed Studio catalog.
- **På printeren** reads spool identities, material, color, remaining percentage when reported, physical slots, nozzle diameter and flow from the selected printer. Choose F1 or **+ Tilføj filament** before clicking a spool. Compatible profiles can also be added by hand.
- **Slice plade** refreshes the inventory and shows **Automatisk match**. Confirm or change the spool and tool per filament. The assignment is checked again on submission. A changed spool or tool reopens the dialog. **Slice uden printer** explicitly skips live matching. The print dialog reuses approved choices only if the physical route and material still match.
- Printer discovery runs on demand through a dedicated host-network helper. The web service stays on the Docker bridge and receives IP addresses and serial numbers over a local Unix socket. On Proxmox the VM or LXC running Docker must receive Bambu multicast and broadcast traffic on UDP 1990 and 2021. Manual entry remains available across routed networks.
- LAN model recognition covers the 16 Bambu printer models in the bundled slicer catalog. Available telemetry and controls vary by firmware and hardware. Camera streaming requires an RTSPS endpoint. The server connects directly to the printer. Use a trusted LAN with private IPv4, TLS MQTT on TCP 8883, implicit FTPS on TCP 990 with passive transfers, and optional RTSPS on TCP 322. Keep those ports private. Use your existing authenticated HTTPS endpoint remotely. Preserve the external Host header and disable buffering for the camera route.
- LAN Only disconnects Bambu Handy and cloud access. Developer Mode enables local control where supported. LAN Only Liveview allows camera access. The Bambu Studio desktop application can still connect on the same LAN. The server uses Studio's CLI for slicing.
- Connections are encrypted per account using the application secret. Back up `/data/secret_key.txt` with your database and protect both. Check certificate fingerprints before trusting a printer. Re-enter the code after any change of address or certificate. A previous global pairing can be assigned automatically if there is exactly one administrator. Otherwise pair again. Historical tables remain available by account.
- **Hent K-værdier** requests the full saved Flow Dynamics table. Review differences and save a new snapshot explicitly. Active AMS values are identified separately. Firmware can restrict reports, camera access and controls. Notifications work while the browser allows the page to run.
- **Print på LAN** accepts server-generated archives with matching SHA-256 and file permissions. Check the physical printer, empty bed, nozzles, filament and AMS routes. The model comes from pairing and is compared to the file and available telemetry. Only explicit confirmation starts printing. The plan is single-use and expires after five minutes. A failed transfer can leave a file on the device. Inspect the printer after any missing acknowledgement.

For the first upgrade from the graphical Studio version, back up your installation, run `git pull --ff-only` on main and use the updated [update script](Useful%20Scripts/README.md). Compose starts `fjord3d` and its `printer-discovery` dependency. After the new service passes its health check the updater stops the old graphical Studio service in the same project. It preserves the volumes. A plain `docker compose up -d --build fjord3d` can leave the old service running.

#### Memory and temporary storage

Docker Compose gives the whole Fjord3D service 3 GiB by default, including the web worker, previews, geometry calculations and Bambu Studio. Set `FJORD3D_MEMORY_MB` in FjordHub or `.env` and recreate the container to change it. The swap allowance is zero where Docker supports swap accounting. `CUT_MEMORY_MB` controls the geometry worker within this shared budget.

Fjord3D processes STL triangles in blocks. The bundled Studio launcher starts using private disk-backed allocations after about 512 MiB of allocator reservations. Linux can reclaim those pages while generating G-code. Scratch space is released when Studio exits, including cancellation. Keep several GiB free on the local filesystem backing `/tmp` in the container. A large slice may take longer on a busy disk. The configured Studio timeout defaults to 1,800 seconds per attempt.

The RAM setting applies to working memory regardless of input file size. Studio falls back to regular allocation if the filesystem cannot reserve temporary space. An unusually demanding job can still exhaust available resources. Check free disk space and the service memory budget if Docker stops a job.

#### Slicer regression tests

`SLICING_DISABLED=0` keeps the slicer actions available for testing and normal use.
Set `SLICING_DISABLED=1` when slicing must be paused without removing the profiles.

The Docker build pins Bambu Studio 2.9.2.65 and verifies the default AppImage checksum. An existing `BAMBUSTUDIO_APPIMAGE_URL` override takes precedence. Remove an old override to use the bundled version and rebuild the image.

Run the slicer integration test from the project directory with Docker Desktop or Docker Engine.

```sh
docker build -t fjord3d:regression .
docker run --rm --network none fjord3d:regression python tests/slicer_smoke.py
docker run --rm --network none fjord3d:regression python tests/slicer_matrix.py
docker run --rm --network none fjord3d:regression python tests/slicer_catalog.py --catalog
```

The test creates temporary models, runs the worker and checks the downloadable archives without contacting a printer. It covers support on/off, both extruders on three dual-extruder models, all four H3C nozzle diameters (0.2/0.4/0.6/0.8 mm), and cancellation during an H3C slice. The H3C overhang fixture uses green and red 0.2 mm tools for separate support and interface paths and a black 0.8 mm tool for 0.40 mm infill. A separate Studio height-range experiment checks two green and three red wall layers at Z 0.50–0.90 mm. Studio reports 0.50 mm of black infill at Z 0.90 mm and an additional 0.20 mm pass at Z 0.60 mm. This does not establish a single infill pass per five layers. The experiment is isolated from the editor and no test starts a physical print.

The matrix checks every advertised printer and process combination. The catalog check validates each stock filament, its editor fields and a compatible route. Omit `--catalog` to slice one small test model per stock filament and verify the actual nozzle temperatures, flow ratio, volumetric speed and toolpaths. Use `CHECK_SHARDS` and a zero-based `CHECK_SHARD` to split the full run across containers.

The Docker regression also checks mixed diameters, nine H3C objects, painted faces, transforms, editable 3MF files and generated tool selections. With Playwright and Chromium installed, run `python tests/slicer_browser.py fjord3d:regression` for a disposable browser test. The independent 3MF reader used in the Python tests needs `python -m pip install pytest lxml networkx` in addition to the application requirements.

Run `python -m pytest -q tests` for the local suite, including per-account storage, migration, access control, TLS transport, incorrect credentials, job confirmation, hardware mapping, recorded calibrations and update paths. The browser test uses a real slicer with simulated printers, three plates, independent parts, mouse and touch editing, and a model with a hole, solid surfaces and open infill. Physical H2D and H3C compatibility still requires a supervised check.

The GitHub workflow runs on main, pull requests and a weekly schedule. For a Studio upgrade, update the URL in Dockerfile and Compose, verify the AppImage checksum, review upstream option changes and update the tag and source hashes in `tools/studio_registry.py`. Regenerate `studio-process.json` and `studio-filament.json` with that script and run the complete suite before publishing.

### Personal filament profiles

Open **Indstillinger → Slicer → Filamentbibliotek** or the library in the slicer. Choose a standard profile for a printer and nozzle, change the name and desired fields, and choose **Gem som ny**. Use **Mine** to edit your own profiles. Temperature, cooling, flow and retraction can differ between variants. Review any temperature warnings before printing.

**Mine** and **Standard** group profiles by their resolved material type. Open a material family such as ABS to see the individual variants. Search also works across folders.

Private filament profiles are stored per account in the application database. The selected values are captured when a job enters the queue. Editing or removing a preset later does not change a queued job. Exported print archives contain material settings used for that job. Share them accordingly.

The optional **Avanceret · fælles profilfiler** area contains installation-wide files for legacy workflows. Keep personal profiles out of this area and the source tree.

### Printer bed sizes (bed mapping)

- Table includes:
  - Printer profile
  - Vendor
  - Model
  - X/Y (auto-detected from model)
  - Source
  - Actions
- `Add printer`, `Edit` (modal for manual X/Y), `Delete`
- Save/reset mapping
- Deleted rows are persisted as hidden so they do not auto-return on refresh

## Built-in Bambu Presets (Bed Sizes)

The preview obtains its size from the resolved machine profile, including inherited values. The default BBL dimensions in millimetres are shown below. Multi-nozzle reach and excluded print areas can reduce usable space.

| Model | X × Y |
| --- | --- |
| A1 mini | 180 × 180 |
| A1, P1P, P1S, P2S, P3C, X1, X1 Carbon, X1E, X2D | 256 × 256 |
| A2L, H2C, H3C | 330 × 320 |
| H2S | 340 × 320 |
| H2D, H2D Pro | 350 × 320 |

## Run Locally With Docker

### Fastest Setup (Recommended)

```bash
ssh <user>@<server-ip>
cd ~
git clone https://github.com/qlerup/fjord3d.git
cd fjord3d
chmod +x scripts/fresh_setup_lxc.sh
./scripts/fresh_setup_lxc.sh
```

This wizard is step-by-step and guides you through:

1. Basic app settings (port/timezone)
2. Upload destination strategy:
   - NAS path already mounted (for example Proxmox bind mount), or
   - Script-managed NFS mount in `/etc/fstab`
3. App data + thumbnail paths
4. Slicer defaults
5. Optional strict fs-type checks

After the questions, it runs preflight checks and starts Docker Compose.

Re-run later:

```bash
# full guided wizard again
./scripts/fresh_setup_lxc.sh

# only preflight + start (reuse existing .env)
./scripts/fresh_setup_lxc.sh --start-only

# backward-compatible alias (still works)
./scripts/fresh_setup.sh
```

### Proxmox Host -> LXC Bind-Mount (Manual quick commands)

Use this if you want uploads on NAS via a Proxmox host mount + LXC bind mount.

1. Mount NFS share on the Proxmox host:

```bash
mkdir -p /mnt/pve/synology-fjord3d
mount -t nfs 10.10.0.161:/volume1/Fjord3DProxmox /mnt/pve/synology-fjord3d
```

2. Verify host mount:

```bash
ls -la /mnt/pve/synology-fjord3d
```

3. Bind-mount share into the LXC (example CTID `1001`):

```bash
bash <<'FJORDHUB_NFS_LXC'
set -euo pipefail
ctid='1001'
target='/mnt/fjord3d-nfs'
mount_source='/mnt/pve/synology-fjord3d'
config=$(pct config "$ctid")
slot=''
for i in $(seq 0 255); do
  line=$(printf '%s\n' "$config" | grep "^mp$i:" || true)
  [ -n "$line" ] || continue
  existing=$(printf '%s\n' "$line" | sed -n 's/.*,mp=\([^,]*\).*/\1/p')
  if [ "$existing" = "$target" ]; then
    source=$(printf '%s\n' "$line" | cut -d ' ' -f 2- | cut -d ',' -f 1)
    if [ "$source" = "$mount_source" ]; then
      echo "Mount already exists on mp$i; preserving existing settings."
      exit 0
    fi
    echo "Directory $target is already used by another storage on mp$i. Choose a different target."
    exit 1
  fi
done
for i in $(seq 0 255); do
  if ! printf '%s\n' "$config" | grep -q "^mp$i:"; then slot="mp$i"; break; fi
done
[ -n "$slot" ] || { echo 'No unused mount slots in the LXC.'; exit 1; }
echo "Adding mount on $slot"
pct set "$ctid" "-$slot" "$mount_source,mp=$target"
pct reboot "$ctid"
FJORDHUB_NFS_LXC
```

4. Enter container and verify:

```bash
pct enter 1001
ls -la /mnt/fjord3d-nfs
```

5. Create uploads folder inside container:

```bash
mkdir -p /mnt/fjord3d-nfs/uploads
```

Then use this path in setup:

- `UPLOADS_HOST_DIR=/mnt/fjord3d-nfs/uploads`

### Manual Setup

```bash
cd fjord3d
cp .env.example .env
docker compose up -d --build
```

Then open:

- `http://<server-ip>:9090` (or the port configured in `.env`)
- `http://localhost:9090` if you are on the server itself

## Important Environment Variables (.env)

- `DATA_DIR`
- `UPLOADS_HOST_DIR`
- `TUS_TMP_DIR` (container path for resumable-upload temp files; default compose value keeps it on `/uploads`)
- `THUMBS_HOST_DIR`
- `THUMB_WORKER_COUNT`
- `THUMB_DEFER_MAX_SECONDS`
- `THUMB_MESH_RENDER_MAX_BYTES`
- `FJORD3D_MEMORY_MB` defaults to 3072 MiB for the whole Compose service.
- `BAMBUSTUDIO_BIN` (default: `bambu-studio`)
- `BAMBUSTUDIO_TIMEOUT_SEC` (default: `1800`)
- `BAMBUSTUDIO_CONFIG_PATH` (optional)
- `BAMBUSTUDIO_PROFILE_ROOT` (optional)
- `BAMBUSTUDIO_PRINTER_PROFILES` (optional fallback list)
- `BAMBUSTUDIO_PRINT_PROFILES` (optional fallback list)
- `BAMBUSTUDIO_FILAMENT_PROFILES` (optional fallback list)
- `BAMBUSTUDIO_LOAD_SETTINGS` (optional direct load)
- `BAMBUSTUDIO_LOAD_FILAMENTS` (optional direct load)
- `BAMBUSTUDIO_ALLOW_PROFILE_FALLBACK` (`1`/`0`)
- `SMS_TOKEN_ENCRYPTION_KEY` (Fernet key for encrypted GatewayAPI token storage; setup/update scripts generate it when missing)
- `MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY` (dedicated Fernet key for MakerWorld connections). Per-user connections use the installation secret if the key is unset. Changing the active key requires reconnecting to Bambu Cloud.
- `SLICER_PROFILE_MAX_BYTES`
- `EXPECT_UPLOADS_FSTYPES` (optional mount validation)
- `EXPECT_THUMBS_FSTYPES` (optional mount validation)
- `EXPECT_DATA_FSTYPES` (optional mount validation)
- `SETUP_NFS_UPLOADS_ENABLED` (`1`/`0`, optional rerun metadata)
- `SETUP_NFS_EXPORT` (optional rerun metadata)
- `SETUP_NFS_MOUNT_ROOT` (optional rerun metadata)
- `SETUP_NFS_UPLOADS_SUBDIR` (optional rerun metadata)
- `SETUP_NFS_FSTAB_OPTIONS` (optional rerun metadata)

## Optional import from Bambu Studio on Windows

Use **Importér fra Studio** inside the filament library to import custom filament JSON files from `%APPDATA%\BambuStudio\user\<account>\filament`. The app accepts individual profiles or a JSON array, up to 512 profiles and 8 MiB per import. Include any custom parent profiles in the same import. Review the counts and confirm before saving. Existing profiles are preserved unless you explicitly choose to replace conflicts.

Built-in machine, process and material presets already come from the release image. The importer accepts references to recognized stock start and end templates. Arbitrary machine commands and unknown settings are rejected. Only select the intended filament files. Never import an entire application data directory.

## Slicer bed models

The slicer serves the appropriate 3D bed model from the installed Studio catalog, including H3C. The server limits asset access to known printer models. The preview falls back to the profile dimensions and grid if an asset is unavailable.

## Useful Scripts

Helper scripts are included here:

- `Useful Scripts/fjord3d-update.sh`
- `Useful Scripts/fjord3d-cleanup.sh`
- `Useful Scripts/README.md`

These scripts support operations, updates, and cleanup for Fjord3D NAS deployments using Docker Compose.

## Data Paths

Inside the container:

- app state root: `/data`
- uploads root: `/uploads`
- thumbnails root: `/thumbs`

Typical split deployment:

- `${DATA_DIR}` -> `/data` (local disk, DB + internal app state)
- `${UPLOADS_HOST_DIR}` -> `/uploads` (NAS/NFS for shared files)
- `${THUMBS_HOST_DIR}` -> `/thumbs` (local or NAS, your choice)

Stored paths:

- database: `/data/fjord3d.db`
- uploaded files: `/uploads`
- thumbnails: `/thumbs`
- TUS temp files: `/uploads/.tus_uploads` by default, configurable with `TUS_TMP_DIR`
- slicer profiles: `/data/bambu/profiles`
- sliced output: `/data/bambu/sliced`

## Notes

- Large uploads should keep `TUS_TMP_DIR` on the same filesystem as `/uploads` (the Docker Compose default does this) so finalizing a file is a rename instead of a full copy.
- During multi-file TUS uploads, thumbnail workers are deferred until the active upload batch finishes.
- Very large raw mesh files skip automatic mesh thumbnail rendering when they exceed `THUMB_MESH_RENDER_MAX_BYTES`; embedded 3MF/LYS/PWSCENE preview images are still used when available.
- If Bambu Studio release auto-detection fails during build, pin an AppImage URL in `.env` and rebuild.
- `fjord3d-cleanup.sh` is destructive and should be used with care.
