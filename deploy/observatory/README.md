# Polaris browser address

Render runs this directory as a free Docker web service. It forwards to the
existing Render app over HTTPS. No database credentials or second application
worker are required. The NAS uses the original endpoint directly. Keep the
origin service and its hostname active. Before retiring the origin, disable
this service or update its fixed destination and verify ownership first.

Use /health/ready for health checks. Verify /operator, authenticated history,
and a 401 on anonymous /capture-history. For rollback use the original site.
Each browser origin has separate login storage. Configure the new operator
URLs in the Supabase redirect allowlist for password recovery.
