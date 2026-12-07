# Python Discord ES Bot

Para configurar y utilizar el bot solo hay que instalar los requerimientos
del bot en un entorno virtual, y ejectuar el archivo `bot.py`:

```
python -m venv env
source env/bin/activate
pip install -r requirements.txt

python bot.py
```

Actualmente el bot utilizado en el servidor tiene estas funcionalidades:

 * Moderación de canales de anuncios (eventos y ofertas)
 * Moderación automática (spam, flood, menciones, imágenes)
 * Herramientas para el equipo de moderación
 * Canales inactivos
 * Tip de la semana
 * Privacidad y datos (RGPD)

El comando `%ayuda` mostrará los comandos disponibles para moderación,
y `%terminos` el enlace a los términos de uso y política de datos.

## Moderación Canales Anuncios

La moderación de anuncios consiste en una interacción entre 3 canales,
por ejemplo:

 * `#envio-anuncios`, para que las personas envíen sus anuncios, a lo que
   el bot responderá que el mensaje ya entró en moderación.
   Ambos mensajes serán borrados.
 * `#moderación`, con cada nuevo mensaje de envio-anuncios, el bot publicará
   un mensaje avisando a los moderadores, con los botones **Aprobar** y
   **Rechazar** (los botones siguen funcionando aunque el bot se reinicie).
   También se puede usar `%aceptar ID` y `%rechazar ID razón`.
 * `#anuncios`, el bot publicará los anuncios aceptados en este canal,
   y avisará en `#envio-anuncios` de los rechazados, señalando la razón.

Al aprobar con el botón, el mensaje de moderación se reduce a un aviso de
aprobación (sin botones) y el bot confirma con un enlace al anuncio publicado.

Complementariamente en el canal de `#moderación` se podrán utilizar los
comandos:

 * `%mod` listar todos los mensajes pendientes de moderación
 * `%mod ID` mostrar información sobre el anuncio ID.
 * `%limpia N` para borrar N líneas del canal.

Si un anuncio lleva más de 24 horas pendiente, el bot avisa **una vez** al
rol de coordinación en el canal de moderación correspondiente (configurable
con `pending_reminder_hours` en `[moderation]`).

Opcionalmente, las ofertas publicadas pueden expirar: con
`ofertas_days` en la sección `[expiry]` de `config.toml` el bot borra su
copia publicada de cada oferta pasados esos días. Si no se configura, las
ofertas no expiran. Ver `config.toml.example`.

## Moderación automática

En los siguientes casos, el bot silenciará a las personas que rompan
unas de las siguientes reglas:

* **Spam**: Personas que envien mensajes de *phishing* con palabras como
  'discord', 'free', 'nitro', etc., o un mensaje ya conocido como spam.
* **Flood**: Personas que envien el mismo mensaje 3 veces o más dentro de
  una ventana de 30 minutos (el contador se reinicia cada 30 minutos).
* **Menciones**: Personas que envían mensajes con 3 menciones o más
  a roles o personas.
* **Imágenes**: Personas que envían mensajes con 2 imágenes o más en 2
  canales distintos en menos de 5 minutos (posible cuenta comprometida), o
  una imagen ya conocida como spam.

Cada detección se reporta en el canal de moderación (`channel_id`), en
**un hilo por persona**: si la misma cuenta genera varias alertas, todas
quedan en el mismo hilo. El reporte incluye cuándo se creó la cuenta y
cuándo entró al servidor, y los botones:

 * **Banear Usuario**: banea a la persona.
 * **Desmutear**: quita el rol *Muted*. Además, como el mensaje (o las
   imágenes) ya se habían guardado como spam conocido al detectarlo, se
   eliminan de esa lista para que un falso positivo no se repita.

Al usar cualquiera de los dos, el reporte se reduce a una línea con el
resultado y el hilo se archiva. Si la misma persona vuelve a ser reportada,
el hilo se reabre.

## Herramientas de moderación

Solo para el rol de coordinación:

 * `%enviar #canal mensaje`: envía un mensaje de coordinación a un canal.
 * `%archivar #canal` y `%archivar_categoria categoría`: archivan los
   mensajes de un canal (o de una categoría) en un CSV en el canal de
   moderación.
 * `%limpia N`: borra N mensajes.
 * Los errores inesperados del bot se publican en el canal de moderación
   (el detalle completo queda en `bot.log`).

## Canales inactivos

Una vez por semana el bot revisa los canales de texto de las categorías
configuradas (por ejemplo `=== 📖 | Salas por tema ===`) y archiva los que ya
no se usan, en dos etapas:

 1. **Aviso.** Si un canal lleva `inactive_days` (90) días sin mensajes de
    personas, el bot escribe en el propio canal que está inactivo y que será
    archivado en `grace_days` (30) días, con la fecha. El canal queda como
    *candidato* y se avisa al canal de moderación.
 2. **Archivado o indulto.** Pasado ese mes se mira lo que se escribió
    **después del aviso**. Para salvar el canal hace falta conversación real:
    al menos `min_messages` (5) mensajes de `min_chars` (50) o más caracteres,
    escritos por al menos `min_authors` (2) personas distintas. Los
    comentarios cortos, los mensajes de bots y las menciones, enlaces o emojis
    no cuentan para el largo. Si se cumple, se retira el aviso y no pasa nada;
    si no, el canal se **mueve a la categoría de archivados** y se le quita
    *Ver canal* a `@everyone` (conserva sus otros permisos).

Los hilos del canal cuentan como actividad. Cada informe a moderación indica
cuántos mensajes válidos y de cuántas personas hubo, para que se entienda la
decisión.

**Qué canales se tocan.** Solo canales de texto en las categorías de
`categories` (una lista, se pueden añadir más). Nunca los de la `whitelist`
(IDs), los canales de tipo *anuncios* ni los de solo lectura (informativos).
"Solo lectura" se mide para quien **puede ver** la categoría: si hace falta un
rol para verla (por ejemplo `temas`), indícalo en `access_roles`; sin él se
mide para `@everyone`, que en ese caso ni siquiera ve los canales y los
descartaría todos. Al archivar, el canal se oculta también para ese rol (si no,
seguiría visible para quien lo tiene). Si el rol indicado no existe, el bot no
toca ningún canal y lo avisa en moderación.

**Configuración** (opcional; sin la sección la función queda apagada):

```toml
[inactivity]
categories=["=== 📖 | Salas por tema ==="]   # nombres o IDs
archive_category="Canales Archivados"        # nombre o ID
access_roles=["temas"]                       # rol(es) necesarios para ver las categorías
whitelist=[123, 456]                         # canales que nunca se tocan
dry_run=true                                 # true = solo informa, no cambia nada
```

Más opciones (con sus valores por defecto): `inactive_days=90`,
`grace_days=30`, `min_messages=5`, `min_chars=50`, `min_authors=2`,
`weekday=0`, `hour=10`. Ver `config.toml.example`.

**Recomendación para empezar:** deja `dry_run=true` unas semanas. El informe
semanal en moderación dice qué avisaría y qué archivaría, sin cambiar nada;
cuando te convenza, ponlo en `false`.

**Comandos de moderación** (`/inactividad ...` y `%inactividad ...`):

 * `/inactividad avisar #canal`: envía ahora el aviso. Solo funciona si el
   canal cumple las condiciones (en una categoría monitoreada, no excluido y
   sin actividad en `inactive_days` días); si no, no hace nada y lo informa
   en el canal de moderación. Actúa de verdad aunque `dry_run` esté activo.
 * `/inactividad avisar_todos`: envía ahora el aviso a **todos** los canales
   que cumplan las condiciones (los mismos criterios de la revisión semanal),
   aunque `dry_run` esté activo, e informa en el canal de moderación.
 * `/inactividad revisar`: muestra, solo para ti, los candidatos y qué
   pasaría hoy, sin cambiar nada.
 * `/inactividad conservar #canal`: quita un canal de los candidatos y
   borra su aviso.

**Permisos del bot:** *Gestionar canales* (para mover y ocultar) y
*Ver canal*, *Leer el historial* y *Enviar mensajes* en los canales
monitoreados. El estado (IDs de canal y fechas, sin datos de personas) está
en `logs/inactive_channels.csv`. Una categoría de Discord admite 50 canales:
si la de archivados se llena, el bot lo informa y no oculta el canal.

## Tip de la semana

Cada semana el bot publica un tip de Python como **un post en un canal de
foro**, para que la conversación quede dentro de cada tip. Opcionalmente
avisa en otro canal con un mensaje que menciona al rol de avisos (fuera del
embed, para que notifique) y un embed con el título, el primer párrafo del
tip, sus temas, el enlace al post y el botón para suscribirse.

**¿Por qué una vez por semana y en un foro?**

 * 52 tips son un año de contenido; uno diario sería insostenible.
 * En un foro cada tip es un post con su propia discusión, que no se pierde
   al subir los mensajes, y el archivo se puede buscar y filtrar por
   etiquetas (`básico`, `stdlib`, `sintaxis`, `rendimiento`...).
 * Los foros se ven menos que un canal normal, por eso existe el aviso
   semanal en otro canal.

**Configuración** (todo opcional; sin `forum_channel_id` la función queda
apagada). En `config.toml`:

```toml
[tips]
forum_channel_id=123          # canal de foro donde se publican
announcement_channel_id=456   # opcional: canal que recibe el aviso semanal
ping_role="Tips"              # opcional: rol mencionado en el aviso (solo ese rol)
weekday=0                     # 0 = lunes ... 6 = domingo
hour=10                       # hora del día (hora local del servidor)
file="resources/tips.toml"
```

Recomendaciones para el foro: que solo el bot y moderación puedan **crear
posts** (todos pueden responder), y crear etiquetas con los mismos nombres
que las de los tips. El bot **no crea etiquetas**: aplica solo las que
existan, y si el foro exige una etiqueta y ninguna coincide, usa la primera.
Un rol opcional (`ping_role`) permite que las personas se *suscriban* al
aviso en vez de mencionar a todo el servidor: cada aviso lleva un botón
**"Avisarme de los tips"** que da (o quita, al pulsarlo de nuevo) ese rol, con
una respuesta visible solo para quien pulsa. El rol es la lista de
suscriptores, así que el bot no guarda nada. Con `/tip aviso` un moderador
puede publicar un mensaje fijo con ese mismo botón (por ejemplo en el canal
de reglas o de bienvenida).

**Puesta en marcha**

 1. Crea el **canal de foro** y copia su ID. Activa el modo desarrollador de
    Discord para poder copiar IDs.
 2. En el foro, crea las **etiquetas**: `básico`, `stdlib`, `sintaxis`,
    `rendimiento`, `herramientas`, `buenas-prácticas` (los mismos nombres que
    usan los tips; las mayúsculas no importan).
 3. En los permisos del foro, deja que solo el bot y moderación puedan
    **crear posts**; el resto del servidor puede ver y responder.
 4. Al bot dale en ese foro: *Ver canal, Crear publicaciones, Enviar
    mensajes en publicaciones* y *Insertar enlaces*.
 5. Opcional, para el aviso semanal: elige o crea un canal de anuncios
    (copia su ID; el bot necesita *Enviar mensajes* e *Insertar enlaces*) y
    crea un rol, por ejemplo `Tips`. Ese rol debe ser **mencionable por el
    bot** (o el bot tener *Mencionar a todos los roles*), y el rol del bot
    debe estar **por encima** del rol `Tips` en la lista de roles, además de
    tener el permiso *Gestionar roles*. Si no, el botón no podrá asignarlo.
 6. Añade la sección `[tips]` a `config.toml` (ver arriba) y reinicia el bot.
 7. Prueba: `/tip siguiente` (vista previa), `/tip publicar` (publica el primer tip y
    el aviso) y pulsa el botón dos veces. Si todo se ve bien, el bot seguirá
    solo cada semana. Con `/tip aviso` puedes poner el botón en otro canal.

**Cómo funciona**

 * Los tips están en [`resources/tips.toml`](resources/tips.toml). El bot
   publica el primero que aún no se ha usado; al agotarlos vuelve a empezar
   por el más antiguo. Recuerda lo publicado por `id` en `logs/tips_log.csv`
   (no contiene datos personales), así que se puede reordenar el archivo o
   añadir tips sin repetir ni saltarse ninguno.
 * Se revisa cada hora: desde el día y hora configurados, si esa semana aún
   no se publicó un tip, se publica. Si el bot estuvo caído en ese momento,
   lo publica al volver.
 * Comandos para moderación, disponibles como `/tip ...` (comandos de
   barra) y como `%tip ...`:
   * `/tip siguiente` (o `%tip`): muestra el próximo tip (sin publicarlo).
   * `/tip publicar`: lo publica ahora (cuenta como el de la semana).
   * `/tip saltar`: lo omite, por ejemplo si ya no aplica.
   * `/tip aviso`: publica el mensaje fijo con el botón de avisos.

   Los comandos de barra los ve cualquiera en el selector de Discord, pero
   **solo el rol de moderación puede ejecutarlos** (se comprueba al ejecutar,
   igual que con `%`); quien no lo tiene recibe un mensaje privado. Las
   respuestas de `/tip` son visibles solo para quien las ejecuta, salvo el
   mensaje de `/tip aviso`. El bot registra los comandos de barra del servidor
   al iniciar (también `/ping`, `/enviar` y `/limpia`).
 * Si el archivo tiene errores, el bot lo indica en `bot.log` y deja la
   función apagada en vez de publicar algo a medias (las pruebas también
   validan el archivo).

**Añadir tips.** Cada tip es una entrada `[[tip]]` con `id` (único y estable),
`title`, `body` (Markdown de Discord, con un ejemplo corto) y, opcionalmente,
`tags`, `source`, `url` y `author` (para dar crédito a quien lo aportó). Se
pueden proponer con un *pull request* o un *issue*. Las pruebas comprueban
que el archivo sea válido, los `id` no se repitan y los enlaces usen `https`.

**Derechos de autor.** Los tips son textos y ejemplos **originales**, escritos
para este servidor; las fuentes son enlaces a material de uso abierto (la
documentación oficial de Python, que usa la licencia de la PSF, y los PEP,
de dominio público o con licencia abierta) para profundizar. Poner
"Fuente: ..." no reemplaza el permiso de copiar: no pegues párrafos ni código
de blogs, cursos o libros. Reescribe la idea con tus palabras y tu ejemplo, y
enlaza el original en `url`. Si un tip lo aporta alguien, debe estar de
acuerdo en que se publique.

## Privacidad y datos

El bot almacena algunos datos personales (ver [TERMS.md](TERMS.md)) con
fines de moderación, con borrado automático a los 30 días y comandos para
ejercer tus derechos de acceso (`%exportar`, uso del equipo de moderación)
y de eliminación (`%olvidar`). El comando `%terminos` muestra el enlace a
la política completa en cualquier momento.

## Tengo una idea para el bot

Las futuras ideas del bot están definidas como 'Issues' en este repositorio.
Si tienes alguna sugerencia, te recomendamos que abras un nuevo 'Issue'.
