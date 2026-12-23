"""Scenario metadata, bounded diagnostics and explicit native-manager gaps."""
from __future__ import annotations

from math import dist

from .host_map import test_map
from .host_reactions import configure
from .language import ScriptError


class Events:
    facts = {
        "up-compare-text": 4, "map-type": 1, "map-size": 1, "difficulty": 2, "starting-resources": 2,
        "game-type": 2, "victory-condition": 1, "death-match-game": 0,
        "taunt-detected": 2, "town-under-attack": 0,
        "up-projectile-target": 3, "up-projectile-detected": 3, "sheep-and-forage-too-far": 0, "wall-completed-percentage": 3, "enemy-captured-relics": 0, "hold-relics": 0,
        "hold-koh-ruin": 0, "up-allied-goal": 4, "up-allied-sn": 4,
        "up-pending-placement": 2, "up-allied-resource-amount": 4,
        "up-allied-resource-percent": 4,
    }
    actions = {
        "up-set-defense-priority": 4, "up-set-offense-priority": 4,
        "set-difficulty-parameter": 2, "enable-wall-placement": 1, "up-assign-builders": 4,
        "up-set-placement-data": 4, "up-reset-placement": 2,
        "fe-cc-effect-amount": 4, "acknowledge-taunt": 2, "up-send-flare": 1,
        "up-get-projectile-player": 2, "up-get-threat-data": 4, "up-get-victory-data": 3, "up-find-player-flare": 2,
        "chat-to-all": 1, "chat-to-enemies": 1, "chat-to-allies": 1,
        "chat-local-to-self": 1, "chat-to-player": 2, "up-chat-data-to-player": 4,
        "up-chat-data-to-self": 3, "up-chat-data-to-all": 3, "up-chat-data-to-allies": 3,
        "chat-to-allies-using-id": 1, "chat-to-player-using-id": 2,
        "up-chat-data-to-player-using-id": 4, "chat-to-all-using-id": 1,
        "chat-to-all-using-range": 2, "up-store-type-name": 2,
        "up-store-player-name": 1, "up-store-player-chat": 1,
        "up-store-tech-name": 2, "up-store-object-name": 0,
    }

    def scenario(self, f, op, a):
        defines = f.script.defines
        if op in ("map-type", "map-size"):
            return test_map(f, op, a[0])
        if op == "difficulty":
            n = next((self.constants[k[11:]] for k in defines
                      if k.startswith("difficulty-") and k[11:] in self.constants), None)
            if n is None:
                raise ScriptError("missing difficulty define")
            return f.test(n, *a)
        if op == "starting-resources":
            resource = next((self.constants[k[:-6]] for k in defines
                             if k.endswith("-resources-start") and k[:-6] in self.constants), None)
            if resource is None:
                raise ScriptError("missing starting resource define")
            return f.test(resource, *a)
        if op == "victory-condition":
            flags = defines.intersection(("standard-victory", "conquest"))
            if len(flags) != 1:
                f.approximate("victory:simulation")
            return f.num(a[0]) == int("standard-victory" not in defines)
        if op == "game-type":
            return f.test(2 if "death-match" in defines else 0, *a)
        return "death-match" in defines

    def prepare_events(self, f):
        if self.taunts:
            i = self.mem.get("taunt_cursor", 0)
            while i < len(self.taunts) and self.taunts[i][0] <= self.view.tick:
                _, sender, code = self.taunts[i]
                self.mem.setdefault("taunts", set()).add((sender, code))
                f.event("receive-taunt", sender=sender, number=code)
                i += 1
            self.mem["taunt_cursor"] = i
        # Observe target changes only at the script's own scan cadence.
        previous = self.mem.get("attack_since", {})
        visible = {u.id for u in self.view.visible}
        self.mem["attack_since"] = {
            (u.id, u.order.target): previous.get((u.id, u.order.target), f.ms)
            for u in self.view.own if u.order.verb == "attack" and u.order.target in visible
        }
        self.threats = getattr(self.view, "threats", None)
        if self.threats is None:
            # Older profiles can only infer damage from surviving units.
            # Keep that approximation explicit. Even here, a target class
            # must not be replaced by a per-seat object handle.
            hp = self.mem.get("hp", {})
            hurt = [(self.view.tick, -1, "", u.kind, u.pos, u.id)
                    for u in self.view.own if u.hp < hp.get(u.id, u.hp)]
            self.mem["hp"] = {u.id: u.hp for u in self.view.own}
            if hurt:
                self.mem["threat"] = hurt[-1]
            self.threats = hurt or ([self.mem["threat"]] if "threat" in self.mem else ())
        if self.threats:
            # Classify at the first scan following the event. Later movement,
            # loss of the defender, or changing the town radius cannot undo it.
            last = self.mem.get("threats_seen", -1)
            radius = f.sn.get(74, self.bank.opts["danger"])
            times = self.mem.get("last_threat_ticks", {})
            for tick, _, _, _, pos, own_id in reversed(self.threats):
                if tick <= last:
                    break
                times[own_id] = max(times.get(own_id, -1), tick)
                if dist(pos, self.seat.home) <= radius:
                    self.mem["town_threat_tick"] = max(tick, self.mem.get("town_threat_tick", -1))
            self.mem["last_threat_ticks"] = {i: t for i, t in times.items() if i in self.own
                                             and self.view.tick - t < 60*self.view.hz}
            self.mem["threats_seen"] = self.threats[-1][0]

    def threat(self, f, op, slots):
        events = self.threats
        if op == "town-under-attack":
            tick = self.mem.get("town_threat_tick")
            if tick is None:
                return False
            elapsed = self.view.tick-tick
            if elapsed >= 10*self.view.hz:
                return False
            if elapsed >= self.view.hz:
                # Documented persistence is 1..10 seconds. Only the ends
                # of that interval are unambiguous without game calibration.
                f.approximate("threat:town-window")
            return True
        if not events:
            f.approximate("threat:no-history")
            values = (-1,)*4
        else:
            tick, sender, source, target, _, _ = events[-1]
            source_class = self.catalog.classes.get(self.catalog.ids.get(source))
            target_class = self.catalog.classes.get(self.catalog.ids.get(target))
            if sender == -1 and (f.num(slots[1]) or f.num(slots[2])):
                f.approximate("threat:unseen-source")
            elif f.num(slots[2]) and source_class is None:
                f.approximate("threat:unmapped-source")
            if f.num(slots[3]) and target_class is None:
                f.approximate("threat:unmapped-target")
            values = (f.ms - tick*1000//self.view.hz, self.seat.ids.get(sender, -1),
                      source_class if source_class is not None else -1,
                      target_class if target_class is not None else -1)
        for slot, value in zip(slots, values):
            if f.num(slot):
                f.put(f.key(slot), value)
        return True

    def incoming(self, f, op, a):
        category = f.num(a[0])
        if category not in range(8):
            raise ScriptError(f"invalid projectile type {category}")
        if not hasattr(self.view, "incoming"):
            f.approximate("unobserved:"+op)
        for tick, player, kind, target in reversed(getattr(self.view, "incoming", ())):
            code = self.catalog.ids.get(kind)
            group = self.catalog.classes.get(code)
            base = self.catalog.base.get(code, code)
            if category == 7:
                pass
            elif category == 6:
                if code not in (82, 79, 234, 235, 236):
                    continue
            elif category == 5:
                if group not in (913, 954) or base in (279, 542):
                    continue
            elif category == 4:
                if self.bank.public_types[kind].medium != "water":
                    continue
            elif code not in ((109,), (82,), (79, 234, 235), (236,))[category]:
                continue
            if op == "up-projectile-detected":
                return f.test(f.ms - tick*1000//self.view.hz, *a[1:])
            if op == "up-get-projectile-player":
                f.put(f.key(a[1]), self.seat.ids[player])
                return True
            victim = self.catalog.classes.get(self.catalog.ids.get(target))
            if victim is None:
                f.approximate("projectile:unmapped-target")
                return False
            return f.test(victim, *a[1:])
        if op == "up-get-projectile-player":
            f.approximate("projectile:no-known-shooter")
            f.put(f.key(a[1]), -1)
            return True
        return False

    def execute(self, f, op, a):
        if op in ("map-type", "map-size", "difficulty", "starting-resources", "game-type",
                  "victory-condition", "death-match-game"):
            return self.scenario(f, op, a)
        if op == "sheep-and-forage-too-far":
            f.approximate("resource:food-source")
            distance = self.fact_value(f, self.view.owner, 12, 0)
            return not 0 <= distance <= 8
        if op == "wall-completed-percentage":
            return f.test(self.progress_layer(f, f.num(a[0])), *a[1:])
        if op == "up-compare-text":
            needle = f.resolve(a[1])
            if a[0] != "c:" or not (needle.startswith('"') and needle.endswith('"')):
                raise ScriptError("text comparison needs a string constant")
            return f.test(self.mem.get("text", "").find(needle[1:-1]), *a[2:])
        if op == "up-store-player-chat":
            self.mem["text"] = ""
            return True
        if op in ("up-store-tech-name", "up-store-object-name"):
            # A seat-local diagnostic buffer. No language tables, cross-seat
            # string leakage or external chat are involved.
            f.approximate("text:local-name")
            if op == "up-store-tech-name":
                code = self.unit_code(f, *a, tech=True)
                self.mem["text"] = self.catalog.techs.get(code, "")
            else:
                self.mem["text"] = self.selected.kind if self.selected else ""
            return True
        if op in ("up-store-player-name", "up-store-type-name"):
            f.approximate("text:local-name")
            self.mem["text"] = ("player-"+str(f.num(a[0])) if op == "up-store-player-name"
                                else self.catalog.objects.get(f.value(*a), ""))
            return True
        if op in ("taunt-detected", "acknowledge-taunt"):
            pending = self.mem.get("taunts")
            if not pending:
                return op != "taunt-detected"
            code, number = map(f.num, a)
            if op == "taunt-detected":
                return self.owners(f, code, lambda sender: (sender, number) in pending)
            for sender in self.players(f, code):
                pending.discard((sender, number))
            return True
        if op == "up-find-player-flare":
            self.write(f, a[1], (-1, -1))
        elif op in ("up-get-threat-data", "town-under-attack"):
            if not hasattr(self.view, "threats"):
                f.approximate("threat:observed-damage-only")
            return self.threat(f, op, a)
        elif op == "up-get-victory-data":
            f.approximate("victory:no-special-countdown")
            for slot in a:
                if f.num(slot):
                    f.put(f.key(slot), -1)
        elif op in ("up-projectile-detected", "up-projectile-target", "up-get-projectile-player"):
            return self.incoming(f, op, a)
        elif op in ("hold-relics", "hold-koh-ruin", "enemy-captured-relics"):
            f.approximate("unobserved:"+op)
            return False
        elif op.startswith("up-allied-"):
            if not any(p in self.view.allies and p != self.view.owner
                       for p in self.players(f, f.num(a[0]))):
                return False
            f.approximate("unobserved:ally-private")
            return False
        elif op in ("up-set-placement-data", "up-reset-placement"):
            self.placement_data(f, op, a)
        elif op == "up-pending-placement":
            code = f.value(*a)
            return self.count(f, code, self.view.owner, True) > self.count(f, code, self.view.owner)
        elif op == "fe-cc-effect-amount":
            # The only supported effect sets a flare's dying graphic. Preserve
            # its identifier per seat, never infer a duration from an asset
            # or route the value through the combat/economy modifiers.
            effect, item, attr, value = map(f.num, a)
            if (effect, item, attr) != (0, 274, 73):
                raise ScriptError(f"unsupported data effect {effect} on {item} field {attr}")
            self.mem["flare_attr"] = value
            f.event("flare-graphic", graphic=value)
        elif op == "up-assign-builders":
            self.set_builders(f, a)
        elif op == "enable-wall-placement":
            self.enable_layer(f, f.num(a[0]))
        elif op == "set-difficulty-parameter" and hasattr(self.view, "warnings"):
            configure(self, f, a)
        elif op in ("up-set-defense-priority", "up-set-offense-priority",
                    "set-difficulty-parameter"):
            f.approximate("manager:"+op)
            key = tuple(f.resolve(t) for t in a[:-1])
            self.mem.setdefault("settings", {})[op, key] = (f.value(*a[-2:]) if len(a) == 4
                                                           else f.num(a[-1]))
        else:
            # Output does not change other players or reach a user interface.
            f.event("diagnostic", kind=op)
        return True
