#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""medicoes.py - Le o DWG/DXF (layers TT-*) e produz o ficheiro Excel (.xls) de medicoes."""
from shapely.ops import nearest_points
import argparse, collections, json, math, os, re, subprocess, sys
import ezdxf
from ezdxf.enums import TextEntityAlignment
import shapely
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import polygonize, unary_union

# ======================================================================================= leitura DWG
READ_MJS = """import { LibreDwg, Dwg_File_Type } from "@mlightcad/libredwg-web";
import fs from "fs";
const buf = fs.readFileSync(process.argv[2]);
const lib = await LibreDwg.create();
const ptr = lib.dwg_read_data(buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.byteLength), Dwg_File_Type.DWG);
const db = lib.convert(ptr);
fs.writeFileSync(process.argv[3], JSON.stringify(db, (k, v) => typeof v === "bigint" ? Number(v) : v));
"""
FROZEN = getattr(sys, "frozen", False)
BASE = os.path.dirname(sys.executable) if FROZEN else os.path.dirname(os.path.abspath(__file__))
CACHE = os.path.join(__import__("tempfile").gettempdir(), "gerar_plantas_cache") if FROZEN else os.path.expanduser("~/.cache/gerar_plantas")
LAYER_COLORS = {}
def _guarda_layers(d):
    try:
        for l in (d.get("tables", {}).get("LAYER", {}) or {}).get("entries", []): LAYER_COLORS[str(l["name"]).upper()] = abs(int(l.get("colorIndex", 7)))
    except Exception: pass
    return d["entities"]
def load_entities(path):
    if path.lower().endswith(".json"):
        return _guarda_layers(json.load(open(path)))
    os.makedirs(CACHE, exist_ok=True)
    out = os.path.join(CACHE, os.path.basename(path) + ".json")
    if not os.path.exists(path): raise SystemExit(f"Ficheiro nao encontrado: {path}")
    if not os.path.exists(out) or os.path.getmtime(out) < os.path.getmtime(path):
        if FROZEN:      # node.exe e node_modules vao embutidos no executavel
            pasta = sys._MEIPASS; node = os.path.join(pasta, "node.exe")
        else:
            pasta = CACHE; node = "node"
            if not os.path.isdir(os.path.join(CACHE, "node_modules", "@mlightcad")):
                subprocess.run(["npm", "install", "@mlightcad/libredwg-web"], cwd=CACHE, check=True, stdout=subprocess.DEVNULL, shell=(os.name == "nt"))
        mjs = os.path.join(pasta, "read.mjs"); open(mjs, "w").write(READ_MJS)
        subprocess.run([node, mjs, os.path.abspath(path), out], cwd=pasta, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return _guarda_layers(json.load(open(out)))

# ======================================================================================= respostas (perguntas ao utilizador)
RESP = {}; RESP_PATH = "respostas.json"
RING = ["N", "NE", "E", "SE", "S", "SO", "O", "NO"]
ALIAS = {"NW": "NO", "SW": "SO", "W": "O", "L": "E", "NORTE": "N", "SUL": "S", "ESTE": "E", "OESTE": "O"}
def norm_ori(s):
    s = str(s).upper().strip().replace("Ó", "O"); s = ALIAS.get(s, s); return s if s in RING else None
def ori_de(nx, ny, topo):           # orientacao (8) de uma normal exterior, dado a orientacao do "topo" do desenho
    k = int(round((90 - math.degrees(math.atan2(ny, nx))) / 45.0)) % 8
    return RING[(RING.index(topo) + k) % 8]
def guardar():
    try: json.dump(RESP, open(RESP_PATH, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    except Exception: pass
def perg(chave, texto, defeito=None, tipo="s", validos=None):
    if chave in RESP: return RESP[chave]
    while True:
        try: s = input(texto + (f" [{defeito}]" if defeito not in (None, "") else "") + ": ").strip().strip('"')
        except EOFError: raise SystemExit(f"Falta a resposta '{chave}' (execucao sem teclado).")
        if s == "":
            if defeito is None: continue
            v = defeito
        else:
            try: v = float(s.replace(",", ".")) if tipo == "f" else int(s) if tipo == "i" else s
            except ValueError: print("   valor invalido"); continue
        if tipo == "o":
            v = norm_ori(v)
            if v is None: print("   use N, NE, E, SE, S, SO, O ou NO"); continue
        if validos is not None and v not in validos: print("   opcoes:", validos); continue
        RESP[chave] = v; guardar(); return v


def _dist(a, b): return math.hypot(a[0] - b[0], a[1] - b[1])
def runs_de(src):
    """Agrupa troços (a, b, ori, chave) alinhados e a menos de 0.9 m numa 'parede'. Devolve lista de dict(ori, key, t0, t1, off, u, n, L)."""
    grupos = collections.defaultdict(list)
    for it in src:
        a_, b_, o_, key = it[:4]; pay = it[4] if len(it) > 4 else None
        Lg = _dist(a_, b_)
        if Lg < 1e-6: continue
        ux, uy = (b_[0] - a_[0]) / Lg, (b_[1] - a_[1]) / Lg
        if ux < -1e-9 or (abs(ux) < 1e-9 and uy < 0): ux, uy = -ux, -uy
        n_ = (-uy, ux); t0, t1 = sorted((a_[0] * ux + a_[1] * uy, b_[0] * ux + b_[1] * uy))
        grupos[(o_, key)].append(dict(t0=t0, t1=t1, off=a_[0] * n_[0] + a_[1] * n_[1], u=(ux, uy), n=n_, L=Lg, m=[pay]))
    runs = []
    for (o_, key), ss in grupos.items():
        ss.sort(key=lambda s_: (round(s_["off"] / 0.4), s_["t0"])); cur = None
        for s_ in ss:
            if cur and abs(s_["off"] - cur["off"]) <= 0.4 and s_["t0"] - cur["t1"] <= 0.9 and abs(s_["u"][0] - cur["u"][0]) < 0.05 and abs(s_["u"][1] - cur["u"][1]) < 0.05:
                cur["t1"] = max(cur["t1"], s_["t1"]); cur["L"] += s_["L"]; cur["m"] += s_["m"]
            else:
                if cur: runs.append(cur)
                cur = dict(s_, ori=o_, key=key)
        if cur: runs.append(cur)
    return runs


# ======================================================================================= leitura do desenho (layers TT-*)
def area_poly(pts):
    return abs(sum(pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1] for i in range(len(pts)))) / 2

def _xd(xdata):
    d = {}
    for it in xdata or []:
        v = it.get("value") if isinstance(it, dict) else getattr(it, "value", None)
        if isinstance(v, str) and "=" in v: k, _, val = v.partition("="); d[k] = val
    return d

def _cor(co, ly, doc_layers=None):
    """Cor efectiva: ByLayer (256) / ByBlock (0) usam a cor do layer."""
    if co in (256, 0, None):
        if doc_layers is not None:
            try: return abs(doc_layers.get(ly).dxf.color)
            except Exception: return 7
        return LAYER_COLORS.get(str(ly).upper(), 7)
    return abs(co)

def _hatch_dir(angs):
    """True se a trama e' a 45 graus (so 45/135); False se quadrada (0/90) ou outra."""
    a = {round(x % 180) for x in angs}
    return bool(a) and a <= {45, 135}

def _hatch_pts(e):
    """Contorno exterior de um HATCH (ezdxf): polilinhas e arestas de linhas encadeadas."""
    best = []
    try:
        for path in e.paths:
            pts = []
            if path.type.name == "POLYLINE_PATH" or hasattr(path, "vertices"): pts = [tuple(v[:2]) for v in path.vertices]
            else:
                for ed in path.edges:
                    if ed.type == "LineEdge": pts.append(tuple(ed.start)[:2])
                    elif ed.type == "ArcEdge":
                        c = ed.center; r = ed.radius; a0, a1 = math.radians(ed.start_angle), math.radians(ed.end_angle)
                        if a1 < a0: a1 += 2 * math.pi
                        pts += [(c[0] + r * math.cos(a0 + (a1 - a0) * t / 8), c[1] + r * math.sin(a0 + (a1 - a0) * t / 8)) for t in range(8)]
            if len(pts) >= 3 and (not best or area_poly(pts) > area_poly(best)): best = pts
    except Exception: pass
    return best

def ler_desenho(path):
    """Entidades normalizadas: dict(type L/P/T/H, layer, color, pts, closed, text, pos, xd). H = hatch (pts, ang, padrao)."""
    out = []
    if path.lower().endswith(".dxf"):
        doc = ezdxf.readfile(path)
        for e in doc.modelspace():
            t = e.dxftype(); ly = e.dxf.layer; co = _cor(e.dxf.get("color", 256), ly, doc.layers)
            try: xd_ = _xd(e.get_xdata("TT"))
            except Exception: xd_ = {}
            if t == "LINE": out.append(dict(type="L", layer=ly, color=co, pts=[tuple(e.dxf.start)[:2], tuple(e.dxf.end)[:2]], closed=False, xd=xd_))
            elif t == "LWPOLYLINE": out.append(dict(type="P", layer=ly, color=co, pts=[tuple(p[:2]) for p in e.get_points()], closed=bool(e.closed), xd=xd_))
            elif t == "POLYLINE":
                try: out.append(dict(type="P", layer=ly, color=co, pts=[tuple(v.dxf.location)[:2] for v in e.vertices], closed=bool(e.is_closed), xd=xd_))
                except Exception: pass
            elif t == "TEXT":
                p = e.dxf.align_point if e.dxf.halign or e.dxf.valign else e.dxf.insert
                out.append(dict(type="T", layer=ly, color=co, text=e.dxf.text.strip(), pos=(p[0], p[1]), xd=xd_))
            elif t == "MTEXT":
                p = e.dxf.insert; out.append(dict(type="T", layer=ly, color=co, text=e.plain_text().replace("\n", " ").strip(), pos=(p[0], p[1]), xd=xd_))
            elif t == "HATCH":
                pts = _hatch_pts(e)
                try: pa_ = float(e.dxf.get('pattern_angle', 0) or 0); angs = [float(getattr(d_, 'angle', None) if hasattr(d_, 'angle') else d_[0]) + pa_ for d_ in e.pattern.lines] if e.pattern else []
                except Exception: angs = []
                if not angs: angs = [float(e.dxf.get("pattern_angle", 0) or 0)]
                if len(pts) >= 3: out.append(dict(type="H", layer=ly, color=co, pts=pts, closed=True, diag=_hatch_dir(angs), padrao=e.dxf.get("pattern_name", ""), xd=xd_))
        return out
    for e in load_entities(path):
        t = e["type"]; ly = e.get("layer", "0"); co = _cor(e.get("colorIndex", 256), ly); xd_ = _xd(e.get("xdata"))
        if t == "LINE": out.append(dict(type="L", layer=ly, color=co, pts=[(e["startPoint"]["x"], e["startPoint"]["y"]), (e["endPoint"]["x"], e["endPoint"]["y"])], closed=False, xd=xd_))
        elif t == "LWPOLYLINE": out.append(dict(type="P", layer=ly, color=co, pts=[(v["x"], v["y"]) for v in e["vertices"]], closed=bool(e["flag"] & 512), xd=xd_))
        elif t.startswith("POLYLINE") and e.get("vertices"): out.append(dict(type="P", layer=ly, color=co, pts=[(v["x"], v["y"]) for v in e["vertices"]], closed=bool(e.get("flag", 0) & 1), xd=xd_))
        elif t == "TEXT":
            p = e["endPoint"] if (e.get("halign") or e.get("valign")) else e["startPoint"]
            out.append(dict(type="T", layer=ly, color=co, text=e["text"].strip(), pos=(p["x"], p["y"]), xd=xd_))
        elif t == "MTEXT":
            p = e.get("insertionPoint") or e.get("startPoint")
            if p: out.append(dict(type="T", layer=ly, color=co, text=re.sub(r"\\[A-Za-z][^;]*;|[{}]", "", str(e.get("text", ""))).replace("\\P", " ").strip(), pos=(p["x"], p["y"]), xd=xd_))
        elif t == "HATCH":
            best = []
            for pth in e.get("boundaryPaths") or []:
                try:
                    if pth.get("vertices"): pts = [(v["x"], v["y"]) for v in pth["vertices"]]
                    else:
                        pts = []
                        for ed in pth.get("edges", []):
                            if "start" in ed and "end" in ed: pts.append((ed["start"]["x"], ed["start"]["y"]))
                            elif "center" in ed:
                                c = ed["center"]; r = ed["radius"]; a0, a1 = ed["startAngle"], ed["endAngle"]
                                if not ed.get("isCCW", True): a0, a1 = a1, a0
                                if a1 < a0: a1 += 2 * math.pi
                                pts += [(c["x"] + r * math.cos(a0 + (a1 - a0) * s / 8), c["y"] + r * math.sin(a0 + (a1 - a0) * s / 8)) for s in range(8)]
                    if len(pts) >= 3 and (not best or area_poly(pts) > area_poly(best)): best = pts
                except Exception: pass
            angs = [float(d_.get("angle", 0)) for d_ in e.get("definitionLines") or []] or [float(e.get("patternAngle", 0) or 0)]
            if angs and max(abs(x) for x in angs) <= 6.4: angs = [math.degrees(x) for x in angs]      # DWG guarda radianos
            if len(best) >= 3: out.append(dict(type="H", layer=ly, color=co, pts=best, closed=True, diag=_hatch_dir(angs), padrao=e.get("patternName", ""), xd=xd_))
    return out

def comprimento(e): return sum(_dist(e["pts"][i + 1], e["pts"][i]) for i in range(len(e["pts"]) - 1)) + (_dist(e["pts"][0], e["pts"][-1]) if e["closed"] else 0)
LY = lambda e: str(e["layer"]).upper()
EXTENSO = {"N": "Norte", "NE": "Nordeste", "E": "Este", "SE": "Sudeste", "S": "Sul", "SO": "Sudoeste", "O": "Oeste", "NO": "Noroeste"}
OPC = ["Terr", "Cob", "Var", "Int", "Pav"]
def num_cod(c): m = re.search(r"(\d+)$", c); return int(m.group(1)) if m else 0
cen = lambda e: (sum(p[0] for p in e["pts"]) / len(e["pts"]), sum(p[1] for p in e["pts"]) / len(e["pts"]))

NP = [0]
LET = {"T": "Terr", "C": "Cob", "V": "Var", "I": "Int", "P": "Pav"}
def perg_let(chave, texto, dflt):
    while True:
        s = str(perg(chave, texto, dflt)).strip().upper()[:1]
        if s in LET: return s
        print("   use T, C, V, I ou P"); RESP.pop(chave, None)

def topo_por_E1(ents, areas_pl):
    """Reconhece a parede do envidracado E1 e pergunta a sua orientacao; deduz a orientacao do topo do desenho."""
    from shapely.ops import nearest_points
    U = unary_union([Polygon(e["pts"]).buffer(0) for e in areas_pl])
    c = [t for t in ents if t["type"] == "T" and LY(t) == "TT-ENV" and re.match(r"^E1(\s|$)", t["text"])]
    if c:
        pnt = Point(*c[0]["pos"]); q = nearest_points(U.boundary, pnt)[0]; nx, ny = pnt.x - q.x, pnt.y - q.y
        if math.hypot(nx, ny) > 0.05:
            k = int(round((90 - math.degrees(math.atan2(ny, nx))) / 45.0)) % 8
            o = perg("ori_E1", f"Orientacao da parede onde esta o envidracado E1 (desenho, perto de x={pnt.x:.1f} y={pnt.y:.1f}) (N, NE, E, SE, S, SO, O, NO)", "N", "o")
            t0 = RING[(RING.index(o) - k) % 8]; RESP["topo"] = t0; return t0
    return perg("topo", "Nao encontrei o envidracado E1. Orientacao da parede do TOPO do desenho (N, NE, E, SE, S, SO, O, NO)", "N", "o")


# ---- Tabela 48: fator solar do vao envidracado com dispositivo de protecao (g_tot,vc). Ordem: simples C/M/E, duplo C/M/E
G_VIDRO_SEM = {"S": 0.85, "D": 0.75}
G_EXT = [("Estore veneziano de laminas de madeira", (.11, .11, .11, .08, .08, .08)), ("Estore veneziano de laminas metalicas", (.14, .14, .14, .09, .09, .09)),
    ("Lona muito transparente", (.21, .23, .25, .16, .18, .20)), ("Lona opaca", (.07, .09, .12, .04, .06, .08)), ("Lona pouco transparente", (.14, .17, .19, .10, .12, .14)),
    ("Persiana de reguas de madeira", (.05, .08, .10, .04, .05, .07)), ("Persiana de reguas metalicas ou plasticas", (.07, .10, .13, .04, .07, .09)),
    ("Portada de laminas fixas", (.14, .14, .14, .09, .09, .09)), ("Portada de laminas reguilaveis".replace("reguilaveis", "regulaveis"), (.07, .10, .13, .04, .07, .09)), ("Portada opaca", (.04, .07, .09, .03, .05, .06))]
G_INT = [("Cortina ligeiramente transparente", (.36, .46, .56, .38, .47, .56)), ("Cortina muito transparente", (.70, None, None, .63, None, None)), ("Cortina opaca", (.33, .44, .54, .37, .46, .55)),
    ("Cortina transparente", (.38, .48, .58, .39, .48, .58)), ("Estore de laminas", (.45, .56, .65, .47, .59, .69)), ("Persiana", (.35, .45, .57, .40, .55, .65)),
    ("Portada de laminas fixas", (.45, .56, .65, .47, .59, .69)), ("Portada de laminas regulaveis", (.35, .45, .57, .40, .55, .65)), ("Portada opaca", (.30, .40, .50, .35, .46, .58)),
    ("Protecao entre dois vidros: estore veneziano, laminas delgadas", (None, None, None, .28, .34, .40))]
DEMO = [False]
import random as _random
_RND = _random.Random(20261231)

def perg_g():
    """Pergunta (uma vez, para o conjunto dos envidracados) o dispositivo de sombreamento, cor e vidro e devolve g (tabela 48)."""
    if DEMO[0]: return round(_RND.uniform(0, 1), 2)
    tp = str(perg("g_dispositivo", "Dispositivo de sombreamento dos envidracados: E=exterior, I=interior, N=nenhum", "E", "s", ["E", "I", "N", "e", "i", "n"])).upper()
    vi = str(perg("g_vidro", "Vidro: S=simples ou D=duplo", "D", "s", ["S", "D", "s", "d"])).upper()
    if tp == "N": return G_VIDRO_SEM[vi]
    lista = G_EXT if tp == "E" else G_INT
    print("\n  Dispositivos " + ("exteriores" if tp == "E" else "interiores") + ":")
    for i, (nm, _) in enumerate(lista, 1): print(f"   {i:2d} - {nm}")
    for tent in range(1, 6):
        suf = "" if tent == 1 else f"_{tent}"
        n = perg("g_disp_num" + suf, "Numero do dispositivo", 1, "i", list(range(1, len(lista) + 1)))
        cor = str(perg("g_cor" + suf, "Cor: C=clara, M=media, E=escura", "M", "s", ["C", "M", "E", "c", "m", "e"])).upper()
        v = lista[n - 1][1][("CME".index(cor)) + (0 if vi == "S" else 3)]
        if v is not None: return v
        print("   essa combinacao nao existe na tabela; escolha outra")
    raise SystemExit("Combinacao invalida para o g.")

def analisa(fich, idx, topo0):
    from shapely.ops import nearest_points
    ents = ler_desenho(fich)
    areas_pl = [e for e in ents if e["type"] == "P" and LY(e) == "TT-AREAS" and e["closed"] and len(e["pts"]) >= 3]
    if not areas_pl: raise SystemExit("Nao encontrei espacos (polilinhas fechadas no layer TT-Areas).")
    bbs = sorted([(min(p[0] for p in e["pts"]), min(p[1] for p in e["pts"]), max(p[0] for p in e["pts"]), max(p[1] for p in e["pts"])) for e in areas_pl])
    pisos = []
    for b_ in bbs:
        if pisos and b_[0] - pisos[-1]["b"][2] <= 8.0: pisos[-1]["b"] = (min(pisos[-1]["b"][0], b_[0]), min(pisos[-1]["b"][1], b_[1]), max(pisos[-1]["b"][2], b_[2]), max(pisos[-1]["b"][3], b_[3]))
        else: pisos.append(dict(b=b_))
    if topo0 is None: topo0 = topo_por_E1(ents, areas_pl)
    def piso_de(x, y):
        for pf in pisos:
            if pf["b"][0] - 4 <= x <= pf["b"][2] + 4 and pf["b"][1] - 4 <= y <= pf["b"][3] + 4: return pf
        # fora de todas as caixas (ex.: varandas, tramas afastadas): piso mais proximo
        return min(pisos, key=lambda pf: math.hypot(max(pf["b"][0] - x, 0, x - pf["b"][2]), max(pf["b"][1] - y, 0, y - pf["b"][3])))
    for pf in pisos:
        NP[0] += 1; i = NP[0]
        pf["i"] = i; pf["nome"] = f"PISO {perg(f'p{i}_nome', f'Piso {i} do desenho - nome/numero do piso', i - 1)}"; pf["topo"] = topo0
        pf["pd"] = perg(f"p{i}_pd", f"{pf['nome']} - pe-direito habitual (m) (cada espaco pode alterar)", 2.7, "f")
    # ---------------------------------------------------------------- 1.o passo: espacos
    for pf in pisos:
        pf["esp"] = []; pf["segs"] = []; pf["ext"] = []; pf["enu"] = []
        ae = [e for e in areas_pl if piso_de(*cen(e)) is pf]
        ae.sort(key=lambda e: (-round(Polygon(e["pts"]).centroid.y / 3.0), Polygon(e["pts"]).centroid.x))
        for j, e in enumerate(ae, 1):
            pg = Polygon(e["pts"]).buffer(0)
            tx = [t for t in ents if t["type"] == "T" and not re.match(r"^[\d.,]+$", t["text"]) and (LY(t) in ("0", "TT-AREAS") or t["xd"].get("ESP") == "nome") and pg.contains(Point(*t["pos"]))]
            tx.sort(key=lambda t: t["xd"].get("ESP") != "nome")
            nm = perg(f"e{pf['i']}_{j}_nome", f"{pf['nome']} - espaco {j} ({pg.area:.2f} m2) - nome", tx[0]["text"] if tx else f"ESPACO {j}")
            pdv = perg(f"e{pf['i']}_{j}_pd", f"{pf['nome']} - {nm} - pe-direito (m)", pf["pd"], "f")
            pf["esp"].append(dict(nome=nm, poly=pg, area=pg.area, pd=pdv))
        pf["union"] = unary_union([s["poly"] for s in pf["esp"]])
        print(f"  {pf['nome']}: {len(pf['esp'])} espacos, topo = {pf['topo']}")
    def esp_de(pf, p, perto=True):
        c = min(pf["esp"], key=lambda s: s["poly"].distance(Point(*p)), default=None); return c
    def ori_seg(pf, p, q):
        Lg = _dist(p, q) or 1.0; n = (-(q[1] - p[1]) / Lg, (q[0] - p[0]) / Lg); mx, my = (p[0] + q[0]) / 2, (p[1] + q[1]) / 2
        d1 = pf["union"].distance(Point(mx + n[0] * 0.8, my + n[1] * 0.8)); d2 = pf["union"].distance(Point(mx - n[0] * 0.8, my - n[1] * 0.8))
        if d2 > d1: n = (-n[0], -n[1])
        return ori_de(n[0], n[1], pf["topo"])
    # ---------------------------------------------------------------- elementos por layer / cor
    def classif(e):
        ly = LY(e); co = e["color"]
        if ly == "TT-AREAS" or ly.startswith("TT-ENV") or "SOMB" in ly: return None
        m = re.match(r"TT-(EXT|ENU|ESR)-(\w+)", ly)
        suf_ = m.group(2) if m else ""
        t_ly = "COB" if suf_.startswith("COB") else "PV" if (suf_.startswith("PV") or suf_.startswith("PAV")) else "P" if suf_ in ("P", "PAR", "PAREDE") else None
        if m and t_ly: g, t = m.group(1), t_ly
        else:
            if m and e["type"] == "P": return None      # polilinha em layer TT-xxx-? desconhecido: nao e' parede
            if not (ly.startswith("TT-") or e["type"] == "H"): return None
            g = {1: "EXT", 5: "ENU", 2: "ENU", 4: "ESR"}.get(co)
            if g is None: return None
            t = None
        if e["type"] == "H":
            if t not in ("PV", "COB"): t = "COB" if e.get("diag") else "PV"
        elif t is None: t = "P"
        return g, t
    solo_len = collections.defaultdict(float); polys = collections.defaultdict(list); vistos = set(); enu_els = collections.defaultdict(list)
    def add_ext(pf, e):
        for i in range(len(e["pts"]) - 1 + (1 if e["closed"] else 0)):
            a, b = e["pts"][i], e["pts"][(i + 1) % len(e["pts"])]; pf["ext"].append((a, b, ori_seg(pf, a, b), None)); pf["segs"].append((a, b))
    resumo = collections.Counter(); ext_e = collections.defaultdict(list)
    for e in ents:
        if e["type"] == "T": continue
        c = classif(e)
        if c is None: continue
        g, t = c; pf = piso_de(*cen(e))
        if pf is None: continue
        if t == "P" and e["type"] in ("P", "L"):
            resumo[(g, "parede")] += 1
            if g == "EXT": ext_e[pf["i"]].append(e)
            elif g == "ENU": enu_els[pf["i"]].append(e)
            elif g == "ESR" and e["color"] == 4: solo_len[pf["nome"]] += comprimento(e)
        elif t in ("PV", "COB") and e["type"] in ("P", "H") and e["closed"] and len(e["pts"]) >= 3:
            pg = Polygon(e["pts"]).buffer(0); k = (g, t, round(pg.area, 1), round(pg.centroid.x, 1), round(pg.centroid.y, 1))
            if k in vistos: continue          # polilinha e hatch do mesmo contorno contam uma vez
            vistos.add(k); lst = polys[(g, t, pf["nome"])]; dup = None
            for j_, (q, e2) in enumerate(lst):
                if pg.intersection(q).area > 0.8 * min(pg.area, q.area): dup = j_; break
            if dup is not None:      # contorno (polilinha fina) em volta da trama: conta uma so vez, prevalece a trama
                if e["type"] == "H" and lst[dup][1]["type"] != "H": lst[dup] = (pg, e)
                continue
            lst.append((pg, e)); resumo[(g, "pavimento" if t == "PV" else "cobertura")] += 1
            if g == "ENU": enu_els[pf["i"]].append(e)
    for pf in pisos:        # paredes exteriores: se ha LINHAS contam so as linhas (as polilinhas finas em volta de tramas nao sao paredes)
        es = ext_e.get(pf["i"], []); ls = [e for e in es if e["type"] == "L"]
        for e in (ls or es): add_ext(pf, e)
    for pf in pisos:
        if not pf["ext"]:
            print(f"  AVISO: {pf['nome']}: nao encontrei linhas no layer TT-Ext-P; uso as linhas/polilinhas de cor vermelha de qualquer layer.")
            cand = [e for e in ents if e["type"] in ("P", "L") and e["color"] == 1 and LY(e) != "TT-AREAS" and not re.search(r"PV|COB|PAV", LY(e)) and piso_de(*cen(e)) is pf and not (e["type"] == "P" and e["closed"])]
            for e in ([c for c in cand if c["type"] == "L"] or cand): add_ext(pf, e)
    print("  Reconhecido: " + "; ".join(f"{g} {t}: {n}" for (g, t), n in sorted(resumo.items())) + f"; paredes exteriores (troços de linha): {sum(len(pf['ext']) for pf in pisos)}")
    # ---------------------------------------------------------------- ENU: espacos adjacentes a linhas/tramas azuis ou amarelas
    alto = set(); enu_nomes = []
    for pf in pisos:
        pf["enu_comp"] = []
        es = enu_els.get(pf["i"], [])
        if es:
            area_el = lambda e: e["type"] == "H" or bool(re.search(r"-(PV|COB)$", LY(e)))
            gm = [(Polygon(e["pts"]).buffer(0) if area_el(e) else LineString(e["pts"])) for e in es]
            U = unary_union([g_.buffer(0.3) for g_ in gm])
            for k, comp in enumerate(U.geoms if U.geom_type == "MultiPolygon" else [U], 1):
                mem = [(e, g_) for e, g_ in zip(es, gm) if comp.contains(g_.representative_point())]
                if not mem: continue
                nm0 = next((e["xd"]["ENU"] for e, _ in mem if e["xd"].get("ENU")), ""); tx_ok = bool(nm0)
                if not nm0:
                    tx = [t for t in ents if t["type"] == "T" and not re.match(r"^[\d.,]+$", t["text"]) and not re.match(r"^[EP][A-Z]*\d+", t["text"]) and LY(t) in ("0", "TT-AREAS") and comp.convex_hull.buffer(0.5).contains(Point(*t["pos"])) and not pf["union"].contains(Point(*t["pos"]))]
                    tx_ok = bool(tx); nm0 = tx[0]["text"] if tx else f"ENU{k}"
                lw = sum(g_.length for e, g_ in mem if not area_el(e)); ap = sum(g_.area for e, g_ in mem if area_el(e) and (e["type"] != "H" or not e.get("diag")) and not LY(e).endswith("COB")); ac = sum(g_.area for e, g_ in mem if area_el(e) and (LY(e).endswith("COB") or (e["type"] == "H" and e.get("diag"))))
                cont = ", ".join(x for x in (f"paredes ({lw:.1f} m de linha)".replace(".", ",") if lw else "", f"pavimento - trama quadrada ({ap:.1f} m2)".replace(".", ",") if ap else "", f"cobertura - trama a 45 graus ({ac:.1f} m2)".replace(".", ",") if ac else "") if x)
                nm = perg(f"enu_{pf['i']}_{k}_nome", f"{pf['nome']} - ENU reconhecido {k}: centro x={comp.centroid.x:.1f} y={comp.centroid.y:.1f}; em contacto com {cont}; nome no desenho: {nm0 if tx_ok else 'nenhum'} - designacao", nm0).upper()
                hi = any(e["color"] == 2 for e, _ in mem)
                if hi: alto.add(nm)
                pf["enu_comp"].append(dict(nome=nm, comp=comp, alto=hi)); enu_nomes.append(nm)
                for e, g_ in mem:
                    if area_el(e): continue
                    for i in range(len(e["pts"]) - 1 + (1 if e["closed"] else 0)):
                        a, b = e["pts"][i], e["pts"][(i + 1) % len(e["pts"])]; pf["enu"].append((a, b, ori_seg(pf, a, b), nm))
    extra = []
    for pos_ in ("abaixo", "acima"):
        if str(perg(f"enu_{pos_}_{idx}", f"Ha ENU's {pos_} deste piso (nao desenhados)? S/N", "N")).strip().upper().startswith("S"):
            s_ = str(perg(f"enu_{pos_}_{idx}_nomes", f"Nomes dos ENU's {pos_} (separados por virgulas)", "ENU"))
            for n_ in [x.strip().upper() for x in s_.split(",") if x.strip()]:
                if str(perg(f"enu_{pos_}_{n_}_alto", f"{n_} ({pos_}): ENU > 0,7 (amarelo)? S/N", "N")).upper().startswith("S"): alto.add(n_)
                extra.append((n_, pos_))
    def enu_proximo(pf, p, tol=2.5):
        c = [(x["comp"].distance(Point(*p)), x["nome"]) for x in pf["enu_comp"]]
        c = [t for t in c if t[0] <= tol]; return min(c)[1] if c else None
    # ---------------------------------------------------------------- pavimentos / coberturas: areas
    areas = collections.defaultdict(float); lista_pc = collections.defaultdict(list)
    for (fam_ly, tipo, pn), pl in polys.items():
        pf = next(p_ for p_ in pisos if p_["nome"] == pn)
        for pg, e in pl:
            if fam_ly == "EXT": suf = "EXT"
            elif fam_ly == "ENU":
                near = min(pf["enu_comp"], key=lambda x: x["comp"].distance(pg.representative_point()), default=None)
                suf = "ENU-" + (e["xd"].get("ENU") or (near["nome"] if near else "ENU"))
            else: suf = "SOLO" if e["color"] == 4 else "ESR"
            if suf.startswith("ENU-") and e["color"] == 2: alto.add(suf[4:])
            lista_pc[("Pav" if tipo == "PV" else "Cob", suf, pn)].append(pg)
    pav_ext = [(pf, p_.area, p_.representative_point().x, p_.representative_point().y) for (fam_, suf_, pn_), pl_ in lista_pc.items() if fam_ == "Pav" and suf_ == "EXT" for pf in pisos if pf["nome"] == pn_ for p_ in pl_]
    for k, pl in lista_pc.items():
        pl.sort(key=lambda p: -p.area); tot = 0.0
        for i, p in enumerate(pl): tot += -p.area if any(q.buffer(0.01).contains(p) for q in pl[:i]) else p.area
        areas[k] = tot
    # ---------------------------------------------------------------- envidracados e portas (layer TT-Env)
    wins, doors = [], []
    CD = re.compile(r"^([EP][A-Z]*\d+)\s+(\d+(?:[.,]\d+)?)\s*[xX]\s*(\d+(?:[.,]\d+)?)$"); C_ = re.compile(r"^([EP][A-Z]*\d+)$"); D_ = re.compile(r"^(\d+(?:[.,]\d+)?)\s*[xX]\s*(\d+(?:[.,]\d+)?)$")
    f_ = lambda s: float(s.replace(",", "."))
    for pf in pisos:
        T = [e for e in ents if e["type"] == "T" and LY(e) == "TT-ENV" and piso_de(*e["pos"]) is pf]
        dims = [e for e in T if D_.match(e["text"])]; usados = set(); its = []
        for c in T:
            m = CD.match(c["text"]); m1 = C_.match(c["text"])
            if m: its.append(dict(cod=m.group(1), w=f_(m.group(2)) / 100, h=f_(m.group(3)) / 100, pos=c["pos"], xd=c["xd"]))
            elif m1:
                d = min([d for d in dims if id(d) not in usados], key=lambda d: _dist(d["pos"], c["pos"]), default=None)
                if d is None or _dist(d["pos"], c["pos"]) > 1.0: continue
                usados.add(id(d)); mm = D_.match(d["text"]); its.append(dict(cod=m1.group(1), w=f_(mm.group(1)) / 100, h=f_(mm.group(2)) / 100, pos=c["pos"], xd=c["xd"]))
        portas_ = [i for i in its if i["cod"][0] == "P"]
        for it in its:
            if it["cod"][0] != "P": continue
        for it in [i for i in its if i["cod"][0] == "P"]:
            x_ = it["xd"]; pt = tuple(float(v) for v in x_["PT"].split(",")) if x_.get("PT") else it["pos"]
            if x_.get("ORI"): ori = norm_ori(x_["ORI"]) or "N"
            else:
                ori = ori_proximo(pf, pt)
                if ori is None:
                    pnt = Point(*pt); q = nearest_points(pf["union"].boundary, pnt)[0]; ori = ori_de(pnt.x - q.x, pnt.y - q.y, pf["topo"])
            enu = None
            d_ = x_.get("DEST")
            if d_ and d_.startswith("ENU:"): enu = d_[4:]
            elif not d_ and it["cod"].startswith("PENU"): enu = enu_proximo(pf, pt) or "ENU"
            elif not d_:
                de = min([_dist_seg(pt, s) for s in pf["segs"]] or [9e9]); dn = min([_dist_seg(pt, (a, b)) for a, b, _, _ in pf["enu"]] or [9e9])
                if dn < 0.8 and dn < de: enu = enu_proximo(pf, pt, 1.0)
            room = esp_de(pf, pt)
            it.update(piso=pf, ori=ori, pt=pt, enu=enu, room=x_.get("ROOM") or (room["nome"] if room else "?"), glz=[])
            doors.append(it)
        for it in [i for i in its if i["cod"][0] == "E"]:
            x_ = it["xd"]; pt = tuple(float(v) for v in x_["PT"].split(",")) if x_.get("PT") else it["pos"]
            pr = min(doors, key=lambda d: _dist(d["pos"], it["pos"]) if d["piso"] is pf else 9e9, default=None)
            em_porta = pr["cod"] if pr is not None and pr["piso"] is pf and abs(pr["pos"][0] - it["pos"][0]) <= 0.15 and 0.2 <= pr["pos"][1] - it["pos"][1] <= 0.75 and not x_.get("TIPO") else None
            if x_.get("ORI"): ori = norm_ori(x_["ORI"]) or "N"
            else:
                ori = ori_proximo(pf, pt)
                if ori is None:
                    pnt = Point(*pt); q = nearest_points(pf["union"].boundary, pnt)[0]; ori = ori_de(pnt.x - q.x, pnt.y - q.y, pf["topo"])
            enu = None; d_ = x_.get("DEST")
            if d_ and d_.startswith("ENU:"): enu = d_[4:]
            elif not d_ and it["cod"].startswith("EENU"): enu = enu_proximo(pf, pt) or "ENU"
            elif not d_:
                de = min([_dist_seg(pt, s) for s in pf["segs"]] or [9e9]); dn = min([_dist_seg(pt, (a, b)) for a, b, _, _ in pf["enu"]] or [9e9])
                if dn < 0.8 and dn < de: enu = enu_proximo(pf, pt, 1.0)
            room = esp_de(pf, pt)
            w = dict(cod=it["cod"], ori=ori, piso=pf, w=it["w"], h=it["h"], area=it["w"] * it["h"], room=x_.get("ROOM") or (room["nome"] if room else "?"), pt=pt, enu=enu, em_porta=em_porta)
            wins.append(w)
            if em_porta: pr["glz"].append(w); w["enu"] = pr["enu"]; w["ori"] = pr["ori"]; w["pt"] = pr["pt"]
    for d in doors: d["bruta"] = d["w"] * d["h"]; d["liq"] = max(0.0, d["bruta"] - sum(g["area"] for g in d["glz"]))
    wins.sort(key=lambda w: (w["cod"][0], num_cod(w["cod"]))); doors.sort(key=lambda d: num_cod(d["cod"]))
    print(f"\n  {len(wins)} envidracados e {len(doors)} portas lidos.")
    # ---------------------------------------------------------------- paredes exteriores: troços clockwise
    def atrib(it, runs, tol=0.9):
        c = [(abs(it["pt"][0] * r["n"][0] + it["pt"][1] * r["n"][1] - r["off"]), i) for i, r in enumerate(runs) if (r.get("ori") == it["ori"] or r.get("key")) and r["t0"] - 0.3 <= it["pt"][0] * r["u"][0] + it["pt"][1] * r["u"][1] <= r["t1"] + 0.3]
        c = [x for x in c if x[0] <= tol]
        return min(c)[1] if c else None
    for pf in pisos:
        runs = runs_de(pf["ext"]); cx, cy = pf["union"].centroid.x, pf["union"].centroid.y
        for r_ in runs:
            tm = (r_["t0"] + r_["t1"]) / 2; r_["mid"] = (r_["u"][0] * tm + r_["n"][0] * r_["off"], r_["u"][1] * tm + r_["n"][1] * r_["off"])
            r_["ang"] = math.degrees(math.atan2(r_["mid"][0] - cx, r_["mid"][1] - cy)) % 360
        pf["runs"] = sorted(runs, key=lambda r_: (r_["ang"] + 45) % 360)
        for k, r_ in enumerate(pf["runs"], 1):
            e_ = esp_de(pf, r_["mid"]); r_["pd"] = e_["pd"] if e_ else pf["pd"]; r_["gross"] = r_["L"] * r_["pd"]
            r_["aber"] = sum(w["area"] for w in wins if w["piso"] is pf and w["em_porta"] is None and w["enu"] is None and atrib(w, pf["runs"]) == k - 1) + sum(d["bruta"] for d in doors if d["piso"] is pf and d["enu"] is None and atrib(d, pf["runs"]) == k - 1)
    wext = [w for w in wins if w["enu"] is None]; went = [w for w in wins if w["enu"] is not None]
    # ---------------------------------------------------------------- sombreamento
    def n_fora(pf, p, n):
        q = nearest_points(pf["union"], Point(*p))[0]
        return n if (p[0] - q.x) * n[0] + (p[1] - q.y) * n[1] >= 0 else (-n[0], -n[1])
    def n_de(pf, p):
        best = None
        for a, b in pf["segs"]:
            d = _dist_seg(p, (a, b)); L_ = _dist(a, b) or 1.0
            if best is None or d < best[0]: best = (d, (-(b[1] - a[1]) / L_, (b[0] - a[0]) / L_))
        return n_fora(pf, p, best[1]) if best else (0.0, 1.0)
    itens = []
    for pf in pisos:
        for r_ in pf["runs"]: itens.append(dict(o=r_, pf=pf, c=r_["mid"], n=n_fora(pf, r_["mid"], r_["n"]), id="W", lat={}))
    for w_ in [x for x in wext if x["em_porta"] is None] + [x for x in doors if x["enu"] is None]:
        itens.append(dict(o=w_, pf=w_["piso"], c=w_["pt"], n=n_de(w_["piso"], w_["pt"]), id=w_["cod"], lat={}))
    somb_l = [e for e in ents if e["type"] in ("L", "P") and len(e["pts"]) >= 2 and ("SOMB" in LY(e) or (e["color"] == 5 and not re.match(r"TT-(ENU|ESR|EXT|AREAS|ENV)", LY(e)) and len(e["pts"]) == 2))]
    for e in somb_l:
        a, b = e["pts"][0], e["pts"][-1]; pf = piso_de(*a); eid = e["xd"].get("ID")
        cand = [it for it in itens if it["pf"] is pf]
        if eid: cand = [it for it in cand if it["id"] == eid] or cand
        best = None
        for it in cand:
            for p0, p1 in ((a, b), (b, a)):
                d = _dist(p0, it["c"])
                if d <= 1.0 and (best is None or d < best[0]): best = (d, it, p0, p1)
        if best is None: continue
        _, it, st, far = best; n = it["n"]; u = (-n[1], n[0]); v = (far[0] - st[0], far[1] - st[1]); vu = v[0] * u[0] + v[1] * u[1]
        ang = min(90.0, math.degrees(math.atan2(abs(v[0] * n[0] + v[1] * n[1]), abs(vu))))
        if abs(vu) > 1e-6: lado = "esq" if vu > 0 else "dir"        # visto do interior para o exterior
        else: lado = "esq" if e["xd"].get("SIDE") == "R" else "dir"
        it["lat"][lado] = max(it["lat"].get(lado, 0.0), ang)
    lat_de = {id(it["o"]): it["lat"] for it in itens}
    def hor(L_, ref): return 90.0 if ref <= 1e-6 else round(min(90.0, math.degrees(math.atan(L_ / ref))), 1)
    def pala(chave, txt):
        return 0.0 if DEMO[0] else float(perg(chave, txt + " - comprimento da pala L (m) (0 = sem pala)", 0, "f"))
    def rnd90(): return round(_RND.uniform(0, 90), 1)
    for pf in pisos:
        for k, r_ in enumerate(pf["runs"], 1):
            lt = lat_de.get(id(r_), {})
            h_ = rnd90() if DEMO[0] else hor(pala(f"pala_p{pf['i']}_{k}", f"{pf['nome']} - parede exterior {k} ({EXTENSO[r_['ori']]})"), r_["pd"] / 2)
            r_["somb"] = (h_, rnd90() if DEMO[0] else round(lt.get("esq", 0.0), 1), rnd90() if DEMO[0] else round(lt.get("dir", 0.0), 1))
    def pd_de(pf, pt):
        e_ = esp_de(pf, pt); return e_["pd"] if e_ else pf["pd"]
    for w_ in sorted([x for x in wext], key=lambda x: (x["piso"]["i"], x["cod"][0], num_cod(x["cod"]))):
        pf = w_["piso"]; lt = lat_de.get(id(w_), {})
        if w_["em_porta"] is not None:
            pr = next((d_ for d_ in doors if d_["cod"] == w_["em_porta"] and d_["piso"] is pf), None); lt = lat_de.get(id(pr), {}) if pr else {}
        ref = (pd_de(pf, w_["pt"]) - w_["h"]) + w_["h"] / 2
        h_ = rnd90() if DEMO[0] else hor(pala(f"pala_e{pf['i']}_{w_['cod']}", f"{pf['nome']} - envidracado {w_['cod']} ({w_['room']})"), ref)
        w_["somb"] = (h_, rnd90() if DEMO[0] else round(lt.get("esq", 0.0), 1), rnd90() if DEMO[0] else round(lt.get("dir", 0.0), 1))
    for d_ in [x for x in doors if x["enu"] is None]:
        pf = d_["piso"]; lt = lat_de.get(id(d_), {})
        ref = (pd_de(pf, d_["pt"]) - d_["h"]) + d_["h"] / 2
        h_ = rnd90() if DEMO[0] else hor(pala(f"pala_d{pf['i']}_{d_['cod']}", f"{pf['nome']} - porta {d_['cod']} ({EXTENSO[d_['ori']]})"), ref)
        d_["somb"] = (h_, rnd90() if DEMO[0] else round(lt.get("esq", 0.0), 1), rnd90() if DEMO[0] else round(lt.get("dir", 0.0), 1))
    # ---------------------------------------------------------------- terreno
    solo_pisos = sorted({k[2] for k in areas if k[0] == "Pav" and k[1] == "SOLO"}); terreo = {}
    for nome in solo_pisos:
        terreo[nome] = str(perg(f"solo_{nome.split()[-1]}", f"{nome} - pavimento (trama ciano) em contacto com o terreno e: T=terreo ou E=enterrado", "T")).upper().startswith("T") if solo_len.get(nome, 0) > 0 else True
    h_ent = 0.0
    if any(v > 0 for v in solo_len.values()): h_ent = perg("h_enterrada", "Altura da parede enterrada (linhas ciano 0.5) (m)", 2.0, "f")
    # ---------------------------------------------------------------- PTL exteriores
    nao_est = str(perg(f"sem_estore_{idx}", "Quais os envidracados exteriores SEM caixa de estore? Codigos separados por virgulas (Enter = nenhum)", "nenhum")).upper()
    sem = set(re.findall(r"E[A-Z]*\d+", nao_est))
    cxe = sum(w["w"] + 0.30 for w in wext if w["cod"] not in sem); caix = sum(2 * (w["w"] + w["h"]) for w in wext)
    def dois_pv(segs, pd_):
        pts = collections.defaultdict(list)
        for a, b in segs:
            Lg = _dist(a, b)
            if Lg < 1e-6: continue
            pts[(round(a[0] / 0.05), round(a[1] / 0.05))].append(((b[0] - a[0]) / Lg, (b[1] - a[1]) / Lg)); pts[(round(b[0] / 0.05), round(b[1] / 0.05))].append(((a[0] - b[0]) / Lg, (a[1] - b[1]) / Lg))
        return sum(1 for k, v in pts.items() if len(v) >= 2 and any(abs(v[i][0] * v[j][1] - v[i][1] * v[j][0]) > 0.3 for i in range(len(v)) for j in range(i + 1, len(v))))
    tot_2pv = sum(dois_pv(pf["segs"], pf["pd"]) * pf["pd"] for pf in pisos)
    soma_ext = {"abaixo": collections.Counter(), "acima": collections.Counter()}
    for pf in pisos:
        for k, r_ in enumerate(pf["runs"], 1):
            for pos_, dflt in (("abaixo", "T"), ("acima", "I")):
                o = perg_let(f"ptl_{pf['i']}_{k}_{pos_}", f"{pf['nome']} - parede exterior {k} ({EXTENSO[r_['ori']]}, {str(round(r_['L'], 2)).replace('.', ',')} m) - o que esta {pos_}? T=Terr C=Cob V=Var I=Int P=Pav", dflt)
                soma_ext[pos_][LET[o]] += r_["L"]
    # ---------------------------------------------------------------- ENU
    enus = sorted(set(enu_nomes) | {n for n, _ in extra})
    rows_w = []; runs_enu = []
    for pf in pisos:
        rs = runs_de(pf["enu"])
        for i, r_ in enumerate(rs):
            e_ = esp_de(pf, ((r_["u"][0] * (r_["t0"] + r_["t1"]) / 2 + r_["n"][0] * r_["off"]), (r_["u"][1] * (r_["t0"] + r_["t1"]) / 2 + r_["n"][1] * r_["off"])))
            pd_ = e_["pd"] if e_ else pf["pd"]
            sel_ = lambda it: it["piso"] is pf and it["enu"] == r_["key"] and atrib(dict(it, ori=None), [dict(x, ori=None) for x in rs], 0.6) == i
            aber = sum(w["area"] for w in went if w["em_porta"] is None and sel_(w)) + sum(d["bruta"] for d in doors if sel_(d))
            rows_w.append([r_["key"], r_["L"] * pd_, aber]); runs_enu.append((pf, r_))
    nm_enu = lambda n: f"{n} (ENU>0,7)" if n in alto else n
    ptl_enu = {"abaixo": collections.Counter(), "acima": collections.Counter()}; cxe_e = caix_e = 0.0; pv2_e = 0.0
    went_alto = [w for w in went if w["enu"] in alto]
    if went_alto:
        nao_e = str(perg(f"sem_estore_enu_{idx}", "Quais os envidracados ENU>0,7 SEM caixa de estore? Codigos (Enter = nenhum)", "nenhum")).upper(); sem_e = set(re.findall(r"E[A-Z]*\d+", nao_e))
        cxe_e = sum(w["w"] + 0.30 for w in went_alto if w["cod"] not in sem_e); caix_e = sum(2 * (w["w"] + w["h"]) for w in went_alto)
    for j, (pf, r_) in enumerate(runs_enu, 1):
        if r_["key"] not in alto: continue
        for pos_, dflt in (("abaixo", "T"), ("acima", "I")):
            o = perg_let(f"ptle_{idx}_{j}_{pos_}", f"ENU {r_['key']} - troco de parede {j} ({str(round(r_['L'], 2)).replace('.', ',')} m) - o que esta {pos_}? T=Terr C=Cob V=Var I=Int P=Pav", dflt)
            ptl_enu[pos_][LET[o]] += r_["L"]
    for pf in pisos:
        segs = [(a, b) for a, b, _, n_ in pf["enu"] if n_ in alto]
        pv2_e += dois_pv(segs, pf["pd"]) * pf["pd"]
    return dict(pav_ext=pav_ext, pisos=pisos, wins=wins, wext=wext, went=went, doors=doors, areas=areas, solo_len=dict(solo_len), terreo=terreo, h_ent=h_ent, caix=caix, cxe=cxe, tot_2pv=tot_2pv,
                soma_ext=soma_ext, rows_w=rows_w, alto=alto, enu_nomes=enu_nomes, extra=extra, ptl_enu=ptl_enu, cxe_e=cxe_e, caix_e=caix_e, pv2_e=pv2_e, topo=topo0)

def fv(v): return f"{v:.2f}".replace(".", ",")

def medicoes():
    import xlwt
    print("\n=== MEDICOES (a partir do DWG/DXF com layers TT-*) ===\n")
    Rs = []; idx = 0; topo = None
    while True:
        fich = perg(f"dwg{idx}", f"Ficheiro DWG (ou DXF) do piso {idx} (arraste-o para aqui)")
        R = analisa(fich, idx, topo); topo = R["topo"]; Rs.append(R)
        if not str(perg(f"mais_pisos_{idx}", "Ha mais pisos? S/N", "N")).strip().upper().startswith("S"): break
        idx += 1
    multi = len(Rs) > 1
    pisos = [pf for R in Rs for pf in R["pisos"]]
    wins = [w for R in Rs for w in R["wins"]]; doors = [d for R in Rs for d in R["doors"]]
    wext = [w for R in Rs for w in R["wext"]]; went = [w for R in Rs for w in R["went"]]
    alto = set().union(*[R["alto"] for R in Rs])
    areas = collections.defaultdict(float); solo_len = collections.defaultdict(float); terreo = {}; soma = collections.Counter(); somae = collections.Counter(); enu_w = collections.OrderedDict()
    for R in Rs:
        for k, v in R["areas"].items(): areas[k] += v
        for k, v in R["solo_len"].items(): solo_len[k] += v
        terreo.update(R["terreo"])
        for pos_ in ("abaixo", "acima"): soma.update(R["soma_ext"][pos_]); somae.update(R["ptl_enu"][pos_])
        for nm, g_, a_ in R["rows_w"]:
            r0 = enu_w.setdefault(nm, [0.0, 0.0]); r0[0] += g_; r0[1] += a_
    h_ent = max([R["h_ent"] for R in Rs] + [0.0]); tot_2pv = sum(R["tot_2pv"] for R in Rs); caix = sum(R["caix"] for R in Rs); cxe = sum(R["cxe"] for R in Rs)
    pv2_e = sum(R["pv2_e"] for R in Rs); caix_e = sum(R["caix_e"] for R in Rs); cxe_e = sum(R["cxe_e"] for R in Rs)
    pav_ext = [x for R in Rs for x in R["pav_ext"]]
    enu_nomes = sorted({n for R in Rs for n in R["enu_nomes"]}); extra = [x for R in Rs for x in R["extra"]]
    g_vidro = perg_g() if wext else ""
    enu_dat = {}
    for n_ in sorted(set(enu_nomes) | {n for n, _ in extra}):
        if DEMO[0]: enu_dat[n_] = (round(_RND.uniform(0, 1), 2), round(_RND.uniform(0, 100), 1))
        else: enu_dat[n_] = (float(perg(f"enu_{n_}_aiau", f"ENU {n_} - Ai/Au", 0, "f")), float(perg(f"enu_{n_}_vol", f"ENU {n_} - volume (m3)", 0, "f")))
    wb = xlwt.Workbook(encoding="utf-8"); ws = wb.add_sheet("Medicoes"); linha = [1]
    st_t = xlwt.easyxf("font: bold on, height 240"); st_c = xlwt.easyxf("font: bold on; pattern: pattern solid, fore_colour gray25; alignment: wrap on, vert top")
    def sec(titulo, cab, linhas):
        linha[0] += 1; ws.write(linha[0] - 1, 0, titulo, st_t); linha[0] += 1
        for j, c in enumerate(cab): ws.write(linha[0] - 1, j, c, st_c)
        for r in linhas:
            linha[0] += 1
            for j, v in enumerate(r): ws.write(linha[0] - 1, j, fv(float(v)) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)       # decimais com virgula (texto)
        linha[0] += 1
    pnum = lambda pf: pf["nome"].split()[-1]
    def nP(n, pf): return f"{n.title() if n.isupper() else n} P{pnum(pf)}"
    sec("1 - Espacos e pe-direito", ["Espaco", "Area (m2)", "Pe-direito (m)"], [[nP(s["nome"], pf), float(s["area"]), float(s["pd"])] for pf in pisos for s in pf["esp"]])
    sec("2 - Paredes exteriores (sentido dos ponteiros do relogio, a partir do topo do desenho)", ["Troco", "Orientacao", "Comprimento (m)", "Pe-direito (m)", "Area da parede (m2)", "Area a deduzir: envidracados + portas (m2)", "Sombreamento horizontal (graus)", "Sombreamento esquerda (graus)", "Sombreamento direita (graus)"],
        [[f"{k} P{pnum(pf)}", EXTENSO[r_["ori"]], r_["L"], float(r_["pd"]), r_["gross"], r_["aber"], *r_["somb"]] for pf in pisos for k, r_ in enumerate(pf["runs"], 1)])
    sec("3 - Envidracados exteriores", ["Espaco", "Orientacao", "Codigo", "Area (m2)", "Sombreamento horizontal (graus)", "Sombreamento esquerda (graus)", "Sombreamento direita (graus)", "g vidro"], [[nP(w["room"], w["piso"]), EXTENSO[w["ori"]], w["cod"] + (f" (em {w['em_porta']})" if w["em_porta"] else ""), w["area"], *w["somb"], g_vidro] for w in wext])
    cob = lambda fam, suf: sum(v for k, v in areas.items() if k[0] == fam and k[1] == suf)
    ntot = " (soma dos pisos)" if multi else ""
    sec("4 - Pavimentos exteriores (por piso)", ["Item", "Area (m2)", "Posicao"], [[f"Pavimento exterior {j} P{pnum(pf)}", a_, f"x={x_:.1f}; y={y_:.1f}".replace(".", ",")] for j, (pf, a_, x_, y_) in enumerate(pav_ext, 1)] + [["Total", cob("Pav", "EXT"), ""]])
    sec("5 - Coberturas exteriores" + ntot, ["Item", "Area (m2)"], [["Total", cob("Cob", "EXT")]])
    sec("6 - Portas exteriores", ["Orientacao", "Codigo", "Area a deduzir (m2)", "Area da porta sem envidracado (m2)", "Sombreamento horizontal (graus)", "Sombreamento esquerda (graus)", "Sombreamento direita (graus)"], [[f"{EXTENSO[d['ori']]}", d["cod"], d["bruta"], d["liq"], *d["somb"]] for d in doors if d["enu"] is None])
    sol = collections.defaultdict(float)
    for k, v in areas.items():
        if k[0] == "Pav" and k[1] == "SOLO": sol[k[2]] += v
    sec("7 - Pavimentos terreos" + ntot, ["Item", "Area (m2)"], [["Total", sum(v for p_, v in sol.items() if terreo.get(p_, True))]])
    sec("8 - Pavimentos enterrados" + ntot, ["Item", "Area (m2)"], [["Total", sum(v for p_, v in sol.items() if not terreo.get(p_, True))]])
    sl = sum(solo_len.values())
    sec("9 - Paredes enterradas" + ntot, ["Comprimento (m)", "Altura (m)", "Area (m2)"], [[sl, float(h_ent), sl * h_ent]])
    ptl = lambda dv, cx_, ce_, c: [["2PV - Duas paredes verticais em angulo saliente (m)", dv], ["Caix - Fachada com caixilharia (m)", cx_], ["CE - Zona da caixa de estores (m)", ce_],
        ["Terr - Fach. com pavimentos terreos (m)", float(c["Terr"])], ["Cob - Fachada com cobertura (m)", float(c["Cob"])], ["Var - Fachada com varanda (m)", float(c["Var"])],
        ["Int - Fachada com pavimento intermedio (m)", float(c["Int"])], ["Pav - Fach. com pavimento sobre o exterior ou ENU (m)", float(c["Pav"])]]
    sec("10 - PTL exteriores" + ntot, ["Designacao", "Valor"], ptl(tot_2pv, caix, cxe, soma))
    sec("11 - ENU's", ["ENU", "Posicao", "ENU>0,7", "Ai/Au", "Volume (m3)"], [[n, "planta", "sim" if n in alto else "nao", *enu_dat[n]] for n in enu_nomes] + [[n, p_, "sim" if n in alto else "nao", *enu_dat[n]] for n, p_ in extra])
    sec("12 - Paredes ENU" + ntot, ["Espaco ENU", "Area da parede sem deducoes (m2)", "Area a deduzir: portas + envidracados (m2)"], [[n, g_, a_] for n, (g_, a_) in enu_w.items()])
    sec("12 - Portas ENU" + ntot, ["Espaco ENU", "Codigo", "Area da porta (m2)"], [[d["enu"], f"{d['cod']} P{pnum(d['piso'])}", d["bruta"]] for d in doors if d["enu"]])
    sec("13 - Pavimentos ENU" + ntot, ["Espaco ENU", "Area (m2)"], [[k[1][4:], v] for k, v in sorted(areas.items(), key=lambda kv: kv[0][1]) if k[0] == "Pav" and k[1].startswith("ENU-")])
    sec("14 - Coberturas ENU" + ntot, ["Espaco ENU", "Area (m2)"], [[k[1][4:], v] for k, v in sorted(areas.items(), key=lambda kv: kv[0][1]) if k[0] == "Cob" and k[1].startswith("ENU-")])
    sec("15 - Envidracados ENU", ["Espaco ENU", "Espaco", "Codigo", "Area (m2)"], [[w["enu"], nP(w["room"], w["piso"]), w["cod"], w["area"]] for w in went])
    sec("16 - PTL ENU (so ENU>0,7)" + ntot, ["Designacao", "Valor"], ptl(pv2_e, caix_e, cxe_e, somae))
    ws.col(0).width = 46 * 256
    for c_ in range(1, 9): ws.col(c_).width = 22 * 256
    sal = perg("saida", "Nome do ficheiro Excel a criar", "Medicoes.xls"); sal = sal if sal.lower().endswith(".xls") else os.path.splitext(sal)[0] + ".xls"; wb.save(sal); guardar()
    print(f"\nExcel criado: {os.path.abspath(sal)}")


def ori_proximo(pf, pt, maxd=1.2):
    c = [(_dist_seg(pt, (a, b)), o) for a, b, o, _ in pf["ext"] + pf["enu"]]
    c = [t for t in c if t[0] <= maxd]
    return min(c)[1] if c else None

def _dist_seg(p, s):
    return Point(*p).distance(LineString(s))

def main():
    args = sys.argv[1:]
    global RESP_PATH
    if "--respostas" in args:
        RESP_PATH = args[args.index("--respostas") + 1]
        if os.path.exists(RESP_PATH): RESP.update(json.load(open(RESP_PATH, encoding="utf-8")))
    elif os.path.exists(RESP_PATH):
        r = input("Encontrei respostas anteriores (respostas.json). Reutiliza-las? (S/n) [S]: ").strip().lower()
        if r in ("", "s", "sim"): RESP.update(json.load(open(RESP_PATH, encoding="utf-8")))
    if "--demo" in args: DEMO[0] = True
    try: medicoes()
    except SystemExit as e: print(e)
    except Exception:
        import traceback; traceback.print_exc()
    if FROZEN and "--respostas" not in args: input("\nPrima Enter para fechar...")

if __name__ == "__main__": main()
