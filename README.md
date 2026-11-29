# Bot de altas Sugo + panel agenciasupernovas.com

Dos programas que comparten una base de datos (Postgres en Railway):

- **El bot** (`bot.py`): trabaja en segundo plano en **tus chats privados** gracias a Telegram Business (Secretary Mode). Lee con Claude las capturas de Sugo que te mandan, arma una fila por persona, saluda a los chats nuevos, pide las capturas que faltan y manda la capacitación cuando das el alta.
- **La web** (`web/`): la página pública de reclutamiento y el **panel** del equipo (altas, consultas de las líderes, objetivo del mes, cuentas de líderes, tráfico y estadísticas).

Desde el 12/11/2026 **todo vive en la base de datos**: ya no se usan las planillas de Google (quedaron como archivo histórico) ni el grupo de Telegram de consultas. Google se usa solo para el **Calendar** de capacitaciones.

---

## Índice

1. [Cómo funciona](#1-cómo-funciona)
2. [Cómo está armado el código](#2-cómo-está-armado-el-código)
3. [Cómo se publica un cambio](#3-cómo-se-publica-un-cambio)
4. [Variables de Railway](#4-variables-de-railway)
5. [Mensajes automáticos del bot](#5-mensajes-automáticos-del-bot)
6. [El panel](#6-el-panel)
7. [Probar en tu PC](#7-probar-en-tu-pc)
8. [Monitoreo y respaldo](#8-monitoreo-y-respaldo)
9. [Costos aproximados](#9-costos-aproximados)
10. [Problemas comunes](#10-problemas-comunes)
11. [Privacidad y límites](#11-privacidad-y-límites)
12. [Puesta en marcha desde cero](#12-puesta-en-marcha-desde-cero)

---

## 1. Cómo funciona

Cada persona te manda **dos capturas** de Sugo:

1. **Perfil**: Claude lee el ID de Sugo, el nombre y la fecha de registro.
2. **"Mi Agencia"**: Claude lee a qué agencia mandó la solicitud (nombre, ID de agencia, ID del jefe), en qué estado está y la fecha.

Las dos se juntan en **una sola fila por persona** (se la reconoce por su ID de Telegram), lleguen en el orden que lleguen. Cada fila queda con uno de estos estados:

| Estado | Qué significa | ¿Te avisa? |
|---|---|---|
| **OK** | Están las dos capturas y la agencia es la tuya. | No. Si está activado, le manda el instructivo. |
| **INCOMPLETO** | Falta una de las dos capturas. | Sí, si a los 30 minutos sigue faltando. |
| **REVISAR** | Algo no se leyó bien. | Sí, con la captura. |
| **AGENCIA INCORRECTA** | Mandó la solicitud a otra agencia. | Sí, con la captura. |
| **RECHAZADA** | Sugo rechazó la solicitud. | Sí, con el motivo. |
| **SIN VERIFICAR** | Es miembro temporal: le falta verificar el rostro. | Sí, y se lo pide a ella. |
| **YA ES MIEMBRO** | En Mi Agencia no hay solicitud: ya estaba en la agencia. | Sí. |

Además te avisa si el **ID de Sugo ya estuvo cargado alguna vez** (se busca en toda la historia, no solo en los últimos meses): si es la misma persona queda como "repetida", si es otra como "duplicada", y no se carga de nuevo. Si llega una imagen que no es ninguna de las dos capturas, no se carga. Los mensajes de texto no los toca: esos los seguís contestando vos.

Cuando das el **alta** desde el panel, el bot (en su revisión de cada 2 minutos) le manda a esa persona la capacitación con el próximo horario de Google Calendar y, antes de que empiece, el recordatorio.

Cada fila pertenece a un "archivo" con el nombre del mes (`Altas SUGO 2026-11`): es el nombre que tenían las planillas, y hoy sirve como el mes de cada fila. El bot y el panel trabajan con el mes actual y el anterior.

🧪 **Modo prueba:** las capturas que le mandás vos directo al bot se procesan como si fueran de otra persona, así probás sin molestar a nadie.

---

## 2. Cómo está armado el código

| Archivo | Qué hace |
|---|---|
| `bot.py` | El bot: recibe los mensajes de Telegram, procesa capturas, saluda, avisa y corre las revisiones automáticas. |
| `ia.py` | Le pasa cada captura a Claude (Haiku) y revisa lo que leyó. Anota en los logs el gasto de cada lectura (`IA: entrada…, salida… -> US$`). |
| `base_altas.py` | Altas y saludos en la base de datos: una fila por persona, duplicados, altas por avisar, recordatorios, seguimientos. |
| `reglas.py` | Las reglas puras: columnas, estados y cómo se decide el estado de una fila. |
| `calendario.py` | Lee Google Calendar (capacitaciones y AFOMYS). |
| `espejo_db.py` | Anota qué archivo de Telegram es cada captura, para verla desde el panel. |
| `config.py` | Lee las variables (Railway) o el `.env` (tu PC). |
| `*.md` de la raíz | Los textos que manda el bot (`saludo.md`, `capacitacion.md`, `falta_perfil.md`, etc.). **Se leen cada vez que se usan**: podés editarlos sin reiniciar. |
| `web/servidor.py` | El servidor de la web y del panel. |
| `web/db.py` | Todas las tablas de la base y las consultas a ella (la usan la web **y** el bot). |
| `web/estadisticas.py` | Los números de la pestaña Estadísticas. |
| `web/plantillas/` | Las páginas del panel. `web/publico/` es la página pública. |
| `tests/` | Las pruebas automáticas (ver abajo). |

---

## 3. Cómo se publica un cambio

Railway publica **solo la rama `main`**: cada vez que algo llega a `main`, se reinstala y reinicia (el bot si cambió algo de la raíz; la web si cambió algo de `web/`). Para no romper nada:

1. Los cambios se suben primero a la rama **`test`**.
2. En GitHub, la pestaña **Actions** corre las **pruebas automáticas** (`pytest`, carpeta `tests/`): unas 30 pruebas que simulan capturas, duplicados, altas, "Ya la di", recordatorios, consultas, paginado, sesiones y estadísticas, con una base de prueba (nunca la real).
3. **Solo si queda en verde**, se pasa a `main` (y ahí se publica).

```bash
git switch test && git push origin test        # subir a test y esperar el verde
git switch main && git merge --ff-only test && git push origin main   # publicar
```

Para correr las pruebas en tu PC: `pip install -r requirements.txt -r web/requirements.txt pytest` y `pytest`.

La versión de Python está fijada en **3.13** (`.python-version`, en la raíz y en `web/`): así Railway no la cambia por su cuenta.

---

## 4. Variables de Railway

**Bot** (servicio `sugo-bot`): `TELEGRAM_TOKEN`, `ANTHROPIC_API_KEY`, `MI_TELEGRAM_ID`, `AGENCIA_ID`, `AGENCIA_JEFE_ID`, `AGENCIA_NOMBRE`, `DATABASE_URL` (apunta a Postgres), `GOOGLE_CREDENTIALS_JSON` (la cuenta de servicio, para Calendar), `GOOGLE_CALENDAR_ID`, `GOOGLE_CALENDAR_ID_AFOMYS`, `GRUPO_ID`, los interruptores (`SALUDAR`, `PEDIR_FALTANTE`, `ENVIAR_INSTRUCTIVO`, `ENVIAR_CAPACITACION`) y los códigos de video (`VIDEO_SALUDO`, `VIDEO_CAPACITACION`). `MODELO_IMAGENES` cambia el modelo de Claude (por defecto `claude-haiku-5-5`).

**Web** (servicio `web`): `DATABASE_URL`, `ADMIN_USUARIOS` (los usuarios del panel, con contraseña cifrada; se crean con `web/crear_usuario.py`), `TELEGRAM_TOKEN` (para mostrar las capturas en el panel). `ADMIN_SECRETO` es opcional: si no está, la clave que firma las sesiones queda guardada en la base.

Ya no se usan: `CONSULTAS_GRUPO_ID`, `CONSULTAS_TEMA_ID`, `CONSULTAS_ARCHIVO` (se pueden borrar). `GOOGLE_CREDENTIALS_JSON` en la web tampoco hace falta, pero no molesta.

---

## 5. Mensajes automáticos del bot

### Instructivo
Con `ENVIAR_INSTRUCTIVO=true`, cuando una fila queda OK (sola o porque la pasaste a OK desde el panel) le manda `instructivo.md`.

### Pedir la captura que falta
Con `PEDIR_FALTANTE=true`. Si pasaron `MINUTOS_AVISO_INCOMPLETO` minutos (30 por defecto) y la persona mandó solo una de las dos capturas, se la pide desde tu cuenta (`falta_perfil.md` o `falta_agencia.md`).

- Si en vez de la captura que falta manda **otra pantalla de Sugo** (el inicio, "Yo", el perfil sin el ID…), a los `MINUTOS_PEDIDO_RAPIDO` minutos (1 por defecto) le pide lo que le falte. Si mandó 2 o más pantallas que no sirven, manda `falta_ambas.md`. Con `MINUTOS_PEDIDO_RAPIDO=0` se desactiva.
- Si manda **tu perfil** (el ID de jefe de agencia o uno de `IDS_EXCLUIDOS`), no se carga y le manda `mi_perfil.md`.
- Si su **perfil no muestra el ID**, la fila queda en REVISAR y además le pide `falta_perfil.md`.
- Si es **miembro temporal** (SIN VERIFICAR), le manda `falta_verificar.md` una sola vez.
- Si Mi Agencia **no muestra solicitud**, la fila queda **YA ES MIEMBRO** y no se toma como alta nueva (si decidís que sí lo es, pasala a OK desde el panel). Si estaba SIN VERIFICAR, eso quiere decir que verificó el rostro y pasa a OK.
- No le pide nada si vos ya le escribiste en ese chat después de su captura, ni a quien no recibió el saludo (salvo que ya tenga fila en Altas). Igual te avisa a vos.

### Capacitación (al dar el alta)
Con `ENVIAR_CAPACITACION=true`. Cuando das el alta desde el panel, le manda `capacitacion.md` con la próxima capacitación del calendario `Capacitaciones` (si ese día hay varias, con todos los horarios que no empezaron) y después el video. En "Mensaje enviado" queda cuándo lo mandó o por qué no pudo.

- **"Ya la di"** en el panel: marca el alta sin mandar ningún mensaje (para las que ya diste por fuera).
- **Ventana de 24 horas:** Telegram solo deja escribir si la persona mandó algo en las últimas 24 horas. Si no, te avisa para que se lo mandes vos.
- **AFOMYS:** van en un calendario aparte (`GOOGLE_CALENDAR_ID_AFOMYS`) y se publican en el grupo con `afomys.md`, a las `HORA_AVISO_AFOMYS` (10) y `MINUTOS_AVISO_AFOMYS` (60) minutos antes.

### Saludo a chats nuevos
Con `SALUDAR=true`, a cada chat nuevo le manda una sola vez `saludo.md` con el video de `VIDEO_SALUDO`. No saluda a quien ya tiene fila o ya fue saludado, ni a los chats donde escribiste vos primero. A las `HORAS_SEGUIMIENTO` horas (12), si no mandó capturas, le manda `seguimiento.md`. Mandale `/saludo` al bot para ver cómo llega.

---

## 6. El panel

En `agenciasupernovas.com/admin` (solo usuarios de `ADMIN_USUARIOS`; la sesión no se cierra al publicar cambios).

| Pestaña | Para qué |
|---|---|
| **Altas** | Las filas del mes actual y el anterior, de a 50 por página, con filtros, búsqueda y orden. Tildar **Alta** hace que el bot mande la capacitación; **Ya la di** la marca sin mensaje; **Ver capturas / editar** muestra las dos capturas y deja corregir los datos. |
| **Consultas** | Las consultas que las líderes cargan en `agenciasupernovas.com/consultas`. Se responden ahí y a la líder le aparece al instante (con aviso al celular). Se guardan **15 días**; los totales de atendidas quedan para siempre. |
| **Objetivo** | El objetivo del mes (puntos por día y gastos). |
| **Líderes** | Crear cuentas de líderes, resetear contraseñas, activar o desactivar. |
| **Tráfico** | Visitas a la página pública de los últimos 14 días y clics a Telegram. |
| **Estadísticas** | Últimos 30 días: capturas nuevas, % que queda OK, tiempo típico de captura a capacitación, visitas que escriben, gráficos por día y por hora. |
| **Historial** | Los chats de Telegram de **antes del bot** (desde oct 2022, de la exportación de Telegram): buscar por ID de Sugo, ID de Telegram o nombre y ver si tuvo alta y cuándo. Las IDs de Sugo se leyeron de las capturas con OCR (pueden tener algún número mal). El bot **no saluda** como nueva a nadie que esté en el historial. Se carga subiendo `historial.json.gz`, que arma en la PC `~/Telegram/indice/armar_historial.py` (fuera del repo: tiene datos personales); volver a subirlo reemplaza todo. |

---

## 7. Probar en tu PC

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt -r web/requirements.txt pytest
.venv/bin/pytest                    # las pruebas
.venv/bin/python web/servidor.py    # la web en http://localhost:8080 (con una base SQLite local)
```

Sin `DATABASE_URL`, la web y el bot usan un archivo `web/datos.local.sqlite`. ⚠️ No arranques el bot en tu PC con el token real mientras corre en Railway: Telegram tira `Conflict` si hay dos copias.

---

## 8. Monitoreo y respaldo

- **`https://agenciasupernovas.com/salud`** dice si andan la web, la base y el bot (el bot deja un "latido" en cada vuelta de 2 minutos; si pasan 10 sin latido, responde error 503). Configurá un monitor gratuito (UptimeRobot o similar) contra esa dirección para enterarte si algo se cae.
- Si una revisión automática del bot falla **3 veces seguidas**, el bot te avisa por Telegram (como mucho una vez por hora).
- **Respaldo:** todos los datos están solo en Postgres. Activá las copias de seguridad en Railway (servicio Postgres → **Backups**, copias diarias).

---

## 9. Costos aproximados

| Concepto | Aproximado |
|---|---|
| Claude Haiku 5.5 para leer capturas (~800 a 1000 por día, con las instrucciones en caché) | US$ 15 a 30 por mes |
| Railway (bot ~0,2 GB, web ~0,15 GB, Postgres chico) | el plan Hobby (US$ 5) más poco uso extra |

El gasto real de Claude se ve en **platform.claude.com → Usage**, y el de cada lectura en los logs del bot (`IA: …`).

---

## 10. Problemas comunes

| Problema | Solución |
|---|---|
| `Conflict: terminated by other getUpdates request` | Hay dos copias del bot corriendo. Si pasa una vez justo al publicar un cambio, es normal (la versión vieja y la nueva se cruzan unos segundos). |
| "la API key de Anthropic no es válida" | Revisá `ANTHROPIC_API_KEY`: sin espacios y sin comillas. |
| "credit balance is too low" | Cargá crédito en platform.claude.com → Billing. |
| No lee el calendario | ¿Está compartido con la cuenta de servicio (`client_email` de las credenciales) y activada la Google Calendar API? |
| No procesa los chats | Telegram Premium activo, el chat incluido en los chats del bot y Secretary Mode activado en BotFather. |
| No manda el instructivo o la capacitación | La persona no escribió en las últimas 24 horas, o falta el permiso de responder mensajes. |
| `/salud` da error en "bot" | El bot no hizo su revisión en 10 minutos: mirá sus logs en Railway. |

---

## 11. Privacidad y límites

- **Las imágenes no se guardan:** se descargan en memoria, se mandan a Claude y se descartan. El panel muestra las capturas pidiéndoselas a Telegram en el momento.
- **Los logs no muestran IDs completos** (`32*****52`).
- Por defecto, Anthropic no usa los datos de la API para entrenar modelos.
- El bot ignora a cualquiera que le escriba directo (salvo vos) y a cualquier otra cuenta que intente conectarlo.
- Las altas se guardan para siempre (para detectar reingresos); las consultas, 15 días.
- Panel: ingreso con contraseña, bloqueo tras varios intentos fallidos (por usuario+IP, por IP y por usuario desde cualquier IP), y cada acción pide el código anti-falsificación (CSRF).

---

## 12. Puesta en marcha desde cero

Por si algún día hay que armar todo de nuevo:

1. **Bot en BotFather:** `/newbot`, copiar el token (`TELEGRAM_TOKEN`) y activar **Secretary Mode** en Bot Settings. Si el token se filtra: API Token → Revoke.
2. **Claude:** cuenta en <https://platform.claude.com/>, cargar crédito y crear una API key (`ANTHROPIC_API_KEY`).
3. **Google (solo Calendar):** en Google Cloud, un proyecto con la **Google Calendar API** activada y una **cuenta de servicio** con clave JSON (`GOOGLE_CREDENTIALS_JSON`). Compartir los calendarios `Capacitaciones` y AFOMYS con el `client_email` ("Ver todos los detalles").
4. **Railway:** un proyecto con tres servicios desde el repo de GitHub: `sugo-bot` (raíz, `python bot.py`), `web` (carpeta `web`, `python servidor.py`) y `Postgres`. Cargar las variables de la sección 4. Las tablas se crean solas al arrancar.
5. **Telegram Business:** con Premium, Ajustes → Telegram Business → Chatbots → elegir el bot, los chats y el permiso de responder.
6. Mandale `/start` al bot para confirmar tu ID y esperá el aviso *"🤖 Bot iniciado"*.
