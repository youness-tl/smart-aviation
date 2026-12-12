"""Segmentation des passagers (K-Means) et recommandation de destinations (ALS) — Spark MLlib.

Entrée : tables Silver bookings_passagers / bookings_vols / bookings_reservations (alimentées par Debezium ; données
SYNTHÉTIQUES du simulateur src/ingestion/booking_simulator.py tant qu'il n'y a pas de vraies réservations).

1. Profil par passager (12 mois) : nombre de réservations, prix moyen, part en classe affaires, distance moyenne,
   part de long-courrier (> 3 000 km), délai moyen réservation -> départ, part en été, part le week-end,
   nombre de destinations, taux d'annulation
2. StandardScaler + KMeans, k choisi entre 3 et 7 par le score silhouette ; chaque segment est nommé d'après son
   trait dominant (écart à la moyenne des passagers)
3. ALS (feedback implicite : nombre de voyages par destination) ; évaluation sur le dernier voyage de chaque passager
   (hit rate @3) contre la référence « destinations les plus populaires » ; recommandations finales = 3 destinations
   jamais visitées
4. Sorties : Delta gold/passenger_segments et gold/passenger_recommendations, Parquet data/processed/serving/
   (chargé dans PostgreSQL pour l'API par src/serving/build_serving.py), métriques data/processed/metrics/segmentation.json

Lancement : scripts/spark-job.ps1 src/ml/passenger_segmentation.py
"""
import json
import sys
from pathlib import Path

from pyspark.ml import Pipeline
from pyspark.ml.clustering import KMeans
from pyspark.ml.evaluation import ClusteringEvaluator
from pyspark.ml.feature import StandardScaler, VectorAssembler
from pyspark.ml.recommendation import ALS
from pyspark.sql import DataFrame, Window
from pyspark.sql import functions as F

from src.processing.spark_common import DATA_DIR, GOLD, SILVER, share_local, spark_session, write_text_shared

PROFILE_FEATURES = ["n_bookings", "avg_price", "share_business", "avg_distance_km", "share_long_haul",
                    "avg_lead_days", "share_summer", "share_weekend", "n_destinations", "cancel_rate"]
# trait dominant -> nom du segment (sens : +1 = valeur haute, -1 = valeur basse)
TRAITS = [
    ("share_business", 1, "affaires"), ("n_bookings", 1, "voyageurs fréquents"),
    ("share_long_haul", 1, "long-courrier"), ("share_summer", 1, "loisirs saisonniers"),
    ("avg_lead_days", -1, "réservations de dernière minute"), ("avg_price", -1, "petits budgets"),
    ("avg_lead_days", 1, "voyageurs prévoyants"),
]
SERVING = Path(DATA_DIR) / "processed" / "serving"
METRICS = Path(DATA_DIR) / "processed" / "metrics" / "segmentation.json"
SEED = 42


def haversine_km(lat1, lon1, lat2, lon2):
    rad = F.radians
    h = (F.sin((rad(lat2) - rad(lat1)) / 2) ** 2
         + F.cos(rad(lat1)) * F.cos(rad(lat2)) * F.sin((rad(lon2) - rad(lon1)) / 2) ** 2)
    return 2 * 6371.0 * F.asin(F.sqrt(h))


def load_trips(spark) -> DataFrame:
    """Une ligne par réservation, enrichie du vol et de la distance."""
    res = spark.read.format("delta").load(f"{SILVER}/bookings_reservations")
    vols = spark.read.format("delta").load(f"{SILVER}/bookings_vols")
    airports = (spark.read.option("header", True).csv(f"file://{DATA_DIR}/reference/airports.csv")
                .select("iata_code", F.col("latitude_deg").cast("double").alias("lat"),
                        F.col("longitude_deg").cast("double").alias("lon")))
    dep = airports.select(F.col("iata_code").alias("aeroport_dep"), F.col("lat").alias("dlat"), F.col("lon").alias("dlon"))
    arr = airports.select(F.col("iata_code").alias("aeroport_arr"), F.col("lat").alias("alat"), F.col("lon").alias("alon"))
    v = (vols.select(F.col("id").alias("vol_id"), "aeroport_dep", "aeroport_arr",
                     (F.col("heure_dep") / 1000).cast("timestamp").alias("dep_ts"))
         .join(dep, "aeroport_dep", "left").join(arr, "aeroport_arr", "left")
         .withColumn("distance_km", haversine_km(F.col("dlat"), F.col("dlon"), F.col("alat"), F.col("alon"))))
    return (res.select("passager_id", "vol_id", "classe", "statut", "prix",
                       (F.col("created_at") / 1000).cast("timestamp").alias("booked_ts"))
            .join(v, "vol_id")
            .withColumn("lead_days", (F.unix_timestamp("dep_ts") - F.unix_timestamp("booked_ts")) / 86400.0))


def profiles(trips: DataFrame) -> DataFrame:
    ok = trips.filter(F.col("statut") != "CANCELLED")
    agg = ok.groupBy("passager_id").agg(
        F.count("*").cast("double").alias("n_bookings"),
        F.avg("prix").alias("avg_price"),
        F.avg((F.col("classe") == "BUSINESS").cast("double")).alias("share_business"),
        F.avg("distance_km").alias("avg_distance_km"),
        F.avg((F.col("distance_km") > 3000).cast("double")).alias("share_long_haul"),
        F.avg("lead_days").alias("avg_lead_days"),
        F.avg(F.month("dep_ts").isin(6, 7, 8).cast("double")).alias("share_summer"),
        F.avg(F.dayofweek("dep_ts").isin(1, 7).cast("double")).alias("share_weekend"),
        F.countDistinct("aeroport_arr").cast("double").alias("n_destinations"))
    cancel = trips.groupBy("passager_id").agg(F.avg((F.col("statut") == "CANCELLED").cast("double")).alias("cancel_rate"))
    return agg.join(cancel, "passager_id").na.fill(0.0)


def name_segments(centers: list[dict], means: dict, stds: dict) -> dict[int, str]:
    """Nom de chaque cluster = trait au plus grand écart (en écarts-types) ; noms uniques."""
    names, used = {}, set()
    for cluster, center in sorted(centers.items()):
        scored = sorted(((sign * (center[f] - means[f]) / (stds[f] or 1.0), label) for f, sign, label in TRAITS),
                        reverse=True)
        label = next((lbl for _, lbl in scored if lbl not in used), f"segment {cluster}")
        used.add(label)
        names[cluster] = label
    return names


# Variables très asymétriques (quelques passagers à 20 voyages, prix x3 en affaires) : log1p avant standardisation,
# sinon K-Means ne sépare que les extrêmes
LOG_FEATURES = ["n_bookings", "avg_price", "avg_lead_days", "avg_distance_km", "n_destinations"]


def clustering_inputs(prof: DataFrame) -> tuple[DataFrame, list[str]]:
    cols = []
    for f in PROFILE_FEATURES:
        if f in LOG_FEATURES:
            prof = prof.withColumn(f"log_{f}", F.log1p(F.greatest(F.col(f), F.lit(0.0))))
            cols.append(f"log_{f}")
        else:
            cols.append(f)
    return prof, cols


def segment(spark, prof: DataFrame) -> tuple[DataFrame, dict]:
    prof, inputs = clustering_inputs(prof)
    assembler = VectorAssembler(inputCols=inputs, outputCol="raw")
    scaler = StandardScaler(inputCol="raw", outputCol="features", withMean=True, withStd=True)
    evaluator = ClusteringEvaluator(featuresCol="features", predictionCol="cluster")
    scores, best = {}, None
    for k in range(3, 8):
        model = Pipeline(stages=[assembler, scaler, KMeans(k=k, seed=SEED, featuresCol="features",
                                                           predictionCol="cluster")]).fit(prof)
        scores[k] = evaluator.evaluate(model.transform(prof))
        if best is None or scores[k] > scores[best[0]]:
            best = (k, model)
    k, model = best
    out = model.transform(prof).drop("raw", "features", *[c for c in inputs if c.startswith("log_")])
    stats = prof.select(*[F.avg(f).alias(f"m_{f}") for f in PROFILE_FEATURES],
                        *[F.stddev(f).alias(f"s_{f}") for f in PROFILE_FEATURES]).first()
    centers = {r["cluster"]: r.asDict() for r in out.groupBy("cluster").agg(
        *[F.avg(f).alias(f) for f in PROFILE_FEATURES], F.count("*").alias("size")).collect()}
    names = name_segments(centers, {f: stats[f"m_{f}"] for f in PROFILE_FEATURES},
                          {f: stats[f"s_{f}"] for f in PROFILE_FEATURES})
    mapping = F.create_map(*[x for c, n in names.items() for x in (F.lit(c), F.lit(n))])
    out = out.withColumn("segment", mapping[F.col("cluster")])
    info = {"k": k, "silhouette": scores[k], "silhouette_by_k": scores,
            "segments": {names[c]: {"size": v["size"], **{f: round(v[f], 3) for f in PROFILE_FEATURES}}
                         for c, v in centers.items()}}
    model.write().overwrite().save(f"{GOLD}/models/passenger_kmeans")
    return out, info


def adjusted_rand(seg: DataFrame, passagers: DataFrame) -> float | None:
    """Accord avec les profils du simulateur (vérité terrain hors base) ; None sans fichier."""
    truth_path = Path(DATA_DIR) / "processed" / "simulation" / "ground_truth.csv"
    if not truth_path.exists():
        return None
    import pandas as pd
    from sklearn.metrics import adjusted_rand_score

    truth = pd.read_csv(truth_path)
    # Silver ne garde pas les noms (RGPD) : seulement sim_ref, le nom de code des passagers simulés
    ref = F.col("sim_ref") if "sim_ref" in passagers.columns else F.col("nom")
    pred = seg.join(passagers.select(F.col("id").alias("passager_id"), ref.alias("nom")), "passager_id") \
        .select("nom", "cluster")
    merged = truth.merge(pred.toPandas(), on="nom")
    return float(adjusted_rand_score(merged["profile"], merged["cluster"])) if len(merged) else None


def recommend(trips: DataFrame) -> tuple[DataFrame, dict]:
    ok = trips.filter(F.col("statut") != "CANCELLED")
    dests = ok.select("aeroport_arr").distinct().orderBy("aeroport_arr").rdd.map(lambda r: r[0]).collect()
    index = trips.sparkSession.createDataFrame([(i, d) for i, d in enumerate(dests)], "item INT, aeroport_arr STRING")
    events = ok.join(index, "aeroport_arr")

    # Évaluation : dernier voyage de chaque passager (au moins 3 voyages) mis de côté
    w = Window.partitionBy("passager_id").orderBy(F.col("dep_ts").desc())
    ranked = events.withColumn("rn", F.row_number().over(w)).withColumn(
        "n", F.count("*").over(Window.partitionBy("passager_id")))
    test = ranked.filter("rn = 1 AND n >= 3").select("passager_id", "item")
    train = ranked.filter("NOT (rn = 1 AND n >= 3)")
    als = ALS(userCol="passager_id", itemCol="item", ratingCol="trips", implicitPrefs=True, rank=8, regParam=0.1,
              alpha=10.0, maxIter=15, seed=SEED, coldStartStrategy="drop")
    counts = train.groupBy("passager_id", "item").agg(F.count("*").cast("float").alias("trips"))
    top = (als.fit(counts).recommendForAllUsers(3)
           .select("passager_id", F.col("recommendations.item").alias("items")))
    hit = test.join(top, "passager_id").select(F.array_contains("items", F.col("item")).cast("int").alias("h"))
    popular = [r["item"] for r in counts.groupBy("item").agg(F.sum("trips").alias("t"))
               .orderBy(F.desc("t")).limit(3).collect()]
    pop_hit = test.select(F.col("item").isin(popular).cast("int").alias("h"))
    metrics = {"hit_rate_at_3": hit.agg(F.avg("h")).first()[0], "popularity_hit_rate_at_3": pop_hit.agg(F.avg("h")).first()[0],
               "n_test_passengers": test.count(), "n_destinations": len(dests)}

    # Modèle final sur tout l'historique ; on ne propose que des destinations jamais visitées
    full = events.groupBy("passager_id", "item").agg(F.count("*").cast("float").alias("trips"))
    model = als.fit(full)
    model.write().overwrite().save(f"{GOLD}/models/passenger_als")
    recs = (model.recommendForAllUsers(len(dests))
            .select("passager_id", F.posexplode("recommendations").alias("pos", "rec"))
            .select("passager_id", F.col("rec.item").alias("item"), F.col("rec.rating").alias("score"))
            .join(full.select("passager_id", "item"), ["passager_id", "item"], "left_anti")
            .withColumn("rank", F.row_number().over(Window.partitionBy("passager_id").orderBy(F.desc("score"))))
            .filter("rank <= 3").join(index, "item")
            .select("passager_id", "rank", F.col("aeroport_arr").alias("destination"), "score"))
    return recs, metrics


def main() -> int:
    spark = spark_session("passenger-segmentation")
    trips = load_trips(spark).cache()
    passagers = spark.read.format("delta").load(f"{SILVER}/bookings_passagers")
    prof = profiles(trips).cache()
    seg, seg_info = segment(spark, prof)
    seg_info["adjusted_rand_vs_simulator"] = adjusted_rand(seg, passagers)
    recs, rec_info = recommend(trips)
    seg.write.format("delta").mode("overwrite").option("overwriteSchema", "true").save(f"{GOLD}/passenger_segments")
    recs.write.format("delta").mode("overwrite").option("overwriteSchema", "true").save(f"{GOLD}/passenger_recommendations")
    seg.write.mode("overwrite").parquet(f"file://{SERVING}/segments")
    recs.write.mode("overwrite").parquet(f"file://{SERVING}/recommendations")
    metrics = {"n_passengers": prof.count(), "n_trips": trips.count(), "segmentation": seg_info, "als": rec_info,
               "synthetic_data": True}
    share_local(SERVING)
    write_text_shared(METRICS, json.dumps(metrics, indent=2, ensure_ascii=False, default=str))
    print(json.dumps({k: v for k, v in metrics.items() if k != "segmentation"} | {
        "k": seg_info["k"], "silhouette": round(seg_info["silhouette"], 3),
        "ari": seg_info["adjusted_rand_vs_simulator"], "segments": {n: s["size"] for n, s in seg_info["segments"].items()}},
        ensure_ascii=False, default=str))
    spark.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
