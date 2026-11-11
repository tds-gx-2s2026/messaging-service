# Guía del WebSocket para la app mobile

El socket sólo sirve para enterarse rápido. **La base de datos es la fuente de verdad:** cualquier evento se puede perder, y la app tiene que poder recuperarlo con el `GET`.

## Conexión

```ts
const socket = new WebSocket(`${wsBaseUrl}/api/ws/messages`, undefined, {
  headers: { Authorization: `Bearer ${accessToken}` },
});
```

- `wsBaseUrl` es la URL del Gateway con `wss://` (`ws://` en local). El tercer argumento con `headers` es propio de React Native; un navegador no lo soporta.
- Nunca pongas el token en la URL. El Gateway descarta la query.
- Abrí el socket cuando la app pasa a primer plano y **cerralo cuando pasa a segundo plano**. Si el servidor te ve conectado no manda push, así que un socket abierto en segundo plano puede hacerte perder avisos.

Si el Gateway rechaza el handshake, la conexión falla con un error HTTP: `401` si hay que renovar el token, `429` si superaste el rate limit y `503` si identity no responde.

## Eventos

El servidor sólo manda esto:

```json
{
  "type": "message.created",
  "message": {
    "id": "uuid",
    "conversationId": "uuid",
    "seq": 12,
    "senderId": "uuid",
    "clientMessageId": "uuid",
    "text": "hola",
    "createdAt": "2026-11-05T12:00:00Z"
  }
}
```

- También lo reciben los otros dispositivos de quien envió. Si `clientMessageId` coincide con uno que este dispositivo ya está mostrando, reemplazalo en lugar de agregarlo.
- Deduplicá siempre por `id`: un mismo mensaje puede llegar por el `POST`, por el socket y por el `GET`.
- Ignorá los `type` que no conozcas, para que se puedan sumar otros eventos sin romper versiones viejas.

**No mandes nada por el socket:** cerraría la conexión con `1008`. Para enviar, usá el `POST`. Los pings los responde el sistema solo, no hay que implementarlos.

## Enviar

```http
POST /api/conversations/:id/messages
{ "clientMessageId": "<uuid generado en la app>", "text": "hola" }
```

Generá `clientMessageId` una sola vez por mensaje y reusalo en cada reintento: `200` significa que ya estaba guardado.

## Abrir un chat y recuperar mensajes

1. **Al abrir:** `GET /api/conversations/:id/messages` trae los últimos 50, en orden ascendente por `seq`.
2. **Al hacer scroll hacia arriba:** agregá `?before=<seq del primero>`, mientras `hasMore` sea verdadero.
3. **Al reconectar:** agregá `?after=<último seq visto>` en cada chat abierto, y repetí mientras `hasMore` sea verdadero. Refrescá también `GET /api/conversations` para la lista y los no leídos.
4. **Al leer:** `POST /api/conversations/:id/read` con `{ "lastReadSeq": <seq> }`.

Los `seq` pueden tener huecos, porque una baja de cuenta borra mensajes. No los uses para detectar mensajes faltantes.

Pedí el `GET` **después** de que el socket esté abierto, para no perder lo que llegue entre uno y otro.

## Cierres y reconexión

| Código | Motivo | Qué hacer |
|---|---|---|
| `4401` | Sesión vencida o revocada | Renová el token y reconectá. Si no se puede, cerrá la sesión |
| `4409` | Se abrió una sexta conexión | No reconectes automáticamente: lo reemplazó otra |
| `1008` | La app mandó algo por el socket | Es un bug de la app: reconectá y corregilo |
| `1012` | El servicio se está reiniciando | Reconectá con espera |
| `1013` | Cliente lento o identity sin responder | Reconectá con espera |
| Otro, o se corta la red | | Reconectá con espera |

Reconectá con espera creciente y algo de azar (por ejemplo 1, 2, 4, 8… hasta 30 segundos), para que un deploy no haga reconectar a todos a la vez. Cada intento cuenta en el rate limit del Gateway. Reiniciá la espera sólo después de una conexión estable.
