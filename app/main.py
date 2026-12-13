"""Makiwan – backend FastAPI.

Recibe la foto y los datos del artesano, llama a un modelo de IA multimodal
(Gemini), calcula el precio con una regla propia y devuelve la ficha
trilingüe, el precio y los posts. Registra cada ficha en SQLite para las métricas.

Además ofrece asistentes de IA para las otras fases del Design Thinking
(empatizar, definir, idear y testear) y guarda la opinión de quienes prueban
el prototipo para medir su impacto.
"""
import asyncio
import base64
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field
from fastapi.staticfiles import StaticFiles

BASE = Path(__file__).resolve().parent
load_dotenv(BASE.parent / ".env")

PROVIDER = os.getenv("PROVIDER", "gemini").strip().lower()
GEMINI_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash").strip()
# Modelos de respaldo separados por comas (se usan si el principal está saturado)
GEMINI_FALLBACK = [m.strip() for m in os.getenv("GEMINI_FALLBACK", "gemini-3.8-flash,gemini-3.5-flash-lite").split(",")]
DB = Path(os.getenv("DB_PATH", str(BASE.parent / "makiwan.db")))

TIPOS_IMAGEN = {"image/jpeg", "image/png", "image/webp"}
MAX_BYTES = 5 * 1024 * 1024
FACTOR_MIN, FACTOR_MAX, RANGO = 0.8, 1.6, 0.15

app = FastAPI(title="Makiwan", version="1.1")


# ---------- base de datos (métricas) ----------
def db():
    con = sqlite3.connect(DB)
    con.execute(
        """CREATE TABLE IF NOT EXISTS fichas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha TEXT, tipo TEXT, proveedor TEXT,
            segundos REAL, factor REAL, precio INTEGER)"""
    )
    con.execute(
        """CREATE TABLE IF NOT EXISTS opiniones (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            fecha TEXT, tipo TEXT, utilidad INTEGER, minutos_manual REAL,
            publicaria TEXT, segundos_ia REAL, segundos_total REAL, ediciones INTEGER, comentario TEXT)"""
    )
    return con


# ---------- prompt ----------
def armar_prompt(tipo: str, material: str, horas: float, autor: str) -> str:
    return f"""Eres el asistente de Makiwan, que ayuda a artesanos de Cusco (Perú) a vender sus productos en línea.
Mira la foto del producto adjunta y usa estos datos que dio el artesano:
- Tipo de producto: {tipo}
- Material principal: {material or 'no indicado'}
- Horas de trabajo: {horas or 'no indicado'}
- Artesano y comunidad: {autor or 'no indicado'}

Reglas:
- No inventes materiales, técnicas, historia ni comunidad que no estén en la foto o en los datos. Si algo no se ve claro, dilo en "advertencias".
- Tono respetuoso: el artesano es el autor; evita estereotipos "exóticos".
- Quechua: usa quechua sureño (Cusco-Collao), frases simples. Si no estás seguro de algún término, agrégalo a "advertencias".
- Descripciones de máximo 70 palabras cada una.
- "factor_precio": número entre 0.8 y 1.6 que ajusta un precio base (materiales + horas × valor de la hora) según el detalle, la complejidad y el valor que percibiría un turista. 1 = sin ajuste.

Responde SOLO con un objeto JSON con esta forma exacta:
{{"nombre":{{"es":"","en":"","qu":""}},"descripcion":{{"es":"","en":"","qu":""}},"factor_precio":1.0,"razon_precio":"(en español, 1-2 frases)","posts":{{"instagram":"(español e inglés, con hashtags)","facebook":"(español)","tiktok":"(corto, con hashtags)"}},"advertencias":["..."]}}"""


def extraer_json(texto: str) -> dict:
    t = texto.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("{"):]
    ini, fin = t.find("{"), t.rfind("}")
    if ini < 0 or fin < 0:
        raise ValueError("La IA no devolvió JSON")
    return json.loads(t[ini:fin + 1])


# ---------- proveedores de IA ----------
async def llamar_gemini(prompt: str, img: bytes | None = None, mime: str = "") -> dict:
    if not GEMINI_KEY:
        raise HTTPException(500, "Falta GEMINI_API_KEY en el archivo .env")
    partes_in = [{"text": prompt}]
    if img:
        partes_in.insert(0, {"inline_data": {"mime_type": mime, "data": base64.b64encode(img).decode()}})
    body = {
        "contents": [{"parts": partes_in}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.6},
    }
    # Si el modelo está saturado (503) o hay límite de uso (429), reintenta
    # con espera creciente y, si sigue fallando, prueba el modelo de respaldo.
    modelos = [GEMINI_MODEL] + [m for m in GEMINI_FALLBACK if m and m != GEMINI_MODEL]
    r = None
    async with httpx.AsyncClient(timeout=90) as c:
        for modelo in modelos:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"
            for espera in (0, 2, 5):
                if espera:
                    await asyncio.sleep(espera)
                r = await c.post(url, params={"key": GEMINI_KEY}, json=body)
                if r.status_code not in (429, 500, 503):
                    break
            if r.status_code == 200:
                break
    if r.status_code in (429, 503):
        raise HTTPException(503, "La IA está muy ocupada en este momento. Espera un minuto y vuelve a intentarlo.")
    if r.status_code != 200:
        raise HTTPException(502, f"Error de Gemini ({r.status_code}): {r.text[:300]}")
    data = r.json()
    partes = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    return extraer_json("".join(p.get("text", "") for p in partes))


async def pedir_ia(prompt: str, img: bytes | None = None, mime: str = "") -> dict:
    """Llama a la IA y convierte cualquier falla en un mensaje claro para el usuario."""
    try:
        return await llamar_gemini(prompt, img, mime)
    except HTTPException:
        raise
    except (ValueError, json.JSONDecodeError, IndexError, KeyError, AttributeError):
        raise HTTPException(502, "La respuesta de la IA llegó incompleta. Intenta otra vez.")
    except httpx.HTTPError:
        raise HTTPException(502, "No se pudo conectar con la IA. Revisa tu internet.")


DEMO = {
    "nombre": {"es": "Producto artesanal de Cusco", "en": "Handcrafted product from Cusco",
               "qu": "Qusqumanta makiwan ruwasqa"},
    "descripcion": {
        "es": "Modo demo: este texto es fijo y no lo generó la IA. Configura PROVIDER=gemini en el archivo .env para generar fichas reales a partir de la foto.",
        "en": "Demo mode: this text is fixed and was not generated by AI.",
        "qu": "(Modo demo)",
    },
    "factor_precio": 1.0,
    "razon_precio": "Modo demo: sin ajuste de la IA.",
    "posts": {"instagram": "Modo demo #Cusco #HechoAMano", "facebook": "Modo demo",
              "tiktok": "Modo demo #Cusco"},
    "advertencias": ["Modo demo: resultado fijo, sin IA."],
}


# ---------- API ----------
@app.post("/api/generar")
async def generar(
    foto: UploadFile = File(...),
    tipo: str = Form("Otro"),
    material: str = Form(""),
    horas: float = Form(0),
    costo: float = Form(0),
    tarifa: float = Form(10),
    autor: str = Form(""),
):
    mime = (foto.content_type or "").lower()
    if mime not in TIPOS_IMAGEN:
        raise HTTPException(400, "La foto debe ser JPG, PNG o WEBP.")
    img = await foto.read()
    if len(img) > MAX_BYTES:
        raise HTTPException(400, "La foto pesa más de 5 MB.")

    t0 = time.perf_counter()
    prompt = armar_prompt(tipo, material.strip(), max(horas, 0), autor.strip())
    ficha = DEMO if PROVIDER == "demo" else await pedir_ia(prompt, img, mime)
    segundos = round(time.perf_counter() - t0, 1)

    # Regla de precio: base propia; la IA solo ajusta con un factor acotado.
    horas, costo, tarifa = max(horas, 0), max(costo, 0), max(tarifa, 0)
    base = costo + horas * tarifa
    try:
        factor = float(ficha.get("factor_precio", 1))
    except (TypeError, ValueError):
        factor = 1.0
    factor = min(FACTOR_MAX, max(FACTOR_MIN, factor))
    sugerido = round(base * factor)
    precio = {"base": round(base), "factor": factor, "sugerido": sugerido,
              "minimo": round(sugerido * (1 - RANGO)), "maximo": round(sugerido * (1 + RANGO)),
              "costo": costo, "horas": horas, "tarifa": tarifa}

    try:
        with db() as con:
            con.execute("INSERT INTO fichas (fecha, tipo, proveedor, segundos, factor, precio) VALUES (?,?,?,?,?,?)",
                        (datetime.now(timezone.utc).isoformat(), tipo, PROVIDER, segundos, factor, sugerido))
    except sqlite3.Error:
        pass  # si el servidor no deja guardar, la ficha igual se entrega

    return {"ficha": ficha, "precio": precio, "segundos": segundos, "proveedor": PROVIDER}


@app.get("/api/metricas")
def metricas():
    try:
        with db() as con:
            n, prom = con.execute("SELECT COUNT(*), AVG(segundos) FROM fichas").fetchone()
    except sqlite3.Error:
        n, prom = 0, 0
    return {"fichas": n, "segundos_promedio": round(prom or 0, 1), "proveedor": PROVIDER}


# ---------- opiniones de quienes prueban el prototipo (fase Testear) ----------
class Opinion(BaseModel):
    tipo: str = Field("Otro", max_length=40)
    utilidad: int = Field(..., ge=1, le=5)
    minutos_manual: float = Field(0, ge=0, le=600)
    publicaria: str = Field("", max_length=20)
    segundos_ia: float = Field(0, ge=0, le=600)
    segundos_total: float = Field(0, ge=0, le=7200)  # desde crear la ficha hasta opinar (incluye revisar y editar)
    ediciones: int = Field(0, ge=0, le=50)
    comentario: str = Field("", max_length=1000)


@app.post("/api/opinion")
def guardar_opinion(o: Opinion):
    try:
        with db() as con:
            con.execute(
                "INSERT INTO opiniones (fecha, tipo, utilidad, minutos_manual, publicaria, segundos_ia, segundos_total,"
                " ediciones, comentario) VALUES (?,?,?,?,?,?,?,?,?)",
                (datetime.now(timezone.utc).isoformat(), o.tipo, o.utilidad, o.minutos_manual,
                 o.publicaria, o.segundos_ia, o.segundos_total, o.ediciones, o.comentario.strip()))
    except sqlite3.Error:
        raise HTTPException(500, "No se pudo guardar tu opinión.")
    return {"ok": True}


def leer_opiniones() -> list[dict]:
    try:
        with db() as con:
            con.row_factory = sqlite3.Row
            return [dict(r) for r in con.execute("SELECT * FROM opiniones ORDER BY id")]
    except sqlite3.Error:
        return []


@app.get("/api/resultados")
def resultados():
    """Resumen para el informe: compara el tiempo a mano (declarado) con el tiempo con IA."""
    ops = leer_opiniones()
    n = len(ops)
    prom = lambda xs: round(sum(xs) / len(xs), 1) if xs else None
    manual = [o["minutos_manual"] for o in ops if o["minutos_manual"]]
    ia = [o["segundos_ia"] for o in ops if o["segundos_ia"]]
    total = [o["segundos_total"] for o in ops if o["segundos_total"]]
    min_manual, seg_ia, seg_total = prom(manual), prom(ia), prom(total)
    # Ahorro honesto: compara con el tiempo total con Makiwan (IA + leer + editar), no solo con la IA.
    ahorro = None
    if min_manual and (seg_total or seg_ia):
        ahorro = round(100 * (1 - ((seg_total or seg_ia) / 60) / min_manual), 1)
    publicaria = {k: sum(1 for o in ops if o["publicaria"] == k) for k in ("si", "con cambios", "no")}
    return {
        "opiniones": n,
        "utilidad_promedio": prom([o["utilidad"] for o in ops]),
        "minutos_manual_promedio": min_manual,
        "segundos_ia_promedio": seg_ia,
        "minutos_total_promedio": round(seg_total / 60, 1) if seg_total else None,
        "ahorro_tiempo_pct": ahorro,
        "ediciones_promedio": prom([o["ediciones"] for o in ops]),
        "publicaria": publicaria,
        "comentarios": [o["comentario"] for o in ops if o["comentario"]],
        "filas": ops,
    }


# ---------- asistentes de IA para cada fase del Design Thinking ----------
REGLA_COMUN = """Contexto: Makiwan es una startup de Cusco (Perú) que ayuda a artesanos a vender en línea
(ficha de venta trilingüe, precio sugerido y posts a partir de una foto).
Reglas: trabaja SOLO con la información que te doy; no inventes datos, cifras ni citas.
Si la información es poca o ambigua, dilo en "advertencias". Escribe en español claro.
Responde SOLO con un objeto JSON con esta forma exacta:
"""

FASES = {
    "empatizar": (
        "Eres facilitador de Design Thinking. Analiza estas notas de entrevistas u observaciones a usuarios "
        "y arma un mapa de empatía.",
        '{"mapa":{"piensa":[""],"siente":[""],"dice":[""],"hace":[""]},"dolores":[""],"ganancias":[""],'
        '"insights":["(hallazgo no obvio, 1 frase)"],"citas":["(frase textual de las notas)"],"advertencias":[""]}',
    ),
    "definir": (
        "Eres facilitador de Design Thinking. A partir de estos insights, define el problema: "
        "escribe un punto de vista (usuario + necesidad + porque) y preguntas \"¿Cómo podríamos…?\".",
        '{"usuario":"","necesidad":"","porque":"","pov":"(1 frase)","como_podriamos":["¿Cómo podríamos ...?"],'
        '"advertencias":[""]}',
    ),
    "idear": (
        "Eres facilitador de Design Thinking. Genera 8 ideas de solución variadas para este reto. "
        "Usa lluvia de ideas y SCAMPER (indica la técnica). Califica cada idea de 1 a 5 en impacto para el usuario "
        "y en viabilidad para una startup pequeña con poco presupuesto, y recomienda una para el MVP.",
        '{"ideas":[{"titulo":"","descripcion":"(1-2 frases)","tecnica":"(Lluvia de ideas o S/C/A/M/P/E/R de SCAMPER)",'
        '"impacto":3,"viabilidad":3}],"recomendada":"(título)","razon":"","advertencias":[""]}',
    ),
    "testear": (
        "Eres analista de experiencia de usuario y aplicas Lean Startup. Analiza los comentarios de quienes probaron "
        "el prototipo y los datos de uso. Decide si conviene perseverar, iterar o pivotar.",
        '{"resumen":"(2-3 frases)","positivos":[""],"problemas":[{"problema":"","frecuencia":"(cuántos lo mencionan)",'
        '"mejora":""}],"decision":"perseverar|iterar|pivotar","razon":"","proximos_experimentos":[""],"advertencias":[""]}',
    ),
}

DEMO_FASES = {
    "empatizar": {"mapa": {"piensa": ["(modo demo)"], "siente": [], "dice": [], "hace": []}, "dolores": [],
                  "ganancias": [], "insights": ["Modo demo: resultado fijo, sin IA."], "citas": [],
                  "advertencias": ["Modo demo: configura PROVIDER=gemini para analizar tus notas."]},
    "definir": {"usuario": "(modo demo)", "necesidad": "", "porque": "", "pov": "Modo demo: resultado fijo.",
                "como_podriamos": ["¿Cómo podríamos ...? (modo demo)"], "advertencias": ["Modo demo."]},
    "idear": {"ideas": [{"titulo": "Idea de ejemplo", "descripcion": "Modo demo.", "tecnica": "Lluvia de ideas",
                         "impacto": 3, "viabilidad": 3}], "recomendada": "Idea de ejemplo", "razon": "Modo demo.",
              "advertencias": ["Modo demo."]},
    "testear": {"resumen": "Modo demo: resultado fijo.", "positivos": [], "problemas": [], "decision": "iterar",
                "razon": "Modo demo.", "proximos_experimentos": [], "advertencias": ["Modo demo."]},
}


class PedidoFase(BaseModel):
    texto: str = Field("", max_length=20000)


@app.post("/api/fase/{fase}")
async def asistente_fase(fase: str, pedido: PedidoFase):
    if fase not in FASES:
        raise HTTPException(404, "Fase desconocida.")
    texto = pedido.texto.strip()
    if fase == "testear":
        r = resultados()
        datos = {k: r[k] for k in ("opiniones", "utilidad_promedio", "minutos_manual_promedio",
                                    "segundos_ia_promedio", "minutos_total_promedio", "ahorro_tiempo_pct", "ediciones_promedio", "publicaria")}
        texto = (f"Datos de uso: {json.dumps(datos, ensure_ascii=False)}\n"
                 f"Comentarios guardados: {json.dumps(r['comentarios'], ensure_ascii=False)}\n"
                 f"Notas adicionales del equipo: {texto or 'ninguna'}")
        if not r["opiniones"] and not pedido.texto.strip():
            raise HTTPException(400, "Todavía no hay opiniones guardadas. Pide a algunas personas que prueben la app.")
    elif len(texto) < 20:
        raise HTTPException(400, "Escribe un poco más de información para que la IA pueda analizarla.")
    if PROVIDER == "demo":
        return {"fase": fase, "resultado": DEMO_FASES[fase], "segundos": 0, "proveedor": PROVIDER}
    tarea, forma = FASES[fase]
    t0 = time.perf_counter()
    resultado = await pedir_ia(f"{tarea}\n\n{REGLA_COMUN}{forma}\n\nInformación:\n{texto}")
    return {"fase": fase, "resultado": resultado, "segundos": round(time.perf_counter() - t0, 1), "proveedor": PROVIDER}


@app.get("/api/salud")
def salud():
    return {"ok": True, "proveedor": PROVIDER}


app.mount("/", StaticFiles(directory=BASE / "static", html=True), name="static")
