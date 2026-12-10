import json
import re
import time

import requests

from arranque import RAIZ, Esperar, api, bot, docker, webhook_valido


INSPECCION = r"""
const fs=require('node:fs');
const path=require('node:path');
const crypto=require('node:crypto');
const env={...process.env};
try {
  const archivo=require('dotenv').parse(fs.readFileSync(path.join(process.cwd(),'.env')));
  for(const [k,v] of Object.entries(archivo)) if(env[k]===undefined) env[k]=v;
} catch {}
const dato={baileys:null,manejador_status:null,huella_receptor:null,
  hora_epoch:Math.floor(Date.now()/1000),guarda_mensajes:null,webhook_global:null};
function bandera(k){
  const v=String(env[k]||'').trim().toLowerCase();
  return v==='true'?true:v==='false'?false:null;
}
dato.guarda_mensajes=bandera('DATABASE_SAVE_DATA_NEW_MESSAGE');
dato.webhook_global=bandera('WEBHOOK_GLOBAL_ENABLED');
try {
  let dir=path.dirname(require.resolve('baileys'));
  for(let i=0;i<6;i++,dir=path.dirname(dir)) {
    const paquete=path.join(dir,'package.json');
    if(!fs.existsSync(paquete)) continue;
    const p=JSON.parse(fs.readFileSync(paquete,'utf8'));
    if(p.name!=='baileys' && p.name!=='@whiskeysockets/baileys') continue;
    dato.baileys=/^[0-9A-Za-z.+-]{1,64}$/.test(p.version)?p.version:null;
    const fuente=fs.readFileSync(path.join(dir,'lib/Socket/messages-recv.js'),'utf8');
    dato.manejador_status=/\.on\(\s*(['"])CB:status\1/.test(fuente);
    dato.huella_receptor=crypto.createHash('sha256').update(fuente).digest('hex');
    break;
  }
} catch {}
process.stdout.write(JSON.stringify(dato));
"""

SQL = """
BEGIN READ ONLY;
SET LOCAL statement_timeout = '3s';
SELECT json_build_object(
  'estado_entrante_mas_reciente_epoch', max(m."messageTimestamp") FILTER (WHERE m.key->>'fromMe' = 'false'),
  'estados_entrantes_ultimos_10_minutos', count(*) FILTER (
    WHERE m.key->>'fromMe' = 'false' AND m."messageTimestamp" >= extract(epoch FROM now())::bigint - 600),
  'estado_propio_mas_reciente_epoch', max(m."messageTimestamp") FILTER (WHERE m.key->>'fromMe' = 'true'),
  'estados_propios_ultimos_10_minutos', count(*) FILTER (
    WHERE m.key->>'fromMe' = 'true' AND m."messageTimestamp" >= extract(epoch FROM now())::bigint - 600))
FROM "Message" m JOIN "Instance" i ON i.id = m."instanceId"
WHERE i.name = :'instancia'
  AND lower(trim(coalesce(m.message->>'conversation', m.message#>>'{extendedTextMessage,text}',
      m.message#>>'{ephemeralMessage,message,conversation}',
      m.message#>>'{ephemeralMessage,message,extendedTextMessage,text}', ''))) = 'estado';
COMMIT;
"""


def analizar_registro(texto):
    patrones = dict(
        errores_stream=r"stream errored out|Stream Errored \(ack\)",
        fallos_descifrado=r"Bad MAC|failed to decrypt|No matching sessions|SessionError|Invalid PreKey|No session record",
        fallos_sincronizacion=r"Invalid patch mac|failed to sync state",
        rechazos_webhook=r"(?:statusCode\s*[:=]\s*|HTTP\s+|status code\s+)(?:401|403|404)\b",
        conexion_webhook=r"ECONNREFUSED|ECONNRESET|ETIMEDOUT|ECONNABORTED",
        errores_base_datos=r"PrismaClientKnownRequestError|PrismaClientUnknownRequestError|database.*unreachable",
        tipo_invalido=r"TypeError|UnhandledPromiseRejection",
        entregas_tras_reintentos=r"Sucesso no envio ap[oó]s \d+ tentativas",
        texto_estado_en_registro=r"conversation\s*:\s*['\"]estado['\"]",
    )
    resultado = {k: len(re.findall(p, texto, flags=re.I)) for k, p in patrones.items()}
    fechas = re.findall(r"(?m)^(\d{4}-\d{2}-\d{2}T[0-9:.]+Z)\s", texto)
    resultado["primera_linea_utc"] = min(fechas) if fechas else None
    resultado["ultima_linea_utc"] = max(fechas) if fechas else None
    resultado["stream_con_status"] = 0
    for coincidencia in re.finditer(patrones["errores_stream"], texto, flags=re.I):
        ventana = texto[max(0, coincidencia.start()-300):coincidencia.end()+1200]
        if re.search(r"[\"']?class[\"']?\s*[:=]\s*[\"']status[\"']", ventana, flags=re.I):
            resultado["stream_con_status"] += 1
    return resultado


def leer_salud():
    campos = ("comandos_nuevos", "eventos", "eventos_antiguos", "eventos_propios", "ultima_entrada",
              "ultimo_estado_entrante", "ultimo_estado_propio", "reconexion", "estado", "whatsapp", "webhook_global_efectivo", "motor_whatsapp")
    try:
        r = requests.get("http://127.0.0.1:5000/salud", timeout=(2, 10))
        r.raise_for_status()
        datos = r.json()
        if isinstance(datos, dict):
            return {k: datos[k] for k in campos if k in datos}
    except (requests.RequestException, ValueError):
        pass
    return {"estado": "No se pudo consultar el bot abierto en el puerto 5000."}


def recoger():
    informe = {"hora_epoch": int(time.time()), "salud_python": leer_salud()}
    try:
        estado = api("instance/connectionState") or {}
        informe["estado_evolution"] = (estado.get("instance") or {}).get("state")
        informe["webhook_coincide"] = webhook_valido(api("webhook/find"))
    except Esperar as exc:
        informe["consulta_api"] = str(exc)
    try:
        r = docker("exec", "evolution_api", "node", "-e", INSPECCION, limite=10)
        if r.returncode:
            raise ValueError
        informe["motor_whatsapp"] = json.loads(r.stdout)
    except (Esperar, ValueError):
        informe["motor_whatsapp"] = {"estado": "No se pudo leer la versión de Baileys."}
    try:
        r = docker("logs", "--since", "24h", "--tail", "5000", "--timestamps", "evolution_api", limite=10)
        informe["registro_evolution"] = analizar_registro(r.stdout + "\n" + r.stderr) if not r.returncode else {"estado": "No se pudo leer el registro."}
    except Esperar:
        informe["registro_evolution"] = {"estado": "No se pudo leer el registro."}
    try:
        r = docker("exec", "-i", "evolution_postgres", "sh", "-c",
                   'exec psql -XqAt -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"',
                   "psql", "-v", "instancia=" + bot.INSTANCE_NAME, entrada=SQL, limite=6)
        if r.returncode:
            raise ValueError
        informe["estados_guardados"] = json.loads(r.stdout)
    except (Esperar, ValueError):
        informe["estados_guardados"] = {"estado": "No se pudo consultar el historial de Evolution."}
    return informe


def main():
    print("[DIAGNOSTICO] Leyendo la recepción, la versión de Baileys y el registro de Evolution...", flush=True)
    informe = recoger()
    archivo = RAIZ / "diagnostico.json"
    archivo.write_text(json.dumps(informe, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[DIAGNOSTICO] Informe guardado en " + str(archivo), flush=True)
    print("Abre diagnostico.json y copia su contenido en el chat.", flush=True)


if __name__ == "__main__":
    main()
