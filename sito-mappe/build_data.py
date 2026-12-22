#!/usr/bin/env python3
"""Genera il sito della Rete UdR 3 dal GTFS.

Uso:
    python3 sito-mappe/build_data.py [percorso_gtfs.zip]

Senza argomento usa lo zip GTFS nella radice del repo; se ce n'è più di uno,
quello aggiunto/modificato per ultimo (secondo git, altrimenti per data file).

Riempie sito-mappe/template.html con i dati e scrive due copie identiche del sito,
un unico file HTML autonomo: sito-mappe/index.html (pubblicato online) e index.html
nella radice del repo (da aprire con un doppio clic).
"""
import base64
import csv
import datetime
import glob
import io
import json
import math
import os
import re
import subprocess
import sys
import zipfile
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
TITOLO = "Rete bus UdR 3"

# proxy del tempo reale (Cloudflare Worker, codice nel repository UDR11, cartella proxy-realtime): ritardi delle
# corse di oggi, abbinate col trip_id del GTFS. Nel Worker AGENCY_ID deve comprendere CSCMobilitaScarl.
# Vuoto = sito con i soli orari programmati.
REALTIME = "https://udr-realtime.antonini1971.workers.dev"


# raggruppamento delle linee per comune (dal prefisso del codice linea)
COMUNI = {
    "ANGN": "Anagni", "ARTN": "Artena", "CLFR": "Colleferro", "CV": "Cave", "FGGI": "Fiuggi",
    "GNZZ": "Genazzano", "PLN": "Paliano", "PLST": "Palestrina", "SCSR": "San Cesareo", "SGNI": "Segni",
    "SGRG": "Sgurgola", "VLMN": "Valmontone", "ZGRL": "Zagarolo", "LA": "Linee intercomunali",
}

# località scritte in testa al nome fermata ("CAPRANICA P. | Via Palestrina") con la grafia estesa;
# le altre diventano "Iniziali Maiuscole" (COLLEFERRO -> Colleferro)
LOCALITA = {
    "CAPRANICA P.": "Capranica Prenestina", "CARPINETO": "Carpineto Romano",
    "CASTEL S. PIETRO": "Castel San Pietro Romano", "MONTE COMPATRI": "Monte Compatri",
    "OLEVANO": "Olevano Romano", "ROCCA S. STEFANO": "Rocca Santo Stefano", "S.CESAREO": "San Cesareo",
    "SAN VITO": "San Vito Romano", "ROCCA DI CAVE": "Rocca di Cave", "SAN CESAREO": "San Cesareo",
    "GALLICANO": "Gallicano nel Lazio",
}
# fermate senza comune nel nome (inizio del nome -> comune); le altre prendono quello della fermata
# con comune più vicina, se entro NEAR_MAX_KM
COMUNE_FERMATA = {"Contrada campo d arco": "Subiaco", "Viale Carlo Alberto Dalla Chiesa": "Subiaco"}
NEAR_MAX_KM = 3.0

PRINC_OGNI_MIN = 5      # almeno una fermata principale ogni 5 minuti di viaggio
PRINC_NODO_LINEE = 4    # nodo di interscambio: fermata servita da almeno 4 altre linee

# giorni della settimana dei calendari che in calendar.txt li hanno tutti a 0 e valgono solo nelle date di
# calendar_dates.txt (quelli non scolastici), dalla parte finale del service_id: servono per l'etichetta
GIORNI_CODICE = {
    "LUN_SAB": {0, 1, 2, 3, 4, 5}, "LUN_SAB_NO_PREFEST": {0, 1, 2, 3, 4, 5}, "LUN_VEN": {0, 1, 2, 3, 4},
    "LUN_MER_VEN_SAB": {0, 2, 4, 5}, "MAR_GIO": {1, 3}, "SAB": {5},
}
MESI = ["gennaio", "febbraio", "marzo", "aprile", "maggio", "giugno", "luglio", "agosto", "settembre", "ottobre",
        "novembre", "dicembre"]

GIORNI = ["Lunedì", "Martedì", "Mercoledì", "Giovedì", "Venerdì", "Sabato", "Domenica"]


def find_gtfs():
    """Zip GTFS della radice del repo -> [(data_inizio, percorso)] ordinati per data, uno per data.

    Ogni GTFS vale dalla data di inizio dei suoi calendari (start_date più bassa di calendar.txt)
    fino al giorno prima dell'inizio del GTFS successivo: un nuovo GTFS si può caricare in anticipo.
    A parità di data di inizio vale lo zip caricato per ultimo (secondo git, altrimenti per data file)."""
    zips = glob.glob(os.path.join(ROOT, "*.zip"))
    if not zips:
        raise SystemExit("Nessun file .zip GTFS trovato nella radice del repo.")

    def committed(path):
        try:
            out = subprocess.run(["git", "log", "-1", "--format=%ct", "--", os.path.basename(path)],
                                 cwd=ROOT, capture_output=True, text=True).stdout.strip()
            return int(out) if out else float("inf")  # non ancora in git: è il più recente
        except OSError:
            return 0

    def calendar_range(path):
        try:
            zf = zipfile.ZipFile(path)
            cal = read(zf, "calendar.txt")
            starts = [c["start_date"] for c in cal] or [c["date"] for c in read(zf, "calendar_dates.txt")]
            ends = [c["end_date"] for c in cal] + [c["date"] for c in read(zf, "calendar_dates.txt")]
            return (min(starts), max(ends)) if starts else None
        except (zipfile.BadZipFile, KeyError):
            return None

    per_data = {}
    for z in zips:
        rng = calendar_range(z)
        if not rng:
            print(f"Ignorato (non è un GTFS con calendario): {os.path.basename(z)}")
            continue
        key = (committed(z), rng[1], os.path.getmtime(z))
        if rng[0] not in per_data or key > per_data[rng[0]][0]:
            per_data[rng[0]] = (key, z)
    if not per_data:
        raise SystemExit("Nessun GTFS valido nella radice del repo.")
    return sorted((d, z) for d, (_, z) in per_data.items())


def read(zf, name):
    if name not in zf.namelist():
        return []
    with zf.open(name) as f:
        return list(csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig")))


def natural(code):
    """'LA10' -> ('LA', 10): ordina LA5, LA6, … LA10 invece di LA10, LA5."""
    m = re.match(r"(\D*)(\d*)(.*)", code)
    return (m.group(1), int(m.group(2)) if m.group(2) else 10**6, m.group(3))


def verso(short, trip_name):
    """'A' o 'R' dal codice corsa ('CV1 A', 'Angn 2-B-R', 'LA9A', 'LA21-varA', 'LA22 VAR-R'), altrimenti ''."""
    key = r"\s*".join(map(re.escape, re.sub(r"\s+", "", short).lower()))
    name = re.sub(r"\s+", " ", trip_name).strip().lower()
    rest = re.sub("^" + key, "", name)  # "zgrl4 scol r" -> " scol r", "angn 2-b-r" -> "-b-r"
    tokens = [re.sub(r"^var", "", x) for x in re.split(r"[\s\-]+", rest) if x]
    tokens = [x for x in tokens if x in ("a", "r")]
    return tokens[-1].upper() if tokens else ""


def directions(rtrips, short, st_by_trip, stops):
    """Direzione di ogni corsa. Il GTFS mette quasi tutto in direction_id 0, anche andata e ritorno:
    se la linea ha corse marcate A e R nel codice si usa quello; le corse senza marca vanno con la
    direzione il cui capolinea d'arrivo è più vicino al loro."""
    marks = {t["trip_id"]: verso(short, t.get("trip_short_name") or "") for t in rtrips}
    if not {"A", "R"} <= set(marks.values()):
        return {t["trip_id"]: t["direction_id"] or "0" for t in rtrips}

    def end(t):
        s = stops[st_by_trip[t["trip_id"]][-1]["stop_id"]]
        return (float(s["stop_lat"]), float(s["stop_lon"]))
    ends = {m: Counter(end(t) for t in rtrips if marks[t["trip_id"]] == m).most_common(1)[0][0] for m in "AR"}
    out = {}
    for t in rtrips:
        m = marks[t["trip_id"]] or min("AR", key=lambda x: km_between(end(t), ends[x]))
        out[t["trip_id"]] = "0" if m == "A" else "1"
    return out


def area_of(short):
    for k in sorted(COMUNI, key=len, reverse=True):
        if short.startswith(k):
            return COMUNI[k]
    return ""


def km_between(a, b):
    kx = 111.32 * math.cos(math.radians(a[0]))
    return math.hypot((b[1] - a[1]) * kx, (b[0] - a[0]) * 110.54)


def stop_names(stops, used):
    """fermata -> (nome, comune); senza comune nel nome si prende quello della fermata più vicina che lo ha."""
    out = {sid: split_stop_name(stops[sid]["stop_name"]) for sid in used}
    pos = {sid: (float(stops[sid]["stop_lat"]), float(stops[sid]["stop_lon"])) for sid in used}
    known = [sid for sid in used if out[sid][1]]
    for sid in used:
        nome, com = out[sid]
        if com or not known:
            continue
        near = min(known, key=lambda k: km_between(pos[sid], pos[k]))
        if km_between(pos[sid], pos[near]) <= NEAR_MAX_KM:
            out[sid] = (nome, out[near][1])
    return out


def clean_name(name):
    """'ANAGNI | Stazione FS # f14746' -> 'ANAGNI | Stazione FS'; fermate unite ('A # f1 - B # f2') -> la prima."""
    name = re.sub(r"\s+", " ", (name or "").strip())
    name = re.split(r" # \S+", name)[0]
    name = re.sub(r"\s+f\d+$", "", name)  # "Via Ariana & Via Velletri f13654"
    name = name.replace("+¦", "ù").replace("+á", "à")  # caratteri rovinati dalla codifica
    return name.strip()


def split_stop_name(name):
    """'ANAGNI | Via Acuto 56 # f6180' -> ('Via Acuto 56', 'Anagni'); 'S.BARTOLOMEO (ANAGNI) # 6221' -> ('S. Bartolomeo', 'Anagni')."""
    name = clean_name(name)
    m = re.match(r"^([A-Z][A-Z' .]+?)\s*\|\s*(.+)$", name)
    if m:
        loc = LOCALITA.get(m.group(1).strip(), m.group(1).strip().title())
        rest = m.group(2).strip()
        return (rest[:1].upper() + rest[1:], loc)
    m = re.match(r"^([A-Z][A-Z' .]+?)\s*\(([A-Z][A-Z' .]+)\)$", name)  # "S.BARTOLOMEO (ANAGNI)"
    if m:
        return (m.group(1).replace(".", ". ").title().replace("  ", " "), m.group(2).title())
    m = re.match(r"^([A-Z][A-Z' .]+?) FS\b", name)  # "ZAGAROLO FS BV"
    if m:
        return ("Stazione FS", m.group(1).title())
    m = re.match(r"^Stazione FS (.+)$", name)  # "Stazione FS Labico"
    if m:
        return ("Stazione FS", m.group(1))
    if name in ("", "None") or name.startswith("New Stop"):
        return ("Fermata", "")
    name = re.sub(r"^Vai ", "Via ", name).replace(" & ", " / ").replace(" And ", " / ")
    com = next((c for k, c in COMUNE_FERMATA.items() if name.startswith(k)), "")
    return (name[:1].upper() + name[1:], com)


def minutes(t):
    # orari al minuto (hh:mm): i secondi si troncano, 06:54:30 -> 06:54
    h, m, _ = (int(x) for x in t.split(":"))
    return h * 60 + m


def encode_polyline(points):
    out, plat, plon = [], 0, 0
    for lat, lon in points:
        ilat, ilon = round(lat * 1e5), round(lon * 1e5)
        for v in (ilat - plat, ilon - plon):
            v = ~(v << 1) if v < 0 else v << 1
            while v >= 0x20:
                out.append(chr((0x20 | (v & 0x1f)) + 63))
                v >>= 5
            out.append(chr(v + 63))
        plat, plon = ilat, ilon
    return "".join(out)


def simplify(points, tol_m=5.0):
    """Douglas-Peucker in metri."""
    if len(points) < 3:
        return points
    kx = 111320 * math.cos(math.radians(points[0][0]))
    xy = [(p[1] * kx, p[0] * 110540) for p in points]
    keep = [False] * len(points)
    keep[0] = keep[-1] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        (ax, ay), (bx, by) = xy[a], xy[b]
        dx, dy = bx - ax, by - ay
        L2 = dx * dx + dy * dy
        best, idx = -1.0, -1
        for i in range(a + 1, b):
            px, py = xy[i]
            t = 0 if L2 == 0 else max(0, min(1, ((px - ax) * dx + (py - ay) * dy) / L2))
            d = math.hypot(px - (ax + t * dx), py - (ay + t * dy))
            if d > best:
                best, idx = d, i
        if best > tol_m:
            keep[idx] = True
            stack += [(a, idx), (idx, b)]
    return [p for p, k in zip(points, keep) if k]


def line_colors(n):
    # colori distinti, abbastanza scuri da reggere il testo bianco del riquadro linea
    def hsl(h, s, l):
        s, l = s / 100, l / 100
        c = (1 - abs(2 * l - 1)) * s
        x = c * (1 - abs((h / 60) % 2 - 1))
        m = l - c / 2
        r, g, b = [(c, x, 0), (x, c, 0), (0, c, x), (0, x, c), (x, 0, c), (c, 0, x)][int(h // 60) % 6]
        return "#%02X%02X%02X" % tuple(round((v + m) * 255) for v in (r, g, b))
    return [hsl((i * 137.508) % 360, 70, 40) for i in range(n)]


def service_label(weekdays):
    """Insieme di giorni della settimana -> 'Lunedì–Venerdì', 'Sabato', 'Domenica e festivi', …"""
    ds = sorted(weekdays)
    if not ds:
        return "Nessun giorno"
    if ds == [6]:
        return "Domenica e festivi"
    runs, start = [], ds[0]
    for a, b in zip(ds, ds[1:] + [None]):
        if b != a + 1:
            runs.append((start, a))
            start = b
    parts = [GIORNI[a] if a == b else (f"{GIORNI[a]} e {GIORNI[b]}" if b == a + 1 else f"{GIORNI[a]}–{GIORNI[b]}")
             for a, b in runs]
    return ", ".join(parts)


def ymd(d):
    return d.strftime("%Y%m%d")


def giorno_sett(g):
    return datetime.datetime.strptime(g, "%Y%m%d").weekday()


def elenco_date(ds):
    """['20261224', '20261231'] -> '24 e 31 dicembre'; ['20261231', '20270102'] -> '31 dicembre e 2 gennaio'."""
    per_mese = []
    for g in ds:
        if not per_mese or per_mese[-1][0] != g[:6]:
            per_mese.append((g[:6], []))
        per_mese[-1][1].append(str(int(g[6:])))
    return " e ".join(f"{', '.join(n[:-1])}{' e ' if n[:-1] else ''}{n[-1]} {MESI[int(m[4:]) - 1]}" for m, n in per_mese)


def calendari_linea(svcs, base):
    """Calendari di una linea, uno per ogni gruppo di giorni con gli stessi service_id attivi.

    Nel GTFS nello stesso giorno valgono più service_id insieme (es. il 28/12 NS_LUN_SAB e NS_LUN_SAB_NO_PREFEST):
    le corse di quel giorno sono la somma di tutti e devono stare in un solo quadro.
    Restituisce [(service_id del gruppo, calendario)]."""
    per_giorno = defaultdict(list)
    for s in svcs:
        for g in base[s]["date"]:
            per_giorno[g].append(s)
    gruppi = defaultdict(list)
    for g in sorted(per_giorno):
        gruppi[tuple(per_giorno[g])].append(g)
    out = []
    for gruppo, ds in gruppi.items():
        scol = any(base[s]["scol"] for s in gruppo)
        wd = set.intersection(*(base[s]["wd"] for s in gruppo)) or {giorno_sett(g) for g in ds}
        if len(ds) <= 2 and not scol:  # pochi giorni particolari: si indicano le date
            out.append((gruppo, {"label": cap(elenco_date(ds)), "dal": ds[0], "al": ds[-1], "esclusi": [], "date": ds,
                                 "giorni": len(ds), "scol": scol, "solo": True}))
            continue
        # giorni in cui la linea circola, ma con un altro quadro
        altri = [g for g in per_giorno if g not in ds and giorno_sett(g) in wd and
                 any(base[s]["scol"] for s in per_giorno[g]) == scol]
        label = ("Scolastico " if scol else "Non scolastico ") + re.sub(r", (\w+)$", r" e \1", service_label(wd).lower())
        if 0 < len(altri) <= 3:
            label += f", escluso {elenco_date(altri)}" if len(altri) == 1 else f", esclusi {elenco_date(altri)}"
        dal, al = min(base[s]["dal"] for s in gruppo), max(base[s]["al"] for s in gruppo)
        esclusi, d = [], datetime.datetime.strptime(dal, "%Y%m%d").date()
        while ymd(d) <= al:
            if d.weekday() in wd and ymd(d) not in ds:
                esclusi.append(ymd(d))
            d += datetime.timedelta(days=1)
        out.append((gruppo, {"label": label, "dal": dal, "al": al, "esclusi": esclusi, "date": ds, "giorni": len(ds),
                             "scol": scol}))
    return out


def cap(s):
    return s[:1].upper() + s[1:]


def build(zpath, inizio="00000000", fine="99999999"):
    """Dati del sito per un GTFS, con i calendari limitati al periodo inizio–fine (inclusi)."""
    zf = zipfile.ZipFile(zpath)
    agency = (read(zf, "agency.txt") or [{}])[0]
    routes = read(zf, "routes.txt")
    stops = {s["stop_id"]: s for s in read(zf, "stops.txt")}
    trips = read(zf, "trips.txt")
    calendar = read(zf, "calendar.txt")
    cal_dates = read(zf, "calendar_dates.txt")

    st_by_trip = defaultdict(list)
    for r in read(zf, "stop_times.txt"):
        st_by_trip[r["trip_id"]].append(r)
    for v in st_by_trip.values():
        v.sort(key=lambda r: int(r["stop_sequence"]))
    trips = [t for t in trips if st_by_trip.get(t["trip_id"])]

    # ---- calendari: giorni e validità da calendar.txt, date aggiunte e tolte da calendar_dates.txt,
    # il tutto limitato al periodo in cui questo GTFS è in vigore (inizio–fine)
    flags = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    removed, added = defaultdict(set), defaultdict(set)
    for x in cal_dates:
        (added if x["exception_type"] == "1" else removed)[x["service_id"]].add(x["date"])
    used = {t["service_id"] for t in trips}
    base = {}  # service_id -> date di servizio; i calendari mostrati nel sito si formano linea per linea (più avanti)
    for c in calendar:
        svc = c["service_id"]
        if svc not in used:
            continue
        wd = {i for i, f in enumerate(flags) if c[f] == "1"}
        dal, al = max(c["start_date"], inizio), min(c["end_date"], fine)
        d = datetime.datetime.strptime(dal, "%Y%m%d").date()
        end = datetime.datetime.strptime(al, "%Y%m%d").date()
        ds = set()
        while d <= end:
            if d.weekday() in wd:
                ds.add(ymd(d))
            d += datetime.timedelta(days=1)
        ds = sorted((ds - removed[svc]) | {x for x in added[svc] if dal <= x <= al})
        if not ds:
            continue
        codice = re.sub(r"^.*?_(S_SCUOLA|NS)_|_\d{8}$", "", svc)
        base[svc] = {"dal": dal, "al": al, "date": ds, "scol": "_NS_" not in svc,
                     "wd": wd or GIORNI_CODICE.get(codice) or {giorno_sett(g) for g in ds}}
    trips = [t for t in trips if t["service_id"] in base]
    if not trips:
        return None

    # ---- fermate usate
    names = stop_names(stops, {r["stop_id"] for t in trips for r in st_by_trip[t["trip_id"]]})
    used_stops = sorted(names, key=lambda sid: (names[sid][1], names[sid][0], sid))
    stop_idx = {sid: i for i, sid in enumerate(used_stops)}
    fermate = []
    for sid in used_stops:
        s = stops[sid]
        nome, loc = names[sid]
        fermate.append([s.get("stop_code") or sid, nome, loc, round(float(s["stop_lat"]), 6), round(float(s["stop_lon"]), 6)])

    # ---- percorsi
    pts = defaultdict(list)
    for r in read(zf, "shapes.txt"):
        pts[r["shape_id"]].append((int(r["shape_pt_sequence"]), float(r["shape_pt_lat"]), float(r["shape_pt_lon"]),
                                   float(r.get("shape_dist_traveled") or 0)))
    shapes, shape_km = {}, {}
    for sid in sorted({t["shape_id"] for t in trips}):
        seq = sorted(pts.get(sid, []))
        line = [(p[1], p[2]) for p in seq]
        km = seq[-1][3] / 1000 if seq and seq[-1][3] else 0
        if not km and len(line) > 1:  # senza shape_dist_traveled: lunghezza geometrica
            kx = 111.32 * math.cos(math.radians(line[0][0]))
            km = sum(math.hypot((b[1] - a[1]) * kx, (b[0] - a[0]) * 110.54) for a, b in zip(line, line[1:]))
        shapes[sid] = encode_polyline(simplify(line))
        shape_km[sid] = round(km, 1)

    # ---- linee
    route_lines = defaultdict(set)  # fermata -> linee che la servono (per le fermate di interscambio)
    for t in trips:
        for r in st_by_trip[t["trip_id"]]:
            route_lines[r["stop_id"]].add(t["route_id"])

    # comune principale di ogni linea (quello con più passaggi) e comuni serviti
    passaggi = defaultdict(Counter)
    for t in trips:
        for r in st_by_trip[t["trip_id"]]:
            com = names[r["stop_id"]][1]
            if com:
                passaggi[t["route_id"]][com] += 1
    # comuni attraversati nell'ordine del percorso: prima la corsa con più fermate, poi le altre
    comuni_linea = defaultdict(list)
    for t in sorted(trips, key=lambda t: -len(st_by_trip[t["trip_id"]])):
        seen = comuni_linea[t["route_id"]]
        for r in st_by_trip[t["trip_id"]]:
            com = names[r["stop_id"]][1]
            if com and com not in seen:
                seen.append(com)
    routes = sorted(routes, key=lambda r: natural(r["route_short_name"]))
    colors = line_colors(len(routes))
    # calendari di ogni linea; quelli con le stesse date sono uno solo per tutte le linee
    cal_linea, codici = {}, {}  # route_id -> [(service_id del gruppo, codice)]; calendario -> codice
    servizi = {}
    for r in routes:
        svcs = [s for s in base if any(t["service_id"] == s and t["route_id"] == r["route_id"] for t in trips)]
        cal_linea[r["route_id"]] = []
        for gruppo, v in calendari_linea(svcs, base):
            chiave = (v["label"], tuple(v["date"]))
            if chiave not in codici:
                cid, n = "+".join(gruppo), 2
                while cid in servizi:
                    cid, n = "+".join(gruppo) + f"#{n}", n + 1
                codici[chiave] = cid
                servizi[cid] = v
            cal_linea[r["route_id"]].append((gruppo, codici[chiave]))
    # prima gli scolastici, poi quelli con più giorni
    servizi = dict(sorted(servizi.items(), key=lambda kv: (not kv[1]["scol"], -kv[1]["giorni"], kv[1]["dal"], kv[0])))
    used_svc = list(servizi)
    labels = Counter(v["label"] for v in servizi.values())
    for sv, v in servizi.items():  # due calendari con la stessa etichetta: si distinguono col codice
        if labels[v["label"]] > 1:
            v["label"] += f" ({sv})"
    linee = []
    for ri, r in enumerate(routes):
        rtrips = [t for t in trips if t["route_id"] == r["route_id"]]
        if not rtrips:
            continue
        tabs = []
        groups = defaultdict(list)
        dirs = directions(rtrips, r["route_short_name"], st_by_trip, stops)
        for t in rtrips:
            for gruppo, cid in cal_linea[r["route_id"]]:  # una corsa può stare in più calendari
                if t["service_id"] in gruppo:
                    groups[(cid, dirs[t["trip_id"]])].append(t)
        for (svc, d), ts in sorted(groups.items(), key=lambda kv: (used_svc.index(kv[0][0]), kv[0][1])):
            tabs.append(make_tab(svc, d, ts, st_by_trip, names, stop_idx, route_lines))
        if len({t["titolo"] for t in tabs}) < len({(t["titolo"], t["dir"]) for t in tabs}):
            # due direzioni con lo stesso titolo (giri nei due sensi): si distinguono
            for t in tabs:
                t["titolo"] += " (andata)" if t["dir"] == "0" else " (ritorno)"
        color = (r.get("route_color") or "").strip()
        shp = sorted({t["shape_id"] for t in rtrips})
        linee.append({
            "id": r["route_short_name"], "n": r["route_short_name"], "nome": r["route_long_name"] or r["route_short_name"],
            "area": area_of(r["route_short_name"]), "comuni": comuni_linea[r["route_id"]], "col": "#" + color.upper() if color else colors[ri],
            "shapes": shp, "km": max(shape_km[s] for s in shp), "tab": tabs,
        })

    linee.sort(key=lambda l: (l["area"] == "Linee intercomunali", l["area"], natural(l["n"])))
    all_dates = [d for v in servizi.values() for d in v["date"]]
    return {
        "agenzia": {"nome": agency.get("agency_name", ""), "url": agency.get("agency_url", ""),
                    "tel": agency.get("agency_phone", "")},
        # nel sito pubblicato non compaiono il nome del file GTFS né dettagli tecnici
        "periodo": {"dal": min(all_dates), "al": max(all_dates)},
        "servizi": servizi, "fermate": fermate, "shapes": shapes, "shape_km": shape_km, "linee": linee,
    }


def make_tab(svc, d, ts, st_by_trip, names, stop_idx, route_lines):
    """Quadro orario di una direzione: righe = unione ordinata delle fermate di tutte le corse."""
    # chiave (fermata, n-esima occorrenza): le circolari passano due volte dalla stessa fermata
    def keyed(t):
        seen = Counter()
        out = []
        for r in st_by_trip[t["trip_id"]]:
            out.append((r["stop_id"], seen[r["stop_id"]]))
            seen[r["stop_id"]] += 1
        return out
    ts = sorted(ts, key=lambda t: minutes(st_by_trip[t["trip_id"]][0]["departure_time"]))
    ks = [keyed(t) for t in ts]
    main = Counter(tuple(k) for k in ks).most_common()
    main = max(main, key=lambda kv: (kv[1], len(kv[0])))[0]
    rows = list(main)
    extra = Counter()
    trip_rows = []  # per ogni corsa, la riga del quadro di ciascuna sua fermata
    for k in ks:
        prev, mine = -1, []
        for key in k:
            # la stessa fermata più avanti nel quadro; se la corsa ci passa in un ordine diverso
            # (varianti) si aggiunge una riga, così gli orari della corsa restano in ordine
            at = next((i for i in range(prev + 1, len(rows)) if rows[i][0] == key[0] and
                       (rows[i] == key or rows[i] not in k)), None)
            if at is None:
                extra[key[0]] += 1
                row = key if key not in rows else (key[0], f"x{extra[key[0]]}")
                rows.insert(prev + 1, row)
                at = prev + 1
            mine.append(rows[at])
            prev = at
        trip_rows.append(mine)
    pos = {key: i for i, key in enumerate(rows)}

    corse = []
    for t, k in zip(ts, trip_rows):
        o = [None] * len(rows)
        for key, r in zip(k, st_by_trip[t["trip_id"]]):
            o[pos[key]] = minutes(r["departure_time"] or r["arrival_time"])
        # id = trip_id del GTFS, sempre unico (in alcuni GTFS il trip_short_name è il codice del percorso, ripetuto
        # su tante corse); il trip_short_name, se c'è, si mostra come nome della corsa
        corsa = {"id": t["trip_id"], "shape": t["shape_id"], "o": o}
        if t.get("trip_short_name") and t["trip_short_name"] != t["trip_id"]:
            corsa["sn"] = t["trip_short_name"]
        corse.append(corsa)

    # fermate principali (il GTFS non le indica: timepoint è sempre 1)
    princ = [0] * len(rows)
    for c in corse:  # capolinea di ogni corsa
        served = [i for i, v in enumerate(c["o"]) if v is not None]
        princ[served[0]] = princ[served[-1]] = 1
    route_id = ts[0]["route_id"]
    last_com = None
    for i, (sid, _) in enumerate(rows):
        com = names[sid][1]
        if com:
            if last_com and com != last_com:  # ingresso in un altro comune
                princ[i] = 1
            last_com = com
        if len(route_lines[sid] - {route_id}) >= PRINC_NODO_LINEE:
            princ[i] = 1
    longest = max(corse, key=lambda c: sum(v is not None for v in c["o"]))
    last_t = None
    for i, v in enumerate(longest["o"]):
        if v is None:
            continue
        if princ[i] or last_t is None or v - last_t >= PRINC_OGNI_MIN:
            princ[i] = 1
            last_t = v

    heads = Counter(t["trip_headsign"].strip() for t in ts if t["trip_headsign"].strip())
    last = names[rows[-1][0]][0]
    titolo = heads.most_common(1)[0][0] if heads else last
    titolo = re.sub(r"\s*\((Andata|Ritorno)\)\s*$", "", titolo)
    nome, com = split_stop_name(titolo)  # "GENAZZANO | Castello Colonna" -> "Genazzano - Castello Colonna"
    if "|" in clean_name(titolo) and com:
        titolo = f"{com} - {nome}"
    # colonne in ordine di passaggio: ogni corsa (in ordine di partenza) si inserisce dove crea meno orari fuori
    # ordine con le corse già messe, su tutte le fermate in comune; così una corsa che parte a metà linea alle 14:10
    # va prima di una che vi transita alle 14:14, anche se questa è partita prima dal capolinea
    def dopo(x, y):  # fermate in comune in cui x passa dopo y
        return sum(1 for a, b in zip(x["o"], y["o"]) if a is not None and b is not None and a > b)
    ordinate = []
    for c in corse:
        costo = [0] * (len(ordinate) + 1)
        for k, a in enumerate(ordinate):
            da, dc = dopo(a, c), dopo(c, a)   # a prima di c costa da; a dopo c costa dc
            for p in range(len(costo)):
                costo[p] += da if k < p else dc
        minimo = min(costo)
        p = max(i for i, v in enumerate(costo) if v == minimo)  # a parità, l'ordine di partenza
        ordinate.insert(p, c)
    corse[:] = ordinate
    return {"svc": svc, "dir": d, "titolo": titolo, "fermate": [stop_idx[sid] for sid, _ in rows],
            "princ": princ, "corse": corse}


def main():
    versioni = [("00000000", sys.argv[1])] if len(sys.argv) > 1 else find_gtfs()
    dati = []
    for i, (inizio, zpath) in enumerate(versioni):
        fine = "99999999"
        if i + 1 < len(versioni):
            fine = ymd(datetime.datetime.strptime(versioni[i + 1][0], "%Y%m%d").date() - datetime.timedelta(days=1))
        data = build(zpath, inizio, fine)
        if not data:
            print(f"GTFS: {os.path.basename(zpath)} — nessun giorno di servizio nel periodo, ignorato")
            continue
        data["file"] = os.path.basename(zpath)  # solo per il messaggio qui sotto, tolto prima di scrivere il sito
        dati.append(data)
    if not dati:
        raise SystemExit("Nessun GTFS con giorni di servizio.")
    # ogni versione copre i giorni fino all'inizio della successiva (domeniche comprese)
    for a, b in zip(dati, dati[1:]):
        a["periodo"]["al"] = ymd(datetime.datetime.strptime(b["periodo"]["dal"], "%Y%m%d").date() - datetime.timedelta(days=1))
    feed = {"dal": dati[0]["periodo"]["dal"], "al": dati[-1]["periodo"]["al"]}
    for d in dati:
        d["feed"] = feed
        n = len({c["id"] for l in d["linee"] for t in l["tab"] for c in t["corse"]})
        print(f"GTFS: {d.pop('file')} — in vigore dal {d['periodo']['dal']} al {d['periodo']['al']}: "
              f"{len(d['linee'])} linee, {len(d['fermate'])} fermate, {n} corse")

    with open(os.path.join(HERE, "template.html"), encoding="utf-8") as f:
        html = f.read()
    blob = json.dumps(dati, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    with open(os.path.join(HERE, "logo.png"), "rb") as f:  # logo incluso nella pagina: online va solo index.html
        logo = "data:image/png;base64," + base64.b64encode(f.read()).decode()
    with open(os.path.join(HERE, "icona.png"), "rb") as f:  # icona della scheda e della schermata Home (180×180)
        icona = "data:image/png;base64," + base64.b64encode(f.read()).decode()
    html = html.replace("/*ICONA*/", icona)
    for old, new in (("/*DATI*/null", blob), ("/*TITOLO*/", TITOLO), ("/*LOGO*/", logo),
                     ('/*REALTIME*/""', json.dumps(REALTIME))):
        if old not in html:
            raise SystemExit(f"Segnaposto {old} non trovato in template.html")
        html = html.replace(old, new)
    for out in (os.path.join(HERE, "index.html"), os.path.join(ROOT, "index.html")):
        with open(out, "w", encoding="utf-8") as f:
            f.write(html)
    print(f"index.html: {len(html.encode()) / 1024:.0f} KB — {len(dati)} orari, dal {feed['dal']} al {feed['al']}")


if __name__ == "__main__":
    main()
