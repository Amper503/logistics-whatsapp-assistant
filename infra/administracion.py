import ipaddress
import re
import sys
import time
from urllib.parse import quote, urlsplit
import webbrowser

import requests

from accesos import (AUTOMATICO, GRUPOS, LIDS, NUMEROS, PERMISOS, RAIZ, ConfiguracionLocal,
                     comprobar_entorno, jid_grupo, lid_contacto, telefono)


class NoDisponible(ValueError):
    """Fallo transitorio al consultar la instancia."""


class Evolution:
    def __init__(self, campos):
        comprobar_entorno(campos, ("EVOLUTION_URL", "EVOLUTION_INSTANCE", "EVOLUTION_API_KEY"))
        self.base = campos.get("EVOLUTION_URL", "http://localhost:8080").rstrip("/")
        try:
            url = urlsplit(self.base)
            host = url.hostname or ""
            puerto = url.port
        except ValueError:
            raise ValueError("Revisa el servidor y el puerto de EVOLUTION_URL en .env.") from None
        try:
            local = ipaddress.ip_address(host).is_loopback
        except ValueError:
            local = host == "localhost"
        if (not host or puerto == 0 or url.username is not None or url.password is not None
                or "?" in self.base or "#" in self.base or "\\" in self.base or any(c.isspace() or not c.isprintable() for c in self.base)
                or url.scheme not in ("http", "https") or (url.scheme == "http" and not local)):
            raise ValueError("Revisa EVOLUTION_URL. Usa HTTP local o una dirección HTTPS de confianza, sin claves ni parámetros.")
        self.nombre = campos.get("EVOLUTION_INSTANCE", "Logistica")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", self.nombre):
            raise ValueError("Revisa EVOLUTION_INSTANCE en .env.")
        self.clave = campos.get("EVOLUTION_API_KEY", "")
        if not self.clave.strip() or "\n" in self.clave or "\r" in self.clave:
            raise ValueError("Completa EVOLUTION_API_KEY en .env con la clave de esta instalación.")

    def consultar(self, recurso, incluir_instancia=True, parametros=None, puede_faltar=False, espera=8):
        ruta = self.base + "/" + recurso
        if incluir_instancia:
            ruta += "/" + quote(self.nombre, safe="")
        try:
            with requests.Session() as sesion:
                sesion.trust_env = False
                r = sesion.get(ruta, params=parametros, headers={"apikey": self.clave},
                               allow_redirects=False, timeout=(3, espera))
        except requests.exceptions.SSLError:
            raise ValueError("Evolution no superó la validación del certificado HTTPS.") from None
        except requests.Timeout:
            raise NoDisponible("Evolution tardó en responder. Vuelve a intentar la consulta.") from None
        except requests.ConnectionError:
            raise NoDisponible("Evolution aún no responde. Abre Iniciar_Bot_Demo.bat y espera a Docker Desktop.") from None
        except requests.RequestException:
            raise ValueError("Revisa la dirección y la clave configuradas para Evolution.") from None
        if r.status_code == 404 and puede_faltar:
            return None
        if r.status_code in (401, 403):
            raise ValueError("Evolution rechazó la clave. Revisa EVOLUTION_API_KEY en el .env local.")
        if r.status_code >= 500 or r.status_code == 429:
            raise NoDisponible(f"Evolution devolvió HTTP {r.status_code}. Espera a que la instancia esté disponible.")
        if not 200 <= r.status_code < 300:
            raise ValueError(f"Evolution devolvió HTTP {r.status_code}. Revisa la instancia y el acceso a la API.")
        try:
            return r.json()
        except ValueError:
            raise ValueError("La respuesta de Evolution no se pudo leer.") from None

    def estado(self):
        datos = self.consultar("instance/connectionState", puede_faltar=True)
        if datos is None:
            return "ausente"
        info = datos.get("instance") if isinstance(datos, dict) else None
        if not isinstance(info, dict) or info.get("instanceName") != self.nombre:
            raise ValueError("La respuesta de Evolution no identifica la instancia configurada.")
        estado = info.get("state")
        if estado not in ("open", "close", "connecting", "closed", "refused"):
            raise ValueError("Evolution devolvió un estado desconocido. Revisa la sesión en Manager.")
        return estado

    def propietario(self):
        datos = self.consultar("instance/fetchInstances", False, {"instanceName": self.nombre})
        if not isinstance(datos, list):
            raise ValueError("Evolution no devolvió la lista de instancias esperada.")
        propias = [item for item in datos if isinstance(item, dict) and item.get("name") == self.nombre]
        if len(propias) != 1:
            return ""
        item = propias[0]
        if item.get("connectionStatus") not in (None, "open"):
            return ""
        jid = item.get("ownerJid")
        m = re.fullmatch(r"([0-9]{8,15})(?::[0-9]+)?@(?:s\.whatsapp\.net|c\.us)", jid) if isinstance(jid, str) else None
        return m[1] if m else ""

    def grupos(self):
        if self.estado() != "open":
            raise ValueError("Vincula primero la cuenta del bot para buscar grupos por nombre.")
        datos = self.consultar("group/fetchAllGroups", parametros={"getParticipants": "false"}, espera=120)
        if not isinstance(datos, list):
            raise ValueError("La API no devolvió la lista de grupos esperada.")
        grupos = {}
        for item in datos:
            if not isinstance(item, dict) or not re.fullmatch(r"[0-9]+(?:-[0-9]+)?@g\.us", str(item.get("id", ""))):
                continue
            nombre = item.get("subject")
            nombre = "".join(c if c.isprintable() else " " for c in nombre).strip() if isinstance(nombre, str) else ""
            grupos[item["id"]] = nombre or "(sin nombre)"
        return grupos


def confirmar(texto):
    return input(texto + " [s/N] ").strip().casefold() in ("s", "sí", "si")


def elegir_grupo(config, solo_autorizados):
    consulta = input("Nombre del grupo, * para listar los de la cuenta, o JID completo (Enter cancela): ").strip()
    if not consulta:
        return None
    if consulta.endswith("@g.us"):
        jid = jid_grupo(consulta)
        if solo_autorizados and jid not in config.lista(GRUPOS):
            raise ValueError("Ese grupo no está autorizado.")
        return jid, jid
    print("Consultando los grupos de esta cuenta. Puede tardar si pertenece a muchos grupos.", flush=True)
    grupos = Evolution(config.campos).grupos()
    opciones = [(jid, nombre) for jid, nombre in grupos.items()
                if (not solo_autorizados or jid in config.lista(GRUPOS))
                and (consulta == "*" or consulta.casefold() in nombre.casefold())]
    opciones.sort(key=lambda item: (item[1].casefold(), item[0]))
    if not opciones:
        raise ValueError("Sin coincidencias. Revisa el nombre o pega el JID completo del grupo.")
    for indice, (jid, nombre) in enumerate(opciones, 1):
        print(f"  {indice}. {nombre}  [{jid}]")
    valor = input("Elige el índice tras comprobar el nombre y el JID (Enter cancela): ").strip()
    if not valor:
        return None
    if not re.fullmatch(r"[1-9][0-9]{0,6}", valor) or int(valor) > len(opciones):
        raise ValueError("Selecciona un índice de la lista.")
    jid, nombre = opciones[int(valor) - 1]
    return jid, f"{nombre} [{jid}]"


def cambio_lista(config, clave, valor, agregar):
    actuales = config.lista(clave)
    if agregar:
        if valor in actuales:
            raise ValueError("Ya está autorizado.")
        actuales.add(valor)
    else:
        if valor not in actuales:
            raise ValueError("Ese permiso no está registrado.")
        actuales.remove(valor)
    return ",".join(sorted(actuales))


def cambiar_acceso(config, opcion):
    agregar = opcion in ("1", "3", "6")
    cambios = {}
    if opcion in ("5", "8"):
        if opcion == "8":
            if not config.campos.get(AUTOMATICO):
                print("Los reportes programados ya están desactivados.")
                return
            cambios[AUTOMATICO] = ""
            accion = "¿Desactivar el envío programado?"
        else:
            grupo = elegir_grupo(config, solo_autorizados=True)
            if not grupo:
                return
            cambios[AUTOMATICO] = grupo[0]
            accion = f"¿Enviar los reportes programados a {grupo[1]}?"
    else:
        if opcion in ("3", "4"):
            grupo = elegir_grupo(config, solo_autorizados=not agregar)
            if not grupo:
                return
            clave, (valor, etiqueta) = GRUPOS, grupo
        else:
            clave = NUMEROS if opcion in ("1", "2") else LIDS
            etiqueta = "Teléfono" if clave == NUMEROS else "LID confirmado de WhatsApp"
            entrada = input(etiqueta + " (Enter cancela): ").strip()
            if not entrada:
                return
            valor = telefono(entrada) if clave == NUMEROS else lid_contacto(entrada)
            etiqueta += " " + valor
        cambios[clave] = cambio_lista(config, clave, valor, agregar)
        accion = f"¿{'Autorizar' if agregar else 'Quitar'} {etiqueta}?"
        if not agregar and clave == GRUPOS and config.campos.get(AUTOMATICO) == valor:
            cambios[AUTOMATICO] = ""
            accion = f"¿Quitar {etiqueta} y detener sus reportes programados?"
        if not agregar and clave == NUMEROS and config.lista(LIDS):
            print("También hay permisos por LID. Un LID puede dar acceso privado por sí solo.")
            print("LID registrados:", ", ".join(sorted(config.lista(LIDS))))
            dato = input("LID de este contacto para quitarlo también, 0 si verificaste que no tiene, o Enter para cancelar: ").strip()
            if not dato:
                return
            if dato != "0":
                lid = lid_contacto(dato)
                cambios[LIDS] = cambio_lista(config, LIDS, lid, False)
                accion = f"¿Quitar el teléfono {valor} y el LID {lid}?"
    if confirmar(accion):
        if config.guardar(cambios):
            print("Guardado. Cierra la consola del bot y abre Iniciar_Bot_Demo.bat para aplicar los permisos.")
        else:
            print("La configuración ya tenía ese valor.")


def accesos(ruta):
    while True:
        config = ConfiguracionLocal(ruta)
        comprobar_entorno(config.campos, PERMISOS)
        print("\nACCESOS DEL BOT")
        print("Instancia:", config.campos.get("EVOLUTION_INSTANCE", "Logistica"))
        for clave, titulo in ((NUMEROS, "Teléfonos privados"), (GRUPOS, "Grupos"), (LIDS, "LID privados")):
            print(f"{titulo}: {', '.join(sorted(config.lista(clave))) or '(ninguno)'}")
        print("Grupo de reportes:", config.campos.get(AUTOMATICO) or "(desactivado)")
        print("\n1. Agregar número          2. Quitar número\n3. Agregar grupo           4. Quitar grupo")
        print("5. Elegir grupo de reportes\n6. Agregar LID             7. Quitar LID")
        print("8. Desactivar reportes     0. Salir")
        opcion = input("Opción: ").strip()
        if opcion == "0":
            return 0
        if opcion not in ("1", "2", "3", "4", "5", "6", "7", "8"):
            print("Elige una opción del menú.")
            continue
        try:
            cambiar_acceso(config, opcion)
        except (ValueError, OSError) as exc:
            print("Sin cambios.", exc)


def verificar_vinculo(api, esperado, limite=180):
    fin = time.monotonic() + limite
    anterior = None
    abierto = False
    while True:
        try:
            estado = api.estado()
            if not abierto:
                direccion = api.base + "/manager"
                print("Manager:", direccion)
                try:
                    webbrowser.open(direccion, new=2)
                except (OSError, webbrowser.Error):
                    pass
                abierto = True
            if estado == "open":
                cuenta = api.propietario()
                if cuenta:
                    if cuenta != esperado:
                        print(f"Cuenta distinta. Evolution informa la terminación {cuenta[-4:]}. Revisa la instancia antes de continuar.")
                        return 1
                    print(f"Cuenta verificada en {api.nombre}. El número completo coincide y termina en {cuenta[-4:]}.")
                    return 0
                mensaje = "Sesión abierta. Esperando a que Evolution identifique la cuenta."
            elif estado == "ausente":
                mensaje = "Esperando la instancia. Mantén abierta la consola de Iniciar_Bot_Demo.bat."
            else:
                mensaje = f"Sesión {estado}. En Manager abre la instancia indicada y escanea su QR desde el teléfono del bot."
        except NoDisponible as exc:
            mensaje = str(exc)
        if mensaje != anterior:
            print(mensaje, flush=True)
            anterior = mensaje
        restante = fin - time.monotonic()
        if restante <= 0:
            print("Vinculación sin confirmar. Revisa Manager y vuelve a ejecutar este asistente.")
            return 1
        time.sleep(min(3, restante))


def main(modo):
    ruta = RAIZ / ".env"
    if modo == "accesos":
        return accesos(ruta)
    if modo != "vincular":
        raise ValueError("Usa Administrar_Accesos.bat o Vincular_WhatsApp.bat.")
    api = Evolution(ConfiguracionLocal(ruta).campos)
    print(f"Instancia: {api.nombre}. Deja Iniciar_Bot_Demo.bat abierto en otra ventana.")
    print("Para un piloto usa una instancia de pruebas. En Manager entra con la clave EVOLUTION_API_KEY de tu .env.")
    print("En el teléfono del bot abre Dispositivos vinculados > Vincular un dispositivo y escanea el QR de esa instancia.")
    esperado = input("Número que usarás como bot, con código de país (Enter cancela): ").strip()
    if not esperado:
        print("Vinculación cancelada.")
        return 1
    return verificar_vinculo(api, telefono(esperado))


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1] if len(sys.argv) == 2 else ""))
    except (EOFError, KeyboardInterrupt):
        sys.exit("\nOperación cancelada.")
    except (OSError, ValueError) as error:
        sys.exit(str(error))
