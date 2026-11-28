-- Globo de dialogo de un NPC (objeto dialogue_ballown). Aparece cuando el jugador
-- esta cerca de su dueño y desaparece al alejarse. El dueño NO se escribe aca: es el
-- enlace "owner" de la instancia en la escena (spec/scene-object-links-v0.md), asi el
-- mismo script sirve para el globo de cada robot.
--
-- Por instancia (editor de escena):
--   Enlaces: owner -> id del NPC (ej. robot_1)
--   Props:   radius (opcional, default 45) -- distancia en px al dueño para mostrarse
--   Visible: desmarcado, para que no aparezca un frame al arrancar la escena

local radius = prop("radius", 45)
-- Histeresis: se oculta recien a radius + 5, asi no parpadea si el jugador se queda
-- justo en el borde.
local hide_radius = radius + 5
local show_d2 = radius * radius
local hide_d2 = hide_radius * hide_radius

local owner_h = nil
local player_h = nil
local shown = false
local started = false
local warned = false

function _update(dt)
  if not started then
    started = true
    set_visible(false)
  end

  if not owner_h then
    owner_h = link("owner")
    if not owner_h then
      if not warned then
        warned = true
        print("dialogue_balloon " .. tostring(self_id()) .. ": enlace 'owner' sin destino ("
          .. tostring(link_id("owner")) .. ")")
      end
      return
    end
  end
  if not player_h then
    player_h = find_by_id("player")
    if not player_h then
      return
    end
  end

  local px, py = obj_posx(player_h), obj_posy(player_h)
  local ox, oy = obj_posx(owner_h), obj_posy(owner_h)
  if not px or not ox then
    return
  end
  local dx, dy = px - ox, py - oy
  local d2 = dx * dx + dy * dy

  if not shown and d2 <= show_d2 then
    shown = true
    set_visible(true)
  elseif shown and d2 > hide_d2 then
    shown = false
    set_visible(false)
  end
end
