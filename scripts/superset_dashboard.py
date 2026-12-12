"""Crée (ou recrée) le dashboard métier Superset « Smart Aviation : retards et réservations ».

S'exécute DANS le conteneur sa-superset (identifiants lus dans l'environnement, jamais affichés) :
    docker exec sa-superset python /app/superset_dashboard.py
Idempotent : la base, les jeux de données et le dashboard sont réutilisés ; les graphiques « SA · … » sont recréés.

Contenu (sources : cube Gold gold_cube_retards, base opérationnelle du site, journal des prédictions de l'API) :
  indicateurs (vols, taux de retard, taux d'annulation, retard moyen), retard par compagnie, par tranche horaire et
  météo, par jour de la semaine, aéroports les plus en retard, réservations du site par destination et par jour,
  probabilité moyenne de retard prédite par l'API.
"""
import json
import os
import sys
import uuid

import requests

BASE = os.environ.get("SUPERSET_URL", "http://localhost:8088")
DB_NAME = "Smart Aviation (PostgreSQL)"
SLUG = "smart-aviation"
TITLE = "Smart Aviation : retards et réservations"
PREFIX = "SA · "

RESERVATIONS_SQL = """SELECT r.id, r.classe, r.statut, r.prix, r.created_at, v.numero_vol, v.compagnie,
       v.aeroport_arr AS destination, v.heure_dep
FROM reservations r JOIN vols v ON v.id = r.vol_id"""


class Superset:
    def __init__(self):
        self.s = requests.Session()
        r = self.s.post(f"{BASE}/api/v1/security/login", json={
            "username": os.environ["SUPERSET_ADMIN_USER"], "password": os.environ["SUPERSET_ADMIN_PASSWORD"],
            "provider": "db", "refresh": False}, timeout=30)
        r.raise_for_status()
        self.s.headers["Authorization"] = f"Bearer {r.json()['access_token']}"
        csrf = self.s.get(f"{BASE}/api/v1/security/csrf_token/", timeout=30).json()["result"]
        self.s.headers.update({"X-CSRFToken": csrf, "Referer": BASE})

    def call(self, method: str, path: str, **kw):
        r = self.s.request(method, f"{BASE}/api/v1/{path}", timeout=60, **kw)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code} {r.text[:300]}")
        return r.json() if r.content else {}

    def find(self, resource: str, col: str, value: str) -> list[dict]:
        q = json.dumps({"filters": [{"col": col, "opr": "eq", "value": value}], "page_size": 100})
        return self.call("GET", f"{resource}/", params={"q": q}).get("result", [])


def database(api: Superset) -> int:
    found = api.find("database", "database_name", DB_NAME)
    if found:
        return found[0]["id"]
    uri = (f"postgresql+psycopg2://{os.environ['POSTGRES_USER']}:{os.environ['POSTGRES_PASSWORD']}"
           f"@postgres:5432/{os.environ['POSTGRES_DB']}")
    return api.call("POST", "database/", json={"database_name": DB_NAME, "sqlalchemy_uri": uri,
                                               "expose_in_sqllab": True})["id"]


def dataset(api: Superset, db_id: int, name: str, sql: str | None = None) -> int:
    for d in api.find("dataset", "table_name", name):
        if d["database"]["id"] == db_id:
            return d["id"]
    body = {"database": db_id, "schema": "public", "table_name": name}
    if sql:
        body["sql"] = sql
    return api.call("POST", "dataset/", json=body)["id"]


def metric(expr: str, label: str) -> dict:
    return {"expressionType": "SQL", "sqlExpression": expr, "label": label, "optionName": f"m_{uuid.uuid4().hex[:8]}"}


def where(sql: str) -> dict:
    return {"expressionType": "SQL", "clause": "WHERE", "sqlExpression": sql,
            "filterOptionName": f"f_{uuid.uuid4().hex[:8]}"}


def level(dims: str) -> list[dict]:
    """Niveau du cube : `dimensions` = liste des dimensions gardées ('' = total général)."""
    return [where(f"dimensions = '{dims}'")]


def charts(cube: int, resa: int, pred: int) -> list[tuple[str, int, str, dict, int, int]]:
    """(nom, dataset, type, paramètres, largeur sur 12, hauteur)."""
    rate = metric("MAX(taux_retard)", "Taux de retard")
    return [
        (f"{PREFIX}Vols analysés", cube, "big_number_total",
         {"metric": metric("MAX(vols)", "Vols"), "adhoc_filters": level(""), "subheader": "vols BTS (janvier 2024)",
          "y_axis_format": ",d"}, 3, 30),
        (f"{PREFIX}Taux de retard", cube, "big_number_total",
         {"metric": rate, "adhoc_filters": level(""), "subheader": "départ > 15 min", "y_axis_format": ".1%"}, 3, 30),
        (f"{PREFIX}Taux d'annulation", cube, "big_number_total",
         {"metric": metric("MAX(taux_annulation)", "Annulations"), "adhoc_filters": level(""),
          "subheader": "vols annulés", "y_axis_format": ".1%"}, 3, 30),
        (f"{PREFIX}Retard moyen (min)", cube, "big_number_total",
         {"metric": metric("MAX(retard_moyen_min)", "Retard moyen"), "adhoc_filters": level(""),
          "subheader": "minutes, vols non annulés", "y_axis_format": ".1f"}, 3, 30),
        (f"{PREFIX}Taux de retard par compagnie", cube, "echarts_timeseries_bar",
         {"x_axis": "compagnie", "metrics": [rate], "groupby": [], "adhoc_filters": level("compagnie"),
          "orientation": "horizontal", "y_axis_format": ".0%", "row_limit": 20, "show_legend": False,
          "x_axis_sort": "Taux de retard", "x_axis_sort_asc": True, "show_value": True}, 6, 60),
        (f"{PREFIX}Retard par tranche horaire et météo", cube, "echarts_timeseries_bar",
         {"x_axis": "periode", "metrics": [rate], "groupby": ["meteo_depart"],
          "adhoc_filters": level("periode,meteo_depart"), "y_axis_format": ".0%", "row_limit": 100,
          "show_legend": True, "x_axis_sort_asc": True}, 6, 60),
        (f"{PREFIX}Retard par jour de la semaine", cube, "echarts_timeseries_bar",
         {"x_axis": "jour_semaine", "metrics": [rate, metric("MAX(taux_annulation)", "Taux d'annulation")],
          "groupby": [], "adhoc_filters": level("jour_semaine"), "y_axis_format": ".0%", "row_limit": 10,
          "show_legend": True, "x_axis_sort_asc": True}, 6, 50),
        (f"{PREFIX}Aéroports les plus en retard (≥ 1 000 vols)", cube, "table",
         {"query_mode": "raw", "all_columns": ["aeroport_depart", "vols", "taux_retard", "retard_moyen_min",
                                                "retard_p90_min", "taux_annulation"],
          "adhoc_filters": [*level("aeroport_depart"), where("vols >= 1000")],
          "order_by_cols": [json.dumps(["taux_retard", False])], "row_limit": 15,
          "column_config": {"taux_retard": {"d3NumberFormat": ".1%"}, "taux_annulation": {"d3NumberFormat": ".1%"}}},
         6, 50),
        (f"{PREFIX}Réservations du site par destination", resa, "pie",
         {"groupby": ["destination"], "metric": metric("COUNT(*)", "Réservations"),
          "adhoc_filters": [where("statut = 'CONFIRMED'")], "row_limit": 12, "show_legend": True,
          "label_type": "key_percent", "donut": True}, 6, 50),
        (f"{PREFIX}Réservations par jour (flux CDC)", resa, "echarts_timeseries_bar",
         {"x_axis": "created_at", "time_grain_sqla": "P1D", "metrics": [metric("COUNT(*)", "Réservations")],
          "groupby": ["classe"], "adhoc_filters": [], "row_limit": 1000, "show_legend": True, "stack": "Stack"},
         6, 50),
        (f"{PREFIX}Probabilité moyenne de retard prédite (API)", pred, "echarts_timeseries_line",
         {"x_axis": "created_at", "time_grain_sqla": "PT1H",
          "metrics": [metric("AVG(probability)", "Probabilité moyenne")], "groupby": [], "adhoc_filters": [],
          "y_axis_format": ".0%", "row_limit": 5000, "show_legend": False}, 12, 50),
    ]


def query(params: dict) -> dict:
    """Requête équivalente au graphique (API /chart/data) : sert de query_context et de vérification."""
    filters = [f"({f['sqlExpression']})" for f in params.get("adhoc_filters", [])]
    q = {"filters": [], "extras": {"where": " AND ".join(filters)}, "row_limit": params.get("row_limit", 1000)}
    if params["viz_type"] == "table":
        q["columns"] = params["all_columns"]
        q["orderby"] = [json.loads(o) for o in params.get("order_by_cols", [])]
        return q
    metrics = params.get("metrics") or [params["metric"]]
    q["metrics"] = metrics
    if params["viz_type"] == "big_number_total":
        q["columns"] = []
        return q
    if params["viz_type"] == "pie":
        q["columns"] = params["groupby"]
        return q
    axis = params["x_axis"]
    col = {"columnType": "BASE_AXIS", "sqlExpression": axis, "label": axis, "expressionType": "SQL"}
    if params.get("time_grain_sqla"):
        col["timeGrain"] = params["time_grain_sqla"]
    q["columns"] = [col, *params.get("groupby", [])]
    q["orderby"] = [[metrics[0], False]]
    return q


def check(api: Superset, chart_rows: list[tuple[str, int, dict]]) -> list[str]:
    """Exécute la requête de chaque graphique ; renvoie les graphiques sans données ou en erreur."""
    problems = []
    for name, ds_id, params in chart_rows:
        body = {"datasource": {"id": ds_id, "type": "table"}, "queries": [query(params)], "result_format": "json",
                "result_type": "full", "form_data": params}
        try:
            res = api.call("POST", "chart/data", json=body)["result"][0]
            n = res.get("rowcount", 0)
            print(f"  {name} : {n} ligne(s)")
            if not n:
                problems.append(name)
        except RuntimeError as e:
            print(f"  {name} : ERREUR {str(e)[:200]}")
            problems.append(name)
    return problems


def layout(chart_ids: list[tuple[int, int, int]]) -> dict:
    """Grille Superset : lignes de 12 colonnes, remplies dans l'ordre."""
    pos = {"DASHBOARD_VERSION_KEY": "v2", "ROOT_ID": {"type": "ROOT", "id": "ROOT_ID", "children": ["GRID_ID"]},
           "GRID_ID": {"type": "GRID", "id": "GRID_ID", "children": [], "parents": ["ROOT_ID"]},
           "HEADER_ID": {"type": "HEADER", "id": "HEADER_ID", "meta": {"text": TITLE}}}
    row, used, n = None, 12, 0
    for cid, width, height in chart_ids:
        if used + width > 12:
            n += 1
            row = f"ROW-{n}"
            pos[row] = {"type": "ROW", "id": row, "children": [], "parents": ["ROOT_ID", "GRID_ID"],
                        "meta": {"background": "BACKGROUND_TRANSPARENT"}}
            pos["GRID_ID"]["children"].append(row)
            used = 0
        key = f"CHART-{cid}"
        pos[key] = {"type": "CHART", "id": key, "children": [], "parents": ["ROOT_ID", "GRID_ID", row],
                    "meta": {"chartId": cid, "width": width, "height": height}}
        pos[row]["children"].append(key)
        used += width
    return pos


def main() -> int:
    api = Superset()
    db_id = database(api)
    cube = dataset(api, db_id, "gold_cube_retards")
    resa = dataset(api, db_id, "reservations_site", RESERVATIONS_SQL)
    pred = dataset(api, db_id, "predictions")

    dash = api.find("dashboard", "slug", SLUG)
    dash_id = dash[0]["id"] if dash else api.call("POST", "dashboard/", json={
        "dashboard_title": TITLE, "slug": SLUG, "published": True})["id"]
    q = json.dumps({"filters": [{"col": "slice_name", "opr": "sw", "value": PREFIX}], "page_size": 100})
    for old in api.call("GET", "chart/", params={"q": q}).get("result", []):
        api.call("DELETE", f"chart/{old['id']}")

    placed, created = [], []
    for name, ds_id, viz, params, width, height in charts(cube, resa, pred):
        params = {"viz_type": viz, "datasource": f"{ds_id}__table", **params}
        context = {"datasource": {"id": ds_id, "type": "table"}, "queries": [query(params)], "form_data": params,
                   "result_format": "json", "result_type": "full"}
        cid = api.call("POST", "chart/", json={"slice_name": name, "viz_type": viz, "datasource_id": ds_id,
                                               "datasource_type": "table", "params": json.dumps(params),
                                               "query_context": json.dumps(context), "dashboards": [dash_id]})["id"]
        placed.append((cid, width, height))
        created.append((name, ds_id, params))
    api.call("PUT", f"dashboard/{dash_id}", json={
        "dashboard_title": TITLE, "slug": SLUG, "published": True, "position_json": json.dumps(layout(placed)),
        "json_metadata": json.dumps({"refresh_frequency": 300, "color_scheme": "supersetColors",
                                     "native_filter_configuration": []})})
    print(f"dashboard {BASE}/superset/dashboard/{SLUG}/ : {len(placed)} graphiques ; vérification des requêtes :")
    problems = check(api, created)
    print("tous les graphiques renvoient des données" if not problems else f"sans données : {problems}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
