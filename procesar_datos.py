"""Procesa los geojson y genera data_procesado.json sin abrir servidor."""
import json, os, glob

SEASON_MAP = {
    'siembra2026.geojson':  '2026',
    'siembra2025F.geojson': '2025F',
    'siembra2025f.geojson': '2025F',
    'siembra2025.geojson':  '2025',
    'data.geojson':         '2026',
    'data2025f.geojson':    '2025F',
    'datos2025.geojson':    '2025',
}

def detectar_temporada(nombre):
    label = SEASON_MAP.get(nombre)
    if label: return label
    n = nombre.lower()
    if '2026' in n: return '2026'
    if '2025f' in n or 'final' in n: return '2025F'
    if '2025' in n: return '2025'
    return nombre.replace('.geojson', '')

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
BASE    = os.path.dirname(os.path.abspath(__file__))
CARPETA = os.path.join(BASE, 'Datos')

archivos = sorted(glob.glob(os.path.join(CARPETA, '*.geojson')))
print(f"Procesando {len(archivos)} archivo(s)...")

todos = []
filtrados = 0

for archivo in archivos:
    nombre = os.path.basename(archivo)
    season_label = detectar_temporada(nombre)
    with open(archivo, encoding='utf-8') as f:
        gj = json.load(f)
    procesados = 0
    descartados = 0
    for feat in gj.get('features', []):
        p = feat.get('properties', {})
        partido  = (p.get('PARTIDO') or p.get('partido') or 'DESCONOCIDO').upper().strip()
        org      = (p.get('Organization Name') or '—').strip()
        crop_raw = (p.get('Crop Name') or '').strip()
        variety  = (p.get('Variety Name') or '—').strip()
        field_op = (p.get('Field Operation ID') or '').strip()
        if season_label in ('2026', '2025', '2025F'):
            season = season_label
        else:
            raw_date = p.get('Start Date') or p.get('End Date') or ''
            season = raw_date[:4] if len(raw_date) >= 4 else season_label
        var_area = float(p.get('Variety Area (ha)') or p.get('Area (ha)') or 0) or 0
        area     = float(p.get('Area (ha)') or 0) or 0
        tot_mat  = float(p.get('Variety Total Material') or p.get('Total Material') or 0) or 0
        vin      = (p.get('Machine VIN')   or 'N/A').strip()
        model    = (p.get('Machine Model') or 'N/A').strip()
        use_area = var_area if var_area > 0 else area
        if use_area < MIN_AREA_HA:
            descartados += 1
            continue
        todos.append({
            'partido': partido, 'org': org, 'season': season,
            'crop': clasificar_cultivo(crop_raw), 'crop_raw': crop_raw,
            'variety': variety, 'fieldOpId': field_op,
            'area': round(use_area, 2), 'totalMaterial': round(tot_mat, 1),
            'vin': vin, 'model': model,
        })
        procesados += 1
    filtrados += descartados
    print(f"  {nombre} [{season_label}] — {procesados} registros ({descartados} desc.)")

output = os.path.join(CARPETA, 'data_procesado.json')
with open(output, 'w', encoding='utf-8') as f:
    json.dump(todos, f, ensure_ascii=False, separators=(',', ':'))

temporadas = ', '.join(sorted(set(r['season'] for r in todos)))
print(f"\nTOTAL: {len(todos)} registros | Temporadas: {temporadas}")
print("data_procesado.json generado.")
