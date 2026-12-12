"""Gold : cube analytique des retards et annulations (Spark SQL, GROUP BY CUBE).

Source : Silver flights_bts (tous les vols, annulés compris) + météo au départ issue de Gold features_ml.
Dimensions (5) : compagnie, aeroport_depart, jour_semaine, periode (tranche horaire locale), meteo_depart.
Mesures       : vols, annules, taux_annulation, vols_retardes, taux_retard (> 15 min), retard_moyen_min,
                retard_p90_min, part_retard_meteo (part des retards dont une partie est due à la météo).
CUBE produit les 2^5 = 32 niveaux d'agrégation (du détail au total général) ; `niveau` = grouping_id() et
`dimensions` liste les dimensions conservées (ex. « compagnie,meteo_depart »).

Sorties :
- s3a://gold/cube_retards (Delta, partitionné par niveau) : interrogeable en Spark SQL ;
- data/processed/serving/cube_retards (Parquet) : chargé dans PostgreSQL (gold_cube_retards) par
  src/serving/build_serving.py, pour Superset, l'API (GET /analytics/cube) et la page « Analyse » du site.

Lancement : scripts/spark-job.ps1 src/processing/gold_cube.py
"""
import sys

from src.processing.spark_common import DATA_DIR, GOLD, SILVER, share_local, spark_session

DIMENSIONS = ["compagnie", "aeroport_depart", "jour_semaine", "periode", "meteo_depart"]
OUTPUT = f"{DATA_DIR}/processed/serving/cube_retards"

BASE_SQL = """
SELECT s.airline_iata                                   AS compagnie,
       s.dep_iata                                       AS aeroport_depart,
       CASE dayofweek(s.flight_date) WHEN 1 THEN '7-dimanche' WHEN 2 THEN '1-lundi' WHEN 3 THEN '2-mardi'
            WHEN 4 THEN '3-mercredi' WHEN 5 THEN '4-jeudi' WHEN 6 THEN '5-vendredi' ELSE '6-samedi' END
                                                        AS jour_semaine,
       CASE WHEN s.dep_hour_local < 6 THEN '1-nuit (0h-6h)' WHEN s.dep_hour_local < 12 THEN '2-matin (6h-12h)'
            WHEN s.dep_hour_local < 18 THEN '3-apres-midi (12h-18h)' ELSE '4-soir (18h-24h)' END
                                                        AS periode,
       coalesce(g.dep_weather_group, 'inconnu')         AS meteo_depart,
       s.cancelled, s.diverted, s.dep_delay, s.weather_delay
FROM silver_flights s
LEFT JOIN gold_weather g
  ON s.flight_date = g.flight_date AND s.airline_iata = g.airline_iata
 AND s.flight_number = g.flight_number AND s.dep_iata = g.dep_iata
"""

CUBE_SQL = f"""
SELECT {", ".join(DIMENSIONS)},
       grouping_id()                                                         AS niveau,
       concat_ws(',', {", ".join(f"if(grouping({d}) = 0, '{d}', NULL)" for d in DIMENSIONS)}) AS dimensions,
       count(*)                                                              AS vols,
       sum(cancelled)                                                        AS annules,
       round(avg(cancelled), 4)                                              AS taux_annulation,
       sum(CASE WHEN cancelled = 0 AND dep_delay > 15 THEN 1 ELSE 0 END)     AS vols_retardes,
       round(avg(CASE WHEN cancelled = 0 AND dep_delay IS NOT NULL
                      THEN CASE WHEN dep_delay > 15 THEN 1D ELSE 0D END END), 4) AS taux_retard,
       round(avg(CASE WHEN cancelled = 0 THEN greatest(dep_delay, 0) END), 1) AS retard_moyen_min,
       percentile_approx(CASE WHEN cancelled = 0 THEN greatest(dep_delay, 0) END, 0.9) AS retard_p90_min,
       round(avg(CASE WHEN cancelled = 0 AND dep_delay > 15
                      THEN CASE WHEN weather_delay > 0 THEN 1D ELSE 0D END END), 4) AS part_retard_meteo
FROM cube_base
GROUP BY CUBE({", ".join(DIMENSIONS)})
"""


def build_cube(spark):
    """Enregistre les vues et renvoie le cube (DataFrame) ; les vues silver_flights et gold_weather doivent exister."""
    spark.sql(BASE_SQL).createOrReplaceTempView("cube_base")
    return spark.sql(CUBE_SQL)


def main() -> int:
    spark = spark_session("gold_cube")
    spark.read.format("delta").load(f"{SILVER}/flights_bts").createOrReplaceTempView("silver_flights")
    spark.read.format("delta").load(f"{GOLD}/features_ml") \
        .select("flight_date", "airline_iata", "flight_number", "dep_iata", "dep_weather_group") \
        .createOrReplaceTempView("gold_weather")
    path = f"{GOLD}/cube_retards"
    build_cube(spark).write.format("delta").mode("overwrite").option("partitionOverwriteMode", "static") \
        .option("overwriteSchema", "true") \
        .partitionBy("niveau").save(path)
    cube = spark.read.format("delta").load(path)
    cube.createOrReplaceTempView("cube_retards")
    cube.coalesce(1).write.mode("overwrite").parquet(OUTPUT)
    share_local(OUTPUT)
    total = spark.sql("SELECT vols, taux_retard, taux_annulation FROM cube_retards WHERE niveau = 31").first()
    print(f"GOLD cube_retards cellules={cube.count()} niveaux={cube.select('niveau').distinct().count()} "
          f"vols={total['vols']} taux_retard={total['taux_retard']} taux_annulation={total['taux_annulation']}")
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
