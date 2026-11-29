"""
Avisos al celular de las líderes cuando el equipo les responde una consulta (notificaciones "push").

Para no llenarlas de avisos si se responden muchas consultas seguidas:
  • Se agrupan: después de una respuesta se espera ESPERA segundos sin respuestas nuevas para esa
    líder (y nunca más de ESPERA_MAXIMA desde la primera) y le llega UN aviso: "Te respondimos 4 consultas".
  • Como mucho MAXIMO_POR_HORA avisos por hora a cada una. Si ya tuvo esa cantidad, el aviso no se pierde:
    espera (y se sigue agrupando) hasta que pase la hora, así siempre se entera de las últimas respuestas.

La clave para firmar los avisos (VAPID) sale de la clave secreta del panel: no hay que guardar nada aparte,
y no cambia entre reinicios (si cambiara, las suscripciones dejarían de andar).
"""
import base64
import hashlib
import json
import threading
import time
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

ESPERA = 120            # segundos sin respuestas nuevas para esa líder antes de avisar
ESPERA_MAXIMA = 600     # si se le siguen respondiendo, igual se avisa a los 10 minutos de la primera
MAXIMO_POR_HORA = 3
VENTANA = 3600
CONTACTO = "https://agenciasupernovas.com"


def _b64(datos: bytes) -> str:
    return base64.urlsafe_b64encode(datos).rstrip(b"=").decode()


class Avisos:
    def __init__(self, secreto: str, db, zona, marca: str = "Supernovas", con_logo: bool = True) -> None:
        self.marca, self.con_logo = marca, con_logo
        self._db = db
        self._zona = zona
        semilla = int.from_bytes(hashlib.sha256(("avisos-push|" + secreto).encode()).digest(), "big")
        orden = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551   # del P-256
        self._privada = ec.derive_private_key(semilla % (orden - 1) + 1, ec.SECP256R1())
        punto = self._privada.public_key().public_bytes(serialization.Encoding.X962,
                                                         serialization.PublicFormat.UncompressedPoint)
        self.publica = _b64(punto)       # la que usa el navegador para suscribirse
        self._pem = self._privada.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                serialization.NoEncryption()).decode()
        self._vapid = None                       # se arma la primera vez que se manda un aviso
        self._pendientes: dict[str, list] = {}   # usuario -> [cantidad, primera, última]
        self._candado = threading.Lock()

    # ---- Cola: se llama cada vez que el panel responde una consulta de la web ----

    def encolar(self, usuario: str, ahora: float | None = None) -> None:
        ahora = time.time() if ahora is None else ahora
        with self._candado:
            p = self._pendientes.setdefault(usuario, [0, ahora, ahora])
            p[0] += 1
            p[2] = ahora

    def procesar(self, ahora: float | None = None) -> list[tuple[str, str]]:
        """Manda los avisos que ya esperaron lo suficiente. Devuelve [(usuario, texto)] de los enviados."""
        ahora = time.time() if ahora is None else ahora
        with self._candado:
            listos = [(u, p[0]) for u, p in self._pendientes.items()
                      if ahora - p[2] >= ESPERA or ahora - p[1] >= ESPERA_MAXIMA]
            for u, _ in listos:
                del self._pendientes[u]
        enviados = []
        momento = datetime.fromtimestamp(ahora, timezone.utc).replace(tzinfo=None)
        for usuario, cantidad in listos:
            if self._db.avisos_desde(usuario, momento - timedelta(seconds=VENTANA)) >= MAXIMO_POR_HORA:
                # Ya tuvo 3 en la última hora: se guarda para más tarde (sumándose a las que vengan).
                with self._candado:
                    p = self._pendientes.setdefault(usuario, [0, ahora, ahora])
                    p[0] += cantidad
                    p[1] = min(p[1], ahora)
                continue
            texto = "Te respondimos tu consulta." if cantidad == 1 else f"Te respondimos {cantidad} consultas."
            if self._mandar(usuario, {"titulo": self.marca, "texto": texto, "url": "/consultas", "logo": self.con_logo}):
                self._db.registrar_aviso(usuario, momento)
                enviados.append((usuario, texto))
        return enviados

    def _mandar(self, usuario: str, datos: dict) -> bool:
        from py_vapid import Vapid02
        from pywebpush import WebPushException, webpush
        if self._vapid is None:  # pywebpush no acepta la clave en texto PEM: hay que pasarle el objeto
            self._vapid = Vapid02.from_pem(self._pem.encode())
        llego = False
        for s in self._db.suscripciones_de(usuario):
            try:
                webpush({"endpoint": s["endpoint"], "keys": {"p256dh": s["p256dh"], "auth": s["auth"]}},
                        json.dumps(datos, ensure_ascii=False), vapid_private_key=self._vapid,
                        vapid_claims={"sub": CONTACTO}, ttl=24 * 3600, timeout=10,
                        headers={"Urgency": "high"})  # que llegue aunque el celular esté en reposo
                llego = True
            except WebPushException as error:
                codigo = getattr(error.response, "status_code", None)
                if codigo in (404, 410):           # el celular ya no tiene esa suscripción
                    self._db.borrar_suscripcion(s["endpoint"])
                else:
                    print(f"Avisos: no pude avisarle a {usuario} ({codigo}: {error})", flush=True)
            except Exception as error:
                print(f"Avisos: no pude avisarle a {usuario} ({type(error).__name__}: {error})", flush=True)
        if llego:
            print(f"Avisos: se le avisó a {usuario}: {datos['texto']}", flush=True)
        return llego

    def bucle(self) -> None:
        while True:
            time.sleep(15)
            try:
                self.procesar()
            except Exception as error:
                print(f"Avisos: error ({type(error).__name__}: {error})", flush=True)
