"""Silver -> Gold : features sans fuite, agrégats sur 7 jours précédents, météo, cibles."""
from datetime import date, datetime, timedelta

from pyspark.sql import functions as F

from src.processing import gold_layer as gl
from src.processing.feature_contract import FEATURE_COLUMNS, FORBIDDEN_FEATURES

FLIGHT_SCHEMA = ("flight_date date, airline_iata string, flight_number int, dep_iata string, arr_iata string, "
                 "sched_dep_utc timestamp, sched_arr_utc timestamp, dep_hour_local int, dep_delay double, "
                 "arr_delay double, cancelled int, diverted int, distance_miles double, carrier_delay double, "
                 "weather_delay double, nas_delay double, security_delay double, late_aircraft_delay double")
WEATHER_SCHEMA = ("airport_iata string, obs_time_utc timestamp, temperature_2m double, precipitation double, "
                  "snowfall double, wind_speed_10m double, wind_gusts_10m double, wind_direction_10m double, "
                  "cloud_cover double, pressure_msl double, weather_code double")


def flight(day, num, dep_delay, dep="JFK", arr="LAX", airline="AA", cancelled=0, diverted=0, arr_delay=None,
           causes=(None,) * 5, hour=14):
    dep_ts = datetime(2024, 1, day, hour, 5)
    return (date(2024, 1, day), airline, num, dep, arr, dep_ts, dep_ts + timedelta(hours=6), hour - 5, dep_delay,
            arr_delay if arr_delay is not None else dep_delay, cancelled, diverted, 2475.0, *causes)


def test_features_exclude_leakage_and_airport_identity():
    assert not FORBIDDEN_FEATURES & set(FEATURE_COLUMNS)
    assert "airline_iata" in FEATURE_COLUMNS


def test_weather_groups(spark):
    codes = [0, 2, 45, 61, 81, 73, 95, None]
    df = spark.createDataFrame([(c,) for c in codes], "code int")
    got = [r[0] for r in df.select(gl.weather_group(F.col("code"))).collect()]
    assert got == ["clair", "nuageux", "brouillard", "pluie", "pluie", "neige", "orage", "inconnu"]


def test_build_features(spark):
    rows = [flight(d, d, 10.0 * d) for d in range(1, 9)]                     # JFK->LAX, retard = 10 x jour
    rows += [flight(8, 99, None, cancelled=1),                                # annulé : exclu, compté au taux
             flight(9, 50, 60.0, arr_delay=70.0, causes=(10.0, 45.0, 15.0, 0.0, 0.0)),
             flight(9, 51, 30.0, diverted=1)]
    flights = spark.createDataFrame(rows, FLIGHT_SCHEMA)
    weather = spark.createDataFrame(
        [("JFK", datetime(2024, 1, 9, 14), -2.0, 1.2, 0.5, 30.0, 55.0, 270.0, 100.0, 1000.0, 73.0),
         ("LAX", datetime(2024, 1, 9, 20), 15.0, 0.0, 0.0, 8.0, 12.0, 90.0, 10.0, 1015.0, 0.0)], WEATHER_SCHEMA)
    out = {r["flight_number"]: r for r in gl.build_features(flights, weather).collect()}

    assert 99 not in out and 51 not in out                                    # annulé et dérouté exclus
    first = out[1]
    assert first["avg_dep_delay_7d_origin"] is None                           # pas d'historique avant le 1er
    r = out[50]                                                               # 9 janvier
    assert r["avg_dep_delay_7d_origin"] == sum(10.0 * d for d in range(2, 9)) / 7   # jours 2..8, J exclu
    assert r["avg_delay_7d_route"] == r["avg_dep_delay_7d_origin"]
    assert r["cancellation_rate_7d_airline"] == 1 / 8                        # 1 annulation sur 8 vols (jours 2..8)
    assert r["dep_wind_speed_kmh"] == 30.0 and r["dep_weather_group"] == "neige" and r["dep_snowfall_cm"] == 0.5
    assert r["arr_weather_group"] == "clair" and r["arr_cloud_cover_pct"] == 10.0
    assert r["is_delayed"] == 1 and r["delay_minutes"] == 60.0 and r["delay_cause"] == "weather"
    assert r["distance_km"] == round(2475 * 1.609344, 1)
    assert r["dep_dow"] == 3 and r["dep_month"] == 1                          # mardi 9 janvier 2024
    assert out[1]["is_delayed"] == 0 and out[1]["delay_cause"] == "none"
    assert out[1]["dep_weather_group"] == "inconnu"                           # pas d'observation météo
    assert set(FEATURE_COLUMNS) <= set(gl.build_features(flights, weather).columns)


def test_traffic_index(spark):
    rows = [flight(1, n, 0.0, hour=10) for n in range(4)] + [flight(1, 10 + n, 0.0, hour=11) for n in range(2)]
    t = {r["dep_hour_utc"].hour: r["traffic_index"]
         for r in gl.traffic_index(spark.createDataFrame(rows, FLIGHT_SCHEMA)).filter("dep_iata = 'JFK'").collect()}
    assert t[10] == 1.0 and t[11] == 0.5                                      # p90 horaire de JFK = 4 mouvements


def test_negative_delay_gives_zero_minutes(spark):
    out = gl.build_features(spark.createDataFrame([flight(3, 7, -8.0)], FLIGHT_SCHEMA),
                            spark.createDataFrame([], WEATHER_SCHEMA)).first()
    assert out["delay_minutes"] == 0.0 and out["is_delayed"] == 0


# ---------------------------------------------------------------- cube analytique (Spark SQL, GROUP BY CUBE)
def test_cube_has_32_levels_and_consistent_totals(spark):
    from src.processing import gold_cube as gc

    rows = [(date(2024, 1, 1), "AA", 1, "JFK", 8, 0, 0, 30.0, 10.0), (date(2024, 1, 1), "AA", 2, "JFK", 20, 0, 0, 5.0, 0.0),
            (date(2024, 1, 2), "DL", 3, "ATL", 3, 1, 0, None, None), (date(2024, 1, 2), "DL", 4, "ATL", 14, 0, 0, -4.0, 0.0)]
    spark.createDataFrame(rows, "flight_date DATE, airline_iata STRING, flight_number INT, dep_iata STRING, "
                                "dep_hour_local INT, cancelled INT, diverted INT, dep_delay DOUBLE, weather_delay DOUBLE") \
        .createOrReplaceTempView("silver_flights")
    spark.createDataFrame([(date(2024, 1, 1), "AA", 1, "JFK", "pluie")],
                          "flight_date DATE, airline_iata STRING, flight_number INT, dep_iata STRING, "
                          "dep_weather_group STRING").createOrReplaceTempView("gold_weather")
    cube = gc.build_cube(spark).cache()
    assert cube.select("niveau").distinct().count() == 32
    total = cube.filter("niveau = 31").first()
    assert (total["vols"], total["annules"], total["vols_retardes"]) == (4, 1, 1)
    assert total["dimensions"] == "" and abs(total["taux_retard"] - 1 / 3) < 1e-3
    assert total["part_retard_meteo"] == 1.0                     # le seul retard a une part météo
    by_airline = {r["compagnie"]: r["vols"] for r in cube.filter("dimensions = 'compagnie'").collect()}
    assert by_airline == {"AA": 2, "DL": 2}
    meteo = {r["meteo_depart"] for r in cube.filter("dimensions = 'meteo_depart'").collect()}
    assert meteo == {"pluie", "inconnu"}


# ---------------------------------------------------------------- réconciliation Lambda (batch + speed) dans Gold
def test_weather_reconciliation_prefers_the_latest_ingestion(spark):
    from src.processing import gold_reconciliation as gr

    schema = ("airport_iata STRING, obs_time_utc TIMESTAMP, " + ", ".join(f"{v} DOUBLE" for v in gr.WEATHER_VARS)
              + ", ingestion_ts TIMESTAMP")
    h1, h2 = datetime(2026, 12, 1, 10), datetime(2026, 12, 1, 11)
    vals = [None] * (len(gr.WEATHER_VARS) - 1)
    batch = spark.createDataFrame([("CMN", h1, 15.0, *vals, datetime(2026, 12, 1, 2)),
                                   ("CMN", h2, 16.0, *vals, datetime(2026, 12, 1, 2))], schema)
    speed = spark.createDataFrame([("CMN", h2, 18.0, *vals, datetime(2026, 12, 1, 11, 5)),
                                   ("CDG", h2, 9.0, *vals, datetime(2026, 12, 1, 11, 5))], schema)
    out = {(r["airport_iata"], r["obs_time_utc"]): r for r in gr.reconcile_weather(batch, speed).collect()}
    assert len(out) == 3                                                  # pas de doublon par (aéroport, heure)
    assert out[("CMN", h1)]["couche_source"] == "batch"
    assert out[("CMN", h2)]["couche_source"] == "speed" and out[("CMN", h2)]["temperature_2m"] == 18.0


def test_airline_reconciliation_keeps_both_paths(spark):
    from src.processing import gold_reconciliation as gr

    bts = spark.createDataFrame([("AA", 0, 30.0, date(2024, 1, 1)), ("AA", 0, 0.0, date(2024, 1, 2))],
                                "airline_iata STRING, cancelled INT, dep_delay DOUBLE, flight_date DATE")
    live = spark.createDataFrame([("AT", 40, datetime(2026, 12, 1, 12)), ("AA", 0, datetime(2026, 12, 1, 12))],
                                 "airline_iata STRING, dep_delayed INT, ingested_at TIMESTAMP")
    rows = {r["airline_iata"]: r for r in gr.reconcile_airlines(bts, live).collect()}
    assert rows["AA"]["chemins"] == "batch+speed" and rows["AA"]["taux_retard_historique"] == 0.5
    assert rows["AT"]["chemins"] == "speed" and rows["AT"]["part_retard_annonce"] == 1.0
