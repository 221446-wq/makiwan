---
title: Makiwan
emoji: 🧶
colorFrom: red
colorTo: yellow
sdk: docker
app_port: 7860
pinned: false
---

# Makiwan – Vitrina IA para artesanos de Cusco

Prototipo funcional del proyecto final de Emprendimiento e Innovación 2026-II (UNSAAC).
El artesano sube una foto de su producto y la IA genera la ficha de venta en español,
inglés y quechua, un precio sugerido y posts para redes sociales.

- **Frontend:** HTML + JavaScript (responsive, pensado para celular), en `app/static/`
- **Backend:** FastAPI (Python), en `app/main.py`
- **IA:** Gemini (tiene plan gratuito)
- **Métricas:** SQLite (`makiwan.db`) y el panel "Métricas del prototipo" de la página
- **Laboratorio Design Thinking** (`/laboratorio.html`): asistentes de IA para Empatizar
  (mapa de empatía), Definir (punto de vista y "¿Cómo podríamos…?"), Idear (SCAMPER y matriz
  impacto/viabilidad) y Testear (análisis de opiniones con Crear–Medir–Aprender)
- **Mis vitrinas:** las últimas 12 fichas quedan guardadas en el navegador del celular, con los cambios del artesano

## 1. Instalar (una sola vez)

Requisito: Python 3.10 o superior.

```bash
cd makiwan
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux / Mac:
source .venv/bin/activate
pip install -r requirements.txt
```

## 2. Configurar la IA

1. Copia `.env.example` y renombra la copia a `.env`.
2. Consigue una clave gratuita de Gemini en Google AI Studio (aistudio.google.com, opción "Get API key").
3. Pégala en `.env`, en la línea `GEMINI_API_KEY=`.

| Valor de `PROVIDER` | Qué hace |
| --- | --- |
| `gemini` | Usa Gemini (recomendado, tiene plan gratuito) |
| `demo` | No usa IA; devuelve un resultado fijo. Sirve para probar sin internet |

Si Google cambia el nombre del modelo, actualiza `GEMINI_MODEL` en `.env`.

## 3. Ejecutar

```bash
uvicorn app.main:app --reload
```

Abre http://localhost:8000 en el navegador.

**Desde el celular** (misma red Wi-Fi que la laptop):

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Abre en el celular `http://IP-DE-TU-LAPTOP:8000` (la IP sale con `ipconfig` en Windows).
Sin HTTPS, elige la foto desde la galería; con Render (paso 5) también funciona la cámara.

## 4. Endpoints

| Método | Ruta | Uso |
| --- | --- | --- |
| POST | `/api/generar` | Recibe `foto` + `tipo`, `material`, `horas`, `costo`, `tarifa`, `autor`; devuelve ficha, precio y tiempo |
| GET | `/api/metricas` | Número de fichas y tiempo promedio de generación |
| POST | `/api/opinion` | Guarda la opinión de quien probó la app (utilidad, minutos a mano, ¿publicaría?, comentario) |
| GET | `/api/resultados` | Resumen de las pruebas: tiempo a mano vs. con Makiwan, % de ahorro, utilidad |
| POST | `/api/fase/{fase}` | Asistente de IA para `empatizar`, `definir`, `idear` o `testear` (recibe `{"texto": ...}`) |
| GET | `/api/salud` | Verifica que el servidor esté activo |

Documentación automática de la API: http://localhost:8000/docs

## 5. Publicar en internet (opcional, gratis)

En Render (render.com): New → Web Service → conecta tu repositorio de GitHub.

- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Environment: agrega `PROVIDER=gemini` y `GEMINI_API_KEY=tu_clave`

**Alternativa: Hugging Face Spaces** (gratis, sin tarjeta). Crea un Space con SDK *Docker*,
sube `Dockerfile`, `README.md`, `requirements.txt` y la carpeta `app/`, y en
*Settings → Variables and secrets* agrega el secreto `GEMINI_API_KEY`.

Nunca subas el archivo `.env` a GitHub (ya está en `.gitignore`).

## 6. Regla de precio

```
precio base     = costo de materiales + horas × valor de la hora
precio sugerido = precio base × factor de la IA (acotado entre 0,8 y 1,6)
rango mostrado  = precio sugerido ± 15 %
```

La IA no decide el precio sola: solo ajusta la base y explica por qué.

## 7. Para la exposición

- Prueba todo el día anterior con el internet de la universidad.
- Ten de respaldo el botón **Ver un ejemplo** (funciona sin IA) y `PROVIDER=demo`.
- Antes de las pruebas con usuarios toca **Borrar métricas**; al final, **Copiar métricas**.
- Cada persona que pruebe la app debe responder **¿Te sirvió?** al final de la ficha. Los resultados
  salen en *Laboratorio → Testear*; usa **Copiar tabla para el informe**.
- Para empezar las pruebas desde cero, borra el archivo `makiwan.db` (con el servidor apagado).

## Privacidad

Las fotos se envían al proveedor de IA elegido. En el plan gratuito de Gemini, Google puede
usar los datos para mejorar sus productos: pide consentimiento a los artesanos (Ley 29733)
y no subas datos personales sensibles.
