"""El panel web y la cola: los endpoints de verdad, con `wavelink.Queue` y `Playable` reales y sin red."""

import asyncio
from types import SimpleNamespace

import discord
import pytest
import wavelink
from aiohttp.test_utils import TestClient, TestServer, unused_port

from cogs.music import Music
from core import api, cola_web, config, resolver, tts
from core.dj import DJ

SERVIDOR = 111
AJENO = {"Origin": "http://evil.example.com"}
POSTS = ["/api/cola", "/api/cola/quitar", "/api/cola/mover", "/api/radio/pasar", "/api/buscar", "/api/pausa", "/api/saltar", "/api/entrar"]
GETS = ["/api/cola", "/api/canales"]


def datos(nombre, fuente="youtube"):
    id_ = (nombre + "xxxxxxxxxxx")[:11]
    return {
        "encoded": f"enc-{nombre}", "pluginInfo": {}, "userData": {},
        "info": {
            "identifier": id_, "isSeekable": True, "author": "Alguien", "length": 200_000, "isStream": False,
            "position": 0, "title": nombre, "uri": f"https://www.youtube.com/watch?v={id_}", "sourceName": fuente,
        },
    }


def tema(nombre, **extra):
    pista = wavelink.Playable(datos(nombre))
    for k, v in extra.items():
        setattr(pista, k, v)
    return pista


def corte(presenta=None, ruta=None):
    info = datos("corte", "local")
    info["info"]["identifier"] = info["info"]["uri"] = str(ruta or tts.CACHE_DIR / "dj_x.wav")
    pista = wavelink.Playable(info)
    pista.is_dj_clip = True
    if presenta is not None:
        pista.presenta = presenta
    return pista


class Player:
    def __init__(self, guild, cola=(), radio=(), sonando=None):
        self.guild, self.queue, self.auto_queue = guild, wavelink.Queue(), wavelink.Queue()
        self.queue.put(list(cola))
        self.auto_queue.put(list(radio))
        self.current, self.paused, self.connected, self.volume = sonando, False, True, 100
        self._auto_lock, self.channel, self.resolviendo = asyncio.Lock(), None, 0
        self.tocados, self.saltos = [], 0

    @property
    def playing(self):
        return self.current is not None

    async def play(self, pista, **kwargs):
        self.current = pista
        self.tocados.append(pista)

    async def pause(self, valor):
        self.paused = valor

    async def skip(self, force=True):
        self.saltos += 1

    async def disconnect(self):
        self.guild.voice_client = None


class Canal:
    def __init__(self, guild, id_=10, nombre="General", personas=1, limite=0, **permisos):
        self.guild, self.id, self.name, self.user_limit = guild, id_, nombre, limite
        self.members = [SimpleNamespace(bot=False)] * personas
        self.permisos = SimpleNamespace(**{"view_channel": True, "connect": True, "speak": True, "send_messages": True, **permisos})
        self.conexiones, self.falla, self.espera = [], None, None

    def permissions_for(self, _):
        return self.permisos

    async def connect(self, *, cls, timeout):
        self.conexiones.append((cls, timeout))
        self.guild.voice_client = vc = Player(self.guild)
        if self.espera:
            await self.espera.wait()
        if self.falla:
            raise self.falla
        return vc


class Bot:
    def __init__(self, cog, guilds):
        self.cog, self.guilds, self.user, self.apagar_todo = cog, guilds, "bot", False

    def get_cog(self, _):
        return self.cog

    def is_ready(self):
        return True


def servidor(id_=SERVIDOR):
    guild = SimpleNamespace(id=id_, name=f"Servidor {id_}", me="yo", voice_client=None, voice_channels=[])
    guild.voice_channels.append(Canal(guild))
    return guild


class Banco:
    """La app de verdad en un puerto libre, con un servidor, su cog y su player."""

    def __init__(self, cliente, cog, guild, app):
        self.cliente, self.cog, self.guild, self.app, self.radios = cliente, cog, guild, app, []

    @property
    def vc(self):
        return self.guild.voice_client

    def poner(self, **kwargs):
        self.guild.voice_client = Player(self.guild, **kwargs)
        return self.guild.voice_client

    async def post(self, ruta, estado=200, **params):
        respuesta = await self.cliente.post(ruta, params={k: str(v) for k, v in params.items()})
        cuerpo = await respuesta.json()
        assert respuesta.status == estado, cuerpo
        return cuerpo

    async def get(self, ruta, estado=200, **params):
        respuesta = await self.cliente.get(ruta, params=params)
        cuerpo = await respuesta.json()
        assert respuesta.status == estado, cuerpo
        return cuerpo

    async def reposar(self):
        for _ in range(10):
            await asyncio.sleep(0)

    def resultado(self, nombre="nueva"):
        return self.app["cola_web"].guardar(datos(nombre))

    def titulos(self):
        return ["~" if cola_web.es_corte(p) else p.title for p in self.vc.queue]

    def id_de(self, pista):
        return cola_web.id_de(pista)


@pytest.fixture
async def banco(monkeypatch):
    monkeypatch.setattr(config, "SERVIDORES_PERMITIDOS", frozenset())
    cog = Music(bot=None)
    cog.dj.enabled = False
    guild = servidor()
    puerto = unused_port()
    app = api.crear_app(Bot(cog, [guild]), asyncio.Event(), puerto)
    async with TestClient(TestServer(app, port=puerto)) as cliente:
        b = Banco(cliente, cog, guild, app)

        async def radio(vc, pista):
            b.radios.append(pista.title)

        monkeypatch.setattr(cog, "_radio_tras_pedir", radio)
        yield b
    for tarea in list(cog._tareas):
        tarea.cancel()


def busca(monkeypatch, resultado=None):
    """`Playable.search` de mentira; devuelve las consultas que le llegan."""
    consultas = []

    async def falsa(consulta, *, source="sin indicar", **kwargs):
        consultas.append((consulta, source))
        if isinstance(resultado, Exception):
            raise resultado
        if callable(resultado):
            await resultado()
        return [tema(f"r{i}") for i in range(12)]

    monkeypatch.setattr(cola_web.wavelink.Playable, "search", falsa)
    return consultas


# --- puertas ----------------------------------------------------------------
async def test_host_u_origen_ajeno_dan_403(banco):
    for ruta in POSTS:
        assert (await banco.cliente.post(ruta, headers=AJENO)).status == 403, ruta
    for ruta in GETS:
        assert (await banco.cliente.get(ruta, headers={"Host": "evil.example.com"})).status == 403, ruta


async def test_servidor_no_permitido_desconocido_o_invalido_y_sin_voz(banco, monkeypatch):
    await banco.get("/api/cola", 409)
    await banco.get("/api/cola", 409, servidor=str(SERVIDOR))
    banco.poner()
    assert (await banco.get("/api/cola"))["servidor"] == str(SERVIDOR)
    await banco.get("/api/cola", 404, servidor="999")
    await banco.get("/api/cola", 400, servidor="abc")
    monkeypatch.setattr(config, "SERVIDORES_PERMITIDOS", frozenset({5}))
    await banco.get("/api/cola", 403, servidor=str(SERVIDOR))
    await banco.get("/api/cola", 409)
    await banco.post("/api/entrar", 403, servidor=SERVIDOR, canal=10)
    assert (await banco.get("/api/canales"))["canales"] == [] and not banco.cog._estaciones


async def test_sin_cog_todo_es_503(banco):
    banco.app["bot"].cog = None
    for ruta in POSTS:
        assert (await banco.cliente.post(ruta)).status == 503, ruta
    for ruta in GETS:
        assert (await banco.cliente.get(ruta)).status == 503, ruta


@pytest.mark.parametrize("ruta, params", [
    ("/api/cola", {}), ("/api/cola", {"resultado": "x"}), ("/api/cola", {"resultado": "x", "donde": "arriba"}),
    ("/api/cola", {"resultado": "x", "donde": "final", "puesto": 1}), ("/api/cola", {"resultado": "x", "puesto": 0}),
    ("/api/cola/mover", {"id": "x", "puesto": "-1"}), ("/api/pausa", {"activo": "si"}), ("/api/saltar", {}),
])
async def test_parametros_invalidos_son_400(banco, ruta, params):
    banco.poner()
    await banco.post(ruta, 400, **params)


# --- la cola ----------------------------------------------------------------
async def test_la_foto_oculta_los_cortes_y_da_ids_distintos_y_estables_a_los_duplicados(banco):
    a, repetida = tema("a"), tema("a")
    banco.poner(cola=[corte(a), a, repetida], radio=[tema(f"r{i}") for i in range(20)])
    foto = await banco.get("/api/cola")
    assert [t["titulo"] for t in foto["cola"]] == ["a", "a"] and len(foto["radio"]) == 12
    assert foto["cola"][0]["id"] != foto["cola"][1]["id"]
    assert foto == await banco.get("/api/cola")
    assert set(foto["cola"][0]) == {"id", "titulo", "autor", "duracion_ms", "vivo", "pedido_por"}
    # Quitar el segundo duplicado no toca el primero.
    await banco.post("/api/cola/quitar", id=foto["cola"][1]["id"])
    assert banco.vc.queue[1] is a and len(banco.vc.queue) == 2
    await banco.post("/api/cola/quitar", 404, id=foto["cola"][1]["id"])
    await banco.post("/api/cola/mover", 404, id="nada", puesto=1)
    await banco.post("/api/radio/pasar", 404, id="nada")


async def test_la_version_cambia_con_la_cola_la_radio_la_semilla_y_el_autoplay(banco):
    vc = banco.poner(cola=[tema("a")])
    vistas = []

    async def anotar():
        vistas.append((await banco.get("/api/cola"))["version"])

    await anotar()
    vc.queue.put(tema("b"))
    await anotar()
    vc.armando_radio = 1
    await anotar()
    vc.semilla = "a"
    await anotar()
    banco.cog._autoplay[SERVIDOR] = False
    await anotar()
    assert len(set(vistas)) == 5


async def test_quitar_se_puede_deshacer_en_el_mismo_puesto(banco):
    banco.poner(cola=[tema("a"), tema("b", requester="ana"), tema("c")], sonando=tema("x"))
    foto = await banco.get("/api/cola")
    fuera = await banco.post("/api/cola/quitar", id=foto["cola"][1]["id"])
    assert fuera["puesto"] == 2 and banco.titulos() == ["a", "c"]
    vuelta = await banco.post("/api/cola", resultado=fuera["resultado"], puesto=fuera["puesto"], radio=0)
    assert banco.titulos() == ["a", "b", "c"] and vuelta["puesto"] == 2 and not banco.radios
    assert vuelta["cola"]["cola"][1]["pedido_por"] == "ana"


async def test_el_mismo_resultado_dos_veces_crea_dos_objetos_con_ids_distintos(banco):
    banco.poner(sonando=tema("x"))
    clave = banco.resultado()
    uno = await banco.post("/api/cola", resultado=clave, donde="final")
    dos = await banco.post("/api/cola", resultado=clave, donde="final")
    assert uno["id"] != dos["id"] and (uno["puesto"], dos["puesto"]) == (1, 2)
    assert banco.vc.queue[0] is not banco.vc.queue[1]
    assert [t["pedido_por"] for t in dos["cola"]["cola"]] == ["Panel web", "Panel web"]


async def test_resultado_vencido_410_y_cola_llena_409_sin_contar_cortes(banco, monkeypatch):
    a = tema("a")
    banco.poner(cola=[corte(a), a], sonando=tema("x"))
    await banco.post("/api/cola", 410, resultado="no-existe", donde="final")
    clave, ahora = banco.resultado(), [0.0]
    banco.app["cola_web"].reloj = lambda: ahora[0]
    ahora[0] = 10 ** 9
    await banco.post("/api/cola", 410, resultado=clave, donde="final")
    ahora[0] = 0.0
    monkeypatch.setattr(config, "QUEUE_LIMIT", 2)
    await banco.post("/api/cola", resultado=clave, donde="final")
    await banco.post("/api/cola", 409, resultado=clave, donde="final")


@pytest.mark.parametrize("radio, pedidas", [(None, ["nueva"]), (1, ["nueva"]), (0, [])])
async def test_agregar_rearma_la_radio_salvo_que_se_pida_que_no(banco, radio, pedidas):
    banco.poner(sonando=tema("x"))
    extra = {} if radio is None else {"radio": radio}
    await banco.post("/api/cola", resultado=banco.resultado(), donde="final", **extra)
    await banco.reposar()
    assert banco.radios == pedidas


async def test_agregar_sin_nada_sonando_arranca_en_segundo_plano(banco):
    banco.poner()
    respuesta = await banco.post("/api/cola", resultado=banco.resultado(), donde="final")
    await banco.reposar()
    assert respuesta["puesto"] == 0 and [p.title for p in banco.vc.tocados] == ["nueva"]


async def test_agregar_con_la_radio_eligiendo_no_arranca_encima(banco):
    vc = banco.poner()
    async with vc._auto_lock:
        respuesta = await banco.post("/api/cola", resultado=banco.resultado(), donde="final")
        await banco.reposar()
        assert respuesta["puesto"] == 1 and not vc.tocados
        vc.current = tema("de la radio")
    await banco.reposar()
    assert not vc.tocados and banco.titulos() == ["nueva"]


# --- cortes del DJ ----------------------------------------------------------
async def test_siguiente_va_delante_del_corte_que_espera(banco):
    a = tema("a")
    banco.poner(cola=[corte(a), a], sonando=tema("x"))
    await banco.post("/api/cola", resultado=banco.resultado(), donde="siguiente")
    assert banco.titulos() == ["nueva", "~", "a"]


@pytest.mark.parametrize("donde", [{"donde": "siguiente"}, {"puesto": 1}])
async def test_con_el_corte_sonando_no_se_separa_de_su_cancion(banco, donde):
    a = tema("a")
    banco.poner(cola=[a], sonando=corte(a))
    respuesta = await banco.post("/api/cola", resultado=banco.resultado(), **donde)
    assert banco.titulos() == ["a", "nueva"] and respuesta["puesto"] == 2


async def test_playnext_tampoco_separa_el_corte_que_suena(banco, monkeypatch):
    a = tema("a")
    vc = banco.poner(cola=[a], sonando=corte(a))

    async def conectar(ctx):
        return vc

    async def encontrar(consulta, **kwargs):
        return [tema("nueva")]

    async def nada(*args, **kwargs):
        return None

    class Escribiendo:
        async def __aenter__(self):
            return None

        async def __aexit__(self, *args):
            return False

    monkeypatch.setattr(banco.cog, "_connect_voice", conectar)
    monkeypatch.setattr(wavelink.Playable, "search", encontrar)
    ctx = SimpleNamespace(
        guild=banco.guild, author=SimpleNamespace(display_name="ana"), interaction=None,
        defer=nada, send=nada, typing=Escribiendo,
    )
    await banco.cog.playnext.callback(banco.cog, ctx, query="nueva")
    assert banco.titulos() == ["a", "nueva"]


@pytest.mark.parametrize("donde, queda, sigue_el_wav", [("final", ["nueva"], False), ("siguiente", ["nueva", "~"], True)])
async def test_el_corte_de_un_tema_de_la_radio_solo_vive_si_queda_justo_antes(banco, tmp_path, monkeypatch, donde, queda, sigue_el_wav):
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path)
    wav = tmp_path / "dj_1.wav"
    wav.write_bytes(b"RIFF")
    r = tema("r")
    banco.poner(cola=[corte(r, wav)], radio=[r], sonando=tema("x"))
    await banco.post("/api/cola", resultado=banco.resultado(), donde=donde)
    assert banco.titulos() == queda and wav.exists() is sigue_el_wav


@pytest.mark.parametrize("accion", ["quitar", "mover"])
async def test_quitar_o_mover_una_cancion_borra_su_corte_y_su_wav(banco, tmp_path, monkeypatch, accion):
    monkeypatch.setattr(tts, "CACHE_DIR", tmp_path)
    wav = tmp_path / "dj_1.wav"
    wav.write_bytes(b"RIFF")
    a, b = tema("a"), tema("b")
    banco.poner(cola=[corte(a, wav), a, b], sonando=tema("x"))
    extra = {"puesto": 2} if accion == "mover" else {}
    await banco.post(f"/api/cola/{accion}", id=banco.id_de(a), **extra)
    assert banco.titulos() == (["b", "a"] if accion == "mover" else ["b"]) and not wav.exists()


async def test_mover_otra_cancion_al_frente_deja_el_corte_pegado_a_la_suya(banco):
    a, b, c = tema("a"), tema("b"), tema("c")
    banco.poner(cola=[corte(a), a, b, c], sonando=tema("x"))
    respuesta = await banco.post("/api/cola/mover", id=banco.id_de(c), puesto=1)
    assert banco.titulos() == ["c", "~", "a", "b"] and respuesta["puesto_anterior"] == 3
    await banco.post("/api/cola/mover", id=banco.id_de(c), puesto=99)
    assert banco.titulos() == ["~", "a", "b", "c"]


async def test_los_avisos_sin_cancion_se_quedan(banco):
    a = tema("a")
    banco.poner(cola=[corte(), a], sonando=tema("x"))
    await banco.post("/api/cola/quitar", id=banco.id_de(a))
    assert banco.titulos() == ["~"]


async def test_pasar_de_la_radio_la_pone_al_frente_sin_rearmar(banco):
    a, r = tema("a"), tema("r", _recommended=True)
    banco.poner(cola=[a], radio=[tema("q"), r], sonando=tema("x"))
    respuesta = await banco.post("/api/radio/pasar", id=banco.id_de(r))
    assert banco.titulos() == ["r", "a"] and len(banco.vc.auto_queue) == 1 and not banco.radios
    assert r.requester == "Panel web" and not r.recommended and respuesta["cola"]["cola"][0]["id"] == respuesta["id"]


async def test_rearmar_la_radio_registra_semilla_y_tira_el_corte_de_la_anterior(banco, monkeypatch):
    vieja, semilla = tema("vieja"), tema("semilla")
    vc = banco.poner(cola=[corte(vieja)], radio=[vieja], sonando=semilla)
    vc.node = None
    banco.cog._autoplay[SERVIDOR] = True
    armando = []

    async def mix(consulta, **kwargs):
        armando.append(vc.armando_radio)
        return [tema("nueva")]

    monkeypatch.setattr(wavelink.Playable, "search", mix)
    assert await banco.cog.rearmar_radio(vc, semilla) == 1
    assert armando == [1] and vc.armando_radio == 0 and vc.semilla == "semilla" and not vc.queue


# --- búsqueda ---------------------------------------------------------------
async def test_buscar_texto_da_diez_resultados_y_cachea(banco, monkeypatch):
    consultas = busca(monkeypatch)
    primera = await banco.post("/api/buscar", q="  soda\x00 stereo ")
    assert consultas == [("ytmsearch:soda stereo", None)] and len(primera["resultados"]) == 10
    assert set(primera["resultados"][0]) == {"resultado", "titulo", "autor", "duracion_ms", "vivo", "video"}
    assert await banco.post("/api/buscar", q="Soda Stereo") == primera and len(consultas) == 1


@pytest.mark.parametrize("q", [
    "https://www.youtube.com/watch?v=dQw4w9WgXcQ&list=RDx&t=3", "youtu.be/dQw4w9WgXcQ?si=a",
    "http://music.youtube.com/watch?v=dQw4w9WgXcQ", "youtube.com/shorts/dQw4w9WgXcQ",
])
async def test_la_direccion_de_un_video_se_rearma(banco, monkeypatch, q):
    consultas = busca(monkeypatch)
    await banco.post("/api/buscar", q=q)
    assert consultas == [("https://www.youtube.com/watch?v=dQw4w9WgXcQ", None)]


@pytest.mark.parametrize("q", [
    "x", "a" * 201, "http://evil.com/a.mp3", "file:///etc/passwd", "ftp://youtube.com/watch?v=dQw4w9WgXcQ",
    "https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ", "https://evil@youtube.com/watch?v=dQw4w9WgXcQ",
    "https://www.youtube.com/playlist?list=PL123", "https://www.youtube.com/watch?v=corto",
    "https://open.spotify.com/track/abc", "open.spotify.com/playlist/abc", "spotify:track:abc", "www.evil.com/x",
])
async def test_lo_que_no_es_texto_ni_un_video_de_youtube_no_llega_a_lavalink(banco, monkeypatch, q):
    consultas = busca(monkeypatch)
    assert "error" in await banco.post("/api/buscar", 422, q=q)
    assert consultas == []


@pytest.mark.parametrize("q", ["C:\\Windows\\a.mp3", "/etc/passwd", "//evil.com/x", "evil.com/a.mp3"])
async def test_las_rutas_locales_van_como_texto(banco, monkeypatch, q):
    consultas = busca(monkeypatch)
    await banco.post("/api/buscar", q=q)
    assert consultas == [("ytmsearch:" + q, None)]


async def test_buscar_502_504_y_429(banco, monkeypatch):
    busca(monkeypatch, wavelink.LavalinkLoadException(data={"message": "m", "severity": "s", "cause": "c"}))
    await banco.post("/api/buscar", 502, q="algo")
    monkeypatch.setattr(cola_web, "PLAZO_DE_BUSQUEDA", 0.01)
    busca(monkeypatch, asyncio.Event().wait)
    await banco.post("/api/buscar", 504, q="algo")
    monkeypatch.setattr(cola_web, "PLAZO_DE_BUSQUEDA", 5)
    suelta = asyncio.Event()
    consultas = busca(monkeypatch, suelta.wait)
    en_curso = [asyncio.create_task(banco.post("/api/buscar", q=f"tema {i}")) for i in range(3)]
    while len(consultas) < 3:
        await asyncio.sleep(0.01)
    await banco.post("/api/buscar", 429, q="una más")
    suelta.set()
    await asyncio.gather(*en_curso)
    assert banco.app["cola_web"].buscando == 0


def test_las_caches_tienen_tope():
    cache = cola_web.Cache()
    for i in range(cola_web.RESULTADOS_EN_CACHE + 5):
        cache.guardar(datos(f"t{i}"))
    assert len(cache.pistas) == cola_web.RESULTADOS_EN_CACHE


# --- pausa, saltar y estado -------------------------------------------------
async def test_pausa_repinta_el_panel_de_discord(banco):
    banco.poner(sonando=tema("x"))
    ediciones = []

    async def editar(**kwargs):
        ediciones.append(kwargs)
        raise discord.HTTPException(SimpleNamespace(status=404, reason="no"), "borrado")

    vista = SimpleNamespace(pintar=lambda vc, guild: "embed")
    banco.cog.estacion(SERVIDOR).panel = (SimpleNamespace(edit=editar), vista)
    assert await banco.post("/api/pausa", activo=1) == {"pausado": True}
    assert await banco.post("/api/pausa", activo=0) == {"pausado": False}
    await banco.reposar()
    assert ediciones == [{"embed": "embed", "view": vista}] * 2


async def test_saltar_una_sola_vez_y_solo_lo_que_se_ve(banco):
    vc = banco.poner(sonando=tema("x"))
    await banco.post("/api/saltar", 409, pista="otra")
    pista = resolver.clave_de_pista(vc.current)
    await banco.post("/api/saltar", pista=pista)
    await banco.post("/api/saltar", 409, pista=pista)
    assert vc.saltos == 1
    vc.current = corte()
    await banco.post("/api/saltar", pista="")
    vc.current = None
    await banco.post("/api/saltar", 409, pista="")
    assert vc.saltos == 2


async def test_el_estado_dice_quien_pidio_si_se_prepara_y_no_cuenta_cortes(banco):
    a = tema("a")
    vc = banco.poner(cola=[corte(a), a], sonando=tema("x", requester="ana"))
    vc.channel = SimpleNamespace(name="General")

    async def sala():
        return (await banco.get("/api/status"))["voz"][0]

    voz = await sala()
    assert (voz["en_cola"], voz["pedido_por"], voz["autor"], voz["preparando"]) == (1, "ana", "Alguien", False)
    assert voz["cola_version"] == (await banco.get("/api/cola"))["version"]
    vc.current, vc.preparando_titulo = None, "a"
    assert not (await sala())["preparando"] and (await sala())["preparando_titulo"] is None
    vc.resolviendo = 1
    assert ((await sala())["preparando"], (await sala())["preparando_titulo"]) == (True, "a")
    vc.resolviendo = 0
    async with vc._auto_lock:
        assert (await sala())["preparando"]
    assert not banco.cog._estaciones
    async with banco.cog.estacion(SERVIDOR).arranque:
        assert (await sala())["preparando"]


# --- quién lo pidió ---------------------------------------------------------
def test_lo_que_suena_conserva_quien_lo_pidio_y_su_id():
    original = tema("a", requester="ana", web_id="abc", _recommended=True)
    sonando = resolver._con_la_cara_del_original(wavelink.Playable(datos("http", "http")), original)
    assert (sonando.requester, sonando.web_id, sonando.recommended, sonando.title) == ("ana", "abc", True, "a")


async def test_resolviendo_se_ve_el_titulo_y_quien_lo_pidio_sigue(monkeypatch):
    vistos = []
    player = resolver.ResolvingPlayer.__new__(resolver.ResolvingPlayer)
    player.reanudar, player.resolviendo, player._connected, player.channel = {}, 0, True, "canal"

    async def resolve(pista):
        vistos.append(player.preparando_titulo)
        return resolver._con_la_cara_del_original(wavelink.Playable(datos("http", "http")), pista)

    async def intro_de(pista):
        return 0

    async def play(self, pista, **kwargs):
        return pista

    player.resolver = SimpleNamespace(resolve=resolve, intro_de=intro_de)
    monkeypatch.setattr(wavelink.Player, "play", play)
    sonando = await player.play(tema("a", requester="ana"))
    await player.play(corte())
    assert sonando.requester == "ana" and vistos == ["a", None] and player.preparando_titulo is None


async def test_el_reintento_conserva_quien_lo_pidio(banco):
    sonando = tema("a", requester="ana", web_id="abc")
    vc = banco.poner(sonando=sonando)
    del_evento = wavelink.Playable(datos("a"))
    await banco.cog.on_wavelink_track_exception(SimpleNamespace(player=vc, track=del_evento, exception="302"))
    assert vc.queue[0] is del_evento and (del_evento.requester, del_evento.web_id) == ("ana", "abc")


async def test_el_dj_no_nombra_al_panel_como_persona(monkeypatch):
    dj, nombres = DJ(), []
    dj.enabled = True

    async def texto(titulo, artista, session, pidio):
        nombres.append(pidio)
        return "", False, "x"

    monkeypatch.setattr(dj, "should_speak", lambda _: True)
    monkeypatch.setattr(dj, "build_text", texto)
    for quien in (config.PEDIDO_DEL_PANEL, "ana"):
        await dj.prepare(1, tema("a", requester=quien), None)
    assert nombres == ["", "ana"]


# --- canales y entrar -------------------------------------------------------
async def test_los_canales_van_con_mas_gente_primero_y_su_motivo(banco):
    guild = banco.guild
    guild.voice_channels.extend([
        Canal(guild, 11, "Fiesta", personas=4), Canal(guild, 12, "Lleno", personas=2, limite=2),
        Canal(guild, 13, "Mudo", personas=0, speak=False),
    ])
    canales = (await banco.get("/api/canales"))["canales"]
    assert [(c["nombre"], c["personas"], c["puede"]) for c in canales] == [
        ("Fiesta", 4, True), ("Lleno", 2, False), ("General", 1, True), ("Mudo", 0, False),
    ]
    assert canales[0]["id"] == "11" and canales[1]["motivo"] and canales[0]["motivo"] is None


async def test_entrar_prepara_el_player_y_programa_la_salida_por_inactividad(banco):
    canal = banco.guild.voice_channels[0]
    respuesta = await banco.post("/api/entrar", servidor=SERVIDOR, canal=10)
    assert respuesta["canal"] == "10" and canal.conexiones == [(resolver.ResolvingPlayer, 10)]
    assert banco.vc.resolver is banco.cog.resolver and banco.vc.text_channel is canal
    assert banco.vc.autoplay is wavelink.AutoPlayMode.enabled and banco.cog.estacion(SERVIDOR).idle
    await banco.post("/api/entrar", 409, servidor=SERVIDOR, canal=10)
    banco.cog.estacion(SERVIDOR).cancelar_idle()


@pytest.mark.parametrize("cambio", [{"connect": False}, {"speak": False}, {"view_channel": False}, {"limite": 1}])
async def test_entrar_sin_permiso_o_lleno_es_422(banco, cambio):
    canal = Canal(banco.guild, **cambio)
    banco.guild.voice_channels[:] = [canal]
    await banco.post("/api/entrar", 422, servidor=SERVIDOR, canal=10)
    assert not canal.conexiones
    await banco.post("/api/entrar", 404, servidor=SERVIDOR, canal=99)


async def test_entrar_dos_a_la_vez_conecta_una(banco):
    canal = banco.guild.voice_channels[0]
    canal.espera = asyncio.Event()
    primera = asyncio.create_task(banco.post("/api/entrar", servidor=SERVIDOR, canal=10))
    while not canal.conexiones:
        await asyncio.sleep(0.01)
    banco.guild.voice_client = None
    await banco.post("/api/entrar", 409, servidor=SERVIDOR, canal=10)
    canal.espera.set()
    await primera
    assert len(canal.conexiones) == 1
    banco.cog.estacion(SERVIDOR).cancelar_idle()


@pytest.mark.parametrize("error, estado", [(wavelink.ChannelTimeoutException("x"), 504), (RuntimeError("x"), 502)])
async def test_entrar_fallido_limpia_el_player_a_medias(banco, error, estado):
    banco.guild.voice_channels[0].falla = error
    await banco.post("/api/entrar", estado, servidor=SERVIDOR, canal=10)
    assert banco.guild.voice_client is None and not banco.app["cola_web"].entrando
