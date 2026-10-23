import json, os, pathlib, requests

ticket = os.environ.get("MP_TICKET")
if not ticket:
    for line in pathlib.Path(".env").read_text().splitlines():
        if line.startswith("MP_TICKET="):
            ticket = line.split("=", 1)[1].strip()

url = "https://api.mercadopublico.cl/servicios/v1/publico/licitaciones.json"
r = requests.get(url, params={"estado": "activas", "ticket": ticket}, timeout=60)
print("HTTP", r.status_code)
r.raise_for_status()
data = r.json()
print("Cantidad:", data.get("Cantidad"), "| En Listado:", len(data["Listado"]))
out = pathlib.Path("data/full_list.json")
out.parent.mkdir(exist_ok=True)
out.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
print("Guardado en", out)