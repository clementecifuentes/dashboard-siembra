"""Procesa los geojson de siembra y genera data_procesado.json.

Tres correcciones sobre la version anterior, en orden de impacto:

1. Target vs Result. El Operations Center exporta DOS mediciones por
   operacion: 'Target' (lo que se planifico sembrar) y 'Result' (lo que
   efectivamente se sembro), y ademas repite filas Target. El script viejo
   las sumaba todas, inflando la superficie +225%. Ahora se usa una sola
   medicion por operacion: Result si existe, Target si no hay Result.

2. Variedades. Una operacion sembrada con varias variedades trae una fila
   por variedad, cada una con su 'Variety Area (ha)'. Esas SI se suman
   entre si (suman el 'Area (ha)' del lote), pero no hay que contar la
   misma variedad dos veces.

3. Lotes cortados por el limite de partido. Al intersectar contra los
   partidos, QGIS parte en dos el lote que cruza un limite pero COPIA los
   atributos en cada pedazo, asi que cada mitad se lleva la superficie
   entera. Las geometrias si estan bien recortadas, asi que se reparte
   segun lo que mide cada pedazo.

Ademas avisa si dos archivos de entrada comparten Field Operation ID, que
significa que son la misma campana exportada dos veces.
"""
import json, os, glob, math, re, collections

# Nombres viejos, que no llevan el año adentro. Para las capas nuevas no hace
# falta tocar esto: la campaña sale del nombre del archivo.
SEASON_MAP = {
    'data.geojson':      '2026',
    'data2025f.geojson': '2025F',
    'datos2025.geojson': '2025',
}

# siembra2027.geojson -> '2027'   |   siembra2026F.geojson -> '2026F'
# La 'F' marca una campaña cerrada.
SEASON_RE = re.compile(r'(\d{4})\s*(f?)', re.IGNORECASE)

def detectar_temporada(nombre):
    label = SEASON_MAP.get(nombre)
    if label:
        return label
    m = SEASON_RE.search(nombre.replace('.geojson', ''))
    if m:
        return m.group(1) + m.group(2).upper()
    return nombre.replace('.geojson', '')

# ── Ventana de cada campana ─────────────────────────────────────────────────
# La campana de siembra va del 1 de NOVIEMBRE al 31 de OCTUBRE: la 2027
# arranca el 1-nov-2026 y termina el 31-oct-2027.
# El recorte lo hacés vos al exportar; esto solo te avisa si no coincide.

def ventana_campana(label):
    m = re.match(r'(\d{4})', label or '')
    if not m:
        return None
    a = int(m.group(1))
    return (f"{a-1}-11-01", f"{a}-10-31")

# Capas que el dashboard espera. Tiene que coincidir con el bloque CAMPANAS
# de index.html: ACTUALIZAR las dos cosas juntas al rotar de campaña.
CAPAS_ESPERADAS = {
    '2027':  ('siembra2027.geojson',  'campaña en curso, la que actualizás cada semana'),
    '2026':  ('siembra2026.geojson',  'avance de la 2026 recortado al mismo punto que la 2027'),
    '2026F': ('siembra2026F.geojson', 'campaña 2026 cerrada, el recorrido completo'),
    '2025F': ('siembra2025F.geojson', 'campaña 2025 cerrada, no se toca mas'),
}

def clasificar_cultivo(nombre):
    if not nombre: return 'OTROS'
    n = nombre.lower()
    if 'wheat' in n:     return 'Trigo'
    if 'barley' in n:    return 'Cebada'
    if 'oats' in n:      return 'Avena'
    if 'soybeans' in n:  return 'Soja'
    if 'corn' in n:      return 'Maiz'
    if 'sunflower' in n: return 'Girasol'
    if 'canola' in n:    return 'Canola'
    return 'OTROS'

MIN_AREA_HA = 0.5


# ── Area de la geometria ────────────────────────────────────────────────────
# Solo se usa para sacar proporciones entre los pedazos de un lote partido,
# asi que alcanza con proyectar a plano equirectangular.

def _anillo_ha(anillo, cos_lat):
    n = len(anillo)
    if n < 3:
        return 0.0
    s = 0.0
    for i in range(n):
        x1, y1 = anillo[i][0], anillo[i][1]
        x2, y2 = anillo[(i + 1) % n][0], anillo[(i + 1) % n][1]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0 * (111320.0 * cos_lat) * 110540.0 / 10000.0

def geom_ha(geom):
    if not geom:
        return 0.0
    tipo = geom.get('type')
    if tipo == 'Polygon':
        poligonos = [geom.get('coordinates') or []]
    elif tipo == 'MultiPolygon':
        poligonos = geom.get('coordinates') or []
    else:
        return 0.0
    lat0 = None
    for poli in poligonos:
        for anillo in poli:
            if anillo:
                lat0 = anillo[0][1]
                break
        if lat0 is not None:
            break
    if lat0 is None:
        return 0.0
    cos_lat = math.cos(math.radians(lat0))
    total = 0.0
    for poli in poligonos:
        for i, anillo in enumerate(poli):
            a = _anillo_ha(anillo, cos_lat)
            total += a if i == 0 else -a   # primer anillo borde, resto huecos
    return max(total, 0.0)


def area_declarada(p):
    """Superficie de la fila: la de la variedad si viene, si no la del lote."""
    v = float(p.get('Variety Area (ha)') or 0)
    a = float(p.get('Area (ha)') or 0)
    return v if v > 0 else a

def material(p):
    return float(p.get('Variety Total Material') or p.get('Total Material') or 0)


def filas_de_operacion(feats_op, stats):
    """Devuelve [(feature, factor)] de UNA operacion, ya sin duplicados.

    factor 1.0 = la fila va entera; <1 = es un pedazo de un lote partido por
    el limite de partido; 0.0 = astilla, su parte se sumo al pedazo grande.
    """
    # 1) Una sola medicion por operacion: Result manda, Target es el respaldo.
    cats = {(f['properties'].get('Measurement Category') or '') for f in feats_op}
    if 'Result' in cats:
        usar = 'Result'
    elif 'Target' in cats:
        usar = 'Target'
        stats['solo_target'] += 1
    else:
        usar = None
    sel = [f for f in feats_op
           if (f['properties'].get('Measurement Category') or '') == usar] if usar else list(feats_op)
    stats['descartadas_medicion'] += len(feats_op) - len(sel)

    # 2) Una fila por (variedad, partido). Variedades distintas SI se suman.
    unicos = {}
    for f in sel:
        p = f['properties']
        clave = ((p.get('Variety Name') or '').strip(),
                 (p.get('PARTIDO') or '').upper().strip())
        if clave not in unicos:
            unicos[clave] = f
        else:
            stats['descartadas_repetidas'] += 1

    # 3) Reparto por limite de partido: la MISMA variedad en mas de un partido
    #    declarando la MISMA superficie es el lote que QGIS corto en dos.
    por_variedad = collections.defaultdict(list)
    for (variedad, _partido), f in unicos.items():
        por_variedad[variedad].append(f)

    salida = []
    for variedad, fs in por_variedad.items():
        if len(fs) < 2:
            salida.append((fs[0], 1.0))
            continue
        areas = {round(area_declarada(f['properties']), 2) for f in fs}
        if len(areas) > 1:
            # Ya vienen repartidas: no hay doble conteo que corregir.
            for f in fs:
                salida.append((f, 1.0))
            continue
        geo = [geom_ha(f.get('geometry')) for f in fs]
        validos = [k for k, g in enumerate(geo) if g >= MIN_AREA_HA]
        if not validos:
            validos = [max(range(len(geo)), key=lambda k: geo[k])]
        suma = sum(geo[k] for k in validos)
        for k, f in enumerate(fs):
            if suma <= 0:
                salida.append((f, 1.0 / len(fs)))
            elif k in validos:
                salida.append((f, geo[k] / suma))
            else:
                salida.append((f, 0.0))
        stats['lotes_repartidos'] += 1
        stats['ha_duplicadas'] += list(areas)[0] * (len(fs) - 1)

    return salida, usar


BASE    = os.path.dirname(os.path.abspath(__file__))
CARPETA = os.path.join(BASE, 'Datos')

archivos = sorted(glob.glob(os.path.join(CARPETA, '*.geojson')))
print(f"Procesando {len(archivos)} archivo(s)...\n")

todos = []
ids_por_archivo = {}

for archivo in archivos:
    nombre = os.path.basename(archivo)
    season_label = detectar_temporada(nombre)
    with open(archivo, encoding='utf-8') as f:
        gj = json.load(f)
    features = gj.get('features', [])

    por_op = collections.defaultdict(list)
    for feat in features:
        p = feat.get('properties', {}) or {}
        por_op[(p.get('Field Operation ID') or '').strip()].append(feat)
    ids_por_archivo[nombre] = set(por_op) - {''}

    stats = collections.Counter()
    stats['ha_duplicadas'] = 0.0
    procesados = descartados = 0
    fechas = []

    for opid, feats_op in por_op.items():
        filas, medicion = filas_de_operacion(feats_op, stats)
        for feat, factor in filas:
            if factor <= 0:
                continue
            p = feat.get('properties', {}) or {}
            partido = (p.get('PARTIDO') or p.get('partido') or 'DESCONOCIDO').upper().strip()
            if season_label in ('2026', '2025', '2025F'):
                season = season_label
            else:
                raw_date = p.get('Start Date') or p.get('End Date') or ''
                season = raw_date[:4] if len(raw_date) >= 4 else season_label
            use_area = area_declarada(p) * factor
            if use_area < MIN_AREA_HA:
                descartados += 1
                continue
            fecha = (p.get('Start Date') or p.get('End Date') or '')[:10]
            if fecha:
                fechas.append((fecha, use_area))
            todos.append({
                'partido': partido,
                'org':     (p.get('Organization Name') or '—').strip(),
                'season':  season,
                'crop':    clasificar_cultivo((p.get('Crop Name') or '').strip()),
                'crop_raw': (p.get('Crop Name') or '').strip(),
                'variety': (p.get('Variety Name') or '—').strip(),
                'fieldOpId': opid,
                'area':    round(use_area, 2),
                'totalMaterial': round(material(p) * factor, 1),
                'medicion': medicion or '—',
                'vin':     (p.get('Machine VIN')   or 'N/A').strip(),
                'model':   (p.get('Machine Model') or 'N/A').strip(),
            })
            procesados += 1

    print(f"  {nombre} [{season_label}]")
    print(f"      {len(features):,} filas crudas -> {procesados:,} registros "
          f"({len(por_op):,} operaciones)")
    print(f"      descartadas por ser Target duplicado o medicion repetida: "
          f"{stats['descartadas_medicion']:,}")
    print(f"      descartadas por variedad/partido repetido: {stats['descartadas_repetidas']:,}")
    if stats['solo_target']:
        print(f"      [OJO] {stats['solo_target']:,} operaciones sin Result: "
              f"se uso Target (lo planificado, no lo sembrado)")
    if stats['lotes_repartidos']:
        print(f"      [REPARTO] {stats['lotes_repartidos']:,} lote(s) cortado(s) por el limite "
              f"de partido: se reparten {stats['ha_duplicadas']:,.1f} ha duplicadas")
    if descartados:
        print(f"      descartados por area menor a {MIN_AREA_HA} ha: {descartados:,}")

    # ¿La capa cubre la ventana de su campana? (1-nov al 31-oct)
    if fechas:
        solo = [f for f, _ in fechas]
        print(f"      ventana real: {min(solo)} -> {max(solo)}")
        v = ventana_campana(season_label)
        if v:
            desde, hasta = v
            fuera = [(f, a) for f, a in fechas if f < desde or f > hasta]
            if fuera:
                ha = sum(a for _, a in fuera)
                print(f"      [OJO] la campana {season_label} va de {desde} a {hasta}, y hay")
                print(f"            {len(fuera):,} registros fuera de esa ventana ({ha:,.1f} ha,"
                      f" {ha/sum(a for _, a in fechas)*100:.0f}% de la capa)")
                print(f"            desde {min(f for f, _ in fuera)} hasta {max(f for f, _ in fuera)}")
                print(f"            Reexporta la capa recortada, o la campana que corresponde")
                print(f"            a estas fechas es otra.")

# ── Aviso: capas que el dashboard espera y no estan ─────────────────────────
cargadas = {detectar_temporada(n) for n in ids_por_archivo}
faltan = [(lbl, dat) for lbl, dat in CAPAS_ESPERADAS.items() if lbl not in cargadas]
if faltan:
    print("\n  ! FALTA(N) CAPA(S) QUE EL DASHBOARD ESPERA:")
    for lbl, (arch, que_es) in faltan:
        print(f"      Datos/{arch}")
        print(f"        campaña {lbl} — {que_es}")
    print("    No es un error: el dashboard anda igual, pero la tarjeta de esa")
    print("    campaña va a quedar vacia y el delta va a decir \"sin base\".")
    print("    El archivo lo generas vos exportando del Operations Center y")
    print("    pasandolo por QGIS. Ver Datos/LEEME.txt.")

# ── Aviso: archivos que son la misma campana exportada dos veces ────────────
nombres = list(ids_por_archivo)
avisos = []
for i in range(len(nombres)):
    for j in range(i + 1, len(nombres)):
        a, b = ids_por_archivo[nombres[i]], ids_por_archivo[nombres[j]]
        if not a or not b:
            continue
        comun = len(a & b)
        pct = comun / min(len(a), len(b)) * 100
        if pct >= 50:
            avisos.append((nombres[i], nombres[j], comun, pct))
if avisos:
    print("\n  !! ARCHIVOS QUE SE PISAN ENTRE SI")
    for n1, n2, comun, pct in avisos:
        print(f"     {n1} y {n2} comparten {comun:,} Field Operation ID ({pct:.1f}%)")
    print("     Son la misma campana exportada dos veces. El dashboard los va a")
    print("     mostrar como temporadas distintas y a compararlos entre si, asi")
    print("     que la comparacion no significa nada. Reexporta la temporada que")
    print("     corresponda antes de usar estos numeros.")

output = os.path.join(CARPETA, 'data_procesado.json')
with open(output, 'w', encoding='utf-8') as f:
    json.dump(todos, f, ensure_ascii=False, separators=(',', ':'))

temporadas = ', '.join(sorted(set(r['season'] for r in todos)))
print(f"\nTOTAL: {len(todos):,} registros | Temporadas: {temporadas}")
for s in sorted(set(r['season'] for r in todos)):
    rs = [r for r in todos if r['season'] == s]
    ha = sum(r['area'] for r in rs)
    print(f"   {s:6} {len(rs):6,} registros {ha:12,.1f} ha")
print("data_procesado.json generado.")
