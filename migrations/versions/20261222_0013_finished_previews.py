"""Private, rebuildable preview cache. Originals remain on the NAS."""
from alembic import op
import sqlalchemy as sa

revision = "20261222_0013"
down_revision = "20261013_0012"
branch_labels = depends_on = None


def upgrade():
    op.create_table("finished_previews",
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("profiles.user_id", ondelete="CASCADE"), primary_key=True),
        sa.Column("target", sa.String(100), primary_key=True),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("jpeg", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint("length(jpeg) BETWEEN 1 AND 1500000"))
    if op.get_context().dialect.name == "postgresql":
        for statement in """ALTER TABLE finished_previews ENABLE ROW LEVEL SECURITY;
ALTER TABLE finished_previews FORCE ROW LEVEL SECURITY;
CREATE POLICY finished_previews_owner ON finished_previews
USING (user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid)
WITH CHECK (user_id = NULLIF(current_setting('app.current_user_id', true), '')::uuid);
REVOKE ALL ON finished_previews FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT, UPDATE ON finished_previews TO polaris_app;""".strip().strip(";").split(";"):
            op.execute(statement.strip())


def downgrade():
    op.drop_table("finished_previews")
