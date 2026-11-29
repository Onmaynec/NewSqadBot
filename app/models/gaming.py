"""Долговечные игровые профили, составы, сессии и турнирная сетка."""
from sqlalchemy import BigInteger, Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base


class GameProfile(Base):
    __tablename__ = "gaming_profiles"
    __table_args__ = (UniqueConstraint("guild_id", "user_id", "game_key"), Index("ix_gaming_profile_search", "guild_id", "game_key", "visible"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    user_id: Mapped[int] = mapped_column(BigInteger)
    game: Mapped[str] = mapped_column(String(80))
    game_key: Mapped[str] = mapped_column(String(160))
    rank: Mapped[str] = mapped_column(String(60))
    role: Mapped[str] = mapped_column(String(60))
    activity: Mapped[str] = mapped_column(String(80))
    visible: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[int] = mapped_column(BigInteger)


class GamingGroup(Base):
    __tablename__ = "gaming_groups"
    __table_args__ = (UniqueConstraint("guild_id", "name_key"), Index("ix_gaming_group_guild", "guild_id", "kind"),
                      CheckConstraint("kind IN ('group','clan')", name="ck_gaming_group_kind"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(80))
    name_key: Mapped[str] = mapped_column(String(160))
    game: Mapped[str] = mapped_column(String(80))
    game_key: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(12))
    captain_id: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[int] = mapped_column(BigInteger)
    archived_at: Mapped[int | None] = mapped_column(BigInteger)


class GamingMembership(Base):
    __tablename__ = "gaming_memberships"
    __table_args__ = (UniqueConstraint("group_id", "user_id"),
                      CheckConstraint("status IN ('invited','member','left')", name="ck_gaming_member_status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("gaming_groups.id"))
    user_id: Mapped[int] = mapped_column(BigInteger)
    status: Mapped[str] = mapped_column(String(12))
    invited_at: Mapped[int] = mapped_column(BigInteger)
    joined_at: Mapped[int | None] = mapped_column(BigInteger)


class GamingSession(Base):
    __tablename__ = "gaming_sessions"
    __table_args__ = (Index("ix_gaming_session_group", "group_id", "created_at"),
                      CheckConstraint("(kind = 'play' AND party_id IS NOT NULL AND event_id IS NULL) OR "
                                      "(kind = 'training' AND event_id IS NOT NULL AND party_id IS NULL)",
                                      name="ck_gaming_session_link"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("gaming_groups.id"))
    kind: Mapped[str] = mapped_column(String(12))
    event_id: Mapped[int | None] = mapped_column(ForeignKey("community_events.id"), unique=True)
    party_id: Mapped[int | None] = mapped_column(ForeignKey("party_listings.id"), unique=True)
    created_at: Mapped[int] = mapped_column(BigInteger)


class EventSeries(Base):
    __tablename__ = "gaming_event_series"
    __table_args__ = (CheckConstraint("interval_days BETWEEN 1 AND 30 AND occurrences BETWEEN 2 AND 12",
                                      name="ck_gaming_series_limits"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger, index=True)
    creator_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(100))
    interval_days: Mapped[int] = mapped_column(Integer)
    occurrences: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[int] = mapped_column(BigInteger)


class EventOccurrence(Base):
    __tablename__ = "gaming_event_occurrences"
    __table_args__ = (UniqueConstraint("series_id", "position"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    series_id: Mapped[int] = mapped_column(ForeignKey("gaming_event_series.id"))
    event_id: Mapped[int] = mapped_column(ForeignKey("community_events.id"), unique=True)
    position: Mapped[int] = mapped_column(Integer)


class Tournament(Base):
    __tablename__ = "gaming_tournaments"
    __table_args__ = (Index("ix_gaming_tournament_guild", "guild_id", "status"),
                      CheckConstraint("capacity IN (2,4,8,16) AND team_size BETWEEN 1 AND 25",
                                      name="ck_gaming_tournament_limits"),
                      CheckConstraint("status IN ('registration','active','finished','cancelled')",
                                      name="ck_gaming_tournament_status"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(BigInteger)
    creator_id: Mapped[int] = mapped_column(BigInteger)
    title: Mapped[str] = mapped_column(String(100))
    game: Mapped[str] = mapped_column(String(80))
    game_key: Mapped[str] = mapped_column(String(160))
    capacity: Mapped[int] = mapped_column(Integer)
    team_size: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(12))
    champion_id: Mapped[int | None] = mapped_column(ForeignKey("gaming_groups.id"))
    created_at: Mapped[int] = mapped_column(BigInteger)


class TournamentEntry(Base):
    __tablename__ = "gaming_tournament_entries"
    __table_args__ = (UniqueConstraint("tournament_id", "group_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tournament_id: Mapped[int] = mapped_column(ForeignKey("gaming_tournaments.id"))
    group_id: Mapped[int] = mapped_column(ForeignKey("gaming_groups.id"))
    roster_json: Mapped[str] = mapped_column(Text)
    seed: Mapped[int | None] = mapped_column(Integer)
    registered_at: Mapped[int] = mapped_column(BigInteger)


class TournamentMatch(Base):
    __tablename__ = "gaming_tournament_matches"
    __table_args__ = (UniqueConstraint("tournament_id", "round", "slot"),
                      CheckConstraint("round BETWEEN 1 AND 4 AND slot BETWEEN 1 AND 8", name="ck_gaming_match_position"),
                      CheckConstraint("(winner_id IS NULL AND left_score IS NULL AND right_score IS NULL) OR "
                                      "(left_id IS NOT NULL AND right_id IS NOT NULL AND left_score BETWEEN 0 AND 999 "
                                      "AND right_score BETWEEN 0 AND 999 AND "
                                      "((left_score > right_score AND winner_id = left_id) OR "
                                      "(right_score > left_score AND winner_id = right_id)))",
                                      name="ck_gaming_match_result"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tournament_id: Mapped[int] = mapped_column(ForeignKey("gaming_tournaments.id"))
    round: Mapped[int] = mapped_column(Integer)
    slot: Mapped[int] = mapped_column(Integer)
    left_id: Mapped[int | None] = mapped_column(ForeignKey("gaming_groups.id"))
    right_id: Mapped[int | None] = mapped_column(ForeignKey("gaming_groups.id"))
    left_score: Mapped[int | None] = mapped_column(Integer)
    right_score: Mapped[int | None] = mapped_column(Integer)
    winner_id: Mapped[int | None] = mapped_column(ForeignKey("gaming_groups.id"))
    reported_by: Mapped[int | None] = mapped_column(BigInteger)
    reported_at: Mapped[int | None] = mapped_column(BigInteger)


class GamingPartyVisit(Base):
    """Участие сохраняется даже после выхода из временной группы."""
    __tablename__ = "gaming_party_visits"
    __table_args__ = (UniqueConstraint("party_id", "user_id"), Index("ix_gaming_visit_user", "user_id", "party_id"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    party_id: Mapped[int] = mapped_column(ForeignKey("party_listings.id"))
    user_id: Mapped[int] = mapped_column(BigInteger)
    joined_at: Mapped[int] = mapped_column(BigInteger)
