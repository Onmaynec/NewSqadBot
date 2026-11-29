"""Community & Gaming: additive schema (including retained party history)."""
from alembic import op

revision = "0022_community_gaming"
down_revision = "0021_moderation_automation"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE gaming_event_series (
	id INTEGER NOT NULL,
	guild_id BIGINT NOT NULL,
	creator_id BIGINT NOT NULL,
	title VARCHAR(100) NOT NULL,
	interval_days INTEGER NOT NULL,
	occurrences INTEGER NOT NULL,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_gaming_series_limits CHECK (interval_days BETWEEN 1 AND 30 AND occurrences BETWEEN 2 AND 12)
)""")
    op.execute('CREATE INDEX ix_gaming_event_series_guild_id ON gaming_event_series (guild_id)')
    op.execute("""CREATE TABLE gaming_groups (
	id INTEGER NOT NULL,
	guild_id BIGINT NOT NULL,
	name VARCHAR(80) NOT NULL,
	name_key VARCHAR(160) NOT NULL,
	game VARCHAR(80) NOT NULL,
	game_key VARCHAR(160) NOT NULL,
	kind VARCHAR(12) NOT NULL,
	captain_id BIGINT NOT NULL,
	created_at BIGINT NOT NULL,
	archived_at BIGINT,
	PRIMARY KEY (id),
	UNIQUE (guild_id, name_key),
	CONSTRAINT ck_gaming_group_kind CHECK (kind IN ('group','clan'))
)""")
    op.execute('CREATE INDEX ix_gaming_group_guild ON gaming_groups (guild_id, kind)')
    op.execute("""CREATE TABLE gaming_profiles (
	id INTEGER NOT NULL,
	guild_id BIGINT NOT NULL,
	user_id BIGINT NOT NULL,
	game VARCHAR(80) NOT NULL,
	game_key VARCHAR(160) NOT NULL,
	rank VARCHAR(60) NOT NULL,
	role VARCHAR(60) NOT NULL,
	activity VARCHAR(80) NOT NULL,
	visible BOOLEAN NOT NULL,
	updated_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (guild_id, user_id, game_key)
)""")
    op.execute('CREATE INDEX ix_gaming_profile_search ON gaming_profiles (guild_id, game_key, visible)')
    op.execute("""CREATE TABLE gaming_event_occurrences (
	id INTEGER NOT NULL,
	series_id INTEGER NOT NULL,
	event_id INTEGER NOT NULL,
	position INTEGER NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (series_id, position),
	FOREIGN KEY(series_id) REFERENCES gaming_event_series (id),
	UNIQUE (event_id),
	FOREIGN KEY(event_id) REFERENCES community_events (id)
)""")
    op.execute("""CREATE TABLE gaming_memberships (
	id INTEGER NOT NULL,
	group_id INTEGER NOT NULL,
	user_id BIGINT NOT NULL,
	status VARCHAR(12) NOT NULL,
	invited_at BIGINT NOT NULL,
	joined_at BIGINT,
	PRIMARY KEY (id),
	UNIQUE (group_id, user_id),
	CONSTRAINT ck_gaming_member_status CHECK (status IN ('invited','member','left')),
	FOREIGN KEY(group_id) REFERENCES gaming_groups (id)
)""")
    op.execute("""CREATE TABLE gaming_party_visits (
	id INTEGER NOT NULL,
	party_id INTEGER NOT NULL,
	user_id BIGINT NOT NULL,
	joined_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (party_id, user_id),
	FOREIGN KEY(party_id) REFERENCES party_listings (id)
)""")
    op.execute('CREATE INDEX ix_gaming_visit_user ON gaming_party_visits (user_id, party_id)')
    op.execute("""CREATE TABLE gaming_sessions (
	id INTEGER NOT NULL,
	group_id INTEGER NOT NULL,
	kind VARCHAR(12) NOT NULL,
	event_id INTEGER,
	party_id INTEGER,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_gaming_session_link CHECK ((kind = 'play' AND party_id IS NOT NULL AND event_id IS NULL) OR (kind = 'training' AND event_id IS NOT NULL AND party_id IS NULL)),
	FOREIGN KEY(group_id) REFERENCES gaming_groups (id),
	UNIQUE (event_id),
	FOREIGN KEY(event_id) REFERENCES community_events (id),
	UNIQUE (party_id),
	FOREIGN KEY(party_id) REFERENCES party_listings (id)
)""")
    op.execute('CREATE INDEX ix_gaming_session_group ON gaming_sessions (group_id, created_at)')
    op.execute("""CREATE TABLE gaming_tournaments (
	id INTEGER NOT NULL,
	guild_id BIGINT NOT NULL,
	creator_id BIGINT NOT NULL,
	title VARCHAR(100) NOT NULL,
	game VARCHAR(80) NOT NULL,
	game_key VARCHAR(160) NOT NULL,
	capacity INTEGER NOT NULL,
	team_size INTEGER NOT NULL,
	status VARCHAR(12) NOT NULL,
	champion_id INTEGER,
	created_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	CONSTRAINT ck_gaming_tournament_limits CHECK (capacity IN (2,4,8,16) AND team_size BETWEEN 1 AND 25),
	CONSTRAINT ck_gaming_tournament_status CHECK (status IN ('registration','active','finished','cancelled')),
	FOREIGN KEY(champion_id) REFERENCES gaming_groups (id)
)""")
    op.execute('CREATE INDEX ix_gaming_tournament_guild ON gaming_tournaments (guild_id, status)')
    op.execute("""CREATE TABLE gaming_tournament_entries (
	id INTEGER NOT NULL,
	tournament_id INTEGER NOT NULL,
	group_id INTEGER NOT NULL,
	roster_json TEXT NOT NULL,
	seed INTEGER,
	registered_at BIGINT NOT NULL,
	PRIMARY KEY (id),
	UNIQUE (tournament_id, group_id),
	FOREIGN KEY(tournament_id) REFERENCES gaming_tournaments (id),
	FOREIGN KEY(group_id) REFERENCES gaming_groups (id)
)""")
    op.execute("""CREATE TABLE gaming_tournament_matches (
	id INTEGER NOT NULL,
	tournament_id INTEGER NOT NULL,
	round INTEGER NOT NULL,
	slot INTEGER NOT NULL,
	left_id INTEGER,
	right_id INTEGER,
	left_score INTEGER,
	right_score INTEGER,
	winner_id INTEGER,
	reported_by BIGINT,
	reported_at BIGINT,
	PRIMARY KEY (id),
	UNIQUE (tournament_id, round, slot),
	CONSTRAINT ck_gaming_match_position CHECK (round BETWEEN 1 AND 4 AND slot BETWEEN 1 AND 8),
	CONSTRAINT ck_gaming_match_result CHECK ((winner_id IS NULL AND left_score IS NULL AND right_score IS NULL) OR (left_id IS NOT NULL AND right_id IS NOT NULL AND left_score BETWEEN 0 AND 999 AND right_score BETWEEN 0 AND 999 AND ((left_score > right_score AND winner_id = left_id) OR (right_score > left_score AND winner_id = right_id)))),
	FOREIGN KEY(tournament_id) REFERENCES gaming_tournaments (id),
	FOREIGN KEY(left_id) REFERENCES gaming_groups (id),
	FOREIGN KEY(right_id) REFERENCES gaming_groups (id),
	FOREIGN KEY(winner_id) REFERENCES gaming_groups (id)
)""")
    op.execute("INSERT INTO gaming_party_visits (party_id,user_id,joined_at) SELECT party_id,user_id,joined_at FROM party_members")


def downgrade():
    raise RuntimeError("0022: restore a verified pre-upgrade backup to retain gaming history")
