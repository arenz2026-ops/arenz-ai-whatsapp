# Agente de propietarios

Conversa por WhatsApp con un dueño hasta dejar la visita agendada. Es aparte del agente de compradores.

1. Un asesor manda la foto del aviso al número del agente. `agente/captacion.py` la lee, abre la ficha en Propietarios y devuelve un enlace
   con el primer mensaje escrito. También se puede desde la ficha: «Abrir en WhatsApp con el mensaje».
2. La persona envía ese mensaje desde su app. El agente nunca escribe primero.
3. El dueño responde y sigue el agente (`agente/propietarios.py`): datos, horas libres de la agenda del CRM y visita con hora preliminar.
4. Queda la conversación, la nota por campos y la tarea «Visita preliminar por confirmar con …» en el CRM.

Una persona retoma cuando quiere: si escribe desde la app con el agente ya conversando, el agente se pausa con ese dueño. En la ficha
hay un botón para pausar o reanudar.

## El chat en el CRM

Cada ficha de Propietarios tiene «Chat por WhatsApp» (`agente/chat_propietarios.py`, ruta `/crm/propietarios/chat`). Sirve para los dos caminos:

- **Chip solo en el sistema** (`origin = sistema`, `/admin/activar-numero` con `"numero": "propietarios"`): el primer mensaje sale desde el CRM.
- **Chip también en la app WhatsApp Business** (`origin = app`, `/conectar-whatsapp?numero=propietarios`): además puede salir del celular, y se ve en el chat.

El primer mensaje es una plantilla de Meta, categoría marketing: nombre `primer_contacto_propietario`, idioma `es`, texto en `TEXTO_PLANTILLA`, botones de
respuesta rápida «Sí, dígame» y «No, gracias». Hasta que esté aprobada, el botón queda desactivado. Meta exige además que la persona haya aceptado antes que
le escriban: la ficha debe tener el permiso en «Sí». El texto libre solo se habilita dentro de las 24 horas desde el último mensaje del dueño.

Antes de publicar se aplica `sql/chat_propietarios.sql`. Para verlo con dueños inventados: `python eval/simulador_chat.py`.

## Dos números a la vez

`whatsapp_connection` guarda el número de compradores y `whatsapp_owner_connection` el de captación. **El de captación se conecta solo desde
`/conectar-whatsapp?numero=propietarios`**; sin ese parámetro reemplazaría al de compradores. Lo que llega al número de captación nunca
pasa al bot ni al agente de compradores, esté el agente encendido o no: si el teléfono no está en Propietarios, no se responde ni se guarda.

En Meta, la app necesita además suscribirse a los campos `smb_message_echoes` y `account_update` (WhatsApp > Configuración) para ver lo que
se envía desde el celular. El token de esa conexión caduca a los 60 días: se repite la conexión.

## Encendido, en este orden

1. Aplicar `sql/agente_propietarios.sql` en Supabase.
2. Unir a `main` (Render despliega solo). Sin variables nuevas, no cambia nada.
3. Conectar el número de captación.
4. `AGENTE_PROPIETARIOS=prueba` y una ficha marcada «Es una prueba» con un teléfono propio.
5. `AGENTE_PROPIETARIOS=on`. Para apagarlo: `off`.

## Límites

- La agenda es la del CRM; Google Calendar no se consulta. Por eso la hora queda preliminar.
- Comisión, exclusividad, contrato, registro de agente y compra directa no se responden: queda una tarea para el asesor.
- Si el servidor se reinicia justo mientras el agente escribe, ese mensaje queda guardado sin respuesta.

Conversaciones ficticias: `python eval/simulador_propietarios.py`.
