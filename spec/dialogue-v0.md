# Dialogos (v0)

Formato de los archivos `dialogues/<stem>.json` de un proyecto TurtleStudio: secuencias de lineas con hablante que pueden ramificarse mediante opciones elegidas por el jugador. Portado de Semi-FantasyConsole (`tortoisengine/dialogue.py`): mismo JSON y mismo vocabulario de acciones, con las diferencias listadas al final.

**Estado**: solo autoria. TurtleStudio edita estos archivos (pestaña *Dialogos*, `dialogue_editor.py`; modelo en `dialogues.py`), pero **todavia no se exportan al build ni existe runtime en el firmware**. Lo que sigue sobre ejecucion describe la semantica esperada para cuando exista un interprete.

## Estructura

```json
{
  "lines": [
    { "speaker": "Robot1", "text": "[t[r1_d1]]" },
    {
      "speaker": "mechaturtle", "text": "",
      "options": [
        { "text": "[t[textyes]]", "action": true, "type": "jumpdialog", "action_content": { "id": "yes" } },
        { "text": "[t[textno]]",  "action": true, "type": "jumpdialog", "action_content": { "id": "no" } }
      ]
    },
    { "id": "yes", "speaker": "Robot1", "text": "[t[r1_d6]]",
      "action": true, "type": "var_set", "action_content": { "var": "send_message_r3", "value": true } },
    { "id": "no", "speaker": "Robot1", "text": "[t[r1_d8]]" }
  ]
}
```

| Campo de linea | Tipo | Descripcion |
|---|---|---|
| `speaker` | string | Nombre del hablante (literal o `[t[clave]]`). |
| `text` | string | Texto literal, **o** exactamente un placeholder `[t[clave]]` (nunca mezclado). |
| `icon` | string, opcional | Id de sprite para el retrato. |
| `id` | string, opcional | Destino de `jumpdialog`. Puede declararse despues de la linea que salta a el. |
| `options` | lista, opcional | Si hay opciones, la linea es un punto de decision. Cada opcion: `text` + accion opcional. |
| `action`/`type`/`action_content` | opcional | Accion de la linea (ver abajo). |

Flujo por defecto: al terminar una linea se avanza a la siguiente; al pasar la ultima, el dialogo termina. Si la linea tiene opciones, primero corre la accion de la opcion elegida y luego la accion de la linea. Una accion que redirige el flujo (`jumpdialog`, `changedialog`, `finishdialog`, o una rama de `var_compare_*` que resuelve a una de ellas) reemplaza el avance por defecto.

## Acciones

Sobre de accion (en linea u opcion): `"action": true, "type": "<tipo>", "action_content": {...}`. `"action": false` = sin accion. Por tolerancia a archivos escritos a mano, si falta la clave `"action"` pero hay `"type"`, se considera accion presente.

| `type` | `action_content` | Efecto |
|---|---|---|
| `var_set` | `{"var": k, "value": v}` | Asigna `v` a la variable `k`. |
| `do_action` | `{"function": f, "value": [arg...]}` | Llama a la funcion `f`; cada arg es `{"type":"literal","value":v}` o `{"type":"var","value":k}`. |
| `jumpdialog` | `{"id": id}` | Salta a la linea con ese `id` del mismo archivo. |
| `changedialog` | `{"path": "dialogues/x.json"}` | Termina este archivo y empieza otro desde su primera linea. |
| `finishdialog` | `{}` | Termina el dialogo. |
| `var_compare_text` | `{"var": k, "values": {valor: sobre}}` | Corre el sobre anidado cuya clave coincide con el valor actual de `k`; sin coincidencia = nada. |
| `var_compare_number` | `{"var": k, "cases": [{"op", "threshold", "action": sobre}], "default": sobre}` | Primer caso cuyo `op` (`<`,`<=`,`==`,`!=`,`>=`,`>`) cumple contra `threshold` gana; si ninguno, `default`. |

Los sobres anidados de `var_compare_*` tienen la forma `{"action": true, "type": ..., "action_content": ...}` o `{"action": false}`.

### Variables

Las variables se mapean al almacen compartido `state_*` (`spec/lua/state-v0.md`): claves de hasta **31** caracteres y valores **int32** (`true`/`false` se guardan como 1/0). Un `var_set` con texto o float no es representable en el ESP32; el editor lo marca como advertencia. Con 16 slots en total, conviene reutilizar pocas variables por cartucho. `var_compare_text` compara contra la representacion decimal del entero.

`do_action` queda reservado: el mecanismo para llamar funciones Lua desde el dialogo se define junto con el runtime.

## Traducciones

Un `text` (de linea u opcion) o `speaker` de la forma `[t[clave]]` se resuelve con `translations/*.csv`, igual que las etiquetas de texto de escena (`resolve_t_placeholders` en `turtle_scene.cpp`). Al escribir una clave nueva desde el editor, su fila se crea en `translations/<stem-del-dialogo>.csv` (con desborde a `<stem>_part2.csv` pasadas 200 filas); una clave existente se edita en el CSV donde ya vive.

## Diferencias con Semi-FantasyConsole

- Placeholder `[t[clave]]` en lugar de `[<[clave]>]`. Al cargar se aceptan `[<[clave]>]` y `[T[clave]]`, y al guardar se normalizan a `[t[clave]]`.
- Variables en `state_*` (int32) en lugar de un modulo Python `scripts/<stem>_vars.py`.
