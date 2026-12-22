# Saved setup spots and explicit Tonight selection

## Workflow

**Locations** shows the observing home and other saved sites. Add or edit a secondary site for Sky View without changing Tonight. Edit home opens the existing settings. Cancel returns to Locations. Only saving the home updates the planning location.

Use **Local obstructions** to enter a survey for your home. Open **Saved setup spots** to name,
load, save and delete complete reviewed surveys. Saving never enables a survey.
An existing spot must be loaded before it can be edited/replaced. Saving requires
both the editor's complete-coverage confirmation and a separate review of the exact
scope position/height, with an explicit source declaration. Incomplete drafts can
still be exported using the editor; they cannot be saved as planning-ready spots.

**Local obstructions for Tonight** defaults to Off. Select a named reviewed spot,
then Refresh plan. The choice lasts only in this signed-in page, never localStorage
or the account. Reload/logout/account changes/BFCache reset selection to Off. A
selected spot that changes, is deleted, or becomes invalid stays explicitly
unavailable until the user re-selects its reviewed revision or chooses Off.
Saving/loading never silently updates the active revision. Selection changes and
saved-list reloads invalidate visible/in-flight plans. Older account and selection responses are ignored.

Only the hosted primary observing home is used by Tonight. Other homes' spots
cannot be applied. This stage deliberately does not add a multi-home switcher or
local-mode persistence; local preview/export behavior remains available.

## Storage and isolation

One additive `obstruction_spots` table stores owner, parent observing home, name,
immutable schema version, revision, geometry JSON, source quality, review/update
timestamps and a home-geometry binding. Composite owner foreign key cascades
on home deletion. PostgreSQL migration enables and forces RLS with owner checks,
revokes public/anon/authenticated access, and grants the existing app role access.
No role, credential, or other security configuration is changed.

The bounded JSON reader accepts at most 128 KiB and rejects duplicate/nonfinite
JSON, extra fields and invalid geometry without echoing submitted input. CRUD
uses authenticated tenant sessions and filters both owner and home. Updates and
deletes use atomic revision comparisons. Supported PostgreSQL saves/deletes lock
the parent row, serializing the 32-spot cap and concurrent home changes. Home edits
that change coordinates, elevation, timezone or rig invalidate all its survey
bindings and increment revisions in the same transaction. Reverting coordinates
does not restore confirmation. A fresh save after explicit review is required.
Direct unsupported database edits are not an authorized data workflow.

SQLite does not enforce row locks.

## Planning and provenance

`GET/POST /tonight` add optional `obstruction_spot_id` and
`obstruction_revision` query parameters. Omit both for Off; providing only one
fails validation. The server checks ownership, primary home, exact revision,
source, home binding and geometry before constructing an immutable request
snapshot. An invalid selection yields a clear error before planning, never an
unobstructed fallback. A request uses its validated snapshot; later edits do not
retroactively change an already generated plan. Refresh after environmental changes.

Tonight returns applied/off provenance. Hosted recommendation history retains
spot ID/name/revision/source/review timestamp and the full geometry snapshot in
existing JSON provenance, so later edits/deletion cannot rewrite the evidence for
an earlier plan. Spot and Tonight responses use no-store. No image, precise spot
GPS, camera access, telescope control or payload logging is introduced.

Source quality currently accepts `manual_measured` (user-declared, not verified
accuracy) or `synthetic` (testing only, never accepted by Tonight). Storage reserves
`photo_estimate`, but the write API rejects it and no extractor/upload exists.
Future photo estimates need explicit pose/projection assumptions, observed and
unknown coverage, review/correction state and uncertainty treatment; review alone
must not certify angular accuracy. Four iPhone cardinal photos are not currently
converted into a calibrated map. A future metadata/schema extension must preserve
that distinction rather than relabel estimates as measured.

Existing obstruction planning retains the independent 35° floor, one-minute UTC
samples and conservative angular checks, longest contiguous clear window, blocked
interval reasons and DST safeguards. The scheduler never joins disjoint clear
windows. This remains advisory target-center clearance, not continuous visibility
or full-frame clearance. See `OBSTRUCTION_PROFILE_PROTOTYPE.md` for exact limits.
