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
- Optional GatewayAPI SMS setup/test and user phone-verification onboarding; SMS and MakerWorld credentials use their configured encryption keys.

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

- 3D thumbnails in the file grid for `.glb`, `.gltf`, `.stl`, `.obj`, `.step`, `.stp`, `.3mf`, `.lys`
- In-browser 3D viewer for `.glb`, `.gltf`, `.stl`, `.obj`

### Slicer integration (Bambu Studio)

- The release image includes the Bambu Studio CLI and its BBL profiles. A fresh installation can slice with the built-in printers, processes and filaments immediately. No profile upload or desktop installation is required.
- The current catalog covers 16 printer models, 64 model and nozzle combinations, 265 process presets and 2,247 filament presets. These counts exclude internal templates. The selectors show the presets compatible with the current machine.
- Select the printer model once. The diameter selects the matching Studio machine, process and material presets. The Register tab lists 306 editable fields from Studio's 314 FFF process keys. Compatibility metadata, extruder routing, file naming and scripts are reserved.
- Drop STL or 3MF models on the slicer, or choose **Indlæs model**. The picker offers local upload and existing server folders. Local models are saved in the user's Slicer folder. The **Alle plader** view shows the build plates together. The object tree groups models and parts under each plate. Switch plates to edit or slice one at a time. Plate layouts live in the current browser tab.
- Use **Skær** to cut on X, Y or Z. Place up to 24 fixed plugs or loose dowels on the cross-section. Choose round, hexagonal or square joints and adjust diameter, insertion depth, clearance per side and extra hole depth. The operation creates STL files alongside the source and leaves the original intact. Check joint placement and test the fit before a full print.
- Rotate, move relative to the bed center, scale and mirror the source. **Objekter på pladen** supports up to 32 instances, including additional STL files from the folder. Set each object's scale, Z rotation, filament, walls, infill and shell layers. Auto orientation ranks candidate faces by bed contact and height. Studio handles automatic placement. Manual XY values are offsets in mm from bed center. Intersecting bounding boxes are rejected. The editor previews the source model. Inspect the combined toolpaths after slicing.
- Choose one source plate at a time in a Bambu 3MF project. Geometry import resolves component transforms and repeated instances. Copies use the selected plate. **Hent indstillinger fra 3MF** loads recognized presets, supported scalar settings and either material roles or compatible whole-triangle colors, including object and part assignments. Check colors, orientation and per-object settings before printing. Imported geometry is combined on the selected plate. The importer refuses unsupported modifier volumes and negative parts. Detailed subdivided paint and a combination of painted surfaces with explicit role assignments require Bambu Studio. Printer scripts and custom per-part process overrides are excluded.
- Use **Gemte opsætninger** to save and edit named printer, process, material and nozzle selections in this browser under the current user. Geometry, object lists, face painting and LAN credentials are separate.
- Assign material to walls, fill, support, objects or painted regions. Brush and fill affect whole triangles. F1 erases color. The brush includes triangles inside the sphere even on thin opposite walls. Inspect both sides. Unused filament assignments are rejected.
- The slicer filters Standard, High Flow, E3D High Flow, TPU High Flow and TPU285 by hardware and filament. Multi-material slicing uses the installed multi-nozzle rules. H3C exposes nine slots and P3C seven in **Dyser**. Activate the next slot by choosing its diameter. H3C, P3C, H2D and H2D Pro support mixed diameters in the pinned release. H2C and X2D use a common diameter. Single-nozzle AMS jobs support up to four colors. The downloaded AMS plan is a separate checklist.
- In H3C material routing, choose the primary nozzle and separate assignments for sparse infill, support, support interface and solid infill including top and bottom. A diameter limits the compatible filaments. Automatic selection prefers the primary material, filament profile and color. Review alternatives if no exact match is available. Enable support when assigning a support nozzle.
- **Vis lag** shows toolpaths by color or feature, with optional travel moves, 2D layers, 3D orbit and layer playback. The preview reads the line width and layer height from Studio to approximate the extruded material. Large jobs switch to a lightweight 3D line view. Browser limits are 128 MiB of G-code and 4.5 million segments.
- Download the sliced plate as `.gcode.3mf`. Repeat jobs keep the same extension. Fjord3D checks the plate G-code and its checksum when provided.
- Failed slice jobs expose the error and latest debug trace from the file drawer.
- The server does not run user-supplied post-processing scripts.

#### Bambu Cloud in Fjord3D

Use **Printer → Forbind Bambu** as a Fjord3D administrator over HTTPS. The official Studio client runs in the separate `studio` service. The first connection downloads Bambu's own network plug-in into that temporary session. Sign in through the Bambu dialog inside Fjord3D. Neither a Studio installation nor a change to LAN-only mode is required on the user's computer. The server handles the display and input for this private session, so use a trusted installation.

- After sign-in, Fjord3D accepts Studio's specific prompt to synchronize your cloud presets in this temporary session. The printer selector shows progress while the profiles and printer names load. **Opdatér** refreshes the list. Select the printer before opening the camera or calibration. If a name is truncated or cannot be verified, select the device in **Åbn Bambu-panelet**. Always check the name and current job inside Bambu before controlling the printer.
- **Hent K-værdier** reads the saved Flow Dynamics table. For dual extruders, select **Venstre** or **Højre** first. After **Ny kalibrering**, finish and save the result on the printer through Bambu. When Fjord3D recognizes the confirmation it requests a fresh table. You can also fetch it manually, including after calibration on the printer. Review the printer, nozzle, diameter and changes, then choose **Gem i Fjord3D**. The app reads the table again before replacing the account's copy. These values remain separate from filament profiles. Removing a saved table only affects Fjord3D.
- **Cloudprint…** prepares a copy of the server-generated plate after checking its SHA-256 and your write access. The copy keeps the sliced G-code and removes editable project geometry. Review the printer, build plate, filament mapping and any warnings in Bambu's send dialog. Only you can approve the print. Use **Printer og kamera** for Bambu's device and stop controls. Wait for any file transfer to complete before changing the plate or ending the session.
- **Hurtig status og printerliste** is optional. A separate Bambu email code enables native status readings for the account's bound printers, including progress, temperatures and AMS information when available. Choose **Jeg har allerede en kode** if a code has arrived. The access token is encrypted and expires within 24 hours. Logging out revokes its use here. This connection only requests status.
- The guided views use the pinned English Studio layout. Changes to Studio, firmware, the network plug-in or the account login flow may require the full Bambu panel. Physical printing, stop, camera and the save cycle on a live printer require supervised testing.

Rebuild both Compose services with `docker compose up -d --build`. The two containers communicate over a private Unix socket. The Studio service has no published port, host display, uploads, web database or Docker socket. It needs outbound Bambu connectivity. It handles one private session at a time, bound to the Fjord3D administrator and browser session. **Skjul** keeps it open. **Afslut session** clears it. The temporary home is also discarded after 30 minutes idle or two hours total. The server CLI and saved calibration history remain usable without this service.

#### LAN printer setup (experimental)

Administrators can pair a printer in **Printer på LAN**. Select the physical model first. The server needs access to the printer's private IPv4 address, MQTT over TLS (8883), implicit FTPS (990) and passive file transfers. Firmware must allow local control. Verify both SHA-256 fingerprints on a trusted network before accepting. Credentials are encrypted using a key derived from the app secret. Protect the database and app secret. Re-pair after rotating the secret or replacing printer certificates.

The open panel checks status every ten seconds. **Tjek printfil og AMS** accepts only new server-generated archives with matching SHA-256. It suggests unambiguous loaded trays by material, color and available profile code. Confirm the actual model, fitted nozzles, plate, spool routing and materials locally. The model comes from pairing. The software cannot verify an empty bed. Only an explicit confirmation starts a print. The plan expires after five minutes and is single-use. A failed transfer can leave a file on the device. Check the printer before retrying an uncertain result.

LAN tests simulate printer responses. Real H2D and H3C firmware compatibility and physical print quality still require supervised validation.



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

The test creates temporary models, runs the worker and checks the downloadable archives without contacting a printer. It covers support on/off, both extruders on three dual-extruder models, all four H3C nozzle diameters (0.2/0.4/0.6/0.8 mm), and cancellation during an H3C slice.

The matrix checks every advertised printer and process combination. The catalog check validates each stock filament, its editor fields and a compatible route. Omit `--catalog` to slice one small test model per stock filament and verify the actual nozzle temperatures, flow ratio, volumetric speed and toolpaths. Use `CHECK_SHARDS` and a zero-based `CHECK_SHARD` to split the full run across containers.

The Docker regression also checks mixed diameters, nine H3C objects, painted faces, transforms, 3MF input and generated tool selections. With Playwright and Chromium installed, run `python tests/slicer_browser.py fjord3d:regression` for a disposable browser test.

To test the dedicated Studio service, build `docker build --target cloud-studio -t fjord3d:studio-test .` and run `python tests/slicer_studio.py fjord3d:regression fjord3d:studio-test`. The test uses an offline Studio container, a real slice and synthetic calibration data.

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
- `MAKERWORLD_CREDENTIALS_ENCRYPTION_KEY` (Fernet key for encrypted MakerWorld credential storage)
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
