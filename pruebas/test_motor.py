import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "infra"))
import arranque


class Motor(unittest.TestCase):
    def setUp(self):
        cambios = patch.multiple(arranque, motor_revisado=False, reinicio_motor_solicitado=False, siguiente_reinicio_motor=0)
        cambios.start()
        self.addCleanup(cambios.stop)

    def respuesta(self, estado, pendiente):
        return Mock(returncode=0, stdout=json.dumps(dict(estado=estado, necesita_reinicio=pendiente)))

    def test_aplica_y_solicita_un_solo_reinicio_del_contenedor(self):
        resultados = [self.respuesta("aplicado", True), Mock(returncode=0), self.respuesta("listo", False)]
        with patch.object(arranque, "docker", side_effect=resultados) as docker, patch.object(arranque, "aviso"):
            with self.assertRaises(arranque.Esperar):
                arranque.revisar_motor_whatsapp()
            self.assertTrue(arranque.reinicio_motor_solicitado)
            arranque.revisar_motor_whatsapp()
            arranque.revisar_motor_whatsapp()
        self.assertTrue(arranque.motor_revisado)
        self.assertEqual(sum(c.args[0] == "restart" for c in docker.call_args_list), 1)
        self.assertEqual(docker.call_args_list[1].args, ("restart", "evolution_api"))

    def test_reintenta_el_reinicio_fallido_con_espera(self):
        with patch.object(arranque, "docker", side_effect=[self.respuesta("aplicado", True), Mock(returncode=1),
                                                         self.respuesta("listo", True)]) as docker, \
             patch.object(arranque.time, "monotonic", return_value=100), patch.object(arranque, "aviso"):
            with self.assertRaises(arranque.Esperar):
                arranque.revisar_motor_whatsapp()
            with self.assertRaises(arranque.Esperar):
                arranque.revisar_motor_whatsapp()
        self.assertFalse(arranque.motor_revisado)
        self.assertEqual(sum(c.args[0] == "restart" for c in docker.call_args_list), 1)

    def test_receptor_diferente_se_informa_y_permanece_disponible_para_el_bot(self):
        with patch.object(arranque, "docker", return_value=self.respuesta("no_aplicable", False)) as docker, \
             patch.object(arranque, "aviso"):
            arranque.revisar_motor_whatsapp()
        self.assertTrue(arranque.motor_revisado)
        self.assertFalse(arranque.reinicio_motor_solicitado)
        self.assertEqual(docker.call_count, 1)

    def test_error_en_la_comprobacion_permite_un_reintento(self):
        with patch.object(arranque, "docker", return_value=Mock(returncode=1, stdout="")):
            with self.assertRaises(arranque.Esperar):
                arranque.revisar_motor_whatsapp()
        self.assertFalse(arranque.motor_revisado)
        self.assertFalse(arranque.reinicio_motor_solicitado)


if __name__ == "__main__":
    unittest.main(verbosity=2)
