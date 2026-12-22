# Sky view

From Locations, choose **View sky** on any saved site to set the coordinates and current UTC time. Changing sites clears the temporary skyline after confirmation.

Open Locations or Edit home → **Sky view**. Choose Use observing home or explicitly enter latitude, east longitude, elevation, IANA display timezone and UTC instant. Pick up to twelve existing catalog targets and Calculate sky. Hour buttons recalculate; Now sets the input and requires Calculate. The authenticated read-only API uses the existing Polaris astronomy service and tenant-scoped home lookup. Coordinates are not written to settings. Signing out, account changes and browser history restoration reset the view.

The horizontally scrollable SVG uses linear true-north clockwise azimuth 0–360° and geometric altitude 0–90°, with a 10° grid. These are angular diagram axes, not a panorama projection. Target centers below zero remain in the result list but are not drawn. Missing calculations remain unavailable. True north occurs at both ends. Changing latitude, longitude or elevation clears the display skyline.

## Landscape honesty

The initial landscape is unknown. Load synthetic demo explicitly loads a fictional partial outline and an equatorial example location; all target calculations still use the real astronomy service. Sketching requires at least two points in a finished segment. Separate segments preserve unknown gaps; no extrapolation or joining across gaps occurs. Import/export uses bounded `polaris-skyline` version 1 JSON with ascending azimuth/altitude points, source and notes. Source claims are user declarations, not verified accuracy. North seam and shared endpoint heights must agree. A hand sketch does not become measured because it looks plausible.

Black polygons cover zero elevation up to the supplied skyline. Overhead roofs and bounded altitude sectors are **not modeled in this display**; above a skyline is explicitly not a clearance claim. This format is separate from the scheduling obstruction profile and does not enable or change a saved spot or Tonight. It checks target centers at a single instant, not frame extent, safety limits, continuous tracks or scheduling samples. No automatic photographic calibration, heading sensor, pixel-to-angle conversion, 3D view, or image upload is implemented. Opposite phone panorama sweeps do not establish calibrated 180° image spans. A single measured roof peak cannot define a surrounding silhouette.

## Selected-time inspector

The per-target result explains the existing 35° imaging floor at the selected
instant and whether the Sun is at or below −18° (astronomical darkness). The
solar calculation uses the same geometric Astroplan method as nightly darkness;
target positions reuse the fixed-target and time-specific planet calculations.
These are instantaneous facts, not a duration or a new Tonight recommendation.
Unavailable solar calculations stay unknown. Weather is explicitly not evaluated.

Landscape reasoning remains client-side against the current displayed skyline.
It distinguishes at/below the outline, above the outline with unknown overhead
clearance, and unknown gaps. Synthetic, approximate, and user-declared measured
sources retain their uncertainty labels. Meeting the altitude floor and darkness
criteria does not establish full-frame or overhead clearance, weather suitability,
or a usable observing interval. UTC/local timestamps, display timezone, coordinates
and elevation identify the calculation; editing time, zone or site invalidates it.

Review found no ranking-before-visibility truncation: all catalog targets are
planned before the observable shortlist is selected. A synthetic regression keeps
a last-listed, low-score, sole observable target eligible even when earlier targets
have higher scores.
