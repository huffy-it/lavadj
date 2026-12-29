# LavaDJ

Un bot de Discord que pone música de YouTube en un canal de voz. Cuando se acaba la cola sigue con temas parecidos al último que pediste. Corre en tu PC, con Windows o Linux, y lo uso en un solo servidor: el mío.

Buena parte del código existe porque YouTube cambia cosas sin avisar y la música deja de sonar. Lo que fui aprendiendo de eso está en [Lo que YouTube rompe](#lo-que-youtube-rompe), por si estás peleando con un bot parecido.

El código lo escribió casi todo una IA (Claude) y yo lo uso y lo reviso. Tiene más de mil tests, pero ningún equipo detrás.

## Qué trae

- Acepta búsquedas, enlaces y playlists de YouTube. También SoundCloud, Bandcamp, Vimeo, Twitch o un enlace directo a un audio.
- De un enlace de Spotify lee los nombres de las canciones y las busca en YouTube. De Spotify no sale audio.
- Se maneja desde Discord, con comandos o botones, y desde una página web en tu PC. En Linux hay además un panel de escritorio (GTK4).
- La letra puede salir en el chat, en un mensaje que se va editando línea a línea.
- Salta las intros habladas y los sketches de los videoclips con las marcas de [SponsorBlock](https://sponsor.ajay.app/).
- Si el bot se reinicia, vuelve al canal y retoma el tema más o menos donde iba, siempre que quede gente escuchando y no hayan pasado 6 horas.

Hubo un locutor que hablaba entre canciones y leía noticias. Molestaba más de lo que aportaba y lo saqué en diciembre de 2026, con casi 5000 líneas de código.

## Lo que YouTube rompe

El plugin de YouTube para Lavalink dejó de darme audio en agosto de 2026. Aquí las búsquedas siguen pasando por él, pero la dirección del audio la consigue [yt-dlp](https://github.com/yt-dlp/yt-dlp) y Lavalink solo la abre y la manda a Discord.

| Lo que ves | Lo que pasa | Lo que hace el bot |
|---|---|---|
| Encuentra las canciones, pero no suena ninguna | La búsqueda y el audio van por caminos distintos, y se cayó el del audio | Tras tres fallos seguidos prueba otros clientes de YouTube y, si ninguno sirve, actualiza yt-dlp |
| Un 403 en una canción cualquiera | Cerca de un tercio de las direcciones que entrega YouTube no abren en Lavalink. Insistir con la misma no sirve | Pide una nueva, hasta cuatro intentos |
| Un 302 justo al cambiar de tema | La dirección se pidió varios minutos antes de usarla | La pide unos 30 segundos antes de que termine el tema actual |
| Fallan todas, y yt-dlp a mano funciona | YouTube ata cada dirección a la IP que la pidió. Si yt-dlp sale por IPv6 y Java por IPv4, no coinciden | En Windows, `lavalink.ps1` hace que Java elija igual que yt-dlp |
| Lavalink no arranca y muestra un `XmlException` | El repositorio de donde baja el plugin devuelve una página HTML | Los scripts bajan el plugin de GitHub y verifican su SHA-256 |

Para probar a mano, no uses el video de Rick Astley (`dQw4w9WgXcQ`): hay clientes de YouTube que abren ese y fallan con casi todos los demás. Prueba también con varias canciones seguidas, porque una sola puede sonar y la siguiente no.

El bot no usa cuentas ni cookies de YouTube, y así se va a quedar.

### Si aun así no suena

Mira `logs/bot.log`. Después, con Lavalink arriba, corre `scripts/probar-que-suena.py --cortar-bot` con el Python del venv: apaga el bot, entra a un canal de voz, toca varias canciones y dice cuáles fallaron. Luego tienes que volver a arrancar el bot. El [diagnóstico completo](AGENTS.md#cuando-youtube-deja-de-sonar) está en AGENTS.md.

## Instalación

### Crear el bot en Discord

1. En el [Portal de desarrolladores de Discord](https://discord.com/developers/applications) crea una aplicación, añade un **Bot** y copia su token (irá en `DISCORD_TOKEN`).
2. En la pestaña **Bot**, activa el intent privilegiado **Message Content Intent**; sin él no se leen los comandos con prefijo.
3. En **OAuth2 > URL Generator** elige los scopes `bot` y `applications.commands` y los permisos ver canales, enviar mensajes, insertar enlaces, leer el historial, añadir reacciones, conectar y hablar. Abre la URL e invita el bot a tu servidor.
4. Para que nadie más pueda invitarlo, desactiva **Public Bot** en la pestaña **Bot**. Si el portal no te deja, primero pon **Install Link** en *None* en la pestaña **Installation**.
5. Pon los IDs de tus servidores en `SERVIDORES_PERMITIDOS` (modo desarrollador de Discord, *Copiar ID del servidor*). Con la lista llena, el bot se va de cualquier servidor nuevo que no esté en ella.

### Windows

Necesitas Python y `winget` (viene con Windows 11). Desde la raíz del proyecto, en PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\windows\setup.ps1   # una sola vez
```

`setup.ps1` crea el venv, instala las dependencias y Java, descarga Lavalink con su plugin de YouTube y crea `.env`. Si winget instaló algo, abre una terminal nueva. Pon tu `DISCORD_TOKEN` en `.env` y arranca:

```powershell
scripts\windows\start.ps1                  # levanta Lavalink, abre el panel web y corre el bot
```

### Linux

Instala con tu gestor `podman` y `curl`. No hace falta Java: se lo lleva adentro el contenedor de Lavalink. Necesitas Python 3.10 o superior.

```bash
git clone https://github.com/huffy-it/lavadj.git
cd lavadj
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env                       # y pon adentro tu DISCORD_TOKEN
scripts/lavalink/start-lavalink.sh         # el nodo de audio (start | stop | status | logs | run)
.venv/bin/python bot.py
```

Para el panel GTK4 instala `python3-gobject` y lánzalo con el python **del sistema**, no con el del venv: `python3 scripts/lavadj-panel.py`.

## Configuración

Todo sale del `.env`; su plantilla, [`.env.example`](.env.example), explica cada variable. **Nunca subas tu `.env`**: ya está en `.gitignore`.

- `DISCORD_TOKEN`: el token del bot. Es lo único obligatorio.
- `SERVIDORES_PERMITIDOS`: los servidores donde puede funcionar. Vacía, acepta cualquiera.
- `CANAL_PANEL`: el canal de texto donde sale siempre el panel de botones. Sin ella, sale en el canal del último comando.

## Uso

El prefijo por defecto es `!` (cámbialo con `PREFIX`) y `!help` lista los comandos. Todos funcionan también como comandos de barra (`/play`, `/skip`...), menos `!search`, que elige con reacciones. Para pedir música tienes que estar en un canal de voz.

| Comando | Qué hace |
|---|---|
| `!play <tema o URL>` | Reproduce o encola un tema, una URL, una playlist o un link de Spotify |
| `!playnext <tema o URL>` | Lo mete al principio de la cola |
| `!search <tema>` | Muestra 5 opciones y se elige con una reacción |
| `!queue`, `!nowplaying` | Muestra la cola; dice qué suena y quién lo pidió |
| `!pause`, `!resume`, `!skip`, `!stop` | Controlan la reproducción; `!stop` vacía la cola y sale del canal |
| `!loop`, `!shuffle`, `!volume <0-100>`, `!remove <posición>` | Repetición, mezcla, volumen y quitar un tema de la cola |
| `!autoplay [on\|off]` | Al vaciarse la cola, sigue solo con temas parecidos |
| `!radio` | Rearma la radio a partir de lo que suena |
| `!lyrics [artista - canción]`, `!letra [on\|off]` | Letra completa; letra en vivo en el chat |
| `!panel` | Vuelve a publicar el panel de botones |

Si los comandos con `/` no aparecen, vuelve a invitar al bot con el permiso `applications.commands`.

Con cada tema sale un panel de botones en Discord: pausa, salto, parar, repetición, mezcla, volumen, cola, 🎤 letra en vivo, 🔮 autoplay y 📻 radio nueva a partir de lo que suena.

El panel web está en <http://127.0.0.1:9876/> mientras el bot esté arriba. Con `/` buscas una canción y decides si suena después o al final; también ordena la cola, pausa, salta, muestra la letra y mete al bot en un canal de voz. No tiene contraseña y solo se abre desde tu propia PC: no lo expongas a la red.

## Arranque diario

- **Windows:** `scripts\windows\crear-acceso-directo.ps1` crea el acceso directo **LavaDJ** en el escritorio, que corre `start.ps1`. **Apagar todo** en el panel web baja el bot y Lavalink.
- **Linux:** `scripts/instalar-acceso-directo.sh` crea el lanzador del panel GTK4; desde ahí, **Salir al aire** levanta Lavalink y el bot, y **Cortar** los baja. Sin el panel: `start-lavalink.sh` y `bot.py`, como arriba.

## Desarrollo

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest                 # unos segundos, sin red
```

En Windows, `.venv\Scripts\python.exe` en lugar de `.venv/bin/python`.

Son tres procesos: Lavalink maneja el audio, `bot.py` habla con Discord y abre una API HTTP local, y los paneles usan esa API. Antes de tocar código lee [AGENTS.md](AGENTS.md), que tiene la arquitectura y las reglas del proyecto.

## Licencia

[MIT](LICENSE).
