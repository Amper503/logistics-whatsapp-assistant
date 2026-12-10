import hmac
import json
import os
from pathlib import Path
import re
import runpy
import sys
import threading
import time
from collections import OrderedDict
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

RAIZ = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    runpy.run_path(str(RAIZ / "infra/arranque.py"), run_name="__main__")
    sys.exit(0)

import requests
import schedule
from dotenv import load_dotenv
from flask import Flask, jsonify, request

from configuracion import lista, numero


load_dotenv(RAIZ / ".env", encoding="utf-8-sig", interpolate=False)
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 2_000_000
EVOLUTION_URL = os.getenv("EVOLUTION_URL", "http://localhost:8080").rstrip("/")
API_KEY = os.getenv("EVOLUTION_API_KEY", "")
INSTANCE_NAME = os.getenv("EVOLUTION_INSTANCE", "Logistica")
APPS_SCRIPT_URL = os.getenv("APPS_SCRIPT_URL", "")
TOKEN_SECRETO = os.getenv("APPS_SCRIPT_TOKEN", "")
DASHBOARD_URL = os.getenv("DASHBOARD_URL", "")
SHIPPING_DETAIL_URL = os.getenv("SHIPPING_DETAIL_URL", "https://example.invalid/shippings")
ZONA_LIMA = ZoneInfo("America/Lima")
GRUPOS_AUTORIZADOS = lista(os.getenv("GRUPOS_AUTORIZADOS", ""))
GRUPO_AUTOMATICO = os.getenv("GRUPO_AUTOMATICO", "")
NUMEROS_AUTORIZADOS = {numero(n) for n in lista(os.getenv("NUMEROS_AUTORIZADOS", "")) if numero(n)}
LIDS_AUTORIZADOS = lista(os.getenv("LIDS_AUTORIZADOS", ""))
WEBHOOK_HEADER = "X-Demo-Webhook"
WEBHOOK_FIRMA = hmac.digest(API_KEY.encode(), ("demo/webhook/" + INSTANCE_NAME).encode(), "sha256").hex()
CACHE_BD = {"data": None, "ts": 0.0}
CACHE_LOCK = threading.Lock()
CACHE_TTL = int(os.getenv("CACHE_TTL", "45"))
MAX_AGE_SECONDS = int(os.getenv("MAX_MESSAGE_AGE_SECONDS", "300"))
CHAT_COOLDOWN_SECONDS = float(os.getenv("CHAT_COOLDOWN_SECONDS", "8"))
ARRANQUE_TS = time.time()
ULTIMO_ENVIO_CHAT = {}
CHATS_EN_PROCESO = set()
ESTADO_LOCK = threading.Lock()
SEEN_IDS_FILE = RAIZ / "src/.seen_msg_ids.json"
DATOS = {"estado": "sin consultar", "filas": 0, "ultima_lectura": None}


def cargar_ids_vistos():
    try:
        items = json.loads(SEEN_IDS_FILE.read_text(encoding="utf-8"))
        if isinstance(items, list):
            return OrderedDict((i, None) for i in items[-2000:] if isinstance(i, str))
    except (OSError, ValueError):
        pass
    return OrderedDict()


def guardar_ids_vistos():
    temporal = SEEN_IDS_FILE.with_suffix(".json.tmp")
    try:
        temporal.write_text(json.dumps(list(MENSAJES_PROCESADOS), ensure_ascii=False), encoding="utf-8")
        temporal.replace(SEEN_IDS_FILE)
    except OSError:
        print("[HISTORIAL] No se pudieron guardar los IDs en disco. Se conserva el control de duplicados en memoria.", flush=True)


MENSAJES_PROCESADOS = cargar_ids_vistos()


def segundos_whatsapp(valor):
    try:
        if isinstance(valor, dict):
            valor = (int(valor.get("high", 0)) << 32) + (int(valor["low"]) & 0xffffffff)
        ts = int(valor)
        return ts // 1000 if ts > 10**12 else ts
    except (ValueError, KeyError, TypeError, OverflowError):
        return None


def texto_mensaje(mensaje):
    if not isinstance(mensaje, dict):
        return ""
    for nombre in ("ephemeralMessage", "viewOnceMessage", "viewOnceMessageV2", "documentWithCaptionMessage"):
        envoltura = mensaje.get(nombre)
        if isinstance(envoltura, dict):
            return texto_mensaje(envoltura.get("message"))
    extendido = mensaje.get("extendedTextMessage")
    texto = mensaje.get("conversation") or (extendido.get("text") if isinstance(extendido, dict) else "")
    return texto.strip() if isinstance(texto, str) else ""


def nombre_comando(mensaje):
    cmd = texto_mensaje(mensaje).lower()
    if cmd.startswith("guia ") and cmd[5:].strip():
        return "guia"
    return cmd if cmd in ("estado", "reporte", "resumen", "top 10", "ayuda") else ""


def jid_normalizado(valor):
    partes = re.fullmatch(r"(\d+)(?::\d+)?@(s\.whatsapp\.net|c\.us|lid)", str(valor or "").strip())
    if not partes:
        return ""
    identificador, dominio = partes.groups()
    if dominio == "lid":
        return identificador + "@lid"
    telefono = numero(identificador)
    return telefono + "@s.whatsapp.net" if telefono else ""


def destino_autorizado(clave):
    remoto = str(clave.get("remoteJid") or "").strip()
    if remoto.endswith("@g.us"):
        return (remoto, "ok") if remoto in GRUPOS_AUTORIZADOS else ("", "ignored_group")
    jid = jid_normalizado(remoto)
    alterno = jid_normalizado(clave.get("remoteJidAlt"))
    if jid.endswith("@s.whatsapp.net"):
        return (jid, "ok") if jid.split("@", 1)[0] in NUMEROS_AUTORIZADOS else ("", "ignored_contact")
    if jid.endswith("@lid"):
        if alterno.endswith("@s.whatsapp.net"):
            return (alterno, "ok") if alterno.split("@", 1)[0] in NUMEROS_AUTORIZADOS else ("", "ignored_contact")
        if jid.split("@", 1)[0] in LIDS_AUTORIZADOS:
            return jid, "ok"
    return "", "ignored_contact"


@app.before_request
def comprobar_webhook():
    if request.path == "/webhook":
        firma = request.headers.get(WEBHOOK_HEADER, "")
        if not hmac.compare_digest(firma, WEBHOOK_FIRMA):
            return jsonify(status="unauthorized_webhook"), 401


def enviar_whatsapp(destino, texto):
    try:
        r = requests.post(f"{EVOLUTION_URL}/message/sendText/{quote(INSTANCE_NAME, safe='')}",
                          headers={"apikey": API_KEY}, json={"number": destino, "text": texto}, timeout=(4, 15))
        r.raise_for_status()
        data = r.json()
        return isinstance(data, dict) and bool((data.get("key") or {}).get("id"))
    except (requests.RequestException, ValueError):
        print("[SALIDA] Evolution no confirmó el envío.", flush=True)
        return False


def obtener_datos_bd(forzar=False):
    with CACHE_LOCK:
        if not forzar and CACHE_BD["data"] is not None and time.time() - CACHE_BD["ts"] < CACHE_TTL:
            return CACHE_BD["data"]
        inicio = time.monotonic()
        try:
            r = requests.get(APPS_SCRIPT_URL, params={"token": TOKEN_SECRETO}, timeout=(4, 20))
            r.raise_for_status()
            data = r.json()
            if not isinstance(data, dict) or data.get("ok") is not True or not isinstance(data.get("filas"), list):
                raise ValueError("Google devolvió un formato inesperado.")
            if not all(isinstance(f, dict) for f in data["filas"]):
                raise ValueError("Google devolvió filas inválidas.")
            CACHE_BD.update(data=data, ts=time.time())
            DATOS.update(estado="lectura correcta", filas=len(data["filas"]), ultima_lectura=datetime.now(ZONA_LIMA).isoformat(timespec="seconds"))
            print(f"[BD] Datos actualizados en {time.monotonic() - inicio:.1f}s ({len(data['filas'])} filas)", flush=True)
            return data
        except Exception:
            DATOS["estado"] = "error en la última lectura de Google"
            raise


def precargar_bd():
    time.sleep(2)
    try:
        print("[INIT] Pre-calentando conexión con Google Apps Script...", flush=True)
        obtener_datos_bd(forzar=True)
    except Exception as exc:
        print(f"[INIT] La precarga de Google falló ({type(exc).__name__}). Se volverá a consultar al recibir un comando.", flush=True)


def icono_semaforo(avance):
    if avance is None:
        return "⚪"
    return "🟢" if avance >= 0.90 else ("🟡" if avance >= 0.75 else "🔴")


def generar_mensaje_demo(solo_top=False, forzar_bd=False):
    payload = obtener_datos_bd(forzar=forzar_bd)
    filas = payload.get("filas", [])
    urbano = [f for f in filas if f.get("segmento") == "URBANO"]
    if not urbano:
        return "⚠️ No hay registros urbanos en BD_GENERAL."

    consultado = payload.get("consultado") or max((str(f.get("updated_at_lima") or "") for f in urbano), default="")
    try:
        fecha_str = datetime.strptime(consultado, "%Y-%m-%d %H:%M:%S").strftime("%d/%m/%Y %H:%M:%S")
    except Exception:
        fecha_str = consultado

    en_gestion = [f for f in urbano if f.get("cierre") in ("Cerrada", "Pendiente")]
    cancelados = sum(1 for f in urbano if f.get("cierre") == "Excluida")
    fuera = sum(1 for f in urbano if f.get("cierre") not in ("Cerrada", "Pendiente", "Excluida"))

    total = len(en_gestion)
    cerradas = sum(1 for f in en_gestion if f.get("cierre") == "Cerrada")
    pendientes_tot = sum(1 for f in en_gestion if f.get("cierre") == "Pendiente")
    en_ruta = sum(1 for f in en_gestion if f.get("cierre") == "Pendiente" and str(f.get("estado") or "").upper() == "INTRANSIT")
    pend_sin_ruta = pendientes_tot - en_ruta
    motivadas = sum(1 for f in en_gestion if str(f.get("estado") or "").upper() == "INCIDENCE")
    efectivas = sum(1 for f in en_gestion if str(f.get("estado") or "").upper() == "DELIVERED")

    avance = (cerradas / total) if total else 0.0
    efectividad = (efectivas / total) if total else 0.0

    por_aliado = {}
    for f in en_gestion:
        u = f.get("aliado") or "Sin dato"
        if u not in por_aliado:
            por_aliado[u] = {
                "unidad": u, "total": 0, "cerradas": 0, "pendientes": 0,
                "en_ruta": 0, "inicio": None, "primera": None
            }
        rec = por_aliado[u]
        rec["total"] += 1
        st = str(f.get("estado") or "").upper()
        if f.get("cierre") == "Cerrada":
            rec["cerradas"] += 1
        else:
            rec["pendientes"] += 1
            if st == "INTRANSIT":
                rec["en_ruta"] += 1

        fecha = str(f.get("updated_at_lima") or "")
        if len(fecha) == 19 and f.get("dia") != "AYER":
            if st == "INTRANSIT" and str(f.get("servicio_id")) != "174":
                if not rec["inicio"] or fecha < rec["inicio"]:
                    rec["inicio"] = fecha
            if st == "DELIVERED":
                if not rec["primera"] or fecha < rec["primera"]:
                    rec["primera"] = fecha

    sin_asignar_pend = por_aliado.get("Sin asignar", {}).get("pendientes", 0)
    candidatos = [
        v for v in por_aliado.values()
        if v["pendientes"] > 0 and v["unidad"] != "Sin asignar"
    ]
    candidatos.sort(key=lambda x: (-x["pendientes"], x["unidad"]))
    top = candidatos[:10]

    tabla_lineas = ["ALIADO               H.INI 1.GES  PEND  RUTA CUMPL  %RUTA"]
    for u in top:
        nombre = (u["unidad"][:19] + "…") if len(u["unidad"]) > 20 else u["unidad"].ljust(20)
        h_ini = u["inicio"][11:16] if u["inicio"] else "–"
        h_ges = u["primera"][11:16] if u["primera"] else "–"
        pend_sr = u["pendientes"] - u["en_ruta"]
        av = (u["cerradas"] / u["total"]) if u["total"] else 0.0
        ico = icono_semaforo(av)
        tabla_lineas.append(
            f"{nombre} {h_ini:>5} {h_ges:>5} {pend_sr:>5} {u['en_ruta']:>5} {u['cerradas']:>5}  {ico}{av*100:6.2f}%"
        )

    bloque_tabla = "```\n" + "\n".join(tabla_lineas) + "\n```"

    if solo_top:
        return (
            f"🏆 *Top {len(top)} aliados con más pendientes (pendientes + en ruta):*\n"
            f"{bloque_tabla}\n"
            f"Sin asignar (sin courier, fuera del Top): {sin_asignar_pend:,} pendientes"
        )

    orden_homo = ["PENDIENTE", "EN RUTA", "MOTIVADO", "ENTREGADO"]
    est_lineas = ["ESTADO             CANTIDAD", "------------------ --------"]
    for h in orden_homo:
        sub = [f for f in en_gestion if f.get("homologado") == h]
        if not sub:
            continue
        est_lineas.append(f"{h:<18} {len(sub):>8,}")
        conteo_nativo = {}
        for f in sub:
            st = str(f.get("estado") or "SIN ESTADO").upper()
            conteo_nativo[st] = conteo_nativo.get(st, 0) + 1
        if len(conteo_nativo) > 1:
            for st_name, cnt in sorted(conteo_nativo.items(), key=lambda x: (-x[1], x[0])):
                est_lineas.append(f"  {st_name:<16} {cnt:>8,}")

    bloque_estados = "```\n" + "\n".join(est_lineas) + "\n```"

    lineas = [
        "🚨 *Resumen de guías · universo urbano (ayer + hoy)*",
        "",
        f"Fecha de actualización: {fecha_str}",
        f"Guías en gestión: *{total:,}*",
        f"Pendientes: *{pend_sin_ruta:,}* · En ruta: *{en_ruta:,}*",
        f"Cumplidas: {cerradas:,} (motivadas {motivadas:,} · entregadas {efectivas:,})",
        f"Cumplimiento de ruta general: {icono_semaforo(avance)} *{avance*100:.2f}%*",
        f"Efectividad (entregadas / gestión): *{efectividad*100:.2f}%*",
        "",
        f"*Top {len(top)} aliados con más pendientes (pendientes + en ruta):*",
        bloque_tabla,
        "🟢 ≥90%  🟡 ≥75%  🔴 <75% · %RUTA = cumplidas / gestión · PEND: CONFIRMED, PICKEDUP, ATPICKUPPOINT, READY · RUTA: INTRANSIT · CUMPL: INCIDENCE + DELIVERED · H.INI: primer INTRANSIT de hoy (sin Recojo) · 1.GES: primer DELIVERED de hoy",
    ]
    if sin_asignar_pend > 0:
        lineas.append(f"Sin asignar (sin courier, fuera del Top): {sin_asignar_pend:,} pendientes")

    lineas.extend([
        "",
        "*Detalle por estado:*",
        bloque_estados,
        f"Fuera del total: {fuera:,} (retornados, cerradas de ayer y otros) · {cancelados:,} cancelados",
        "",
        f"Detalle: {DASHBOARD_URL}"
    ])
    return "\n".join(lineas)


def buscar_guia(termino):
    payload = obtener_datos_bd()
    q = termino.strip().lower()
    for r in payload.get("filas", []):
        if str(r.get("guia") or "").lower() == q or str(r.get("id") or "").lower() == q:
            return (
                f"📦 *Detalle de Guía: {r.get('guia') or r.get('id')}*\n"
                f"• *Cliente:* {r.get('cliente')}\n"
                f"• *Estado:* {r.get('homologado')} ({r.get('estado')})\n"
                f"• *Aliado:* {r.get('aliado')}\n"
                f"• *Distrito / Hub:* {r.get('distrito')} ({r.get('hub')})\n"
                f"• *Motivo:* {r.get('motivo') or '—'}\n"
                f"• *Última act.:* {r.get('updated_at_lima')}\n"
                f"• *Link:* {SHIPPING_DETAIL_URL.rstrip('/')}/{quote(str(r.get('id') or ''), safe='')}"
            )
    return f"🔍 No encontré la guía *{termino}* en el universo actual (ayer + hoy)."


def obtener_reporte_en_vivo(comando):
    try:
        if comando in ["estado", "reporte", "resumen"]:
            return generar_mensaje_demo(solo_top=False)
        elif comando == "top 10":
            return generar_mensaje_demo(solo_top=True)
        elif comando.startswith("guia "):
            return buscar_guia(comando.replace("guia ", "", 1).strip())
        else:
            return (
                "🤖 *Asistente Logístico Demo*\n"
                "Comandos disponibles:\n"
                "• *estado* — Resumen general + Top 10 + Estados\n"
                "• *top 10* — Ranking de aliados con más pendientes\n"
                "• *guia [código]* — Consultar estado de una guía"
            )
    except Exception as exc:
        print(f"[DATOS] La consulta falló ({type(exc).__name__}).", flush=True)
        return "⚠️ No pude actualizar los datos de Google en este momento. Vuelve a enviar el comando en unos segundos."


def tarea_horaria():
    if not GRUPO_AUTOMATICO:
        return
    ahora = datetime.now(ZONA_LIMA)
    if 10 <= ahora.hour <= 22:
        print(f"[AUTO] Enviando reporte horario ({ahora.strftime('%H:%M')}) a {GRUPO_AUTOMATICO}...")
        enviar_whatsapp(GRUPO_AUTOMATICO, generar_mensaje_demo(solo_top=False, forzar_bd=True))


def procesar_comando_async(destino, comando):
    try:
        print(f"[COMANDO] Ejecutando {nombre_comando({'conversation': comando})} en un chat autorizado.", flush=True)
        enviar_whatsapp(destino, "⏳ Consultando MONITOR MONITOR en tiempo real...")
        enviar_whatsapp(destino, obtener_reporte_en_vivo(comando))
    except Exception as exc:
        print(f"[COMANDO] No se completó la respuesta ({type(exc).__name__}).", flush=True)
    finally:
        with ESTADO_LOCK:
            CHATS_EN_PROCESO.discard(destino)
            ULTIMO_ENVIO_CHAT[destino] = time.time()


def procesar_entrada(data):
    if not isinstance(data, dict) or not isinstance(data.get("key"), dict):
        return "invalid_message"
    clave = data["key"]
    if clave.get("fromMe") is True:
        return "fromMe"
    if clave.get("fromMe") is not False:
        return "invalid_message"
    ts = segundos_whatsapp(data.get("messageTimestamp"))
    if ts is None or ts <= 0 or ts > time.time() + 60:
        return "invalid_timestamp"
    if time.time() - ts > MAX_AGE_SECONDS or ts < int(ARRANQUE_TS) - 10:
        return "ignored_old_or_preboot"
    destino, estado = destino_autorizado(clave)
    if not destino:
        return estado
    texto = texto_mensaje(data.get("message"))
    if not texto:
        return "no_text"
    if not nombre_comando(data.get("message")):
        return "ignored_command"
    msg_id = str(clave.get("id") or "").strip()
    if not msg_id:
        return "invalid_message"
    huella = INSTANCE_NAME + "|" + destino + "|" + msg_id
    with ESTADO_LOCK:
        if huella in MENSAJES_PROCESADOS or msg_id in MENSAJES_PROCESADOS:
            return "duplicate"
        if destino in CHATS_EN_PROCESO:
            return "busy_chat"
        if time.time() - ULTIMO_ENVIO_CHAT.get(destino, 0) < CHAT_COOLDOWN_SECONDS:
            return "cooldown_chat"
        CHATS_EN_PROCESO.add(destino)
        MENSAJES_PROCESADOS[huella] = None
        while len(MENSAJES_PROCESADOS) > 2000:
            MENSAJES_PROCESADOS.popitem(last=False)
        guardar_ids_vistos()
    try:
        threading.Thread(target=procesar_comando_async, args=(destino, texto.lower()), daemon=True).start()
    except RuntimeError:
        with ESTADO_LOCK:
            CHATS_EN_PROCESO.discard(destino)
            MENSAJES_PROCESADOS.pop(huella, None)
            guardar_ids_vistos()
        raise
    return "ok"


@app.post("/webhook")
def webhook():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(status="invalid_payload"), 400
    evento = str(data.get("event") or "").lower().replace("_", ".")
    if evento != "messages.upsert":
        return jsonify(status="ignored_event")
    if data.get("instance") != INSTANCE_NAME:
        return jsonify(status="ignored_instance")
    mensajes = data.get("data")
    if not isinstance(mensajes, list):
        return jsonify(status=procesar_entrada(mensajes))
    resultados = [procesar_entrada(m) for m in mensajes]
    return jsonify(status="batch" if resultados else "invalid_message", results=resultados)
