import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import quote

import requests
from flask import request
from waitress import create_server


RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))
from configuracion import preparar

try:
    preparar()
except (OSError, ValueError, EOFError) as exc:
    sys.exit("[CONFIGURACION] " + str(exc))
import bot


AJUSTES = dict(rejectCall=False, groupsIgnore=False, alwaysOnline=True,
               readMessages=False, readStatus=False, syncFullHistory=False)
DESTINO = os.getenv("WEBHOOK_URL") or "http://host.docker.internal:5000/webhook"
LOCK = threading.Lock()
diagnostico = dict(eventos=0, eventos_antiguos=0, eventos_propios=0, comandos_nuevos=0,
                   ultimo_estado_entrante=None, reconexion="pendiente", estado="iniciando",
                   salida_evolution="sin intentar")
COMPOSE = RAIZ / "infra/docker-compose.yml"
REGISTRO = logging.getLogger("arranque_demo")
REGISTRO.propagate = False
desktop_iniciado = False
proxima_lectura_historial = 0.0
proximo_aviso_antiguos = 0.0
proxima_instalacion = 0.0
imagen_existente = None
motor_revisado = False
reinicio_motor_solicitado = False
siguiente_reinicio_motor = 0.0


def aviso(texto):
    print(texto, flush=True)
    if REGISTRO.handlers:
        REGISTRO.info(texto)


def imprimir_del_bot(*args, **kwargs):
    # El webhook contabiliza y agrupa este aviso para que el historial no tape un comando nuevo.
    if args and isinstance(args[0], str) and args[0].startswith("[IGNORADO ANTIGUO] ts="):
        return
    print(*args, **kwargs)


def sesion(texto):
    with LOCK:
        diagnostico["reconexion"] = texto
    aviso("[SESION] " + texto)


class Esperar(RuntimeError):
    pass


def docker(*args, entrada=None, limite=12):
    try:
        entorno = os.environ.copy()
        if imagen_existente:
            entorno["EVOLUTION_IMAGE"] = imagen_existente
        return subprocess.run(["docker", *args], input=entrada, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=limite, check=False, env=entorno)
    except (OSError, subprocess.TimeoutExpired):
        raise Esperar("Docker Desktop no responde. Comprueba que esté abierto.") from None


def levantar():
    global desktop_iniciado, proxima_instalacion, imagen_existente
    try:
        disponible = docker("info", "--format", "{{.ServerVersion}}").returncode == 0
    except Esperar:
        disponible = False
    if not disponible:
        if os.name == "nt" and not desktop_iniciado:
            rutas = (Path(os.getenv("ProgramFiles", "")) / "Docker/Docker/Docker Desktop.exe",
                     Path(os.getenv("LOCALAPPDATA", "")) / "Programs/DockerDesktop/Docker Desktop.exe")
            for ruta in rutas:
                if ruta.is_file():
                    subprocess.Popen([str(ruta)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    desktop_iniciado = True
                    break
        raise Esperar("Esperando el motor de Docker Desktop.")
    faltan = []
    existentes = []
    for nombre, servicio in (("evolution_postgres", "postgres"), ("evolution_api", "evolution-api")):
        fmt = ('{{index .Config.Labels "com.docker.compose.service"}}|{{.State.Status}}|'
               '{{if .State.Health}}{{.State.Health.Status}}{{end}}')
        r = docker("inspect", "--type", "container", "--format", fmt, nombre)
        if r.returncode:
            faltan.append(servicio)
            continue
        partes = r.stdout.strip().split("|")
        if len(partes) != 3 or partes[0] != servicio:
            raise Esperar(f"Revisa a qué proyecto de Compose pertenece {nombre}.")
        existentes.append(nombre)
        if nombre == "evolution_api" and imagen_existente is None:
            imagen = docker("inspect", "--type", "container", "--format", "{{.Config.Image}}", nombre)
            if not imagen.returncode and imagen.stdout.strip():
                imagen_existente = imagen.stdout.strip()
        estado, salud = partes[1:]
        if estado in ("exited", "created"):
            if docker("start", nombre).returncode:
                raise Esperar(f"Docker no pudo iniciar {nombre}. Revisa sus registros.")
            raise Esperar(f"Iniciando {nombre} con su volumen actual.")
        if estado != "running" or (salud and salud != "healthy"):
            raise Esperar(f"Esperando {nombre} ({estado}, {salud or 'sin indicador'}).")
    if faltan:
        if time.monotonic() < proxima_instalacion:
            raise Esperar("Esperando la preparación de los contenedores de Docker.")
        if not os.getenv("POSTGRES_PASSWORD"):
            raise Esperar("Completa POSTGRES_PASSWORD en .env para preparar Docker en este equipo.")
        proyecto = os.getenv("DOCKER_COMPOSE_PROJECT", "proyectowhatsappbussiness")
        if existentes:
            r = docker("inspect", "--type", "container", "--format",
                       '{{index .Config.Labels "com.docker.compose.project"}}', existentes[0])
            proyecto = r.stdout.strip() if not r.returncode else ""
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", proyecto):
            raise Esperar("Revisa el proyecto de Compose de los contenedores existentes.")
        proxima_instalacion = time.monotonic() + 60
        aviso("[DOCKER] Preparando los servicios que faltan. La primera descarga puede tardar.")
        r = docker("compose", "--env-file", str(RAIZ / ".env"), "-p", proyecto, "-f", str(COMPOSE),
                   "up", "-d", "--no-recreate", limite=60)
        if r.returncode:
            raise Esperar("Docker no terminó de preparar los servicios. Revisa la descarga de imágenes en Docker Desktop.")
        raise Esperar("Esperando la disponibilidad de PostgreSQL y Evolution.")


def api(ruta, cuerpo=None, *, instancia=True, consulta=None, ausente=False):
    base = bot.EVOLUTION_URL.rstrip("/")
    sufijo = "/" + quote(bot.INSTANCE_NAME, safe="") if instancia else ""
    try:
        r = requests.request("GET" if cuerpo is None else "POST", f"{base}/{ruta}{sufijo}", params=consulta,
                             json=cuerpo, headers={"apikey": bot.API_KEY}, timeout=(4, 15), allow_redirects=False)
    except requests.RequestException as exc:
        raise Esperar(f"{ruta}: Evolution no responde ({type(exc).__name__}).") from None
    if r.status_code == 404 and ausente:
        return None
    if not 200 <= r.status_code < 300:
        nota = " Revisa la clave de Evolution." if r.status_code in (401, 403) else ""
        raise Esperar(f"{ruta}: HTTP {r.status_code}.{nota}")
    try:
        return r.json() if r.content.strip() else None
    except ValueError:
        raise Esperar(f"{ruta}: respuesta inesperada de Evolution.") from None


def revisar_motor_whatsapp():
    global motor_revisado, reinicio_motor_solicitado, siguiente_reinicio_motor
    if motor_revisado:
        return
    programa = (RAIZ / "infra/baileys-status.cjs").read_text(encoding="utf-8")
    r = docker("exec", "-u", "0", "-i", "evolution_api", "node", "-", "--aplicar", entrada=programa, limite=15)
    try:
        estado = json.loads(r.stdout)
        if (r.returncode or not isinstance(estado, dict)
                or estado.get("estado") not in ("listo", "aplicado", "no_aplicable")
                or not isinstance(estado.get("necesita_reinicio"), bool)):
            raise ValueError
    except ValueError:
        raise Esperar("No se pudo completar la comprobación de Baileys. Ejecuta Verificar_Bot para recoger el diagnóstico.") from None
    if estado.get("necesita_reinicio") is True:
        if time.monotonic() < siguiente_reinicio_motor:
            raise Esperar("Esperando a que Evolution cargue la corrección de Baileys.")
        siguiente_reinicio_motor = time.monotonic() + 120
        reinicio_motor_solicitado = True
        with LOCK:
            diagnostico["motor_whatsapp"] = "Corrección CB:status aplicada. Reinicio solicitado."
            diagnostico["reconexion"] = "Reinicio del contenedor Evolution solicitado para cargar la corrección."
        aviso("[MOTOR] Corrección CB:status preparada. Reiniciando el contenedor Evolution para cargarla.")
        resultado = docker("restart", "evolution_api", limite=60)
        if resultado.returncode:
            raise Esperar("Docker no confirmó el reinicio de Evolution. Se comprobará su proceso nuevamente.")
        raise Esperar("Esperando a Evolution después de cargar la corrección CB:status.")
    motor_revisado = True
    if estado["estado"] == "no_aplicable":
        mensaje = "El receptor de Baileys difiere del revisado. Diagnóstico disponible con Verificar_Bot."
    else:
        mensaje = "Manejador CB:status disponible en el receptor de WhatsApp."
    with LOCK:
        diagnostico["motor_whatsapp"] = mensaje
        if reinicio_motor_solicitado:
            diagnostico["reconexion"] = "El proceso de Evolution se renovó para cargar la corrección."
    aviso("[MOTOR] " + mensaje)


def webhook_valido(hook):
    return (isinstance(hook, dict) and hook.get("enabled") is True and hook.get("url") == DESTINO
            and hook.get("webhookByEvents", hook.get("byEvents")) is False
            and isinstance(hook.get("events"), list) and set(hook["events"]) == {"MESSAGES_UPSERT"}
            and isinstance(hook.get("headers"), dict)
            and hook["headers"].get(bot.WEBHOOK_HEADER) == bot.WEBHOOK_FIRMA)


def configurar():
    actual = api("webhook/find", ausente=True) or {}
    if not webhook_valido(actual):
        mismo = actual.get("url") == DESTINO
        datos = dict(enabled=True, url=DESTINO, byEvents=False, base64=False, events=["MESSAGES_UPSERT"])
        if mismo and actual.get("headers"):
            datos["headers"] = dict(actual["headers"])
        datos.setdefault("headers", {})[bot.WEBHOOK_HEADER] = bot.WEBHOOK_FIRMA
        api("webhook/set", {"webhook": datos})
        if not webhook_valido(api("webhook/find")):
            raise Esperar("Evolution todavía no confirma el webhook de esta instancia.")
    if bot.GRUPOS_AUTORIZADOS:
        grupos = api("settings/find", ausente=True) or {}
        if grupos.get("groupsIgnore") is not False:
            nuevos = {k: grupos.get(k, valor) for k, valor in AJUSTES.items()}
            nuevos.update({k: grupos[k] for k in ("msgCall", "wavoipToken") if isinstance(grupos.get(k), str)})
            nuevos["groupsIgnore"] = False
            api("settings/set", nuevos)
            if (api("settings/find") or {}).get("groupsIgnore") is not False:
                raise Esperar("Evolution aún tiene deshabilitada la recepción de grupos.")


SONDA = """
const axios=require('axios');
const fs=require('node:fs');
const cfg=JSON.parse(fs.readFileSync(0,'utf8'));
const url=process.argv[1];
axios.create({baseURL:url,headers:cfg.h,timeout:5000,maxRedirects:0,validateStatus:()=>true})
 .post('',{event:'demo.prueba_arranque',data:{}})
 .then(r=>{if(r.status!==200 || r.data?.status!=='ignored_event')process.exitCode=1;
   else {const v=process.env.WEBHOOK_GLOBAL_ENABLED;
     process.stdout.write(JSON.stringify({global:String(v||'').trim().toLowerCase()==='true',mismaClave:process.env.AUTHENTICATION_API_KEY===cfg.k}));}})
 .catch(()=>{process.exitCode=2});
"""


def probar_receptor():
    hook = api("webhook/find") or {}
    if not webhook_valido(hook):
        raise Esperar("La configuración del webhook cambió antes de la prueba.")
    r = docker("exec", "-i", "evolution_api", "node", "-e", SONDA, DESTINO,
               entrada=json.dumps({"h": hook.get("headers") or {}, "k": bot.API_KEY}))
    if r.returncode:
        raise Esperar("La petición de Axios desde Evolution no alcanzó el bot original. Revisa puerto 5000 y firewall.")
    try:
        configuracion = json.loads(r.stdout)
        if not isinstance(configuracion.get("global"), bool):
            raise ValueError
        return configuracion
    except (ValueError, AttributeError):
        raise Esperar("La prueba de configuración dentro de Evolution no se pudo interpretar.") from None


def corregir_global(misma_clave):
    if not misma_clave:
        return False
    fmt = '{{index .Config.Labels "com.docker.compose.project"}}|{{.Config.Image}}|{{.Image}}'
    api_info = docker("inspect", "--type", "container", "--format", fmt, "evolution_api")
    pg_info = docker("inspect", "--type", "container", "--format", fmt, "evolution_postgres")
    if api_info.returncode or pg_info.returncode:
        return False
    partes = api_info.stdout.strip().split("|")
    if len(partes) != 3:
        return False
    proyecto, imagen, huella = partes
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", proyecto) or pg_info.stdout.strip().split("|")[0] != proyecto:
        return False
    imagen_local = docker("image", "inspect", "--format", "{{.Id}}", imagen)
    if imagen_local.returncode or not huella or imagen_local.stdout.strip() != huella:
        return False
    def entorno_de(*args):
        info = docker(*args, "--format", "{{json .Config.Env}}", imagen if args[0] == "image" else "evolution_api")
        if info.returncode:
            return None
        return dict(par.split("=", 1) for par in json.loads(info.stdout) if "=" in par)
    try:
        entorno_imagen = entorno_de("image", "inspect")
        entorno_actual = entorno_de("inspect", "--type", "container")
        res = docker("compose", "--env-file", str(RAIZ / ".env"), "-p", proyecto, "-f", str(COMPOSE), "config", "--format", "json")
        if res.returncode or entorno_imagen is None or entorno_actual is None:
            return False
        modelo = json.loads(res.stdout)
        servicio = modelo["services"]["evolution-api"]
        ambiente = servicio["environment"]
        if servicio.get("image") != imagen or str(ambiente.get("WEBHOOK_GLOBAL_ENABLED")).lower() != "false":
            return False
        esperado = {**entorno_imagen, **ambiente}
        claves = esperado.keys() | entorno_actual.keys()
        if any(esperado.get(k) != entorno_actual.get(k) for k in claves if not k.startswith("WEBHOOK_")):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    # El archivo original debe resolver a los dos volúmenes que ya están montados.
    def volumen(contenedor, destino):
        formato = '{{range .Mounts}}{{.Type}}|{{.Destination}}|{{.Name}}{{println}}{{end}}'
        consulta = docker("inspect", "--type", "container", "--format", formato, contenedor)
        filas = [l.split("|") for l in consulta.stdout.splitlines() if l.strip()]
        if consulta.returncode or len(filas) != 1:
            return None
        fila = filas[0]
        if len(fila) == 3 and fila[:2] == ["volume", destino]:
            return fila[2]
        return None
    def volumen_previsto(nombre_servicio, destino):
        montajes = modelo["services"].get(nombre_servicio, {}).get("volumes", [])
        if len(montajes) == 1 and montajes[0].get("type") == "volume" and montajes[0].get("target") == destino:
            return modelo.get("volumes", {}).get(montajes[0].get("source"), {}).get("name")
        return None
    api_vol = volumen_previsto("evolution-api", "/evolution/instances")
    pg_vol = volumen_previsto("postgres", "/var/lib/postgresql/data")
    if (not api_vol or not pg_vol or volumen("evolution_api", "/evolution/instances") != api_vol or
            volumen("evolution_postgres", "/var/lib/postgresql/data") != pg_vol):
        return False
    aviso("[DOCKER] El contenedor tiene el webhook global activo aunque el archivo dice false. Aplicando Compose a Evolution.")
    r = docker("compose", "--env-file", str(RAIZ / ".env"), "-p", proyecto, "-f", str(COMPOSE), "up", "-d", "--no-deps",
               "--force-recreate", "--pull", "never", "evolution-api", limite=60)
    if r.returncode:
        raise Esperar("Compose no confirmó el cambio del webhook global. Se revisará el estado del contenedor.")
    return True


def identidad():
    try:
        raiz = api("", instancia=False)
        version = str(raiz.get("version") or "") if isinstance(raiz, dict) else ""
        if re.fullmatch(r"\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?", version):
            aviso(f"[EVOLUTION] Versión en ejecución {version}.")
            with LOCK:
                diagnostico["version_evolution"] = version
    except Esperar:
        pass
    try:
        lista = api("instance/fetchInstances", instancia=False, consulta={"instanceName": bot.INSTANCE_NAME})
        item = next((i for i in lista if i.get("name") == bot.INSTANCE_NAME), {}) if isinstance(lista, list) else {}
        tel = re.fullmatch(r"(\d{6,15})(?::\d+)?@s\.whatsapp\.net", item.get("ownerJid") or "")
        if tel:
            aviso(f"[CUENTA] La instancia {bot.INSTANCE_NAME} está vinculada al número que termina en {tel[1][-4:]}.")
            with LOCK:
                diagnostico["cuenta_terminacion"] = tel[1][-4:]
        else:
            aviso("[CUENTA] Evolution no informó el número vinculado. Puedes verlo en Manager.")
    except Esperar:
        aviso("[CUENTA] Número vinculado sin confirmar.")


def supervisar():
    anterior = None
    reinicio_pendiente = True
    siguiente_conexion = 0.0
    identificada = False
    global_revisado = False
    comandos_previos = 0
    comandos_al_reconectar = 0
    ultima_revision = time.time()
    intervalo = 6
    while True:
        if time.time() - ultima_revision > intervalo + 120:
            reinicio_pendiente = True
            comandos_al_reconectar = comandos_previos
            identificada = False
            aviso("[SESION] Se detectó una pausa prolongada. Comprobando la recepción al reanudar.")
        ultima_revision = time.time()
        intervalo = 6
        try:
            levantar()
            revisar_motor_whatsapp()
            if reinicio_motor_solicitado:
                reinicio_pendiente = False
            conexion = api("instance/connectionState", ausente=True)
            if conexion is None:
                lista = api("instance/fetchInstances", instancia=False, consulta={"instanceName": bot.INSTANCE_NAME})
                if not isinstance(lista, list) or any(i.get("name") == bot.INSTANCE_NAME for i in lista):
                    raise Esperar("Evolution aún no informa el estado de la instancia configurada.")
                api("instance/create", {"instanceName": bot.INSTANCE_NAME, "integration": "WHATSAPP-BAILEYS",
                                        "qrcode": True, "groupsIgnore": False}, instancia=False)
                raise Esperar("Instancia preparada. Abre http://localhost:8080/manager y vincula WhatsApp por QR.")
            instancia = (conexion or {}).get("instance") or {}
            if instancia.get("instanceName") != bot.INSTANCE_NAME:
                raise Esperar("Comprueba el nombre de la instancia de Evolution.")
            estado = instancia.get("state")
            with LOCK:
                diagnostico["whatsapp"] = estado or "sin confirmar"
            if estado != "open":
                if identificada:
                    reinicio_pendiente = True
                    with LOCK:
                        comandos_al_reconectar = diagnostico["comandos_nuevos"]
                identificada = False
                if estado == "close" and time.monotonic() >= siguiente_conexion:
                    siguiente_conexion = time.monotonic() + 120
                    api("instance/connect")
                raise Esperar(f"Sesión {estado or 'sin confirmar'}. Si pide QR, abre http://localhost:8080/manager y vincula WhatsApp.")
            if not identificada:
                identidad()
                identificada = True
            configurar()
            cfg = probar_receptor()
            if cfg["global"] and not global_revisado:
                global_revisado = True
                if corregir_global(cfg.get("mismaClave") is True):
                    reinicio_pendiente = False
                    sesion("Se reinició el contenedor de Evolution al aplicar su configuración.")
                    raise Esperar("Esperando a Evolution después de aplicar el valor global del ZIP.")
                aviso("[DOCKER] Global activo. Revisa las diferencias de imagen, volúmenes o configuración con Compose.")
            with LOCK:
                diagnostico["webhook_global_efectivo"] = cfg["global"]
            if reinicio_pendiente:
                with LOCK:
                    ya_recibio_comando = diagnostico["comandos_nuevos"] > comandos_al_reconectar
                if not ya_recibio_comando:
                    with bot.ESTADO_LOCK:
                        ocupado = bool(bot.CHATS_EN_PROCESO)
                    if ocupado:
                        raise Esperar("Esperando a que finalice el comando en curso antes de revisar la sesión.")
                reinicio_pendiente = False
                if ya_recibio_comando:
                    sesion("La instancia ya entregó un comando nuevo al bot.")
                else:
                    sesion("Solicitando una reconexión de la instancia existente.")
                    try:
                        resultado = api("instance/restart", {})
                    except Esperar as exc:
                        sesion(f"Reconexión sin confirmar. {exc}")
                        raise
                    if isinstance(resultado, dict) and resultado.get("instance") and not resultado.get("error"):
                        sesion("Evolution aceptó la solicitud de reconexión.")
                    else:
                        sesion("Evolution respondió sin confirmar la reconexión.")
                    raise Esperar("Esperando que la sesión se estabilice después de solicitar la reconexión.")
            mensaje = "Webhook comprobado."
            if cfg["global"]:
                mensaje += " El contenedor aún tiene el webhook global activo."
            intervalo = 45
        except Esperar as exc:
            mensaje = str(exc)
        except Exception as exc:
            mensaje = f"Error al verificar el arranque ({type(exc).__name__})."
        if mensaje != anterior:
            aviso("[ARRANQUE] " + mensaje)
            anterior = mensaje
        with LOCK:
            diagnostico["estado"] = mensaje
            comandos_previos = diagnostico["comandos_nuevos"]
        time.sleep(intervalo)


def registrar_mensaje(data, estado, instancia):
    global proximo_aviso_antiguos
    data = data if isinstance(data, dict) else {}
    clave = data.get("key")
    entrante = isinstance(clave, dict) and clave.get("fromMe") is False and instancia == bot.INSTANCE_NAME
    cmd = bot.nombre_comando(data.get("message"))
    ts = bot.segundos_whatsapp(data.get("messageTimestamp"))
    ahora = int(time.time())
    nuevo = ts is not None and max(int(bot.ARRANQUE_TS), ahora - bot.MAX_AGE_SECONDS) <= ts <= ahora + 60
    aceptado = estado == "ok" and bool(cmd) and entrante
    if estado == "ok":
        estado = f"comando aceptado ({cmd})" if aceptado else "texto sin comando"
    hora = time.strftime("%H:%M:%S")
    linea = None
    with LOCK:
        diagnostico["eventos"] += 1
        diagnostico["ultima_entrada"] = estado
        diagnostico["hora_entrada"] = hora
        if entrante and nuevo:
            if cmd == "estado":
                diagnostico["ultimo_estado_entrante"] = dict(hora=hora, resultado=estado)
            if aceptado:
                diagnostico["comandos_nuevos"] += 1
                diagnostico["ultimo_comando"] = dict(hora=hora, comando=cmd)
        if estado == "ignored_old_or_preboot":
            diagnostico["eventos_antiguos"] += 1
            if time.monotonic() >= proximo_aviso_antiguos:
                proximo_aviso_antiguos = time.monotonic() + 60
                linea = f"[HISTORIAL] Mensajes antiguos descartados desde el arranque: {diagnostico['eventos_antiguos']}."
        elif estado == "fromMe":
            diagnostico["eventos_propios"] += 1
            if nuevo and cmd == "estado":
                diagnostico["ultimo_estado_propio"] = dict(hora=hora, resultado="Evolution lo marcó como mensaje propio.")
                linea = "[PROPIO] Evolution marcó este estado como propio. Comprueba el número de la cuenta usada para la prueba."
        else:
            linea = f"[ENTRADA REAL] {estado}"
    if linea:
        aviso(linea)


@bot.app.after_request
def registrar_entrada(respuesta):
    if request.path != "/webhook" or request.method != "POST" or respuesta.status_code != 200:
        return respuesta
    datos = request.get_json(silent=True)
    if not isinstance(datos, dict) or str(datos.get("event", "")).lower().replace("_", ".") != "messages.upsert":
        return respuesta
    cuerpo = respuesta.get_json(silent=True)
    if not isinstance(cuerpo, dict):
        return respuesta
    data = datos.get("data")
    if isinstance(data, list) and isinstance(cuerpo.get("results"), list):
        for mensaje, estado in zip(data, cuerpo["results"]):
            registrar_mensaje(mensaje, estado, datos.get("instance"))
    else:
        registrar_mensaje(data, cuerpo.get("status", "sin estado"), datos.get("instance"))
    return respuesta


SQL_ESTADOS = """
BEGIN READ ONLY;
SET LOCAL statement_timeout = '3s';
SELECT count(*)::text || '|' || coalesce(max(m."messageTimestamp")::text, '')
FROM "Message" m JOIN "Instance" i ON i.id = m."instanceId"
WHERE i.name = :'instancia'
  AND m."messageTimestamp" >= greatest(:'inicio'::bigint, extract(epoch from now())::bigint - 600)
  AND m."messageTimestamp" <= extract(epoch from now())::bigint + 60
  AND m.key->>'fromMe' = 'false'
  AND lower(trim(coalesce(m.message->>'conversation', m.message#>>'{extendedTextMessage,text}',
                          m.message#>>'{ephemeralMessage,message,conversation}',
                          m.message#>>'{ephemeralMessage,message,extendedTextMessage,text}', ''))) = 'estado';
COMMIT;
"""


def revisar_historial():
    global proxima_lectura_historial
    with LOCK:
        if time.monotonic() < proxima_lectura_historial:
            return
        proxima_lectura_historial = time.monotonic() + 20
    try:
        consulta = docker("exec", "-i", "evolution_postgres", "sh", "-c",
                          'exec psql -XqAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"',
                          "psql", "-v", "instancia=" + bot.INSTANCE_NAME, "-v", "inicio=" + str(int(bot.ARRANQUE_TS)),
                          entrada=SQL_ESTADOS, limite=6)
        valores = re.fullmatch(r"(\d+)\|(\d*)", consulta.stdout.strip())
        if consulta.returncode or not valores:
            raise Esperar("Historial de Evolution sin comprobar.")
        numero = int(valores.group(1))
        if numero:
            ultimo = time.strftime("%H:%M:%S", time.localtime(int(valores.group(2))))
            detalle = f"Evolution guardó {numero} comando(s) estado entrantes. Último a las {ultimo}."
        else:
            detalle = "Sin estados entrantes guardados en esta ventana. El historial puede estar deshabilitado."
    except (Esperar, OSError, ValueError, OverflowError):
        detalle = "Historial de Evolution sin comprobar."
    with LOCK:
        diagnostico["historial_ultimos_10_min_desde_arranque"] = detalle


@bot.app.get("/salud")
def salud():
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return "", 403
    revisar_historial()
    with LOCK:
        return dict(diagnostico, servicio="demo-bot", datos=dict(bot.DATOS),
                    numeros_autorizados=sorted(bot.NUMEROS_AUTORIZADOS),
                    grupos_autorizados=sorted(bot.GRUPOS_AUTORIZADOS),
                    grupo_automatico=bot.GRUPO_AUTOMATICO)


def iniciar():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    if os.name == "nt":
        s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    else:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("0.0.0.0", 5000))
        s.listen(128)
    except OSError:
        s.close()
        sys.exit("Puerto 5000 ocupado. Cierra la ventana del bot que está abierta y vuelve a iniciar.")
    servidor = create_server(bot.app, sockets=[s], threads=8)
    try:
        archivo = RotatingFileHandler(RAIZ / "arranque.log", maxBytes=512_000, backupCount=2, encoding="utf-8")
        archivo.setFormatter(logging.Formatter("%(asctime)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"))
        REGISTRO.addHandler(archivo)
        REGISTRO.setLevel(logging.INFO)
    except OSError:
        aviso("[REGISTRO] Windows no permitió escribir arranque.log. La consola mostrará el diagnóstico.")
    bot.print = imprimir_del_bot
    bot.enviar_whatsapp = enviar_verificado
    aviso("[PYTHON] Bot Logístico Demo en el puerto 5000. Deja esta ventana abierta.")
    aviso(f"[ACCESO] {len(bot.NUMEROS_AUTORIZADOS)} número(s) y {len(bot.GRUPOS_AUTORIZADOS)} grupo(s) autorizados.")
    threading.Thread(target=supervisar, daemon=True).start()
    threading.Thread(target=bot.precargar_bd, daemon=True).start()
    threading.Thread(target=planificar, daemon=True).start()
    servidor.run()


def enviar_verificado(destino, texto):
    try:
        r = api("message/sendText", {"number": destino, "text": texto})
        estado = ("aceptado por Evolution" if isinstance(r, dict) and isinstance(r.get("key"), dict) and r["key"].get("id")
                  else "respuesta sin confirmar el ID del mensaje")
    except Esperar as exc:
        estado = str(exc)
    with LOCK:
        diagnostico["salida_evolution"] = estado
        diagnostico["ultimo_envio"] = dict(hora=time.strftime("%H:%M:%S"), resultado=estado,
                                         tipo="grupo" if destino.endswith("@g.us") else "privado")
    aviso("[SALIDA] " + estado)
    return estado == "aceptado por Evolution"


def planificar():
    def tarea():
        try:
            bot.tarea_horaria()
        except Exception as exc:
            aviso(f"[AUTO] Falló este reporte ({type(exc).__name__}). La siguiente hora sigue programada.")
    bot.schedule.every().hour.at(":05").do(tarea)
    while True:
        bot.schedule.run_pending()
        time.sleep(5)


if __name__ == "__main__":
    iniciar()
