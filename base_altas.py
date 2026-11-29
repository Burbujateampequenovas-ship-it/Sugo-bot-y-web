"""
Altas y saludos en la base de datos (Postgres en Railway; SQLite en tu PC para probar).

Reemplaza a la clase Planilla de planilla.py: tiene las mismas funciones (el bot no nota la
diferencia), pero lee y escribe en la base en vez de en Google Sheets. Las reglas son las mismas
(una fila por persona, duplicados, qué hacer si ya tiene el alta, etc.).

Cada fila se sigue identificando por su "archivo" (ej. "Altas SUGO 2026-11") y su número de fila,
como cuando estaban en la planilla: así el panel y los mensajes del bot no cambian. Una fila nueva
va al "archivo" del mes con el número siguiente al último.

(El 12/11/2026 se trajeron una sola vez las altas y saludos de las planillas; desde entonces todo
vive en la base.)
"""
import asyncio
import importlib.util
import logging
from dataclasses import dataclass
from pathlib import Path

from reglas import (
    COLUMNA_ALTA_DADA, COLUMNA_CAPACITACION, COLUMNA_MENSAJE_ENVIADO, COLUMNA_RECORDATORIO, COLUMNAS,
    ENCABEZADOS, ENCABEZADOS_SALUDOS, NOTA_ATENDIDO, OK, SEPARADOR_CAPACITACIONES, SIN_VERIFICAR,
    SOLICITUD_VERIFICO, EstadoDeFila, Resultado, SaludoPendiente, calcular_estado, nombres_de_archivo,
    solicitud_rechazada, ya_es_miembro,
)

log = logging.getLogger(__name__)


def _cargar_db():
    """Carga web/db.py (la misma definición de tablas que usa el panel)."""
    ruta = Path(__file__).resolve().parent / "web" / "db.py"
    spec = importlib.util.spec_from_file_location("db_panel", ruta)
    modulo = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modulo)
    modulo.preparar()
    return modulo


@dataclass
class AltaPorAvisar:
    """Una fila con "Alta dada" tildada y la capacitación todavía sin mandar."""
    archivo: str
    numero: int
    id_telegram: str
    nombre: str
    recordatorio: str = ""  # lo que ya tenía anotado en "Recordatorio"


def _limpia(datos: dict) -> dict:
    return {c: str(datos.get(c, "") or "").strip() for c in ENCABEZADOS}


class BaseAltas:
    def __init__(self) -> None:
        self._db = None
        # Las escrituras van de a una, así dos capturas que llegan juntas no pisan la misma fila.
        self._candado = asyncio.Lock()

    # ---------- Parte sincrónica (corre en un hilo aparte) ----------

    def _base(self):
        if self._db is None:
            self._db = _cargar_db()
        return self._db

    @staticmethod
    def _archivos() -> tuple[str, str]:
        """(archivo de este mes, archivo del mes anterior)."""
        return nombres_de_archivo()

    def _ventana(self) -> list[str]:
        """Los archivos donde se busca a cada persona: el del mes anterior y el de este mes."""
        actual, anterior = self._archivos()
        return [anterior, actual]

    def _altas(self, toda_la_historia: bool = False, **filtros) -> list[tuple[str, int, dict]]:
        """Altas que cumplen esos filtros (ver db.altas_donde), de la más vieja a la más nueva."""
        archivos = None if toda_la_historia else self._ventana()
        return [(a, n, _limpia(d)) for a, n, d in self._base().altas_donde(archivos, **filtros)]

    def _saludos(self, **filtros) -> list[tuple[str, int, dict]]:
        return [(a, n, {c: str(d.get(c, "") or "").strip() for c in ENCABEZADOS_SALUDOS})
                for a, n, d in self._base().saludos_donde(self._ventana(), **filtros)]

    def _nueva_fila(self, fila: dict) -> tuple[str, int]:
        archivo = self._archivos()[0]
        numero = self._base().siguiente_fila("altas", archivo)
        self._base().guardar_parcial(archivo, numero, {c: fila[c] for c in COLUMNAS})
        return archivo, numero

    def _iniciar(self) -> str:
        actual, anterior = self._archivos()
        cantidad = len(self._base().estados_altas([anterior, actual]))
        return f"✅ Base de datos: {cantidad} altas de «{anterior}» y «{actual}»."

    def _guardar(self, base: dict, parte: str, campos: dict) -> Resultado:
        id_telegram = base["ID Telegram"]
        id_sugo = campos.get("ID Sugo", "")

        # 1) ¿Ese ID de Sugo ya está cargado? Se busca en TODA la historia: si ya estuvo alguna vez,
        #    no se carga de nuevo (te avisa con la fila vieja y decidís vos).
        if parte == "perfil" and id_sugo:
            for archivo, numero, fila in self._altas(toda_la_historia=True, id_sugo=id_sugo):
                accion = "repetida" if fila["ID Telegram"] == id_telegram else "duplicada"
                return Resultado(accion, numero, archivo, fila)

        # 2) Buscar la última fila de esta persona (mes actual o anterior).
        de_la_persona = self._altas(id_telegram=id_telegram)
        elegida = de_la_persona[-1] if de_la_persona else None
        if elegida and parte == "perfil" and elegida[2]["ID Sugo"]:
            if not id_sugo:
                return Resultado("ignorada", elegida[1], elegida[0], elegida[2])
            elegida = None  # manda otra cuenta de Sugo desde el mismo chat: fila nueva
        if elegida and parte == "agencia" and elegida[2][COLUMNA_ALTA_DADA].upper() == "TRUE":
            # Ya le diste el alta: si vuelve a mandar la solicitud (ej. Sugo se la rechazó), lo resolvés vos.
            return Resultado("con_alta", elegida[1], elegida[0], elegida[2])
        if elegida and parte == "agencia" and ya_es_miembro(campos.get("Estado solicitud", "")):
            previa = elegida[2]
            if previa["Estado"] == SIN_VERIFICAR:
                # Era miembro temporal y ahora figura como miembro: verificó el rostro, es su alta.
                campos = {**campos, "Estado solicitud": SOLICITUD_VERIFICO,
                          "Fecha solicitud": previa["Fecha solicitud"]}
            elif previa["Estado"] == OK or previa["Fecha solicitud"]:
                # Ya había mandado su solicitud (o estaba OK): que ahora figure como miembro
                # es porque se la aprobaron. No se pisa lo que ya estaba.
                return Resultado("repetida", elegida[1], elegida[0], previa)
        if elegida and parte == "agencia" and elegida[2]["Estado"] == OK:
            actual_fila = elegida[2]
            misma_solicitud = (actual_fila["ID agencia"] == campos.get("ID agencia")
                               and actual_fila["Fecha solicitud"] == campos.get("Fecha solicitud"))
            if misma_solicitud and not solicitud_rechazada(campos.get("Estado solicitud", "")):
                return Resultado("repetida", elegida[1], elegida[0], actual_fila)
            if campos.get("Obs. agencia"):  # captura dudosa: no pisa una fila que ya estaba OK
                return Resultado("ignorada", elegida[1], elegida[0], actual_fila)

        # 3a) Fila nueva (en el archivo del mes).
        if elegida is None:
            fila = {columna: "" for columna in COLUMNAS}
            fila.update(base)
            fila.update(campos)
            fila["Estado"] = calcular_estado(fila)
            archivo, numero = self._nueva_fila(fila)
            return Resultado("nueva", numero, archivo, fila)

        # 3b) Completar la fila existente (aunque esté en el mes anterior).
        archivo, numero, fila = elegida
        fila = dict(fila)
        anterior_estado = fila["Estado"]
        fila.update(campos)
        fila["Estado"] = calcular_estado(fila)
        self._base().guardar_parcial(archivo, numero, {c: fila[c] for c in COLUMNAS})
        return Resultado("actualizada", numero, archivo, fila, anterior_estado)

    def _fila_de(self, id_telegram: str) -> dict | None:
        filas = self._altas(id_telegram=id_telegram)
        return filas[-1][2] if filas else None

    def _registrar_falla(self, base: dict, nota: str) -> Resultado:
        """
        Anota una imagen que no se pudo leer, para que quede en REVISAR y no se pierda.
        Si la persona tiene una fila a medias, la nota va ahí (en la parte que le falta);
        si no, se crea una fila nueva.
        """
        elegida = next(((a, n, f) for a, n, f in reversed(self._altas(id_telegram=base["ID Telegram"]))
                        if f["Estado"] != OK), None)
        if elegida is None:
            fila = {columna: "" for columna in COLUMNAS}
            fila.update(base)
            fila["Obs. perfil"] = nota
            fila["Estado"] = calcular_estado(fila)
            archivo, numero = self._nueva_fila(fila)
            return Resultado("nueva", numero, archivo, fila)
        archivo, numero, fila = elegida
        fila = dict(fila)
        anterior_estado = fila["Estado"]
        # Si ya tiene el perfil y le falta la agencia, la nota va en la parte de agencia.
        columna = "Obs. agencia" if fila["ID Sugo"] and not fila["ID agencia"] else "Obs. perfil"
        fila[columna] = f"{fila[columna]}. {nota}" if fila[columna] else nota
        fila["Estado"] = calcular_estado(fila)
        self._base().guardar_parcial(archivo, numero, {c: fila[c] for c in COLUMNAS})
        return Resultado("actualizada", numero, archivo, fila, anterior_estado)

    def _altas_por_avisar(self) -> list[AltaPorAvisar]:
        return [AltaPorAvisar(a, n, f["ID Telegram"], f["Nombre Telegram"]) for a, n, f in self._altas(por_avisar=True)
                if f[COLUMNA_ALTA_DADA].upper() == "TRUE" and f[COLUMNA_MENSAJE_ENVIADO].upper() in ("", "FALSE")
                and f["ID Telegram"]]

    def _estados_de_filas(self) -> list[EstadoDeFila]:
        return [EstadoDeFila(a, n, id_tg.strip(), nombre.strip(), estado.strip().upper(), bool(alta))
                for a, n, id_tg, nombre, estado, alta in self._base().estados_altas(self._ventana())
                if id_tg.strip()]

    def _marcar_enviado(self, alta: AltaPorAvisar, texto: str, capacitacion: str = "") -> None:
        """Anota "Mensaje enviado" y, si se mandó, a qué capacitación se la invitó."""
        self._base().guardar_parcial(alta.archivo, alta.numero,
                                     {COLUMNA_MENSAJE_ENVIADO: texto, COLUMNA_CAPACITACION: capacitacion})

    def _por_recordar(self, capacitacion: str) -> list[AltaPorAvisar]:
        """Filas invitadas a esa capacitación (texto dd/mm/aaaa hh:mm) que todavía no tienen recordatorio."""
        pendientes = []
        for archivo, numero, fila in self._altas(capacitacion=capacitacion):
            asignadas = [c.strip() for c in fila[COLUMNA_CAPACITACION].split(SEPARADOR_CAPACITACIONES.strip())]
            anotado = fila[COLUMNA_RECORDATORIO]
            # Con un solo horario alcanza con que haya algo anotado (las filas viejas no dicen de cuál).
            ya_recordado = capacitacion in anotado if len(asignadas) > 1 else bool(anotado)
            if capacitacion in asignadas and not ya_recordado and fila["ID Telegram"]:
                pendientes.append(AltaPorAvisar(archivo, numero, fila["ID Telegram"], fila["Nombre Telegram"], anotado))
        return pendientes

    def _marcar_recordatorio(self, alta: AltaPorAvisar, texto: str, capacitacion: str) -> None:
        """Anota el recordatorio de ese horario, sin borrar el de otro horario del mismo día."""
        nuevo = f"{texto} ({capacitacion})"
        if alta.recordatorio:
            nuevo = f"{alta.recordatorio} | {nuevo}"
        self._base().guardar_parcial(alta.archivo, alta.numero, {COLUMNA_RECORDATORIO: nuevo})

    def _datos_de_filas(self, numeros: list[int]) -> list[tuple[int, str, str]]:
        """(número, nombre, ID Telegram) de esas filas del archivo de este mes (o del anterior si está vacío)."""
        actual, anterior = self._archivos()
        archivo = actual if self._base().siguiente_fila("altas", actual) > 2 else anterior
        por_numero = {n: _limpia(f) for _, n, f in self._base().altas_donde([archivo])}
        return [(n, por_numero[n]["Nombre Telegram"], por_numero[n]["ID Telegram"])
                for n in numeros if n in por_numero and por_numero[n]["ID Telegram"]]

    def _ids_conocidos(self) -> set[str]:
        """IDs de Telegram que ya están en las altas o que ya se saludaron (mes actual y anterior)."""
        return self._base().ids_de_altas_y_saludos(self._ventana())

    def _en_historial(self, id_telegram: str) -> bool:
        return self._base().en_historial(id_telegram)

    def _seguimientos_pendientes(self) -> list[SaludoPendiente]:
        saludos = self._saludos(sin_seguimiento=True)
        con_capturas = self._base().ids_con_alta([s["ID Telegram"] for _, _, s in saludos], self._ventana())
        pendientes = []
        for archivo, numero, s in saludos:
            if not s["ID Telegram"] or s["Seguimiento"]:
                continue
            pendientes.append(SaludoPendiente(archivo, numero, s["ID Telegram"], s["Nombre Telegram"],
                                              s["Fecha y hora"], s["ID Telegram"] in con_capturas))
        return pendientes

    def _marcar_seguimiento(self, pendiente: SaludoPendiente, texto: str) -> None:
        self._base().guardar_saludo(pendiente.archivo, pendiente.numero, {"Seguimiento": texto})

    def _agregar_saludo(self, datos: dict) -> None:
        archivo = self._archivos()[0]
        self._base().guardar_saludo(archivo, self._base().siguiente_fila("saludos", archivo), datos)

    def _marcar_atendido(self, base: dict) -> None:
        """
        Le escribiste vos a mano a esa persona: no hay que saludarla ni recordarle nada.
        Queda en Saludos para que el bot lo sepa también después de reiniciarse.
        """
        id_telegram = base["ID Telegram"]
        ya_estaba = False
        for archivo, numero, s in self._saludos(id_telegram=id_telegram):
            ya_estaba = True
            if not s["Seguimiento"]:
                self._base().guardar_saludo(archivo, numero, {"Seguimiento": NOTA_ATENDIDO})
        if ya_estaba:
            return
        if self._altas(id_telegram=id_telegram):
            return  # ya está en las altas: el bot la conoce
        datos = {c: base.get(c, "") for c in ENCABEZADOS_SALUDOS[:4]}
        self._agregar_saludo({**datos, "Primer mensaje": "(chat que ya venías atendiendo)",
                              "Seguimiento": NOTA_ATENDIDO})

    def _motivo_para_no_pedir(self, id_telegram: str) -> str:
        """Por qué no hay que pedirle la captura que falta a esa persona ("" = se le puede pedir)."""
        recibio_video = tiene_fila = atendido = False
        for _, _, s in self._saludos(id_telegram=id_telegram):
            if s["Seguimiento"] == NOTA_ATENDIDO:
                atendido = True  # le escribiste vos alguna vez (no frena si ya mandó una captura buena)
            else:
                recibio_video = True
        for _, _, f in self._altas(id_telegram=id_telegram):
            if f[COLUMNA_ALTA_DADA].upper() == "TRUE":
                return "ya tiene el alta dada"
            tiene_fila = True  # mandó una captura buena: ya está en el proceso aunque no esté en Saludos
        # Si ya tiene fila en Altas está en pleno proceso de alta: se le pide aunque la hayas
        # atendido vos antes (si le escribiste DESPUÉS de su captura, no: ver pedir_faltante).
        if tiene_fila or (recibio_video and not atendido):
            return ""
        if atendido:
            return "ya la venís atendiendo vos y todavía no mandó ninguna captura buena"
        return "no le mandamos el video de bienvenida (ni tiene fila en Altas)"

    # ---------- Parte asincrónica (la que usa el bot) ----------

    async def _correr(self, funcion, *args):
        async with self._candado:
            return await asyncio.to_thread(funcion, *args)

    async def iniciar(self) -> str:
        """Conecta con la base al arrancar el bot. Devuelve un resumen para el aviso de inicio."""
        return await self._correr(self._iniciar)

    async def guardar(self, base: dict, parte: str, campos: dict) -> Resultado:
        """Guarda una captura en la fila de esa persona (o crea una nueva). Si la base falla, lanza el error."""
        return await self._correr(self._guardar, base, parte, campos)

    async def fila_de(self, id_telegram: str) -> dict | None:
        """La última fila de esa persona (mes actual o anterior), o None."""
        return await self._correr(self._fila_de, id_telegram)

    async def registrar_falla(self, base: dict, nota: str) -> Resultado:
        return await self._correr(self._registrar_falla, base, nota)

    async def altas_por_avisar(self) -> list[AltaPorAvisar]:
        """Filas (mes actual y anterior) con "Alta dada" tildada y "Mensaje enviado" vacío."""
        return await self._correr(self._altas_por_avisar)

    async def estados_de_filas(self) -> list[EstadoDeFila]:
        return await self._correr(self._estados_de_filas)

    async def marcar_enviado(self, alta: AltaPorAvisar, texto: str, capacitacion: str = "") -> None:
        """Anota en "Mensaje enviado" (así no se vuelve a mandar) y la capacitación asignada."""
        await self._correr(self._marcar_enviado, alta, texto, capacitacion)

    async def por_recordar(self, capacitacion: str) -> list[AltaPorAvisar]:
        return await self._correr(self._por_recordar, capacitacion)

    async def marcar_recordatorio(self, alta: AltaPorAvisar, texto: str, capacitacion: str) -> None:
        await self._correr(self._marcar_recordatorio, alta, texto, capacitacion)

    async def datos_de_filas(self, numeros: list[int]) -> list[tuple[int, str, str]]:
        return await self._correr(self._datos_de_filas, numeros)

    async def ids_conocidos(self) -> set[str]:
        return await self._correr(self._ids_conocidos)

    async def en_historial(self, id_telegram: str) -> bool:
        """True si esa persona ya había escrito antes del bot (historial de Telegram cargado en el panel)."""
        return await self._correr(self._en_historial, id_telegram)

    async def registrar_saludo(self, base: dict, primer_mensaje: str) -> None:
        """Anota en Saludos que a esa persona ya se la saludó."""
        datos = {c: base.get(c, "") for c in ENCABEZADOS_SALUDOS[:4]}
        await self._correr(self._agregar_saludo, {**datos, "Primer mensaje": primer_mensaje, "Seguimiento": ""})

    async def marcar_atendido(self, base: dict) -> None:
        await self._correr(self._marcar_atendido, base)

    async def motivo_para_no_pedir(self, id_telegram: str) -> str:
        return await self._correr(self._motivo_para_no_pedir, id_telegram)

    async def seguimientos_pendientes(self) -> list[SaludoPendiente]:
        return await self._correr(self._seguimientos_pendientes)

    async def marcar_seguimiento(self, pendiente: SaludoPendiente, texto: str) -> None:
        await self._correr(self._marcar_seguimiento, pendiente, texto)

    async def latido(self) -> None:
        """El bot está vivo: lo anota en la base (la web lo muestra en /salud)."""
        await asyncio.to_thread(lambda: self._base().latido("bot"))

    async def archivo_del_mes_faltante(self) -> str | None:
        """Con la base no hay planillas que crear a mano."""
        return None
