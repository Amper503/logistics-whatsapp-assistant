import codecs
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "infra"))
from accesos import AUTOMATICO, GRUPOS, LIDS, NUMEROS, ConfiguracionLocal, bloqueo, telefono
from administracion import Evolution, accesos, cambiar_acceso, verificar_vinculo

GRUPO = "120000000000000001@g.us"
OTRO = "120000000000000002@g.us"
TELEFONO = "12025550101"
LID = "70000000000001"


class Permisos(unittest.TestCase):
    def setUp(self):
        entorno = patch.dict(os.environ, {}, clear=True)
        entorno.start()
        self.addCleanup(entorno.stop)
        carpeta = tempfile.TemporaryDirectory()
        self.addCleanup(carpeta.cleanup)
        self.ruta = Path(carpeta.name) / ".env"
        self.ruta.write_bytes((RAIZ / ".env.example").read_bytes())
        silencio = redirect_stdout(StringIO())
        silencio.__enter__()
        self.addCleanup(silencio.__exit__, None, None, None)

    def config(self):
        return ConfiguracionLocal(self.ruta)

    def accion(self, opcion, *entradas):
        with patch("builtins.input", side_effect=entradas):
            cambiar_acceso(self.config(), opcion)

    def test_alta_normaliza_numero_rechaza_duplicado_y_permite_baja(self):
        self.accion("1", "+1 (202) 555-0101", "s")
        self.assertEqual(self.config().lista(NUMEROS), {TELEFONO})
        with self.assertRaisesRegex(ValueError, "Ya está"):
            self.accion("1", TELEFONO)
        self.accion("2", TELEFONO, "s")
        self.assertEqual(self.config().lista(NUMEROS), set())

    def test_telefono_peruano_e_internacional_y_formato_invalido(self):
        self.assertEqual(telefono("900 000 001"), "51900000001")
        self.assertEqual(telefono("+1 (202) 555-0101"), TELEFONO)
        for dato in ["texto", "+++12345", "01 2345 6789", "123", "1234567890123456",
                     "１２３４５６７８９０", "12025550101@lid", "1,2"]:
            with self.subTest(dato=dato), self.assertRaises(ValueError):
                telefono(dato)

    def test_cancelar_es_una_operacion_sin_escrituras(self):
        antes = self.ruta.read_bytes()
        self.accion("1", TELEFONO, "")
        self.accion("1", "")
        self.assertEqual(antes, self.ruta.read_bytes())
        self.assertEqual([self.ruta], list(self.ruta.parent.iterdir()))

    def test_retirar_numero_y_lid_en_la_misma_escritura(self):
        self.config().guardar({NUMEROS: TELEFONO, LIDS: LID + ",71000000000002"})
        antes = self.ruta.read_bytes()
        self.accion("2", TELEFONO, "")
        self.assertEqual(antes, self.ruta.read_bytes())
        self.accion("2", TELEFONO, LID + "@lid", "s")
        self.assertEqual(self.config().lista(NUMEROS), set())
        self.assertEqual(self.config().lista(LIDS), {"71000000000002"})

    def test_lid_independiente_se_puede_autorizar_y_revocar(self):
        self.accion("6", LID + "@lid", "s")
        self.assertEqual(self.config().lista(LIDS), {LID})
        self.accion("7", LID, "s")
        self.assertEqual(self.config().lista(LIDS), set())

    def test_desactivar_reportes_o_eliminar_el_grupo_activo(self):
        self.accion("3", GRUPO, "s")
        self.accion("3", OTRO, "s")
        self.assertEqual(self.config().campos[AUTOMATICO], "")
        self.accion("5", GRUPO, "s")
        self.accion("8", "s")
        self.assertEqual(self.config().campos[AUTOMATICO], "")
        self.accion("5", GRUPO, "s")
        self.accion("4", GRUPO, "s")
        self.assertEqual(self.config().lista(GRUPOS), {OTRO})
        self.assertEqual(self.config().campos[AUTOMATICO], "")

    def test_grupos_homonimos_exigen_elegir_un_jid(self):
        with patch("administracion.Evolution") as api:
            api.return_value.grupos.return_value = {OTRO: "Despacho", GRUPO: "Despacho"}
            self.accion("3", "despacho", "")
            with self.assertRaisesRegex(ValueError, "índice"):
                self.accion("3", "despacho", "3")
            self.assertEqual(self.config().lista(GRUPOS), set())
            self.accion("3", "despacho", "2", "s")
            self.assertEqual(self.config().lista(GRUPOS), {OTRO})
            self.accion("4", "despacho", "1", "s")
            self.assertEqual(self.config().lista(GRUPOS), set())

    def test_jid_manual_funciona_sin_conexion_y_el_nombre_solo_no_concede_acceso(self):
        with patch("administracion.Evolution") as api:
            self.accion("3", GRUPO, "s")
            api.assert_not_called()
            api.return_value.grupos.return_value = {}
            with self.assertRaisesRegex(ValueError, "Sin coincidencias"):
                self.accion("3", "Operaciones")
            with self.assertRaises(ValueError):
                self.accion("3", "inventado@g.us")
            with self.assertRaises(ValueError):
                self.accion("5", OTRO)
        self.assertEqual(self.config().lista(GRUPOS), {GRUPO})

    def test_preserva_bytes_de_otras_claves_bom_comentarios_y_crlf(self):
        resto = "EVOLUTION_API_KEY='literal$" + "{X} #=valor'\r\n# permiso local\r\n"
        original = resto + "export NUMEROS_AUTORIZADOS = '900 000 001'  # acceso\r\n"
        self.ruta.write_bytes(codecs.BOM_UTF8 + original.encode())
        self.accion("1", TELEFONO, "s")
        esperado = original.replace("'900 000 001'", "'12025550101,51900000001'")
        self.assertEqual(self.ruta.read_bytes(), codecs.BOM_UTF8 + esperado.encode())

    def test_agrega_campo_ausente_sin_tocar_valor_multilinea(self):
        original = 'OTRO="primera\nNUMEROS_AUTORIZADOS=texto\núltima"'
        self.ruta.write_bytes(original.encode())
        self.config().guardar({NUMEROS: TELEFONO})
        self.assertEqual(self.ruta.read_text(), original + "\nNUMEROS_AUTORIZADOS=" + TELEFONO + "\n")

    def test_formato_ambiguo_o_valor_inyectado_no_se_guarda(self):
        antes = self.ruta.read_bytes()
        for cambio in ({NUMEROS: TELEFONO + "\nA=1"}, {AUTOMATICO: GRUPO},
                       {"POSTGRES_PASSWORD": "otra"}, {LIDS: "123@lid"}):
            with self.assertRaises(ValueError):
                self.config().guardar(cambio)
            self.assertEqual(antes, self.ruta.read_bytes())
        self.ruta.write_bytes(antes + b"\nNUMEROS_AUTORIZADOS=1\n")
        with self.assertRaisesRegex(ValueError, "repetida"):
            self.config()

    def test_dos_editores_no_pierden_el_primer_cambio(self):
        primero, segundo = self.config(), self.config()
        primero.guardar({NUMEROS: TELEFONO})
        antes = self.ruta.read_bytes()
        with self.assertRaisesRegex(ValueError, "otra ventana"):
            segundo.guardar({GRUPOS: GRUPO})
        self.assertEqual(self.ruta.read_bytes(), antes)
        self.assertFalse(list(self.ruta.parent.glob("*.tmp")))

    def test_bloqueo_y_fallo_del_reemplazo_dejan_el_original(self):
        antes = self.ruta.read_bytes()
        with bloqueo(self.ruta.with_name(".env.lock")), self.assertRaises(ValueError):
            self.config().guardar({LIDS: LID})
        with patch("accesos.os.replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            self.config().guardar({NUMEROS: TELEFONO})
        self.assertEqual(self.ruta.read_bytes(), antes)
        self.assertFalse(list(self.ruta.parent.glob("*.tmp")))

    def test_variable_del_sistema_tendria_prioridad_sobre_el_cambio(self):
        with patch.dict(os.environ, {NUMEROS: TELEFONO}), self.assertRaisesRegex(ValueError, NUMEROS):
            self.config().guardar({NUMEROS: "12025550102"})

    def test_menu_completo_relee_y_permite_salir(self):
        with patch("builtins.input", side_effect=["z", "1", TELEFONO, "s", "0"]):
            self.assertEqual(accesos(self.ruta), 0)
        self.assertEqual(self.config().lista(NUMEROS), {TELEFONO})


class ServicioLocal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlsplit(self.path)
                cls.solicitudes.append((url.path, parse_qs(url.query), self.headers.get("apikey")))
                codigo, cuerpo = cls.rutas.get(url.path, (404, {}))
                self.send_response(codigo)
                if codigo == 302:
                    self.send_header("Location", "/destino")
                self.end_headers()
                self.wfile.write(json.dumps(cuerpo).encode())
            def log_message(self, *args):
                pass
        cls.servidor = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.hilo = threading.Thread(target=cls.servidor.serve_forever, daemon=True)
        cls.hilo.start()

    @classmethod
    def tearDownClass(cls):
        cls.servidor.shutdown()
        cls.servidor.server_close()
        cls.hilo.join()

    def setUp(self):
        entorno = patch.dict(os.environ, {}, clear=True)
        entorno.start()
        self.addCleanup(entorno.stop)
        self.datos = dict(EVOLUTION_URL="http://127.0.0.1:" + str(self.servidor.server_port),
                          EVOLUTION_INSTANCE="Piloto", EVOLUTION_API_KEY="clave-local-de-prueba")
        self.api = Evolution(self.datos)
        self.solicitudes = type(self).solicitudes = []
        self.rutas = type(self).rutas = {
            "/instance/connectionState/Piloto": (200, {"instance": {"instanceName": "Piloto", "state": "open"}}),
            "/instance/fetchInstances": (200, [
                {"name": "Otra", "ownerJid": "12025550102@s.whatsapp.net"},
                {"name": "Piloto", "ownerJid": TELEFONO + ":3@s.whatsapp.net",
                 "connectionStatus": "open", "token": "nunca-mostrar-este-token"}])}
        navegador = patch("administracion.webbrowser.open")
        self.abrir = navegador.start()
        self.addCleanup(navegador.stop)
        self.salida = StringIO()
        captura = redirect_stdout(self.salida)
        captura.__enter__()
        self.addCleanup(captura.__exit__, None, None, None)

    def test_envia_credencial_solo_en_cabecera_verifica_instancia_y_numero(self):
        self.assertEqual(verificar_vinculo(self.api, TELEFONO, 0), 0)
        self.assertEqual(self.solicitudes, [
            ("/instance/connectionState/Piloto", {}, self.datos["EVOLUTION_API_KEY"]),
            ("/instance/fetchInstances", {"instanceName": ["Piloto"]}, self.datos["EVOLUTION_API_KEY"])])
        self.abrir.assert_called_once_with(self.datos["EVOLUTION_URL"] + "/manager", new=2)
        for secreto in ("nunca-mostrar-este-token", TELEFONO, self.datos["EVOLUTION_API_KEY"]):
            self.assertNotIn(secreto, self.salida.getvalue())

    def test_misma_terminacion_no_prueba_la_identidad(self):
        self.assertEqual(verificar_vinculo(self.api, "442025550101", 0), 1)
        self.assertIn("Cuenta distinta", self.salida.getvalue())

    def test_propietario_ausente_ambiguo_u_otra_instancia(self):
        for registros in ([], [{"name": "Otra", "ownerJid": TELEFONO + "@s.whatsapp.net"}],
                          [{"name": "Piloto"}, {"name": "Piloto"}],
                          [{"name": "Piloto", "ownerJid": "123@lid"}],
                          [{"name": "Piloto", "connectionStatus": "close", "ownerJid": TELEFONO + "@s.whatsapp.net"}]):
            self.rutas["/instance/fetchInstances"] = (200, registros)
            self.assertEqual(verificar_vinculo(self.api, TELEFONO, 0), 1)

    def test_grupos_usa_api_sin_participantes_y_limpia_nombres_de_consola(self):
        self.rutas["/group/fetchAllGroups/Piloto"] = (200, [
            {"id": GRUPO, "subject": "Pruebas\nLima", "participants": ["dato-prueba"]},
            {"id": OTRO}, {"id": "inválido", "subject": "Otro"}])
        self.assertEqual(self.api.grupos(), {GRUPO: "Pruebas Lima", OTRO: "(sin nombre)"})
        self.assertEqual(self.solicitudes[-1][1], {"getParticipants": ["false"]})

    def test_sesion_transitoria_se_verifica_tras_escanear_y_abre_manager_una_vez(self):
        with patch.object(self.api, "estado", side_effect=["ausente", "connecting", "open"]), \
             patch("administracion.time.sleep"):
            self.assertEqual(verificar_vinculo(self.api, TELEFONO), 0)
        self.abrir.assert_called_once()

    def test_estado_cerrado_sin_credenciales_o_sin_servidor_no_confirma(self):
        for estado in [(404, {}), (503, {}), (200, {"instance": {"instanceName": "Piloto", "state": "close"}})]:
            self.rutas["/instance/connectionState/Piloto"] = estado
            self.assertEqual(verificar_vinculo(self.api, TELEFONO, 0), 1)
        for codigo in (401, 403):
            self.rutas["/instance/connectionState/Piloto"] = (codigo, {})
            with self.assertRaisesRegex(ValueError, "rechazó"):
                verificar_vinculo(self.api, TELEFONO, 0)

    def test_instancia_erronea_y_redireccion_rechazadas(self):
        self.rutas["/instance/connectionState/Piloto"] = (200, {"instance": {"instanceName": "Otra", "state": "open"}})
        with self.assertRaisesRegex(ValueError, "instancia"):
            self.api.estado()
        self.rutas["/instance/connectionState/Piloto"] = (302, {})
        with self.assertRaisesRegex(ValueError, "302"):
            self.api.estado()
        self.assertNotIn("/destino", [s[0] for s in self.solicitudes])

    def test_url_y_credenciales_invalidas(self):
        for url in ["http://example.invalid", "file:///tmp", "http://usuario@localhost",
                    "http://localhost:8080/?key=privada", "http://localhost:99999"]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                Evolution({**self.datos, "EVOLUTION_URL": url})
        for datos in [{"EVOLUTION_API_KEY": ""}, {"EVOLUTION_INSTANCE": "../ajeno"}]:
            with self.assertRaises(ValueError):
                Evolution({**self.datos, **datos})


if __name__ == "__main__":
    unittest.main()
