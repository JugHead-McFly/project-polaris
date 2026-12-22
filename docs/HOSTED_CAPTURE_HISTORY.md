# NAS history in hosted planning

The hosted planner now accepts an account-owned compact session ledger. The legacy local captures/session tables remain unavailable to hosted planning. Raw FITS files, NAS paths and the local database stay local. The separate finished preview step sends resized JPEGs.

`scripts/sync_nas_capture_history.py` reads verified archive proofs after the newest archive run reports Complete. It groups original successful raw FITS exposures by native session, derives duration from exposure metadata in the filenames, excludes failed frames, calibration, thumbnails, stacked/restacked products and stack-only legacy imports, and deduplicates repeated content hashes. This is recorded exposure time, not a quality grade. The raw importer never grants stack credit.

## Reviewed historical stacks

An offline review can attach a JSON object to the existing legacy review_flags array. It contains fits_v1 (original FITS SHA-256), seconds (EXPTIME), start (local filename timestamp) and end (matching DATE-OBS). Preserve the original string flags, reported values and import hash. Ordinary legacy imports accept only string flags. Removing the review object reverses credit.

Portfolio, Catalogue and Tonight recalculate from the same account history. A reviewed stack contributes one session and its exposure time, with no inferred frames, filter allocation or quality. Conflicting references to one digest are withheld. For the same catalogue target, the first eligible stack in target and source-key order wins overlapping intervals. Raw sessions take precedence with a conservative 36-hour margin on either side because legacy timezone information is uncertain. This may temporarily exclude distinct nearby sessions. Check original files and timing before attaching any review. Unmatched records receive no credit.

Hosted session identity is unique per account/source session. Repeat syncs update the same row and never add its time again. Sync is additive across sessions; absence from a later manifest does not erase previously recorded imaging. Target aliases such as C20 / C 20 / NGC7000 normalize to the same target. Progress is currently combined across filters, with the breakdown retained in the API; goals remain broad existing planning baselines, not filter-specific quality requirements.

## Authentication and isolation

Signed-in users can connect or revoke their importer under Imaging progress. Pairing rotates a random 384-bit credential, valid for one year, scoped to summary and finished preview ingestion. Only its SHA-256 is stored server-side. Both new tables enforce tenant ownership with FORCE RLS; runtime has no RLS bypass. The sync endpoint uses the supplied owner ID to establish a tenant context and then verifies that owner's credential before admitting a bounded, schema-validated body. It cannot read other account data or authorize any other API.

The downloaded pairing file is a secret. On Windows, `--pair PATH` validates and encrypts it with DPAPI CurrentUser, verifies decryption, then deletes that exact plaintext download. Credentials and state stay outside Git. Re-pair after expiry or Windows-account migration; never paste credentials into chat.

Example (from repository root using its Python environment):

```
.venv\Scripts\python.exe scripts\sync_nas_capture_history.py --export .cache\capture-preview.json --state .cache\capture-sync
.venv\Scripts\python.exe scripts\sync_nas_capture_history.py --pair C:\Users\Doug\Downloads\polaris-library-pairing.json
```

Default archive proof root: `G:\Polaris_Workspace\ArchiveHistory`. Default private sync state: `G:\Polaris_Workspace\HostedLibrarySync`. The sync never changes NAS/device payloads or archive receipts. A PC-side scheduled task may run it after archive completion; it requires the PC to be on and the owning Windows account available. Failed publication defers sync. The website exposes last successful sync and recorded per-target hours.

## Planning behavior

Hosted `/tonight`, `/planner/tonight`, and `/planner/schedule` use only the authenticated owner's ledger. Reaching the existing integration goal invokes the existing 75-point completed-target penalty. It is a de-prioritization, not a target ban: visibility and other conditions still matter. Catalog settings remain labeled catalog-derived because this ledger has no image-quality analysis. Recommendation provenance retains the progress snapshot used for that plan.

Migration: `20261006_0010`. Tests cover repeat imports, tenant separation, token ownership/expiry, duplicate and conflicting manifests, exposure exclusions, target aliasing, the completed-target score penalty, and visible progress. Production PostgreSQL isolation was additionally checked with rolled-back two-owner fixtures before deployment. The historical resize-chart JavaScript test already references an absent `accuracyChart` block at the preceding commit; it is unrelated to this change and remains obsolete.

## Finished image sync

Export a static JPEG, PNG or WebP directly into `\\Synology_NAS\Astrophotography\40_Finished`. Use one file per target, named with its catalogue ID (M31.jpg, M57.png, C20.webp or NGC7000.jpg). Use only one alias for each object. Common planet names and Moon are also accepted. Keep drafts and alternate versions outside this folder. The preview belongs to the entire target. It adds no exposures or quality points.

After a successful scheduled archive sync, files stable for at least a minute are resized to 1600 pixels on the long edge or smaller. Only a metadata-free JPEG is sent with the paired credential. The hosted app checks the target against credited account history and re-encodes before storing one private preview per target. A replacement updates the preview. Removing an original does not delete the hosted copy. Sign-in is required to view it. No originals are changed.

The Windows task uses the current Windows user's NAS permissions. Check finished-last-run.json in the sync state directory for deferred files and errors. The finished_previews table is a rebuildable cache outside the history backup. To rebuild after a restore, rename finished-sync.json in the state directory and run the task again with the originals available.
