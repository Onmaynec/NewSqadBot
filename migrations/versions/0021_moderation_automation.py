"""Moderation & Automation: additive, preserves all existing records."""
from alembic import op

revision = "0021_moderation_automation"
down_revision = "0020_workspace"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE moderation_violations (
	id INTEGER NOT NULL,
	guild_id BIGINT NOT NULL,
	user_id BIGINT NOT NULL,
	actor_id BIGINT NOT NULL,
	title VARCHAR(120) NOT NULL,
	details VARCHAR(1000) NOT NULL,
	points INTEGER NOT NULL,
	created_at BIGINT NOT NULL,
	voided_at BIGINT,
	voided_by BIGINT,
	void_reason VARCHAR(400),
	PRIMARY KEY (id)
)""")
    op.execute("CREATE INDEX ix_violation_subject ON moderation_violations (guild_id, user_id, created_at)")
    op.execute("""CREATE TABLE moderation_violation_cases (
	id INTEGER NOT NULL,
	violation_id INTEGER NOT NULL,
	case_id INTEGER NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_violation_case UNIQUE (case_id),
	FOREIGN KEY(violation_id) REFERENCES moderation_violations (id),
	FOREIGN KEY(case_id) REFERENCES moderation_cases (id)
)""")
    op.execute("""CREATE TABLE moderation_appeals (
	id INTEGER NOT NULL,
	guild_id BIGINT NOT NULL,
	user_id BIGINT NOT NULL,
	case_id INTEGER NOT NULL,
	submitted_by BIGINT NOT NULL,
	reason VARCHAR(1000) NOT NULL,
	status VARCHAR(16) NOT NULL,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT uq_appeal_case UNIQUE (case_id),
	FOREIGN KEY(case_id) REFERENCES moderation_cases (id)
)""")
    op.execute("CREATE INDEX ix_appeal_queue ON moderation_appeals (guild_id, status, id)")
    op.execute("""CREATE TABLE moderation_appeal_events (
	id INTEGER NOT NULL,
	appeal_id INTEGER NOT NULL,
	actor_id BIGINT NOT NULL,
	status VARCHAR(16) NOT NULL,
	note VARCHAR(1000) NOT NULL,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	FOREIGN KEY(appeal_id) REFERENCES moderation_appeals (id)
)""")
    op.execute("""CREATE TABLE automation_rules (
	id INTEGER NOT NULL,
	guild_id BIGINT NOT NULL,
	actor_id BIGINT NOT NULL,
	title VARCHAR(100) NOT NULL,
	config_json TEXT NOT NULL,
	enabled INTEGER NOT NULL,
	cursor BIGINT NOT NULL,
	next_at BIGINT NOT NULL,
	failures INTEGER NOT NULL,
	retry_at BIGINT NOT NULL,
	created_at BIGINT NOT NULL,
	updated_at BIGINT NOT NULL,
	PRIMARY KEY (id)
)""")
    op.execute("CREATE INDEX ix_automation_rules_guild ON automation_rules (guild_id, enabled)")
    op.execute("""CREATE TABLE automation_runs (
	id INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT,
	rule_id INTEGER NOT NULL,
	event_key VARCHAR(80) NOT NULL,
	status VARCHAR(16) NOT NULL,
	detail VARCHAR(240) NOT NULL,
	created_at BIGINT NOT NULL,
	CONSTRAINT uq_automation_event UNIQUE (rule_id, event_key),
	FOREIGN KEY(rule_id) REFERENCES automation_rules (id)
)""")
    op.execute("CREATE INDEX ix_automation_runs_rule ON automation_runs (rule_id, created_at)")


def downgrade():
    raise RuntimeError("0021: restore a verified pre-upgrade backup to retain moderation and automation history")
