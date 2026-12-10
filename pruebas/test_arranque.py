import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch


RAIZ = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(RAIZ / "src"), str(RAIZ / "infra")]
os.environ.update(EVOLUTION_URL="http://127.0.0.1:1", EVOLUTION_API_KEY="clave-ficticia",
                  EVOLUTION_INSTANCE="Logistica", APPS_SCRIPT_URL="http://127.0.0.1:1/google",
                  APPS_SCRIPT_TOKEN="token-ficticio", DASHBOARD_URL="https://example.invalid",
                  NUMEROS_AUTORIZADOS="51900000001", LIDS_AUTORIZADOS="70000000000001",
                  GRUPOS_AUTORIZADOS="120000000000000001@g.us", GRUPO_AUTOMATICO="120000000000000001@g.us",
                  CACHE_TTL="45", CHAT_COOLDOWN_SECONDS="0", MAX_MESSAGE_AGE_SECONDS="300")
import arranque


class Detener(BaseException):
    pass


class Recuperacion(unittest.TestCase):
    def ejecutar(self, estados, comandos=0, pausa=0, error=False, ocupado=False):
        reloj = [1_000_000.0]
        reinicios = []
        conexiones = []
        vueltas = []
        secuencia = iter(estados)
        arranque.diagnostico.update(comandos_nuevos=comandos, reconexion="pendiente")
        arranque.bot.CHATS_EN_PROCESO.clear()
        if ocupado:
            arranque.bot.CHATS_EN_PROCESO.add("chat-autorizado")

        def api(ruta, *args, **kwargs):
            if ruta == "instance/connectionState":
                return dict(instance=dict(instanceName="Logistica", state=next(secuencia)))
            if ruta == "instance/connect":
                conexiones.append(ruta)
                return {}
            self.assertEqual(ruta, "instance/restart")
            reinicios.append(ruta)
            if error:
                raise arranque.Esperar("instance/restart: HTTP 503.")
            return dict(instance=dict(instanceName="Logistica", status="connecting"))

        def dormir(segundos):
            vueltas.append(segundos)
            if len(vueltas) == len(estados):
                raise Detener()
            reloj[0] += segundos + (pausa if len(vueltas) == 1 else 0)
            if ocupado:
                arranque.bot.CHATS_EN_PROCESO.clear()
                arranque.diagnostico["comandos_nuevos"] = 1

        with patch.object(arranque, "levantar"), patch.object(arranque, "revisar_motor_whatsapp"), patch.object(arranque, "identidad"), \
             patch.object(arranque, "configurar"), patch.object(arranque, "api", side_effect=api), \
             patch.object(arranque, "probar_receptor", return_value={"global": False}), \
             patch.object(arranque.time, "time", side_effect=lambda: reloj[0]), \
             patch.object(arranque.time, "sleep", side_effect=dormir), patch.object(arranque, "aviso"):
            with self.assertRaises(Detener):
                arranque.supervisar()
        return reinicios, conexiones

    def test_pausa_prolongada_recupera_una_vez_una_sesion_que_antes_funcionaba(self):
        reinicios, _ = self.ejecutar(["open", "open", "open"], comandos=1, pausa=1000)
        self.assertEqual(len(reinicios), 1)
        self.assertEqual(arranque.diagnostico["estado"], "Webhook comprobado.")

    def test_cierre_y_reapertura_revisan_la_recepcion_nueva(self):
        reinicios, conexiones = self.ejecutar(["open", "close", "open", "open"], comandos=1)
        self.assertEqual(len(conexiones), 1)
        self.assertEqual(len(reinicios), 1)

    def test_error_de_reconexion_se_registra_y_no_se_repite_en_bucle(self):
        reinicios, _ = self.ejecutar(["open", "open"], error=True)
        self.assertEqual(len(reinicios), 1)
        self.assertIn("HTTP 503", arranque.diagnostico["reconexion"])

    def test_comando_en_curso_termina_antes_de_decidir_reconectar(self):
        reinicios, _ = self.ejecutar(["open", "open"], ocupado=True)
        self.assertEqual(reinicios, [])
        self.assertEqual(arranque.diagnostico["reconexion"], "La instancia ya entregó un comando nuevo al bot.")

    def test_diagnostico_se_limita_al_equipo_local(self):
        with patch.object(arranque, "revisar_historial") as consulta:
            respuesta = arranque.bot.app.test_client().get("/salud", environ_overrides={"REMOTE_ADDR": "192.168.1.5"})
            self.assertEqual(respuesta.status_code, 403)
            consulta.assert_not_called()

    def test_un_estado_propio_se_identifica_en_el_diagnostico(self):
        datos = dict(event="messages.upsert", instance="Logistica", data=dict(
            key=dict(id="prueba-propia", remoteJid="51900000001@s.whatsapp.net", fromMe=True),
            message={"conversation": "estado"}, messageTimestamp=int(arranque.time.time())))
        with patch.object(arranque.bot, "ARRANQUE_TS", arranque.time.time() - 1), \
             patch.dict(arranque.diagnostico, {"comandos_nuevos": 0}), patch.object(arranque, "aviso"):
            respuesta = arranque.bot.app.test_client().post("/webhook", json=datos,
                headers={arranque.bot.WEBHOOK_HEADER: arranque.bot.WEBHOOK_FIRMA})
            self.assertEqual(respuesta.get_json()["status"], "fromMe")
            self.assertIn("mensaje propio", arranque.diagnostico["ultimo_estado_propio"]["resultado"])
            self.assertEqual(arranque.diagnostico["comandos_nuevos"], 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
