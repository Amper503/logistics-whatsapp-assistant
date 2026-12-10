import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra"))
import diagnostico


class Diagnostico(unittest.TestCase):
    def test_resume_los_errores_y_descarta_el_contenido_privado(self):
        registro = '''{"msg":"stream errored out","reasonNode":{"attrs":{"class":"status"}}}
Session error: Error: Bad MAC
statusCode: 401
Sucesso no envio após 6 tentativas
conversation: 'estado'
apikey=clave-que-no-debe-salir
'''
        resumen = diagnostico.analizar_registro(registro)
        self.assertEqual(resumen["stream_con_status"], 1)
        self.assertEqual(resumen["fallos_descifrado"], 1)
        self.assertEqual(resumen["rechazos_webhook"], 1)
        self.assertEqual(resumen["entregas_tras_reintentos"], 1)
        self.assertNotIn("clave-que-no-debe-salir", json.dumps(resumen))

    def test_el_mensaje_del_usuario_indica_reintento_sin_demostrar_un_fallo_de_stream(self):
        registro = "local: 'p.sendData-Webhook', message: 'Sucesso no envio após 6 tentativas'"
        resumen = diagnostico.analizar_registro(registro)
        self.assertEqual(resumen["entregas_tras_reintentos"], 1)
        self.assertEqual(resumen["stream_con_status"], 0)
        self.assertEqual(resumen["fallos_descifrado"], 0)

    def test_solo_consulta_api_y_controles_de_lectura(self):
        respuesta = lambda texto: Mock(returncode=0, stdout=texto, stderr="")
        comandos = [respuesta('{"baileys":"7.0.0-rc.9","manejador_status":false}'),
                    respuesta("ECONNREFUSED"), respuesta('{"estados_entrantes_ultimos_10_minutos":0}')]
        with patch.object(diagnostico, "leer_salud", return_value={"comandos_nuevos": 0}), \
             patch.object(diagnostico, "api", side_effect=[{"instance": {"state": "open"}}, {}]) as api, \
             patch.object(diagnostico, "docker", side_effect=comandos) as docker:
            informe = diagnostico.recoger()
        self.assertEqual([c.args[0] for c in api.call_args_list], ["instance/connectionState", "webhook/find"])
        self.assertTrue(all(len(c.args) == 1 for c in api.call_args_list))
        self.assertEqual([c.args[0] for c in docker.call_args_list], ["exec", "logs", "exec"])
        self.assertIn("BEGIN READ ONLY", docker.call_args_list[-1].kwargs["entrada"])
        self.assertEqual(informe["motor_whatsapp"]["baileys"], "7.0.0-rc.9")
        self.assertEqual(informe["registro_evolution"]["conexion_webhook"], 1)

    def test_un_componente_inaccesible_permite_recoger_el_resto(self):
        with patch.object(diagnostico, "leer_salud", return_value={}), \
             patch.object(diagnostico, "api", side_effect=diagnostico.Esperar("HTTP 503")), \
             patch.object(diagnostico, "docker", side_effect=diagnostico.Esperar("Docker inaccesible")):
            informe = diagnostico.recoger()
        self.assertEqual(informe["consulta_api"], "HTTP 503")
        self.assertIn("estado", informe["motor_whatsapp"])
        self.assertIn("estado", informe["registro_evolution"])
        self.assertIn("estado", informe["estados_guardados"])

    def test_lectura_de_salud_selecciona_solo_los_campos_de_diagnostico(self):
        respuesta = Mock()
        respuesta.json.return_value = {"comandos_nuevos": 0, "apikey": "clave-privada", "telefono": "51000000000"}
        with patch.object(diagnostico.requests, "get", return_value=respuesta):
            self.assertEqual(diagnostico.leer_salud(), {"comandos_nuevos": 0})

    def test_guarda_un_informe_para_copiar_desde_el_mismo_proyecto(self):
        with tempfile.TemporaryDirectory() as p:
            p = Path(p)
            with patch.object(diagnostico, "RAIZ", p), patch.object(diagnostico, "recoger", return_value={"comandos_nuevos": 0}), \
                 patch("builtins.print"):
                diagnostico.main()
            self.assertEqual(json.loads((p / "diagnostico.json").read_text()), {"comandos_nuevos": 0})


if __name__ == "__main__":
    unittest.main(verbosity=2)
