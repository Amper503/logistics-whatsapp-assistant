import codecs
from contextlib import contextmanager
from io import StringIO
import os
from pathlib import Path
import re
import sys
import tempfile

from dotenv.parser import parse_stream

RAIZ = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RAIZ / "src"))
from configuracion import lista, numero

NUMEROS = "NUMEROS_AUTORIZADOS"
GRUPOS = "GRUPOS_AUTORIZADOS"
LIDS = "LIDS_AUTORIZADOS"
AUTOMATICO = "GRUPO_AUTOMATICO"
PERMISOS = (NUMEROS, GRUPOS, LIDS, AUTOMATICO)


def telefono(entrada):
    valor = numero(entrada) if entrada.isascii() else ""
    if not valor or valor.startswith("0"):
        raise ValueError("Ingresa un teléfono con código de país, o un móvil peruano de nueve dígitos.")
    return valor


def jid_grupo(entrada):
    if not re.fullmatch(r"[0-9]+(?:-[0-9]+)?@g\.us", entrada):
        raise ValueError("El identificador del grupo debe ser el JID completo que termina en @g.us.")
    return entrada


def lid_contacto(entrada):
    valor = entrada.removesuffix("@lid")
    if not re.fullmatch(r"[0-9]+", valor):
        raise ValueError("Ingresa el LID numérico confirmado del contacto. También puedes pegarlo con @lid.")
    return valor


def leer_campos(texto):
    campos = {}
    for dato in parse_stream(StringIO(texto)):
        if dato.error:
            raise ValueError(f"Revisa la sintaxis de .env en la línea {dato.original.line}.")
        if dato.key is not None:
            if dato.key in campos:
                raise ValueError(f"Hay una clave repetida en .env, línea {dato.original.line}.")
            campos[dato.key] = dato.value or ""
    return campos


def comprobar_entorno(campos, claves):
    for clave in claves:
        if clave in os.environ and os.environ[clave] != campos.get(clave, ""):
            raise ValueError(f"Windows o la consola define {clave} con otro valor. Revisa esa variable y reabre la herramienta.")


@contextmanager
def bloqueo(ruta):
    with ruta.open("a+b") as archivo:
        archivo.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(archivo.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(archivo, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError("Otra ventana está guardando los accesos. Vuelve a intentar el cambio.") from None
        yield
        # Al cerrar el archivo, el sistema libera el bloqueo incluso si el proceso termina.


def sustituir(texto, clave, valor, existente):
    if not existente:
        salto = "\r\n" if "\r\n" in texto else "\n"
        separador = "" if not texto or texto.endswith(("\r", "\n")) else salto
        return texto + separador + clave + "=" + valor + salto
    patron = (r"(?m)^(?P<inicio>[ \t]*(?:export[ \t]+)?" + re.escape(clave)
              + r"""[ \t]*=[ \t]*)(?P<valor>'[^'\r\n]*'|"[^"\r\n]*"|[^#\r\n]*?)(?P<fin>[ \t]*(?:#[^\r\n]*)?)(?=\r?$)""")
    def reemplazar(m):
        original = m["valor"]
        comilla = original[0] if original.startswith(("'", '"')) else ""
        fin = m["fin"]
        if fin.startswith("#"):
            fin = " " + fin
        return m["inicio"] + comilla + valor + comilla + fin
    # Se edita únicamente la asignación de este campo, incluso si otra clave contiene texto multilínea.
    partes = []
    for dato in parse_stream(StringIO(texto)):
        fragmento = dato.original.string
        if dato.key == clave:
            fragmento, cantidad = re.subn(patron, reemplazar, fragmento)
            if cantidad != 1:
                raise ValueError(f"Escribe {clave} en una sola línea antes de usar el asistente.")
        partes.append(fragmento)
    return "".join(partes)


class ConfiguracionLocal:
    def __init__(self, ruta):
        self.ruta = Path(ruta)
        try:
            self.original = self.ruta.read_bytes()
        except FileNotFoundError:
            raise ValueError("Falta .env. Consulta «Primera instalación» en README.md o copia tu .env de trabajo.") from None
        self.texto = self.original.decode("utf-8-sig")
        self.campos = leer_campos(self.texto)

    def lista(self, clave):
        valores = lista(self.campos.get(clave))
        if clave == NUMEROS:
            return {telefono(v) for v in valores}
        return valores

    def guardar(self, cambios):
        if not cambios or not cambios.keys() <= set(PERMISOS):
            raise ValueError("La herramienta solo edita los cuatro campos de acceso y reportes.")
        nuevos = {**self.campos, **cambios}
        for n in lista(nuevos.get(NUMEROS)):
            telefono(n)
        for grupo in lista(nuevos.get(GRUPOS)):
            jid_grupo(grupo)
        if any(not re.fullmatch(r"[0-9]+", v) for v in lista(nuevos.get(LIDS))):
            raise ValueError("Revisa LIDS_AUTORIZADOS en .env.")
        if nuevos.get(AUTOMATICO) and nuevos[AUTOMATICO] not in lista(nuevos.get(GRUPOS)):
            raise ValueError("El grupo de reportes debe estar entre los grupos autorizados.")
        comprobar_entorno(nuevos, PERMISOS)
        texto = self.texto
        for clave, valor in cambios.items():
            if not re.fullmatch(r"[0-9,@.gus-]*", valor):
                raise ValueError(f"Valor no válido para {clave}.")
            texto = sustituir(texto, clave, valor, clave in self.campos)
        if leer_campos(texto) != nuevos:
            raise ValueError("No se pudo verificar la actualización de .env.")
        if texto == self.texto:
            return False
        prefijo = codecs.BOM_UTF8 if self.original.startswith(codecs.BOM_UTF8) else b""
        contenido = prefijo + texto.encode("utf-8")
        with bloqueo(self.ruta.with_name(".env.lock")):
            fd, nombre = tempfile.mkstemp(dir=self.ruta.parent, prefix=".env.", suffix=".tmp")
            temporal = Path(nombre)
            try:
                with os.fdopen(fd, "wb") as salida:
                    salida.write(contenido)
                    salida.flush()
                    os.fsync(salida.fileno())
                if self.ruta.read_bytes() != self.original:
                    raise ValueError(".env cambió en otra ventana. Revisa la lista actual y repite la operación.")
                os.replace(temporal, self.ruta)
            finally:
                temporal.unlink(missing_ok=True)
        self.original = contenido
        self.texto = texto
        self.campos = nuevos
        return True
