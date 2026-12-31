from datetime import datetime, timedelta, timezone
import os
import re
import time
import xml.etree.ElementTree as ET
from bs4 import BeautifulSoup
import requests

# Configuración general
URL_BASE = "https://tvretropalmares.com/programacion"
CHANNEL_ID = "TVRetroPalmares.cr"
CHANNEL_NAME = "TV Retro Palmares"
OUTPUT_XML = "epg_tvretropalmares.xml"
TZ_CR = timezone(timedelta(hours=-6))

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-CR,es;q=0.9,en;q=0.8",
}

PATRON_HORA_24 = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
PATRON_HORA_12 = re.compile(
    r"^(\d{1,2}):([0-5]\d)\s*(a\.?\s*m\.?|p\.?\s*m\.?)$", re.IGNORECASE
)
PATRON_RANGO_24 = re.compile(
    r"^([01]?\d|2[0-3]):([0-5]\d)\s*[-–—]\s*([01]?\d|2[0-3]):([0-5]\d)$"
)


def formatear_fecha_xmltv(dt: datetime) -> str:
    return dt.astimezone(TZ_CR).strftime("%Y%m%d%H%M%S %z")


def parsear_hora(texto: str) -> tuple[int, int] | None:
    """Convierte una hora 24h (HH:MM) o 12h (HH:MM a.m./p.m.) a (hora, minuto)."""
    texto = " ".join(texto.split())
    m24 = PATRON_HORA_24.match(texto)
    if m24:
        return int(m24.group(1)), int(m24.group(2))

    m12 = PATRON_HORA_12.match(texto)
    if m12:
        h = int(m12.group(1))
        mi = int(m12.group(2))
        if not (1 <= h <= 12):
            return None
        sufijo = m12.group(3).lower()
        es_pm = sufijo.startswith("p")
        if es_pm and h != 12:
            h += 12
        elif not es_pm and h == 12:
            h = 0
        return h, mi
    return None


def parsear_rango_hora(texto: str) -> tuple[tuple[int, int], tuple[int, int]] | None:
    """Convierte un rango 'HH:MM - HH:MM' a ((h_ini, m_ini), (h_fin, m_fin))."""
    texto = " ".join(texto.split())
    m = PATRON_RANGO_24.match(texto)
    if m:
        return (int(m.group(1)), int(m.group(2))), (int(m.group(3)), int(m.group(4)))
    return None


def obtener_html(fecha_str: str, intentos: int = 3) -> str | None:
    """Descarga el HTML con reintentos y codificación UTF-8 segura."""
    params = {"canal": "tvretropalmares", "dia": fecha_str}
    for intento in range(1, intentos + 1):
        try:
            resp = requests.get(
                URL_BASE, params=params, headers=HEADERS, timeout=20
            )
            resp.raise_for_status()
            if not resp.encoding or resp.encoding.lower() == "iso-8859-1":
                resp.encoding = resp.apparent_encoding or "utf-8"
            return resp.text
        except requests.RequestException as e:
            print(
                f"[ERROR] Intento {intento}/{intentos} falló para {fecha_str}: {e}"
            )
            if intento < intentos:
                time.sleep(2 * intento)
    return None


def extraer_programacion_dia(fecha_dt: datetime) -> list[dict]:
    """Extrae los bloques de programación del HTML para una fecha dada."""
    fecha_str = fecha_dt.strftime("%Y-%m-%d")
    html = obtener_html(fecha_str)
    if not html:
        return []

    if "Todavía no hay programación cargada" in html:
        print(f"[AVISO] Sin programación publicada en la web para {fecha_str}.")
        return []

    soup = BeautifulSoup(html, "html.parser")
    programas_crudos = []

    etiquetas = soup.find_all(["span", "div", "p", "td", "h3", "h4", "strong", "time"])
    for tag in etiquetas:
        # Evitar contenedores grandes que envuelven otros elementos con hora
        if tag.name in ("div", "td") and tag.find(["span", "p", "h3", "h4", "strong", "time"]):
            texto = "".join(
                t for t in tag.find_all(string=True, recursive=False)
            ).strip()
        else:
            texto = " ".join(tag.get_text(" ", strip=True).split())

        if not texto:
            continue

        rango = parsear_rango_hora(texto)
        hora_inicio = parsear_hora(texto) if not rango else rango[0]
        if hora_inicio is None:
            continue

        hora_fin = rango[1] if rango else None

        titulo = ""
        descripcion = ""
        siguiente = tag.find_next_sibling()
        if siguiente:
            titulo = " ".join(siguiente.get_text(" ", strip=True).split())
            siguiente2 = siguiente.find_next_sibling()
            if (
                siguiente2
                and not parsear_hora(siguiente2.get_text(strip=True))
                and not parsear_rango_hora(siguiente2.get_text(strip=True))
            ):
                descripcion = " ".join(siguiente2.get_text(" ", strip=True).split())
        elif tag.parent:
            textos_padre = [
                " ".join(t.split())
                for t in tag.parent.stripped_strings
                if " ".join(t.split()) != texto
            ]
            if textos_padre:
                titulo = textos_padre[0]
                if len(textos_padre) > 1:
                    descripcion = " ".join(textos_padre[1:])

        # Ignorar si el título capturado es otra hora o demasiado corto
        if (
            not titulo
            or len(titulo) <= 1
            or parsear_hora(titulo)
            or parsear_rango_hora(titulo)
        ):
            continue

        h_ini, m_ini = hora_inicio
        inicio_dt = fecha_dt.replace(hour=h_ini, minute=m_ini, second=0, microsecond=0)
        stop_dt = None
        if hora_fin is not None:
            h_fin, m_fin = hora_fin
            stop_dt = fecha_dt.replace(hour=h_fin, minute=m_fin, second=0, microsecond=0)
            if stop_dt <= inicio_dt:
                stop_dt += timedelta(days=1)

        programas_crudos.append({
            "start": inicio_dt,
            "stop": stop_dt,
            "title": titulo,
            "desc": descripcion,
        })

    # Deduplicar por hora de inicio para evitar programas de duración 0
    por_inicio: dict[datetime, dict] = {}
    for p in programas_crudos:
        if p["start"] not in por_inicio:
            por_inicio[p["start"]] = p

    programas_limpios = sorted(por_inicio.values(), key=lambda x: x["start"])
    fin_dia = (fecha_dt + timedelta(days=1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )

    for i, prog in enumerate(programas_limpios):
        if prog["stop"] is None:
            if i + 1 < len(programas_limpios):
                prog["stop"] = programas_limpios[i + 1]["start"]
            else:
                prog["stop"] = fin_dia

    return [p for p in programas_limpios if p["stop"] > p["start"]]


def generar_bloques_respaldo(dias: list[datetime]) -> list[dict]:
    """Genera bloques genéricos de 3 horas en zona -0600 si no hay datos."""
    bloques = []
    franjas = [
        (0, 3, "Madrugada Retro", "Clásicos, series y cine retro continuo."),
        (3, 6, "Cine de Trasnoche", "Películas clásicas seleccionadas."),
        (6, 9, "Mañanas Clásicas", "Series y programas del recuerdo."),
        (9, 12, "Matinal Retro Palmares", "Entretenimiento y series clásicas."),
        (12, 15, "Tarde de Series", "Los mejores episodios de todos los tiempos."),
        (15, 18, "Vespertina Retro", "Aventura, comedia y clásicos familiares."),
        (18, 21, "Estelar Retro", "Cine y series destacadas de la noche."),
        (21, 24, "Noche de Película", "Función estelar en TV Retro Palmares."),
    ]

    for dia in dias:
        for h_ini, h_fin, titulo, desc in franjas:
            start_dt = dia.replace(hour=h_ini, minute=0, second=0, microsecond=0)
            if h_fin == 24:
                stop_dt = (dia + timedelta(days=1)).replace(
                    hour=0, minute=0, second=0, microsecond=0
                )
            else:
                stop_dt = dia.replace(hour=h_fin, minute=0, second=0, microsecond=0)

            bloques.append({
                "start": start_dt,
                "stop": stop_dt,
                "title": titulo,
                "desc": desc,
            })
    return bloques


def xml_existente_vigente(ruta_archivo: str, hoy: datetime) -> bool:
    """Devuelve True si el XML existe, no está vacío y contiene programas desde hoy."""
    if not os.path.exists(ruta_archivo) or os.path.getsize(ruta_archivo) == 0:
        return False
    try:
        root = ET.parse(ruta_archivo).getroot()
        for prog in root.findall("programme"):
            start_raw = prog.attrib.get("start", "").split(" ")[0]
            if len(start_raw) == 14:
                dt_start = datetime.strptime(start_raw, "%Y%m%d%H%M%S").replace(
                    tzinfo=TZ_CR
                )
                if dt_start >= hoy:
                    return True
    except (ET.ParseError, ValueError):
        return False
    return False


def guardar_xmltv(programas: list[dict], ruta_archivo: str):
    """Construye y guarda el archivo en formato estándar XMLTV."""
    programas_ordenados = sorted(
        (p for p in programas if p["stop"] > p["start"]),
        key=lambda x: x["start"],
    )

    tv = ET.Element(
        "tv",
        {
            "generator-info-name": "EPG-TVRetroPalmares",
            "source-info-url": URL_BASE,
        },
    )

    canal = ET.SubElement(tv, "channel", {"id": CHANNEL_ID})
    display_name = ET.SubElement(canal, "display-name", {"lang": "es"})
    display_name.text = CHANNEL_NAME

    for prog in programas_ordenados:
        prog_el = ET.SubElement(
            tv,
            "programme",
            {
                "start": formatear_fecha_xmltv(prog["start"]),
                "stop": formatear_fecha_xmltv(prog["stop"]),
                "channel": CHANNEL_ID,
            },
        )
        ET.SubElement(prog_el, "title", {"lang": "es"}).text = prog["title"]
        if prog.get("desc"):
            ET.SubElement(prog_el, "desc", {"lang": "es"}).text = prog["desc"]

    ET.indent(tv, space="  ", level=0)
    tree = ET.ElementTree(tv)
    tree.write(ruta_archivo, encoding="utf-8", xml_declaration=True)
    print(
        f"[OK] Archivo XMLTV guardado: {ruta_archivo} ({len(programas_ordenados)} programas)"
    )


def main():
    ahora_cr = datetime.now(TZ_CR)
    hoy = ahora_cr.replace(hour=0, minute=0, second=0, microsecond=0)
    manana = hoy + timedelta(days=1)

    todos_los_programas = []
    for dia in [hoy, manana]:
        progs = extraer_programacion_dia(dia)
        if progs:
            todos_los_programas.extend(progs)
        else:
            print(f"[INFO] Sin datos reales para {dia.strftime('%Y-%m-%d')}.")

    if todos_los_programas:
        dias_cubiertos = {p["start"].date() for p in todos_los_programas}
        dias_faltantes = [d for d in [hoy, manana] if d.date() not in dias_cubiertos]
        if dias_faltantes:
            print(
                f"[INFO] Completando {len(dias_faltantes)} día(s) faltante(s) con respaldo."
            )
            todos_los_programas.extend(generar_bloques_respaldo(dias_faltantes))

        print(f"[INFO] Actualizando XML con {len(todos_los_programas)} programas...")
        guardar_xmltv(todos_los_programas, OUTPUT_XML)
    elif xml_existente_vigente(OUTPUT_XML, hoy):
        print(
            f"[PROTECCIÓN] La web no devolvió programas. Se conserva '{OUTPUT_XML}' "
            "porque todavía tiene programación vigente."
        )
    else:
        print(
            "[RESPALDO] No hay datos en la web ni XML vigente. "
            "Generando bloques genéricos cada 3 horas (-0600)..."
        )
        guardar_xmltv(generar_bloques_respaldo([hoy, manana]), OUTPUT_XML)


if __name__ == "__main__":
    main()
