import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from dotenv import set_key


RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))
os.environ.update(EVOLUTION_URL="http://127.0.0.1:1", EVOLUTION_API_KEY="clave-ficticia",
                  EVOLUTION_INSTANCE="Logistica", APPS_SCRIPT_URL="http://127.0.0.1:1/google",
                  APPS_SCRIPT_TOKEN="token-ficticio", DASHBOARD_URL="https://example.invalid",
                  NUMEROS_AUTORIZADOS="51900000001", LIDS_AUTORIZADOS="70000000000001",
                  GRUPOS_AUTORIZADOS="120000000000000001@g.us", GRUPO_AUTOMATICO="120000000000000001@g.us",
                  CACHE_TTL="45", CHAT_COOLDOWN_SECONDS="0", MAX_MESSAGE_AGE_SECONDS="300")
import bot
import configuracion


TELEFONO = "51900000001@s.whatsapp.net"
GRUPO = "120000000000000001@g.us"
CONSULTAR = bot.obtener_datos_bd


def fila(estado, cierre, aliado="Courier A", **otros):
    valores = dict(segmento="URBANO", cierre=cierre, estado=estado,
                homologado={"DELIVERED": "ENTREGADO", "INCIDENCE": "MOTIVADO", "INTRANSIT": "EN RUTA"}.get(estado, "PENDIENTE"),
                aliado=aliado, updated_at_lima="2026-11-25 12:30:00", dia="HOY")
    valores.update(otros)
    return valores


def datos_prueba():
    return dict(ok=True, consultado="2026-11-25 12:30:00", filas=[
        fila("DELIVERED", "Cerrada", guia="G001", id=123),
        fila("DELIVERED", "Cerrada", "Courier B"), fila("INCIDENCE", "Cerrada"),
        fila("CONFIRMED", "Pendiente"), fila("INTRANSIT", "Pendiente"),
        fila("PICKEDUP", "Pendiente", "Courier B"), fila("CANCELLED", "Excluida"),
        fila("RETURNED", "Fuera"), dict(segmento="PROVINCIA", cierre="Pendiente", estado="CONFIRMED")])


class Recepcion(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.archivo = patch.object(bot, "SEEN_IDS_FILE", Path(self.temp.name) / "ids.json")
        self.archivo.start()
        bot.MENSAJES_PROCESADOS.clear()
        bot.CHATS_EN_PROCESO.clear()
        bot.ULTIMO_ENVIO_CHAT.clear()
        bot.ARRANQUE_TS = time.time() - 1
        bot.CACHE_BD.update(data=None, ts=0)
        self.envio = patch.object(bot, "enviar_whatsapp", return_value=True)
        self.enviados = self.envio.start()
        self.datos = patch.object(bot, "obtener_datos_bd", return_value=datos_prueba())
        self.datos.start()
        self.cliente = bot.app.test_client()
        self.contador = 0

    def esperar(self):
        limite = time.monotonic() + 3
        while bot.CHATS_EN_PROCESO and time.monotonic() < limite:
            time.sleep(.01)
        self.assertFalse(bot.CHATS_EN_PROCESO, "El comando dejó el chat ocupado.")

    def tearDown(self):
        self.esperar()
        self.datos.stop()
        self.envio.stop()
        self.archivo.stop()
        self.temp.cleanup()

    def mensaje(self, jid=TELEFONO, texto="estado", **cambios):
        self.contador += 1
        mensaje = dict(key=dict(id="msg-" + str(self.contador), remoteJid=jid, fromMe=False),
                       message={"conversation": texto}, messageTimestamp=int(time.time()))
        mensaje.update(cambios)
        return mensaje

    def enviar(self, mensaje, instancia="Logistica", **campos):
        respuesta = self.cliente.post("/webhook", headers={bot.WEBHOOK_HEADER: bot.WEBHOOK_FIRMA},
                                       json=dict(event="messages.upsert", instance=instancia, data=mensaje, **campos))
        self.assertEqual(respuesta.status_code, 200)
        return respuesta.get_json()

    def comprobar_resumen(self, destino):
        self.esperar()
        self.assertEqual(len(self.enviados.call_args_list), 2)
        self.assertTrue(all(c.args[0] == destino for c in self.enviados.call_args_list))
        self.assertIn("Resumen de guías", self.enviados.call_args_list[-1].args[1])

    def test_numero_autorizado_recibe_resumen(self):
        self.assertEqual(self.enviar(self.mensaje())["status"], "ok")
        self.comprobar_resumen(TELEFONO)

    def test_lista_blanca_admite_codigo_pais_y_formato_local(self):
        for n in ("900000001", "+51 900 000 001", "51900000001"):
            self.assertEqual(configuracion.numero(n), "51900000001")
        with patch.object(bot, "NUMEROS_AUTORIZADOS", {"51900000001", "51900000002"}):
            otro = "51900000002@s.whatsapp.net"
            self.assertEqual(self.enviar(self.mensaje(otro))["status"], "ok")
            self.comprobar_resumen(otro)

    def test_grupo_autorizado_recibe_resumen_en_el_grupo(self):
        mensaje = self.mensaje(GRUPO)
        mensaje["key"]["participant"] = "51900000999@s.whatsapp.net"
        self.assertEqual(self.enviar(mensaje)["status"], "ok")
        self.comprobar_resumen(GRUPO)

    def test_numero_ajeno_y_coincidencia_parcial_se_rechazan(self):
        for jid in ("51900000999@s.whatsapp.net", "151900000001@s.whatsapp.net", "90000000@s.whatsapp.net"):
            self.assertEqual(self.enviar(self.mensaje(jid))["status"], "ignored_contact")
        self.enviados.assert_not_called()

    def test_sender_de_la_instancia_no_autoriza_un_contacto(self):
        self.assertEqual(self.enviar(self.mensaje("51900000999@s.whatsapp.net"), sender=TELEFONO)["status"], "ignored_contact")
        self.enviados.assert_not_called()

    def test_grupo_ajeno_se_rechaza_aunque_el_participante_este_autorizado(self):
        mensaje = self.mensaje("120363000000000000@g.us")
        mensaje["key"]["participant"] = TELEFONO
        self.assertEqual(self.enviar(mensaje)["status"], "ignored_group")
        self.enviados.assert_not_called()

    def test_lid_con_numero_alternativo_responde_al_numero_autorizado(self):
        mensaje = self.mensaje("888800001@lid")
        mensaje["key"]["remoteJidAlt"] = TELEFONO
        self.assertEqual(self.enviar(mensaje)["status"], "ok")
        self.comprobar_resumen(TELEFONO)

    def test_lid_registrado_sin_numero_alternativo(self):
        lid = "70000000000001@lid"
        self.assertEqual(self.enviar(self.mensaje(lid))["status"], "ok")
        self.comprobar_resumen(lid)

    def test_lid_desconocido_y_alternativo_ajeno_se_rechazan(self):
        self.assertEqual(self.enviar(self.mensaje("888800002@lid"))["status"], "ignored_contact")
        mensaje = self.mensaje("70000000000001@lid")
        mensaje["key"]["remoteJidAlt"] = "51900000999@s.whatsapp.net"
        self.assertEqual(self.enviar(mensaje)["status"], "ignored_contact")
        self.enviados.assert_not_called()

    def test_jid_con_dispositivo_y_contacto_c_us(self):
        for jid in ("51900000001:3@s.whatsapp.net", "51900000001@c.us"):
            self.assertEqual(bot.destino_autorizado(dict(remoteJid=jid)), (TELEFONO, "ok"))

    def test_rechaza_webhook_sin_firma_y_otra_instancia(self):
        respuesta = self.cliente.post("/webhook", json=dict(event="messages.upsert", instance="Logistica", data=self.mensaje()))
        self.assertEqual(respuesta.status_code, 401)
        self.assertEqual(self.enviar(self.mensaje(), instancia="Otra")["status"], "ignored_instance")
        self.enviados.assert_not_called()

    def test_ignora_historial_antiguo_y_mensajes_propios(self):
        for i in range(13):
            self.assertEqual(self.enviar(self.mensaje(messageTimestamp=int(time.time()) - 3600 - i))["status"], "ignored_old_or_preboot")
        propio = self.mensaje()
        propio["key"]["fromMe"] = True
        self.assertEqual(self.enviar(propio)["status"], "fromMe")
        self.enviados.assert_not_called()

    def test_marcas_de_tiempo_invalidas_o_futuras(self):
        for ts in (None, "inválido", {}, int(time.time()) + 3600):
            self.assertEqual(self.enviar(self.mensaje(messageTimestamp=ts))["status"], "invalid_timestamp")
        self.enviados.assert_not_called()

    def test_segundos_milisegundos_y_long_en_el_mismo_segundo_del_arranque(self):
        ahora = int(time.time())
        with patch.object(bot, "ARRANQUE_TS", ahora + .9):
            for ts in (ahora, ahora * 1000, dict(low=ahora, high=0)):
                self.assertEqual(self.enviar(self.mensaje(messageTimestamp=ts))["status"], "ok")
                self.esperar()
        self.assertEqual(self.enviados.call_count, 6)

    def test_lote_procesa_privado_y_grupo(self):
        resultado = self.enviar([self.mensaje(), self.mensaje(GRUPO)])
        self.assertEqual(resultado["results"], ["ok", "ok"])
        self.esperar()
        self.assertEqual(self.enviados.call_count, 4)
        self.assertEqual({c.args[0] for c in self.enviados.call_args_list}, {TELEFONO, GRUPO})

    def test_duplicados_se_guardan_y_cargan_tras_reiniciar(self):
        mensaje = self.mensaje()
        self.assertEqual(self.enviar(mensaje)["status"], "ok")
        self.esperar()
        bot.MENSAJES_PROCESADOS.clear()
        bot.MENSAJES_PROCESADOS.update(bot.cargar_ids_vistos())
        self.assertEqual(self.enviar(mensaje)["status"], "duplicate")
        self.assertEqual(self.enviados.call_count, 2)

    def test_contacto_rechazado_no_impide_un_mensaje_legitimo_con_el_mismo_id(self):
        mensaje = self.mensaje("51900000999@s.whatsapp.net")
        self.assertEqual(self.enviar(mensaje)["status"], "ignored_contact")
        mensaje["key"]["remoteJid"] = TELEFONO
        self.assertEqual(self.enviar(mensaje)["status"], "ok")
        self.comprobar_resumen(TELEFONO)

    def test_cooldown_no_marca_el_comando_como_procesado(self):
        mensaje = self.mensaje()
        bot.ULTIMO_ENVIO_CHAT[TELEFONO] = time.time()
        with patch.object(bot, "CHAT_COOLDOWN_SECONDS", 8):
            self.assertEqual(self.enviar(mensaje)["status"], "cooldown_chat")
            bot.ULTIMO_ENVIO_CHAT[TELEFONO] -= 9
            self.assertEqual(self.enviar(mensaje)["status"], "ok")
            self.comprobar_resumen(TELEFONO)

    def test_chat_ocupado_se_libera_y_admite_reintento(self):
        mensaje = self.mensaje()
        bot.CHATS_EN_PROCESO.add(TELEFONO)
        self.assertEqual(self.enviar(mensaje)["status"], "busy_chat")
        bot.CHATS_EN_PROCESO.clear()
        self.assertEqual(self.enviar(mensaje)["status"], "ok")
        self.comprobar_resumen(TELEFONO)

    def test_comandos_resumen_top_guia_y_ayuda(self):
        for cmd, esperado in (("reporte", "Resumen de guías"), ("resumen", "Resumen de guías"),
                               ("top 10", "aliados con más pendientes"), ("guia 123", "G001"),
                               ("guia G001", "G001"), ("ayuda", "Comandos disponibles")):
            self.assertEqual(self.enviar(self.mensaje(texto=cmd))["status"], "ok")
            self.esperar()
            self.assertIn(esperado, self.enviados.call_args_list[-1].args[1])

    def test_texto_efimero_y_eventos_sin_comando(self):
        mensaje = self.mensaje(message={"ephemeralMessage": {"message": {"extendedTextMessage": {"text": " ESTADO "}}}})
        self.assertEqual(self.enviar(mensaje)["status"], "ok")
        self.comprobar_resumen(TELEFONO)
        self.assertEqual(self.enviar(self.mensaje(texto="hola"))["status"], "ignored_command")
        self.assertEqual(self.enviar(self.mensaje(message={"imageMessage": {}}))["status"], "no_text")

    def test_resumen_conserva_conteos_del_negocio(self):
        reporte = bot.generar_mensaje_demo()
        for texto in ("Guías en gestión: *6*", "Pendientes: *2* · En ruta: *1*", "Cumplidas: 3 (motivadas 1 · entregadas 2)",
                       "*50.00%*", "*33.33%*", "1 cancelados", "Top 2"):
            self.assertIn(texto, reporte)

    def test_datos_vacios_y_campos_nulos(self):
        self.datos.stop()
        with patch.object(bot, "obtener_datos_bd", return_value=dict(filas=[])):
            self.assertIn("No hay registros urbanos", bot.generar_mensaje_demo())
        muestra = dict(filas=[fila(None, "Pendiente", updated_at_lima=None)])
        with patch.object(bot, "obtener_datos_bd", return_value=muestra):
            self.assertIn("Guías en gestión: *1*", bot.generar_mensaje_demo())

    def test_cache_y_consulta_forzada(self):
        self.datos.stop()
        respuesta = Mock()
        respuesta.json.return_value = datos_prueba()
        with patch.object(bot.requests, "get", return_value=respuesta) as peticion:
            CONSULTAR()
            CONSULTAR()
            self.assertEqual(peticion.call_count, 1)
            CONSULTAR(forzar=True)
            self.assertEqual(peticion.call_count, 2)

    def test_error_google_no_divulga_token_y_permite_otro_comando(self):
        self.datos.stop()
        with patch.object(bot.requests, "get", side_effect=RuntimeError("https://example.invalid?token=secreto-de-prueba")):
            self.assertEqual(self.enviar(self.mensaje())["status"], "ok")
            self.esperar()
            texto = self.enviados.call_args_list[-1].args[1]
            self.assertIn("No pude actualizar", texto)
            self.assertNotIn("secreto-de-prueba", texto)
            self.assertEqual(bot.DATOS["estado"], "error en la última lectura de Google")
        with patch.object(bot, "obtener_datos_bd", return_value=datos_prueba()):
            self.assertEqual(self.enviar(self.mensaje())["status"], "ok")
            self.esperar()
            self.assertIn("Resumen de guías", self.enviados.call_args_list[-1].args[1])

    def test_programado_usa_el_grupo_configurado_y_lee_google(self):
        reloj = Mock()
        reloj.now.return_value.hour = 12
        reloj.now.return_value.strftime.return_value = "12:05"
        with patch.object(bot, "datetime", reloj):
            bot.tarea_horaria()
        self.enviados.assert_called_once()
        self.assertEqual(self.enviados.call_args.args[0], GRUPO)
        self.assertIn("Resumen de guías", self.enviados.call_args.args[1])


class Configuracion(unittest.TestCase):
    def crear_configuracion(self, carpeta, **cambios):
        valores = dict(EVOLUTION_API_KEY="clave-prueba", APPS_SCRIPT_TOKEN="token-prueba",
                        APPS_SCRIPT_URL="http://127.0.0.1:1/google", EVOLUTION_URL="http://127.0.0.1:1",
                        WEBHOOK_URL="http://127.0.0.1:5000/webhook", EVOLUTION_INSTANCE="Logistica",
                        NUMEROS_AUTORIZADOS="51900000001", GRUPOS_AUTORIZADOS=GRUPO,
                        GRUPO_AUTOMATICO=GRUPO, LIDS_AUTORIZADOS="70000000000001",
                        CACHE_TTL="45", MAX_MESSAGE_AGE_SECONDS="300", CHAT_COOLDOWN_SECONDS="8",
                        POSTGRES_USER="evolution", POSTGRES_DB="evolution", POSTGRES_PASSWORD="clave-base-ficticia")
        valores.update(cambios)
        (carpeta / ".env.example").write_bytes((RAIZ / ".env.example").read_bytes())
        for clave, valor in valores.items():
            set_key(carpeta / ".env", clave, valor, quote_mode="always")
        return valores

    def test_carga_directa_sin_pedir_otra_carpeta_o_zip(self):
        with tempfile.TemporaryDirectory() as p:
            p = Path(p)
            valores = self.crear_configuracion(p)
            antes = (p / ".env").read_bytes()
            with patch.object(configuracion, "RAIZ", p), patch.dict(os.environ, {}, clear=True), \
                 patch("builtins.input", side_effect=AssertionError("El inicio debe ser directo")):
                configuracion.preparar()
                self.assertEqual(os.getenv("EVOLUTION_API_KEY"), valores["EVOLUTION_API_KEY"])
                self.assertEqual(os.getenv("NUMEROS_AUTORIZADOS"), "51900000001")
            self.assertEqual((p / ".env").read_bytes(), antes)
            self.assertEqual({f.name for f in p.iterdir()}, {".env", ".env.example"})

    def test_credenciales_literales_y_clave_postgres_con_caracteres_especiales(self):
        with tempfile.TemporaryDirectory() as p:
            p = Path(p)
            self.crear_configuracion(p, EVOLUTION_API_KEY="clave${VARIABLE_INEXISTENTE}", POSTGRES_PASSWORD="p@ss:clave#'$")
            with patch.object(configuracion, "RAIZ", p), patch.dict(os.environ, {}, clear=True):
                configuracion.preparar()
                self.assertEqual(os.getenv("EVOLUTION_API_KEY"), "clave${VARIABLE_INEXISTENTE}")
                self.assertIn("p%40ss%3Aclave%23%27%24@postgres", os.getenv("DATABASE_CONNECTION_URI"))

    def test_configuracion_incompleta_informa_el_campo_sin_pedir_una_ruta(self):
        with tempfile.TemporaryDirectory() as p:
            p = Path(p)
            self.crear_configuracion(p, APPS_SCRIPT_TOKEN="")
            with patch.object(configuracion, "RAIZ", p), patch.dict(os.environ, {}, clear=True), \
                 patch("builtins.input", side_effect=AssertionError("El inicio debe ser directo")):
                with self.assertRaisesRegex(ValueError, "APPS_SCRIPT_TOKEN"):
                    configuracion.preparar()

    def test_campos_de_acceso_omitidos_dejan_el_bot_sin_destinatarios(self):
        with tempfile.TemporaryDirectory() as carpeta, patch.dict(os.environ, {}, clear=True):
            src = Path(carpeta) / "src"
            src.mkdir()
            shutil.copyfile(RAIZ / "src/bot.py", src / "bot.py")
            aislado = runpy.run_path(str(src / "bot.py"))
            for clave in ("NUMEROS_AUTORIZADOS", "GRUPOS_AUTORIZADOS", "LIDS_AUTORIZADOS", "GRUPO_AUTOMATICO"):
                self.assertFalse(aislado[clave], clave)
            self.assertEqual(aislado["destino_autorizado"]({"remoteJid": TELEFONO})[1], "ignored_contact")
            self.assertEqual(aislado["destino_autorizado"]({"remoteJid": GRUPO})[1], "ignored_group")

    def test_plantilla_de_entrega_sin_credenciales_ni_accesos_precargados(self):
        valores = configuracion.dotenv_values(RAIZ / ".env.example", interpolate=False)
        for clave in (*configuracion.NECESARIOS, "POSTGRES_PASSWORD", "DATABASE_CONNECTION_URI",
                      "DASHBOARD_URL", "NUMEROS_AUTORIZADOS", "LIDS_AUTORIZADOS",
                      "GRUPOS_AUTORIZADOS", "GRUPO_AUTOMATICO"):
            self.assertEqual(valores[clave], "", clave)
        valores.update(EVOLUTION_API_KEY="prueba", APPS_SCRIPT_URL="https://example.invalid",
                       APPS_SCRIPT_TOKEN="prueba")
        configuracion.validar(valores)


if __name__ == "__main__":
    unittest.main(verbosity=2)
