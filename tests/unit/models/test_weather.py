"""Weather origins and model."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import numpy as np
import polars as pl
import pytest

from apex.models.protocols import WeatherQuery
from apex.models.weather import WeatherModel, evaluate_weather, weather_origins

START = datetime(2024, 3, 2, 15, tzinfo=UTC)


def _samples(
    session_id: str,
    *,
    minutes: int = 120,
    cooling: float = 0.05,
    rain_from: int | None = None,
    circuit: str = "alpha",
    seed: int = 0,
) -> list[dict[str, object]]:
    rng = np.random.default_rng(seed)
    rows = []
    for m in range(minutes):
        raining = rain_from is not None and m >= rain_from
        rows.append(
            {
                "session_id": session_id,
                "circuit_id": circuit,
                "season": int(session_id[:4]),
                "time_utc": START + timedelta(minutes=m),
                "air_temp_c": 25.0,
                "track_temp_c": 45.0 - cooling * m + rng.normal(0, 0.2),
                "humidity_pct": 90.0 if raining or (rain_from and m >= rain_from - 15) else 50.0,
                "pressure_mbar": 1010.0,
                "rainfall": raining,
                "wind_speed_ms": 1.0,
            }
        )
    return rows


def test_origins_pair_now_with_later_and_earlier_samples() -> None:
    rows = pl.DataFrame(_samples("2024-01-R", minutes=60, cooling=0.1, rain_from=30))
    origins = weather_origins(rows, horizons=(10,))
    at = origins.filter(pl.col("time_utc") == START + timedelta(minutes=25)).row(0, named=True)
    assert at["target_rain"] is True
    assert at["rain_now"] is False
    assert at["temp_change"] == pytest.approx(-1.0, abs=0.6)
    assert origins["time_utc"].max() == START + timedelta(minutes=49)
    after = origins.filter(pl.col("time_utc") == START + timedelta(minutes=35)).row(0, named=True)
    assert after["rain_now"] is True
    assert after["rain_recent"] is False  # raining now is not "recent" rain


def _origins() -> pl.DataFrame:
    rows = []
    for i, season in enumerate((2022, 2023, 2024)):
        for r in range(6):
            rain = 60 if r == 0 else None
            rows += _samples(f"{season}-{r:02d}-R", rain_from=rain, seed=10 * i + r)
    return weather_origins(pl.DataFrame(rows))


def test_trend_removes_the_cooling_bias_of_persistence() -> None:
    origins = _origins()
    report = evaluate_weather(origins, ("persistence", "trend"), ("climatology",), (2024,))
    forward = report["temperature"]["forward"]
    assert forward["persistence"]["30"]["bias"] == pytest.approx(-1.5, abs=0.2)
    assert abs(forward["trend"]["30"]["bias"]) < 0.2
    assert forward["trend"]["30"]["mae"] < forward["persistence"]["30"]["mae"]


def test_rain_logistic_beats_climatology() -> None:
    origins = _origins()
    report = evaluate_weather(origins, ("persistence",), ("climatology", "logistic"), (2024,))
    loso = report["rain"]["leave_one_season_out"]
    assert loso["logistic"]["10"]["all"]["log_loss"] < loso["climatology"]["10"]["all"]["log_loss"]


def test_forecast_query_and_round_trip() -> None:
    model = WeatherModel()
    model.fit(_origins())
    query = WeatherQuery(
        "alpha", track_temp_c=40.0, air_temp_c=25.0, humidity_pct=90.0, raining=True
    )
    forecast = model.forecast(query, 10)
    low, high = forecast.track_temp_intervals[0.95]
    assert low < forecast.track_temp_c < high
    dry = model.forecast(
        WeatherQuery("alpha", track_temp_c=40.0, air_temp_c=25.0, humidity_pct=50.0), 10
    )
    assert forecast.rain_probability > dry.rain_probability
    again = WeatherModel.from_dict(model.to_dict())
    assert again.forecast(query, 10) == forecast
    with pytest.raises(ValueError, match="horizon"):
        model.forecast(query, 45)
    with pytest.raises(ValueError, match="unknown rain model"):
        WeatherModel(rain_kind="radar")
