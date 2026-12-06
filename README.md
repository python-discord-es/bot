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

## Privacidad y datos

El bot almacena algunos datos personales (ver [TERMS.md](TERMS.md)) con
fines de moderación, con borrado automático a los 30 días y comandos para
ejercer tus derechos de acceso (`%exportar`, uso del equipo de moderación)
y de eliminación (`%olvidar`). El comando `%terminos` muestra el enlace a
la política completa en cualquier momento.

## Tengo una idea para el bot

Las futuras ideas del bot están definidas como 'Issues' en este repositorio.
Si tienes alguna sugerencia, te recomendamos que abras un nuevo 'Issue'.
