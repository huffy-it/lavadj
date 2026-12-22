"""Lo que el panel web hace con la cola: buscar, agregar, quitar, mover, pausar, saltar y entrar a voz.

Cada cambio de cola se hace sin ningún `await` entre leerla y tocarla: así no se cruza con quien va pasando de tema.
"""

import asyncio
import contextlib
import copy
import logging
import re
import secrets
import time
import unicodedata
from urllib.parse import parse_qs, urlsplit

import discord
import wavelink

from core import config, controller, resolver
from core.locutor import Locutor, indice_siguiente

log = logging.getLogger("cola_web")

RADIO_VISIBLE = 12
RESULTADOS_MAX = 10
VIGENCIA_DE_TEXTO = 300
VIGENCIA_DE_RESULTADO = 600
TEXTOS_MAX = 64
RESULTADOS_EN_CACHE = 800       # holgado: cada texto guardado aporta hasta `RESULTADOS_MAX`
BUSQUEDAS_A_LA_VEZ = 3
PLAZO_DE_BUSQUEDA = 8
PLAZO_DE_VOZ = 10

ANFITRIONES_DE_YOUTUBE = ("youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com")
ID_DE_VIDEO = re.compile(r"[A-Za-z0-9_-]{11}")
PARECE_DIRECCION = re.compile(r"(?i)://|^spotify:|^(www\.|((m|music|open|play)\.)?(youtube\.com|youtu\.be|spotify\.(com|link))(/|\?|$))")
SOLO_VIDEOS = "De direcciones solo tomo videos de YouTube; las listas y los enlaces de Spotify van con /play en Discord."


class ErrorWeb(Exception):
    """Un pedido que no se puede cumplir: el estado HTTP y la frase para la persona."""

    def __init__(self, estado: int, frase: str):
        super().__init__(frase)
        self.estado, self.frase = estado, frase


# --- la cola vista desde la web -----------------------------------------------
def es_corte(pista) -> bool:
    return bool(getattr(pista, "is_dj_clip", False)) or Locutor.es_clip(pista)


def visibles(cola) -> list:
    return [pista for pista in cola if not es_corte(pista)]


def id_de(pista) -> str:
    """El id de este objeto en la cola; se le asigna la primera vez que se lista."""
    propio = getattr(pista, "web_id", None)
    if propio is None:
        propio = pista.web_id = secrets.token_hex(6)
    return propio


def pedido_por(pista) -> str | None:
    quien = getattr(pista, "requester", None)
    return str(quien) if quien else None


def tema(pista) -> dict:
    return {
        "id": id_de(pista), "titulo": resolver.titulo_de(pista), "autor": resolver.autor_de(pista),
        "duracion_ms": resolver.largo_de(pista), "vivo": bool(getattr(pista, "is_stream", False)),
        "pedido_por": pedido_por(pista),
    }


def _autoplay(cog, guild_id: int) -> bool:
    activo = getattr(cog, "autoplay_activo", None)
    return activo(guild_id) if activo else config.AUTOPLAY_DEFAULT


def version(cog, vc, guild_id: int) -> str:
    """Cambia cuando cambia algo de lo que muestra `foto`; barata, va en cada sondeo."""
    radio = list(getattr(vc, "auto_queue", None) or [])[:RADIO_VISIBLE]
    huella = (
        tuple(id_de(p) for p in visibles(getattr(vc, "queue", None) or [])),
        tuple(id_de(p) for p in radio),
        bool(getattr(vc, "armando_radio", 0)), getattr(vc, "semilla", None), _autoplay(cog, guild_id),
    )
    return format(hash(huella) & 0xFFFFFFFFFFFF, "x")


def foto(cog, vc, guild) -> dict:
    return {
        "servidor": str(guild.id),
        "version": version(cog, vc, guild.id),
        "cola": [tema(p) for p in visibles(vc.queue)],
        "radio": [tema(p) for p in visibles(vc.auto_queue)[:RADIO_VISIBLE]],
        "autoplay": _autoplay(cog, guild.id),
        "semilla": getattr(vc, "semilla", None),
        "armando_radio": bool(getattr(vc, "armando_radio", 0)),
    }


def estado_de_sala(cog, vc, guild_id: int) -> dict:
    """Lo que `/api/status` cuenta de la sala además de lo que suena; no crea la `Estacion`."""
    actual = getattr(vc, "current", None)
    if actual is not None and es_corte(actual):
        actual = None
    est = getattr(cog, "_estaciones", {}).get(guild_id)
    candado = getattr(vc, "_auto_lock", None)
    preparando = not getattr(vc, "playing", False) and bool(
        getattr(vc, "resolviendo", 0) or (est and est.arranque.locked()) or (candado and candado.locked())
    )
    return {
        "en_cola": len(visibles(getattr(vc, "queue", None) or [])),
        "autor": resolver.autor_de(actual) if actual is not None else None,
        "pedido_por": pedido_por(actual),
        "preparando": preparando,
        "preparando_titulo": getattr(vc, "preparando_titulo", None) if preparando else None,
        "cola_version": version(cog, vc, guild_id),
    }


def _indice(vc, puesto: int) -> int:
    """Dónde insertar para quedar en ese puesto entre los temas visibles, sin separar un corte de su canción."""
    indices = [i for i, pista in enumerate(vc.queue) if not es_corte(pista)]
    if puesto > len(indices):
        return len(vc.queue)
    i = indices[puesto - 1]
    if i and getattr(vc.queue[i - 1], "presenta", None) is vc.queue[i]:
        i -= 1
    return max(i, indice_siguiente(vc))


def _puesto_de(vc, pista) -> int:
    return next(n for n, p in enumerate(visibles(vc.queue), 1) if p is pista)


def _buscar_id(cola, id_: str) -> int:
    for i, pista in enumerate(cola):
        if getattr(pista, "web_id", None) == id_ and not es_corte(pista):
            return i
    raise ErrorWeb(404, "Ese tema ya no está en la cola.")


def _hay_lugar(vc) -> None:
    if len(visibles(vc.queue)) >= config.QUEUE_LIMIT:
        raise ErrorWeb(409, f"La cola está llena ({config.QUEUE_LIMIT} temas). Saca algo antes de agregar.")


# --- el panel de Discord y el arranque ------------------------------------------
async def _refrescar_panel(cog, vc, guild) -> None:
    est = cog._estaciones.get(guild.id)
    if not est or not est.panel:
        return
    mensaje, vista = est.panel
    with contextlib.suppress(discord.HTTPException):
        await mensaje.edit(embed=vista.pintar(vc, guild), view=vista)


def _refrescar(cog, vc, guild) -> None:
    cog._segundo_plano(_refrescar_panel(cog, vc, guild))


async def _arrancar(cog, vc) -> None:
    # Con la radio eligiendo tema, wavelink pisaría el que arranquemos: primero se le deja terminar.
    async with vc._auto_lock:
        pass
    try:
        if vc.connected:
            await cog._arrancar_si_hace_falta(vc)
    except Exception:  # noqa: BLE001 - tarea suelta: la respuesta ya salió
        log.exception("No pude arrancar lo agregado desde el panel")


def _tras_cambiar(cog, vc, guild) -> None:
    cog.locutor.descartar_huerfanos(vc)
    _refrescar(cog, vc, guild)


# --- cambios de cola -------------------------------------------------------------
def quitar(cache: "Cache", cog, vc, guild, id_: str) -> dict:
    i = _buscar_id(vc.queue, id_)
    pista = vc.queue[i]
    puesto, titulo = _puesto_de(vc, pista), resolver.titulo_de(pista)
    del vc.queue[i]
    _tras_cambiar(cog, vc, guild)
    return {
        "aviso": f"Saqué «{titulo}» de la cola.", "resultado": cache.guardar(pista.raw_data, pedido_por(pista)), "puesto": puesto,
        "cola": foto(cog, vc, guild),
    }


def mover(cog, vc, guild, id_: str, puesto: int) -> dict:
    i = _buscar_id(vc.queue, id_)
    pista = vc.queue[i]
    anterior, titulo = _puesto_de(vc, pista), resolver.titulo_de(pista)
    puesto = min(puesto, len(visibles(vc.queue)))
    if puesto != anterior:
        del vc.queue[i]
        vc.queue.put_at(_indice(vc, puesto), pista)
        _tras_cambiar(cog, vc, guild)
    return {"aviso": f"Moví «{titulo}».", "puesto_anterior": anterior, "cola": foto(cog, vc, guild)}


def pasar(cog, vc, guild, id_: str) -> dict:
    """De la radio al frente de la cola; no rearma la radio."""
    i = _buscar_id(vc.auto_queue, id_)
    _hay_lugar(vc)
    pista = vc.auto_queue[i]
    del vc.auto_queue[i]
    pista.requester, pista._recommended = config.PEDIDO_DEL_PANEL, False
    cog.estacion(guild.id).cancelar_idle()
    vc.queue.put_at(indice_siguiente(vc), pista)
    _tras_cambiar(cog, vc, guild)
    cog._segundo_plano(_arrancar(cog, vc))
    return {"aviso": f"Suena después: {resolver.titulo_de(pista)}", "id": id_, "cola": foto(cog, vc, guild)}


async def pausar(cog, vc, guild, activo: bool) -> dict:
    await (controller.pause if activo else controller.resume)(vc)
    _refrescar(cog, vc, guild)
    return {"pausado": bool(vc.paused)}


async def saltar(vc, pista: str) -> dict:
    actual = vc.current
    if not vc.playing or actual is None:
        raise ErrorWeb(409, "Todavía no suena el tema que sigue: espera un momento.")
    if pista != ("" if es_corte(actual) else resolver.clave_de_pista(actual)) or getattr(vc, "saltada", None) is actual:
        raise ErrorWeb(409, "Ese tema ya cambió.")
    # Se anota antes del `await`: un doble clic llega cuando `current` todavía es el mismo.
    vc.saltada = actual
    try:
        await controller.skip(vc)
    except Exception:
        vc.saltada = None
        raise
    return {"aviso": "Salté al siguiente."}


# --- búsqueda y altas -----------------------------------------------------------
def consulta_de(q: str) -> str:
    """Lo que se le pide a Lavalink: una búsqueda de texto o la dirección de un video rearmada desde su id."""
    q = "".join(c for c in q if not unicodedata.category(c).startswith("C")).strip()
    if not 2 <= len(q) <= 200:
        raise ErrorWeb(422, "Escribe entre 2 y 200 caracteres.")
    if not PARECE_DIRECCION.search(q):
        return "ytmsearch:" + q
    try:
        url = urlsplit(q if "://" in q else "https://" + q)
        anfitrion, ruta = url.netloc.lower(), url.path.split("/")[1:]
        video = ""
        if url.scheme in ("http", "https"):
            if anfitrion == "youtu.be" and len(ruta) == 1:
                video = ruta[0]
            elif anfitrion in ANFITRIONES_DE_YOUTUBE:
                if ruta == ["watch"]:
                    video = parse_qs(url.query).get("v", [""])[0]
                elif len(ruta) == 2 and ruta[0] in ("shorts", "live", "embed"):
                    video = ruta[1]
    except ValueError:
        video = ""
    if not ID_DE_VIDEO.fullmatch(video):
        raise ErrorWeb(422, SOLO_VIDEOS)
    return f"https://www.youtube.com/watch?v={video}"


def _recortar(cache: dict, tope: int, ahora: float) -> None:
    """Saca lo vencido y lo más viejo hasta que quepa una entrada más."""
    for clave in [k for k, (vence, _) in cache.items() if vence <= ahora]:
        del cache[clave]
    while len(cache) >= tope:
        del cache[next(iter(cache))]


class Cache:
    """Lo que la web recuerda entre pedidos: búsquedas, resultados elegibles y quién está entrando a voz."""

    def __init__(self, reloj=time.monotonic):
        self.reloj = reloj
        self.textos: dict[str, tuple[float, list[dict]]] = {}
        self.pistas: dict[str, tuple[float, tuple[dict, str | None]]] = {}
        self.buscando = 0
        self.entrando: set[int] = set()

    def guardar(self, datos: dict, pedido: str | None = config.PEDIDO_DEL_PANEL) -> str:
        ahora = self.reloj()
        _recortar(self.pistas, RESULTADOS_EN_CACHE, ahora)
        clave = secrets.token_urlsafe(9)
        self.pistas[clave] = (ahora + VIGENCIA_DE_RESULTADO, (copy.deepcopy(datos), pedido))
        return clave

    def pista(self, clave: str) -> wavelink.Playable:
        """Un objeto nuevo en cada alta: el mismo dos veces en la cola compartiría id."""
        vence, guardada = self.pistas.get(clave, (0, None))
        if guardada is None or vence <= self.reloj():
            raise ErrorWeb(410, "Ese resultado venció: busca otra vez.")
        pista = wavelink.Playable(copy.deepcopy(guardada[0]))
        pista.requester = guardada[1]
        return pista

    async def buscar(self, q: str) -> dict:
        consulta = consulta_de(q)
        clave = consulta.casefold() if consulta.startswith("ytmsearch:") else consulta
        vence, resultados = self.textos.get(clave, (0, None))
        if vence > self.reloj():
            return {"resultados": resultados}
        if self.buscando >= BUSQUEDAS_A_LA_VEZ:
            raise ErrorWeb(429, "Hay demasiadas búsquedas a la vez: prueba en un momento.")
        self.buscando += 1
        try:
            encontradas = await asyncio.wait_for(wavelink.Playable.search(consulta, source=None), PLAZO_DE_BUSQUEDA)
        except asyncio.TimeoutError:
            raise ErrorWeb(504, "La búsqueda tardó demasiado.") from None
        except Exception:  # noqa: BLE001 - sin nodo o Lavalink con error
            log.warning("Falló la búsqueda del panel: %r", consulta, exc_info=True)
            raise ErrorWeb(502, "El nodo de audio no pudo buscar.") from None
        finally:
            self.buscando -= 1
        pistas = [] if isinstance(encontradas, wavelink.Playlist) else list(encontradas or [])[:RESULTADOS_MAX]
        resultados = [
            {
                "resultado": self.guardar(p.raw_data), "titulo": p.title, "autor": p.author,
                "duracion_ms": p.length, "vivo": p.is_stream, "video": resolver.video_de(p) or None,
            }
            for p in pistas
        ]
        ahora = self.reloj()
        _recortar(self.textos, TEXTOS_MAX, ahora)
        self.textos[clave] = (ahora + VIGENCIA_DE_TEXTO, resultados)
        return {"resultados": resultados}


def agregar(cache: Cache, cog, vc, guild, resultado: str, *, puesto: int | None, al_final: bool, radio: bool) -> dict:
    """Sin `puesto` ni `al_final` es "siguiente"."""
    pista = cache.pista(resultado)
    _hay_lugar(vc)
    est = cog.estacion(guild.id)
    est.cancelar_idle()
    libre = not (cog._ocupado(vc) or est.arranque.locked() or vc._auto_lock.locked())
    if al_final:
        indice = len(vc.queue)
    else:
        indice = indice_siguiente(vc) if puesto is None else _indice(vc, puesto)
    vc.queue.put_at(indice, pista)
    _tras_cambiar(cog, vc, guild)
    cog._segundo_plano(_arrancar(cog, vc))
    if radio:
        cog._segundo_plano(cog._radio_tras_pedir(vc, pista))
    quedo = _puesto_de(vc, pista)
    if libre and quedo == 1:
        quedo = 0
    aviso = {0: "Suena enseguida: ", 1: "Suena después: "}.get(quedo, f"En la cola, puesto {quedo}: ") + pista.title
    return {"aviso": aviso, "id": id_de(pista), "puesto": quedo, "cola": foto(cog, vc, guild)}


# --- canales de voz -------------------------------------------------------------
def _motivo(guild, canal) -> str | None:
    """Por qué el bot no puede entrar a `canal`; None si puede."""
    permisos = canal.permissions_for(guild.me)
    if not permisos.view_channel:
        return "No puedo ver ese canal."
    if not permisos.connect:
        return "No tengo permiso para entrar."
    if not permisos.speak:
        return "No tengo permiso para hablar ahí."
    if canal.user_limit and len(canal.members) >= canal.user_limit:
        return "El canal está lleno."
    return None


def canales(bot) -> dict:
    lista = []
    for guild in bot.guilds:
        if not config.servidor_permitido(guild.id, config.SERVIDORES_PERMITIDOS):
            continue
        vc = guild.voice_client
        for canal in guild.voice_channels:
            if vc:
                motivo = "Ya estoy en este canal." if vc.channel == canal else "Ya estoy en otro canal de este servidor."
            else:
                motivo = _motivo(guild, canal)
            lista.append({
                "id": str(canal.id), "nombre": canal.name, "servidor": guild.name, "servidor_id": str(guild.id),
                "personas": sum(not m.bot for m in canal.members), "puede": motivo is None, "motivo": motivo,
            })
    return {"canales": sorted(lista, key=lambda c: -c["personas"])}


async def entrar(cache: Cache, cog, guild, canal) -> dict:
    if guild.voice_client or guild.id in cache.entrando:
        raise ErrorWeb(409, "Ya estoy en un canal de voz de ese servidor o entrando a uno.")
    if motivo := _motivo(guild, canal):
        raise ErrorWeb(422, motivo)
    cache.entrando.add(guild.id)
    try:
        try:
            vc = await canal.connect(cls=resolver.ResolvingPlayer, timeout=PLAZO_DE_VOZ)
            cog.preparar_player(vc, canal if canal.permissions_for(guild.me).send_messages else None)
        except discord.ClientException:     # alguien conectó antes: ese player no se toca
            raise ErrorWeb(409, "Ya estoy en un canal de voz de ese servidor.") from None
        except BaseException as error:
            if guild.voice_client:
                with contextlib.suppress(Exception):
                    await guild.voice_client.disconnect()
            if isinstance(error, (asyncio.TimeoutError, wavelink.ChannelTimeoutException)):
                raise ErrorWeb(504, "Discord no respondió a tiempo.") from None
            if not isinstance(error, Exception):
                raise
            log.exception("No pude entrar a %s desde el panel", canal)
            raise ErrorWeb(502, "No pude entrar al canal.") from None
        await cog._schedule_idle_disconnect(guild, vc)
    finally:
        cache.entrando.discard(guild.id)
    return {"aviso": f"Entré a {canal.name}.", "servidor": str(guild.id), "canal": str(canal.id)}
