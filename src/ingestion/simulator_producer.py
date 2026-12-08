"""Simulateur de capteurs aéronautiques -> Kafka (topic sensors).

10 appareils x 3 capteurs, une mesure par capteur toutes les 2 s.
5 % des mesures sont des anomalies injectées (valeur hors plage, is_anomaly=True) :
c'est la vérité terrain qui servira à évaluer le LSTM Autoencoder.
"""
import argparse
import random
import sys
import time

from src.ingestion.common import create_producer, envelope, get_logger, load_env, utc_now_iso

TOPIC = "sensors"
AIRCRAFT = [f"AIRCRAFT_{i:03d}" for i in range(1, 11)]
SENSORS = {
    # type: (unité, seuil min, seuil max, valeur nominale, bruit)
    "TEMPERATURE": ("Celsius", 60.0, 110.0, 85.0, 4.0),
    "VIBRATION": ("Hz", 20.0, 120.0, 70.0, 8.0),
    "PRESSION": ("bar", 2.5, 3.5, 3.0, 0.08),
}

log = get_logger("simulator_producer")


class SensorSimulator:
    def __init__(self, anomaly_rate: float = 0.05, seed: int | None = None):
        self.rng = random.Random(seed)
        self.anomaly_rate = anomaly_rate
        self.state = {(a, s): spec[3] for a in AIRCRAFT for s, spec in SENSORS.items()}

    def reading(self, aircraft: str, sensor: str) -> dict:
        unit, lo, hi, nominal, noise = SENSORS[sensor]
        # marche aléatoire rappelée vers la valeur nominale, bornée dans la plage normale
        value = self.state[(aircraft, sensor)]
        value += self.rng.gauss(0, noise * 0.3) + (nominal - value) * 0.1
        value = min(max(value, lo + noise * 0.1), hi - noise * 0.1)
        self.state[(aircraft, sensor)] = value

        anomaly = self.rng.random() < self.anomaly_rate
        if anomaly:
            span = hi - lo
            value = hi + self.rng.uniform(0.1, 0.5) * span if self.rng.random() < 0.5 else lo - self.rng.uniform(0.1, 0.5) * span
        return envelope("simulator", "sensor_reading", {
            "aircraft_id": aircraft,
            "sensor_type": sensor,
            "value": round(value, 3),
            "unit": unit,
            "threshold_min": lo,
            "threshold_max": hi,
            "is_anomaly": anomaly,
            "timestamp": utc_now_iso(),
        })

    def tick(self) -> list[dict]:
        return [self.reading(a, s) for a in AIRCRAFT for s in SENSORS]


def main(argv=None) -> int:
    load_env()
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--interval-s", type=float, default=2.0)
    p.add_argument("--ticks", type=int, default=0, help="nombre de cycles (0 = sans fin)")
    p.add_argument("--anomaly-rate", type=float, default=0.05)
    p.add_argument("--seed", type=int)
    args = p.parse_args(argv)

    sim = SensorSimulator(args.anomaly_rate, args.seed)
    producer = create_producer(log)
    done = 0
    while True:
        batch = sim.tick()
        for msg in batch:
            producer.send(TOPIC, key=msg["aircraft_id"], value=msg)
        producer.flush()
        done += 1
        log.info("tick_published", tick=done, messages=len(batch), anomalies=sum(m["is_anomaly"] for m in batch))
        if args.ticks and done >= args.ticks:
            return 0
        time.sleep(args.interval_s)


if __name__ == "__main__":
    sys.exit(main())
