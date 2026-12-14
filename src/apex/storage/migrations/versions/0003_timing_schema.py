"""Create the timing schema: results, grid, laps, stints, pit stops, weather, race control.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-14 16:08:27.114857
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Apply this migration."""
    op.execute("CREATE SCHEMA timing")
    op.create_table(
        "lap",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("lap_number", sa.SmallInteger(), nullable=False),
        sa.Column("start_utc", postgresql.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("lap_time_s", sa.Double(), nullable=True),
        sa.Column("sector1_s", sa.Double(), nullable=True),
        sa.Column("sector2_s", sa.Double(), nullable=True),
        sa.Column("sector3_s", sa.Double(), nullable=True),
        sa.Column("speed_i1_kph", sa.Double(), nullable=True),
        sa.Column("speed_i2_kph", sa.Double(), nullable=True),
        sa.Column("speed_trap_kph", sa.Double(), nullable=True),
        sa.Column("is_pit_out_lap", sa.Boolean(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_lap_source_provider"),
        ),
        sa.CheckConstraint("lap_number >= 1", name=op.f("ck_lap_lap_number_positive")),
        sa.CheckConstraint(
            "lap_time_s IS NULL OR lap_time_s >= 0", name=op.f("ck_lap_lap_time_s_non_negative")
        ),
        sa.CheckConstraint(
            "sector1_s IS NULL OR sector1_s >= 0", name=op.f("ck_lap_sector1_s_non_negative")
        ),
        sa.CheckConstraint(
            "sector2_s IS NULL OR sector2_s >= 0", name=op.f("ck_lap_sector2_s_non_negative")
        ),
        sa.CheckConstraint(
            "sector3_s IS NULL OR sector3_s >= 0", name=op.f("ck_lap_sector3_s_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_lap_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_lap_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["ref.session.session_id"], name=op.f("fk_lap_session_id_session")
        ),
        sa.PrimaryKeyConstraint("session_id", "driver_id", "lap_number", name=op.f("pk_lap")),
        schema="timing",
    )
    op.create_table(
        "pit_stop",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("time_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("lap_number", sa.SmallInteger(), nullable=True),
        sa.Column("lane_s", sa.Double(), nullable=True),
        sa.Column("stationary_s", sa.Double(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_pit_stop_source_provider"),
        ),
        sa.CheckConstraint(
            "lane_s IS NULL OR lane_s >= 0", name=op.f("ck_pit_stop_lane_s_non_negative")
        ),
        sa.CheckConstraint(
            "stationary_s IS NULL OR stationary_s >= 0",
            name=op.f("ck_pit_stop_stationary_s_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_pit_stop_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_pit_stop_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["ref.session.session_id"], name=op.f("fk_pit_stop_session_id_session")
        ),
        sa.PrimaryKeyConstraint("session_id", "driver_id", "time_utc", name=op.f("pk_pit_stop")),
        schema="timing",
    )
    op.create_table(
        "race_control_message",
        sa.Column("message_id", sa.UUID(), nullable=False),
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("time_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("category", sa.Text(), nullable=True),
        sa.Column("flag", sa.Text(), nullable=True),
        sa.Column("scope", sa.Text(), nullable=True),
        sa.Column("sector", sa.SmallInteger(), nullable=True),
        sa.Column("driver_id", sa.Text(), nullable=True),
        sa.Column("car_number", sa.SmallInteger(), nullable=True),
        sa.Column("lap_number", sa.SmallInteger(), nullable=True),
        sa.Column("qualifying_phase", sa.SmallInteger(), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_race_control_message_source_provider"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["ref.driver.driver_id"],
            name=op.f("fk_race_control_message_driver_id_driver"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_race_control_message_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_race_control_message_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("message_id", name=op.f("pk_race_control_message")),
        schema="timing",
    )
    op.create_table(
        "session_result",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("car_number", sa.SmallInteger(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=True),
        sa.Column("points", sa.Double(), nullable=True),
        sa.Column("number_of_laps", sa.SmallInteger(), nullable=True),
        sa.Column("dnf", sa.Boolean(), nullable=True),
        sa.Column("dns", sa.Boolean(), nullable=True),
        sa.Column("dsq", sa.Boolean(), nullable=True),
        sa.Column("duration_s", sa.Double(), nullable=True),
        sa.Column("q1_s", sa.Double(), nullable=True),
        sa.Column("q2_s", sa.Double(), nullable=True),
        sa.Column("q3_s", sa.Double(), nullable=True),
        sa.Column("gap_to_leader_s", sa.Double(), nullable=True),
        sa.Column("laps_behind", sa.SmallInteger(), nullable=True),
        sa.Column("gap_to_leader_raw", sa.Text(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_session_result_source_provider"),
        ),
        sa.CheckConstraint(
            "car_number BETWEEN 1 AND 99", name=op.f("ck_session_result_car_number_range")
        ),
        sa.CheckConstraint(
            "duration_s IS NULL OR duration_s >= 0",
            name=op.f("ck_session_result_duration_s_non_negative"),
        ),
        sa.CheckConstraint(
            "gap_to_leader_s IS NULL OR gap_to_leader_s >= 0",
            name=op.f("ck_session_result_gap_to_leader_s_non_negative"),
        ),
        sa.CheckConstraint(
            "number_of_laps IS NULL OR number_of_laps >= 0",
            name=op.f("ck_session_result_number_of_laps_non_negative"),
        ),
        sa.CheckConstraint(
            "points IS NULL OR points >= 0", name=op.f("ck_session_result_points_non_negative")
        ),
        sa.CheckConstraint(
            "position IS NULL OR position >= 1", name=op.f("ck_session_result_position_positive")
        ),
        sa.CheckConstraint(
            "q1_s IS NULL OR q1_s >= 0", name=op.f("ck_session_result_q1_s_non_negative")
        ),
        sa.CheckConstraint(
            "q2_s IS NULL OR q2_s >= 0", name=op.f("ck_session_result_q2_s_non_negative")
        ),
        sa.CheckConstraint(
            "q3_s IS NULL OR q3_s >= 0", name=op.f("ck_session_result_q3_s_non_negative")
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"],
            ["ref.driver.driver_id"],
            name=op.f("fk_session_result_driver_id_driver"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_session_result_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_session_result_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("session_id", "driver_id", name=op.f("pk_session_result")),
        schema="timing",
    )
    op.create_table(
        "starting_grid",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("car_number", sa.SmallInteger(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("qualifying_lap_s", sa.Double(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_starting_grid_source_provider"),
        ),
        sa.CheckConstraint("position >= 1", name=op.f("ck_starting_grid_position_positive")),
        sa.CheckConstraint(
            "qualifying_lap_s IS NULL OR qualifying_lap_s >= 0",
            name=op.f("ck_starting_grid_qualifying_lap_s_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_starting_grid_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_starting_grid_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_starting_grid_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("session_id", "driver_id", name=op.f("pk_starting_grid")),
        schema="timing",
    )
    op.create_table(
        "stint",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("driver_id", sa.Text(), nullable=False),
        sa.Column("stint_number", sa.SmallInteger(), nullable=False),
        sa.Column("compound_raw", sa.Text(), nullable=True),
        sa.Column("compound", sa.Text(), nullable=True),
        sa.Column("lap_start", sa.SmallInteger(), nullable=True),
        sa.Column("lap_end", sa.SmallInteger(), nullable=True),
        sa.Column("tyre_age_at_start", sa.SmallInteger(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "compound IN ('soft', 'medium', 'hard', 'intermediate', 'wet')",
            name=op.f("ck_stint_compound"),
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_stint_source_provider"),
        ),
        sa.CheckConstraint(
            "lap_start IS NULL OR lap_end IS NULL OR lap_end >= lap_start - 1",
            name=op.f("ck_stint_lap_order"),
        ),
        sa.CheckConstraint(
            "tyre_age_at_start IS NULL OR tyre_age_at_start >= 0",
            name=op.f("ck_stint_tyre_age_at_start_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["driver_id"], ["ref.driver.driver_id"], name=op.f("fk_stint_driver_id_driver")
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_stint_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"], ["ref.session.session_id"], name=op.f("fk_stint_session_id_session")
        ),
        sa.PrimaryKeyConstraint("session_id", "driver_id", "stint_number", name=op.f("pk_stint")),
        schema="timing",
    )
    op.create_table(
        "weather_sample",
        sa.Column("session_id", sa.Text(), nullable=False),
        sa.Column("time_utc", postgresql.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("air_temp_c", sa.Double(), nullable=True),
        sa.Column("track_temp_c", sa.Double(), nullable=True),
        sa.Column("humidity_pct", sa.Double(), nullable=True),
        sa.Column("pressure_mbar", sa.Double(), nullable=True),
        sa.Column("rainfall", sa.SmallInteger(), nullable=True),
        sa.Column("wind_direction_deg", sa.SmallInteger(), nullable=True),
        sa.Column("wind_speed_ms", sa.Double(), nullable=True),
        sa.Column("source_provider", sa.Text(), nullable=False),
        sa.Column("ingestion_run_id", sa.UUID(), nullable=False),
        sa.Column(
            "created_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            postgresql.TIMESTAMP(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "source_provider IN ('fastf1', 'openf1', 'jolpica', 'open_meteo', 'manual', 'apex_derived')",
            name=op.f("ck_weather_sample_source_provider"),
        ),
        sa.CheckConstraint(
            "rainfall IS NULL OR rainfall >= 0",
            name=op.f("ck_weather_sample_rainfall_non_negative"),
        ),
        sa.CheckConstraint(
            "wind_speed_ms IS NULL OR wind_speed_ms >= 0",
            name=op.f("ck_weather_sample_wind_speed_ms_non_negative"),
        ),
        sa.ForeignKeyConstraint(
            ["ingestion_run_id"],
            ["meta.ingestion_run.run_id"],
            name=op.f("fk_weather_sample_ingestion_run_id_ingestion_run"),
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["ref.session.session_id"],
            name=op.f("fk_weather_sample_session_id_session"),
        ),
        sa.PrimaryKeyConstraint("session_id", "time_utc", name=op.f("pk_weather_sample")),
        schema="timing",
    )


def downgrade() -> None:
    """Revert this migration."""
    op.drop_table("weather_sample", schema="timing")
    op.drop_table("stint", schema="timing")
    op.drop_table("starting_grid", schema="timing")
    op.drop_table("session_result", schema="timing")
    op.drop_table("race_control_message", schema="timing")
    op.drop_table("pit_stop", schema="timing")
    op.drop_table("lap", schema="timing")
    op.execute("DROP SCHEMA timing")
