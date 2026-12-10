import os
from pathlib import Path
import re
from urllib.parse import quote, urlsplit

from dotenv import dotenv_values, load_dotenv


RAIZ = Path(__file__).resolve().parents[1]
NECESARIOS = ("EVOLUTION_API_KEY", "APPS_SCRIPT_URL", "APPS_SCRIPT_TOKEN")


def numero(valor):
    valor = str(valor).strip()
    if not re.fullmatch(r"\+?[\d ()-]+", valor):
        return ""
    digitos = re.sub(r"\D", "", valor)
    if len(digitos) == 9 and digitos.startswith("9"):
        digitos = "51" + digitos
    return digitos if 8 <= len(digitos) <= 15 else ""


def lista(valor):
    return {v.strip() for v in str(valor or "").split(",") if v.strip()}


def conexion_postgres(valores):
    usuario = quote(valores.get("POSTGRES_USER", "evolution"), safe="")
    clave = quote(valores.get("POSTGRES_PASSWORD", ""), safe="")
    base = quote(valores.get("POSTGRES_DB", "evolution"), safe="")
    return f"postgresql://{usuario}:{clave}@postgres:5432/{base}?schema=public"


def validar(valores):
    faltan = [k for k in NECESARIOS if not valores.get(k, "").strip()]
    if faltan:
        raise ValueError("Falta completar " + ", ".join(faltan) + " en .env.")
    for clave in ("EVOLUTION_URL", "APPS_SCRIPT_URL", "WEBHOOK_URL"):
        url = valores.get(clave, "")
        partes = urlsplit(url)
        if partes.scheme not in ("http", "https") or not partes.hostname:
            raise ValueError("Revisa " + clave + " en .env.")
    if valores.get("GRUPO_AUTOMATICO") and valores["GRUPO_AUTOMATICO"] not in lista(valores.get("GRUPOS_AUTORIZADOS")):
        raise ValueError("GRUPO_AUTOMATICO debe figurar en GRUPOS_AUTORIZADOS.")
    for clave, minimo, maximo in (("CACHE_TTL", 0, 86400), ("MAX_MESSAGE_AGE_SECONDS", 1, 86400),
                                   ("CHAT_COOLDOWN_SECONDS", 0, 3600)):
        try:
            valor = float(valores.get(clave, ""))
        except (TypeError, ValueError):
            raise ValueError("Revisa " + clave + " en .env.") from None
        if not minimo <= valor <= maximo or (clave != "CHAT_COOLDOWN_SECONDS" and not valor.is_integer()):
            raise ValueError("Revisa " + clave + " en .env.")
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", valores.get("EVOLUTION_INSTANCE", "")):
        raise ValueError("Revisa EVOLUTION_INSTANCE en .env.")
    for n in lista(valores.get("NUMEROS_AUTORIZADOS")):
        if not numero(n):
            raise ValueError("Revisa NUMEROS_AUTORIZADOS en .env.")
    for lid in lista(valores.get("LIDS_AUTORIZADOS")):
        if not lid.isdigit():
            raise ValueError("LIDS_AUTORIZADOS admite identificadores numéricos separados por coma.")
    for grupo in lista(valores.get("GRUPOS_AUTORIZADOS")):
        if not re.fullmatch(r"\d+(?:-\d+)?@g\.us", grupo):
            raise ValueError("Revisa los identificadores de GRUPOS_AUTORIZADOS.")


def preparar():
    archivo = RAIZ / ".env"
    if not archivo.is_file() and not all(os.getenv(k) for k in NECESARIOS):
        raise ValueError("Falta .env. Extrae todos los archivos del ZIP en la misma carpeta.")
    load_dotenv(archivo, encoding="utf-8-sig", interpolate=False)
    valores = dict(dotenv_values(RAIZ / ".env.example", interpolate=False))
    valores.update({k: v for k, v in os.environ.items() if k in valores})
    validar(valores)
    if not os.getenv("DATABASE_CONNECTION_URI") and os.getenv("POSTGRES_PASSWORD"):
        os.environ["DATABASE_CONNECTION_URI"] = conexion_postgres(valores)


if __name__ == "__main__":
    preparar()
